"""M6.7: replicate-calibrated promotion policy (`paired-v3`). The v1 and v2 policies must stay
bit-for-bit unchanged; the new gates are pure functions of recorded rows."""

import json
import random

import pytest
from pydantic import TypeAdapter, ValidationError
from test_evaluation_registry import FakeRegistryStore, definition, service
from test_policy_v2 import LOW2, T, big_plan, good_arms, row, suites

from experience_engine.capabilities.registry import PromotionBlockedError
from experience_engine.domain.capability import CapabilityState as S
from experience_engine.domain.evaluation import (
    AnyPolicy,
    Arm,
    EvaluationReport,
    ExcessEvidence,
    PairedPolicy,
    PromotionPolicy,
    RiskBasedPolicy,
    RiskEvidence,
    Suite,
    Verdict,
    default_policies,
    default_policies_v2,
    default_policies_v3,
)
from experience_engine.evaluation.engine import evaluate
from experience_engine.evaluation.policy import POLICY_SETS, builtin_policies, load_policies
from experience_engine.evaluation.power import sized_acceptance, zero_event_tasks
from experience_engine.evaluation.risk import build_excess_evidence, build_risk_evidence
from experience_engine.evaluation.risk_policy import (
    decide,
    decide_verdict_v2,
    excess_regression_gate,
    paired_noninferiority_gate,
    relative_gates,
    variant_excess_gates,
)
from experience_engine.evaluation.runner import EvalSettings, _counterfactuals
from experience_engine.ports.registry import ObservationStats, VersionRecord

V3 = default_policies_v3()
LOW3, MED3, HIGH3 = V3["low"], V3["medium"], V3["high"]
H = Suite.HELD_OUT

HASHES = {
    ("v1", "low"): "7b6f0944819b6d81a5a5caa29b8f23837b8aff83a1be6531cb99c73ae9856bf9",
    ("v1", "medium"): "0dc4b4e10369dcfe4d9093691f2d01a68c492f2822143b63ad3c66714b5c95f8",
    ("v1", "high"): "063f0c1923719f13909c282e35d45ae2c8fa96094773a48bbec327cd4e6a06bb",
    ("v2", "low"): "df3e5aa35fdc05c663f40b127e15f024dc2b09b75fb8a8d0a929b56073d14ad9",
    ("v2", "medium"): "e960ba6e35c96dce98f55d9b8dbb0188a3c879f3480c82eacf4a7a15a6651b58",
    ("v2", "high"): "b6264833f5fbc07978eae2c9421064555b951a2be525a8f6664f60ee74392684",
}


# ---- the existing policies are untouched ----------------------------------------------------
def test_v1_and_v2_policy_hashes_are_pinned_and_unchanged() -> None:
    for risk in ("low", "medium", "high"):
        assert default_policies()[risk].policy_hash() == HASHES[("v1", risk)]
        assert default_policies_v2()[risk].policy_hash() == HASHES[("v2", risk)]


def test_v3_fields_never_leak_into_v1_or_v2_and_json_validates_only_as_its_own_version() -> None:
    adapter: TypeAdapter[AnyPolicy] = TypeAdapter(AnyPolicy)
    v1, v2, v3 = (
        default_policies()["low"],
        default_policies_v2()["low"],
        LOW3,
    )
    assert "max_excess_regression" not in v1.model_dump() | v2.model_dump()
    assert type(adapter.validate_python(v1.model_dump(mode="json"))) is PromotionPolicy
    assert type(adapter.validate_python(v2.model_dump(mode="json"))) is RiskBasedPolicy
    assert type(adapter.validate_python(v3.model_dump(mode="json"))) is PairedPolicy
    with pytest.raises(ValidationError):
        PairedPolicy.model_validate(v2.model_dump(mode="json"))
    with pytest.raises(ValidationError):
        RiskBasedPolicy.model_validate(v3.model_dump(mode="json"))
    assert len({v1.policy_hash(), v2.policy_hash(), v3.policy_hash()}) == 3


def test_a_paired_policy_needs_at_least_two_baseline_draws() -> None:
    data = LOW3.model_dump(mode="json")
    for bad in (0, 1):
        with pytest.raises(ValidationError):
            PairedPolicy.model_validate({**data, "min_baseline_draws": bad})
    assert PairedPolicy.model_validate({**data, "min_baseline_draws": 2}) == LOW3


def test_policy_set_and_loader_expose_paired_v3() -> None:
    assert "paired-v3" in POLICY_SETS
    assert builtin_policies("paired-v3") == V3
    assert load_policies(None, "paired-v3")["low"].name == "default-low-v3"


def test_a_policy_file_of_v3_policies_round_trips(tmp_path) -> None:  # type: ignore[no-untyped-def]
    path = tmp_path / "p.json"
    path.write_text(json.dumps({k: p.model_dump(mode="json") for k, p in V3.items()}))
    loaded = load_policies(path)
    assert loaded == V3 and all(isinstance(p, PairedPolicy) for p in loaded.values())


# ---- frozen parameters (docs/experiments/gate-calibration-design.md section 4) --------------
FROZEN = {
    "low": dict(
        delta=0.10, floor=59, variant=0.20, shadow=(9, 7), canary=(21, 16), margin=0.05, conf=0.95
    ),
    "medium": dict(
        delta=0.05, floor=149, variant=0.10, shadow=(15, 12), canary=(28, 24), margin=0.02,
        conf=0.95,
    ),
    "high": dict(
        delta=0.02, floor=183, variant=0.05, shadow=(19, 17), canary=(34, 32), margin=0.0,
        conf=0.975,
    ),
}  # fmt: skip
SPECS = {  # p_bad, p_good, alpha, beta
    ("low", "shadow"): (0.50, 0.85, 0.10, 0.15),
    ("low", "canary"): (0.60, 0.85, 0.10, 0.10),
    ("medium", "shadow"): (0.60, 0.90, 0.10, 0.10),
    ("medium", "canary"): (0.70, 0.92, 0.05, 0.10),
    ("high", "shadow"): (0.70, 0.95, 0.05, 0.10),
    ("high", "canary"): (0.80, 0.97, 0.025, 0.10),
}


@pytest.mark.parametrize("risk", ["low", "medium", "high"])
def test_frozen_values_match_the_design_and_their_derivations(risk: str) -> None:
    p, want, v2 = V3[risk], FROZEN[risk], default_policies_v2()[risk]
    assert p.method == "paired-noninferiority-excess/1" and p.version == 3
    assert p.name == f"default-{risk}-v3"
    assert (p.max_excess_regression, p.min_paired_tasks) == (want["delta"], want["floor"])
    assert (p.max_variant_excess, p.min_variant_tasks, p.min_baseline_draws) == (
        want["variant"],
        8,
        2,
    )
    assert (p.noninferiority_margin, p.confidence) == (want["margin"], want["conf"])
    assert p.min_paired_tasks == zero_event_tasks(p.noninferiority_margin, p.confidence)
    for stage in ("shadow", "canary"):
        rule = sized_acceptance(*SPECS[(risk, stage)])
        assert (rule.n, rule.k) == want[stage]
    shadow, canary = (
        sized_acceptance(*SPECS[(risk, "shadow")]),
        sized_acceptance(*SPECS[(risk, "canary")]),
    )
    assert p.min_shadow_observations == shadow.n
    assert p.max_shadow_failure_rate == shadow.shadow_failure_ceiling
    assert p.min_canary_observations == canary.n
    assert p.min_canary_success_rate == canary.canary_success_floor
    # inherited from v2 unchanged (only the listed fields differ)
    for field in (
        "min_heldout_success_rate", "min_transfer_success_rate", "min_success_lower_bound",
        "max_false_applicability_rate", "min_heldout_n", "min_transfer_n", "canary_fraction",
        "bootstrap_resamples", "bootstrap_seed", "critical_terminations", "max_exec_token_ratio",
    ):  # fmt: skip
        assert getattr(p, field) == getattr(v2, field), field


class RiskStore(FakeRegistryStore):
    """The fake store, but the asset declares the risk class under test (the registry selects the
    policy from the definition)."""

    def __init__(self, risk: str, state: S) -> None:
        super().__init__(state)
        self.risk = risk

    def get_version(self, tenant_id, capability_id, version):  # type: ignore[no-untyped-def]
        rec = super().get_version(tenant_id, capability_id, version)
        if rec is None:
            return None
        return VersionRecord(tenant_id, capability_id, version, rec.state, definition(self.risk))


@pytest.mark.parametrize("risk", ["low", "medium", "high"])
def test_rollout_rules_are_enforced_exactly_by_the_registry(risk: str) -> None:
    policies = {**default_policies(), risk: V3[risk]}
    asset = definition(risk).id
    shadow_n, shadow_k = FROZEN[risk]["shadow"]
    canary_n, canary_k = FROZEN[risk]["canary"]
    for verified in range(shadow_n + 1):
        store = RiskStore(risk, S.SHADOW)
        store.stats[(1, "SHADOW")] = ObservationStats(shadow_n, verified, shadow_n, 0)
        svc = service(store, policies)
        assert svc.policy_for(store.get_version("bench", asset, 1)).name == f"default-{risk}-v3"  # type: ignore[arg-type]
        if verified >= shadow_k:
            svc.advance_to_canary("bench", asset, 1, "ev")
            assert store.states[1] == S.CANARY
        else:
            with pytest.raises(PromotionBlockedError, match="failure rate"):
                svc.advance_to_canary("bench", asset, 1, "ev")
    for verified in range(canary_n + 1):
        store = RiskStore(risk, S.CANARY)
        store.stats[(1, "CANARY")] = ObservationStats(canary_n, verified, canary_n, 0)
        svc = service(store, policies)
        if verified >= canary_k:
            svc.activate("bench", asset, 1, "ev")
            assert store.states[1] == S.ACTIVE
        else:
            with pytest.raises(PromotionBlockedError, match="canary success"):
                svc.activate("bench", asset, 1, "ev")


def test_one_observation_fewer_than_the_sized_count_is_blocked() -> None:
    store = RiskStore("low", S.CANARY)
    store.stats[(1, "CANARY")] = ObservationStats(20, 20, 20, 0)  # n=21 required for low
    with pytest.raises(PromotionBlockedError, match="canary observations"):
        service(store, {**default_policies(), "low": LOW3}).activate("bench", "id", 1, "ev")


# ---- excess evidence ------------------------------------------------------------------------
def trial(task: str, base: list[bool | None], asset: list[bool | None], *, variant: str = "v",
          suite: Suite = H) -> list:  # type: ignore[type-arg]  # fmt: skip
    rows = []
    for seed, ok in enumerate(base):
        rows.append(row(suite, Arm.BASELINE, task, ok, seed=seed, variant=variant))
    for seed, ok in enumerate(asset):
        rows.append(row(suite, T, task, ok, seed=seed, variant=variant))
    return rows


def excess_of(*trials) -> ExcessEvidence:  # type: ignore[no-untyped-def]
    return build_excess_evidence([r for t in trials for r in t], T.value)


def test_only_the_first_baseline_draw_selects_and_the_rest_calibrate() -> None:
    ev = excess_of(
        trial("a", [True, True], [False, False]),  # solved twice, asset always fails: e = 1 - 0
        trial("b", [True, False], [False, False]),  # baseline fails its re-draw too: e = 1 - 1
        trial("c", [True, False], [True, True]),  # asset better than the re-draw: e = 0 - 1
        trial("d", [False, True], [False, False]),  # first draw failed: not selected, e = 0
    )
    assert ev.excess == [1.0, 0.0, -1.0, 0.0]
    assert (ev.n_selected, ev.n_dropped, ev.n_unreplicated, ev.min_baseline_draws) == (3, 0, 0, 2)


def test_a_task_with_three_baseline_draws_averages_the_comparators() -> None:
    ev = excess_of(trial("a", [True, True, False], [True, False]))  # asset fail .5, comparator .5
    assert ev.excess == [0.0]


def test_unknown_unreplicated_and_other_suites_are_handled_explicitly() -> None:
    ev = excess_of(
        trial("u1", [None, True], [True, True]),  # unknown selection draw: dropped
        trial("u2", [True, None], [True, True]),  # no valid comparator: dropped
        trial("u3", [True, True], [None, None]),  # no valid asset draw: dropped
        trial("r1", [True], [True]),  # one baseline draw only: unreplicated
        trial("ok", [True, True], [True, None]),  # an unknown asset draw is ignored
        trial("s", [True, True], [False, False], suite=Suite.SOURCE_REPLAY),  # not compared
    )
    assert ev.excess == [0.0]
    assert (ev.n_selected, ev.n_dropped, ev.n_unreplicated, ev.min_baseline_draws) == (1, 3, 1, 1)


def test_variants_are_grouped_over_all_their_scored_tasks() -> None:
    ev = excess_of(
        trial("a", [True, True], [False, False], variant="w"),
        trial("b", [False, False], [False, False], variant="w"),  # unselected still counts as 0
        trial("c", [True, True], [True, True], variant="x"),
        trial("d", [True, False], [True, True], variant="x"),  # better than the re-draw: negative
    )
    assert ev.variant_excess == {"w": [1.0, 0.0], "x": [0.0, -1.0]}


def test_no_rows_means_zero_baseline_draws_and_an_open_gate_that_says_why() -> None:
    ev = excess_of()
    assert ev.excess == [] and ev.min_baseline_draws == 0 and ev.n_unreplicated == 0
    gate = excess_regression_gate(LOW3, ev3([], draws=0))
    assert gate[0] == "open" and "fewer than 2 baseline draws" in gate[1]
    assert "no scorable" in excess_regression_gate(LOW3, ev3([]))[1]


def test_excess_evidence_is_opt_in_and_earlier_reports_serialise_unchanged() -> None:
    rows = trial("a", [True, True], [True, True])
    plain = build_risk_evidence(rows, T.value)
    assert plain.excess is None and "excess" not in plain.model_dump(mode="json")
    with_ex = build_risk_evidence(rows, T.value, with_excess=True)
    assert with_ex.excess is not None and "excess" in with_ex.model_dump(mode="json")
    assert RiskEvidence.model_validate_json(with_ex.model_dump_json()) == with_ex
    assert RiskEvidence.model_validate_json(plain.model_dump_json()) == plain
    # every field other than `excess` is computed identically
    assert plain.model_dump() == with_ex.model_dump(exclude={"excess"})


def test_a_no_op_asset_has_zero_expected_excess_but_positive_raw_regressions() -> None:
    rng = random.Random(20260607)
    rows = []
    for i in range(6000):
        q = rng.betavariate(0.6 * 5.667, 0.4 * 5.667)  # mean .6, ICC .15
        base = [rng.random() < q for _ in range(2)]
        asset = [rng.random() < q for _ in range(2)]
        rows += trial(f"t{i}", base, asset)
    ev = build_risk_evidence(rows, T.value, with_excess=True)
    assert ev.excess is not None
    mean_excess = sum(ev.excess.excess) / len(ev.excess.excess)
    assert abs(mean_excess) < 0.01
    assert ev.n_regressions / ev.n_pairs > 0.15  # the raw rule would see a "regression rate"


# ---- gates ----------------------------------------------------------------------------------
def ev3(excess, *, diffs=None, variants=None, draws=2, unrep=0, selected=10):  # type: ignore[no-untyped-def]
    ex = ExcessEvidence(
        excess=list(excess), n_selected=selected, n_dropped=0, n_unreplicated=unrep,
        min_baseline_draws=draws, variant_excess=variants or {},
    )  # fmt: skip
    n = len(ex.excess)
    return RiskEvidence(
        n_pairs=1, n_regressions=0, n_dropped_unknown=0, regression_tasks=1, regression_mass=0.0,
        improvement_tasks=0, variant_pairs={}, paired_diffs=[0.0] * n if diffs is None else diffs,
        source_tasks=8, source_mass=8.0, termination_counts={}, excess=ex,
    )  # fmt: skip


def test_excess_gate_is_open_without_replicates_or_tasks() -> None:
    no_ex = ev3([0.0] * 80).model_copy(update={"excess": None})
    assert excess_regression_gate(LOW3, no_ex)[0] == "open"
    assert excess_regression_gate(LOW3, ev3([0.0] * 80, draws=1))[0] == "open"
    status, text = excess_regression_gate(LOW3, ev3([0.0] * 80, unrep=3))
    assert status == "open" and "3 paired task(s) with fewer than 2" in text
    assert excess_regression_gate(LOW3, ev3([]))[0] == "open"


def test_excess_gate_passes_fails_or_stays_open_by_its_bounds_and_the_size_floor() -> None:
    assert excess_regression_gate(LOW3, ev3([0.0] * 80))[0] == "pass"
    status, text = excess_regression_gate(LOW3, ev3([0.0] * 58))  # one below the 59-task floor
    assert status == "open" and "underpowered: 58 paired tasks, policy requires 59" in text
    assert excess_regression_gate(LOW3, ev3([0.0] * 59))[0] == "pass"  # exactly at the floor
    assert excess_regression_gate(LOW3, ev3([1.0] * 6 + [0.0] * 74))[0] == "open"  # UCB > delta
    assert excess_regression_gate(LOW3, ev3([0.5] * 48 + [0.0] * 32))[0] == "fail"
    # clear harm needs no floor
    assert excess_regression_gate(LOW3, ev3([1.0] * 10))[0] == "fail"


def test_excess_gate_tolerance_boundary_is_inclusive() -> None:
    at = LOW3.model_copy(update={"max_excess_regression": 0.5})
    status, _ = excess_regression_gate(at, ev3([0.5] * 80))  # bounds exactly at the tolerance
    assert status == "pass"
    below = at.model_copy(update={"max_excess_regression": 0.49})
    assert excess_regression_gate(below, ev3([0.5] * 80))[0] == "fail"


def test_excess_is_judged_against_the_class_tolerance() -> None:
    values = [0.5] * 6 + [0.0] * 74  # mean 3.75%: inside low's 10%, outside medium's 5% bound
    assert excess_regression_gate(LOW3, ev3(values))[0] == "pass"
    assert excess_regression_gate(MED3, ev3(values))[0] != "pass"


def test_noninferiority_floor_boundary_is_exact() -> None:
    assert paired_noninferiority_gate(LOW3, ev3([0.0] * 59, diffs=[0.0] * 59))[0] == "pass"
    assert paired_noninferiority_gate(LOW3, ev3([0.0] * 58, diffs=[0.0] * 58))[0] == "open"


def test_noninferiority_gate_has_an_evidence_size_floor() -> None:
    assert paired_noninferiority_gate(LOW3, ev3([0.0] * 80, diffs=[0.0] * 80))[0] == "pass"
    status, text = paired_noninferiority_gate(LOW3, ev3([0.0] * 24, diffs=[0.0] * 24))
    assert status == "open" and "underpowered: 24 paired tasks, policy requires 59" in text
    # zero-variance diffs would pass the bootstrap at n = 2; the floor stops that
    assert paired_noninferiority_gate(LOW3, ev3([], diffs=[0.0, 0.0]))[0] == "open"
    # clearly worse than the baseline fails at any size
    assert paired_noninferiority_gate(LOW3, ev3([0.0] * 10, diffs=[-0.5] * 10))[0] == "fail"
    # a mean inside the margin but with a wide bound stays open
    wide = [1.0] * 10 + [-1.0] * 10 + [0.0] * 60
    assert paired_noninferiority_gate(LOW3, ev3([0.0] * 80, diffs=wide))[0] == "open"


def test_variant_gate_fails_only_on_a_clearly_high_lower_bound() -> None:
    ev = ev3(
        [0.0] * 20,
        variants={
            "bad": [0.5] * 12,  # lower bound 0.5 > 0.2: fails
            "noisy": [1.0] * 3 + [0.0] * 7,  # mean 0.3 > 0.2 but the lower bound is below it
            "small": [1.0] * 7,  # fewer than 8 tasks: never blocks
        },
    )
    gates = variant_excess_gates(LOW3, ev)
    assert [g[0] for g in gates] == ["fail"] and "variant bad" in gates[0][1]
    assert variant_excess_gates(LOW3, ev.model_copy(update={"excess": None})) == []


def test_variant_gate_boundaries_are_exact() -> None:
    at = LOW3.model_copy(update={"max_variant_excess": 0.5})
    # exactly min_variant_tasks tasks are judged; one fewer are not
    assert variant_excess_gates(LOW3, ev3([], variants={"v": [1.0] * 8})) != []
    assert variant_excess_gates(LOW3, ev3([], variants={"v": [1.0] * 7})) == []
    # a lower bound exactly at the tolerance does not fail (0.5 sums exactly)
    assert variant_excess_gates(at, ev3([], variants={"v": [0.5] * 8})) == []
    assert variant_excess_gates(at, ev3([], variants={"v": [0.6] * 8})) != []


def test_relative_gates_switch_with_the_policy_kind() -> None:
    ev = ev3([0.0] * 80)
    v3_text = " ".join(g[1] for g in relative_gates(LOW3, ev) if g)
    assert "excess regression" in v3_text
    assert len([g for g in relative_gates(LOW3, ev, require_paired=False) if g]) == 1
    small = ev3([0.0] * 24)
    assert [g[0] for g in relative_gates(LOW3, small) if g] == ["open", "open"]  # both below floor
    assert "underpowered" in relative_gates(LOW3, small)[1][1]  # type: ignore[index]


# ---- verdict --------------------------------------------------------------------------------
def verdict3(ev: RiskEvidence, policy: PairedPolicy = LOW3):  # type: ignore[no-untyped-def]
    return decide_verdict_v2(
        policy, suites(), false_applicability_rate=0.0, evidence=ev, treatment=T
    )


def test_a_neutral_asset_passes_at_the_designed_size_and_is_underpowered_below_it() -> None:
    v, why = verdict3(ev3([0.0] * 80))
    assert v == Verdict.PASS and why == ["all promotion gates satisfied"]
    v, why = verdict3(ev3([0.0] * 24))  # the M6.5 evidence size
    assert v == Verdict.INCONCLUSIVE
    assert all("underpowered: 24 paired tasks, policy requires 59" in w for w in why)


def test_a_harmful_asset_fails_at_both_sizes() -> None:
    for n in (24, 80):
        v, why = verdict3(ev3([0.6] * n, diffs=[-0.4] * n))
        assert v == Verdict.FAIL and any("worse than baseline" in w for w in why)


def test_the_absolute_floors_still_apply_under_v3() -> None:
    weak = suites(held=(36, 20), transfer=(36, 20))  # 56% success
    v, why = decide_verdict_v2(
        LOW3, weak, false_applicability_rate=0.0, evidence=ev3([0.0] * 80), treatment=T
    )
    assert v == Verdict.FAIL and any("held-out success" in w for w in why)


def test_dispatcher_routes_paired_policies_to_the_new_gates() -> None:
    kw = dict(false_applicability_rate=0.0, regressions=0, treatment=T)
    ev = ev3([0.0] * 80)
    assert decide(LOW3, suites(), evidence=ev, **kw) == verdict3(ev)  # type: ignore[arg-type]
    # v2 on the same evidence ignores the excess block and uses its own gates
    v2_v, v2_why = decide(LOW2, suites(), evidence=ev, **kw)  # type: ignore[arg-type]
    assert not any("excess regression" in w for w in v2_why)
    assert (v2_v, v2_why) == decide_verdict_v2(
        LOW2, suites(), false_applicability_rate=0.0, evidence=ev, treatment=T
    )


# ---- engine integration ---------------------------------------------------------------------
def test_engine_records_excess_evidence_and_counterfactuals_for_a_v3_policy() -> None:
    rep = evaluate(
        big_plan(
            good_arms(),
            policy=LOW3,
            seeds=[0, 1],
            counterfactual_policies=[default_policies()["low"], LOW2],
        )
    )
    assert isinstance(rep.policy, PairedPolicy) and rep.policy_hash == LOW3.policy_hash()
    assert rep.risk_evidence is not None and rep.risk_evidence.excess is not None
    assert rep.risk_evidence.excess.min_baseline_draws == 2
    assert [c.policy_name for c in rep.counterfactuals] == ["default-low", "default-low-v2"]
    assert EvaluationReport.model_validate_json(rep.model_dump_json()) == rep
    # a smaller evidence set than the floor never PASSes, whatever the asset does
    assert rep.verdict in (Verdict.INCONCLUSIVE, Verdict.PASS)
    n_paired = len(rep.risk_evidence.paired_diffs)
    assert (rep.verdict == Verdict.PASS) == (n_paired >= LOW3.min_paired_tasks)


def test_engine_with_one_seed_is_open_for_v3_never_pass() -> None:
    rep = evaluate(big_plan(good_arms(), policy=LOW3, seeds=[0]))
    assert rep.verdict == Verdict.INCONCLUSIVE
    assert any("fewer than 2 baseline draws" in r for r in rep.reasons)


def test_earlier_policies_do_not_pay_for_excess_evidence() -> None:
    rep = evaluate(big_plan(good_arms()))
    assert rep.risk_evidence is not None and rep.risk_evidence.excess is None
    assert "excess" not in json.loads(rep.model_dump_json())["risk_evidence"]


def test_settings_resolve_counterfactual_sets_per_risk_class_and_skip_the_governing_set() -> None:
    s = EvalSettings(counterfactual_sets=("default", "risk-v2", "paired-v3"))
    cf = _counterfactuals(s, LOW3)
    assert [p.name for p in cf] == ["default-low", "default-low-v2"]
    assert [p.name for p in _counterfactuals(s, MED3)] == ["default-medium", "default-medium-v2"]
    assert _counterfactuals(EvalSettings(), LOW3) == []
    assert POLICY_SETS == ("default", "risk-v2", "paired-v3")
    assert Arm.CAPABILITY.value == "C_CAPABILITY"
    assert HIGH3.max_excess_regression == 0.02
