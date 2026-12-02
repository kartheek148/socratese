"""CA-M2-EXP: features, experience schema, miner, governance, evaluation and the adapter."""

import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest
from pydantic import ValidationError

from experience_engine.adapters.external.aviator.client import (
    AviatorClient,
    UsageReader,
    document_id,
    workspace_id,
)
from experience_engine.adapters.external.aviator.experience_adapter import (
    BudgetExceeded,
    BudgetMeter,
    ExperimentRunner,
    ExpJob,
)
from experience_engine.adapters.external.aviator.registry_file import FileRagRegistryStore
from experience_engine.adapters.external.aviator.runner import PilotQuestion
from experience_engine.bench.rag_features import features_of, keyword_query
from experience_engine.domain.ca_exp import Arm, CaRunRecord, UsageSource, config_hash, run_id
from experience_engine.domain.ca_experience import (
    ExperienceBundle,
    ExperienceKind,
    FeatureRule,
    Mechanism,
    RagExperience,
)
from experience_engine.domain.capability import CapabilityState
from experience_engine.domain.evaluation import Verdict, default_policies_v3
from experience_engine.domain.rag import (
    CardSource,
    ExpectedBehavior,
    Fact,
    FactCard,
    FactKind,
    Family,
    Split,
)
from experience_engine.evaluation.rag_experiment import (
    TaskInfo,
    approval_decision,
    evaluate_candidate,
    guard_harm,
    lift,
    suite_of,
)
from experience_engine.evaluation.rag_policy import rag_policies, rag_policy
from experience_engine.governance.rag_experience import RagExperienceRegistry
from experience_engine.learning.rag_miner import MIN_SUPPORT, MinerSpec, MiningRow, mine
from experience_engine.memory.rag_experience import (
    CATALOGUE,
    MAX_GUIDANCE_TOKENS,
    TEMPLATES,
    applies,
    candidate_plan,
    estimate_tokens,
    export_bundle,
    neutral_plan,
    plan_request,
)

NOW = datetime(2026, 12, 3, tzinfo=UTC)
WS = "Workspace"
CFG = config_hash({"image": "x"})
SENTINEL_Q = "SENTINEL-QUESTION what is the total of all invoices?"
SENTINEL_A = "SENTINEL-ANSWER the total is 500."


def experience(kind: ExperienceKind = ExperienceKind.RETRY_ON_DECLINE, **kw) -> RagExperience:  # type: ignore[no-untyped-def]
    template = (
        "retry_same_question/1"
        if kind == ExperienceKind.RETRY_ON_DECLINE
        else ("enumerate_then_aggregate/1")
    )
    rules = (
        [FeatureRule(feature="is_yes_no", op="is_false")]
        if kind == ExperienceKind.RETRY_ON_DECLINE
        else [FeatureRule(feature="has_aggregate_cue", op="is_true")]
    )
    draft = RagExperience(
        experience_id=kw.pop("experience_id", "exp_rag_retry_same"),
        version=1,
        tenant_id="ca-bench",
        kind=kind,
        template_id=template,
        applicability=rules,
        mechanism=Mechanism(check="x", applicable_tasks=10),
        source_run_ids=["r1"],
        miner_version="m",
        content_hash="0" * 64,
        created_at=NOW,
    )
    return draft.model_copy(update={"content_hash": draft.hash_body(), **kw})


# ---- features and schema ---------------------------------------------------------------------
def test_features_are_deterministic_structural_and_text_free() -> None:
    f = features_of("What is the total claim amount for policy HIA-89123 and for Sarah Carr?")
    assert f == features_of(
        "What is the total claim amount for policy HIA-89123 and for Sarah Carr?"
    )
    assert f.has_identifier and f.has_aggregate_cue and f.n_entities >= 1 and not f.is_yes_no
    assert features_of("Is John fluent in English?").is_yes_no
    assert "HIA" not in f.model_dump_json()


def test_keyword_query_is_bounded_and_drops_question_words() -> None:
    kw = keyword_query("What was the registration number of the Piper PA-32-260 involved?")
    assert kw == "registration number Piper PA-32-260 involved"
    assert len(keyword_query("word " * 100).split()) <= 12


@pytest.mark.parametrize("field", ["tools", "filters", "where", "permissions", "free_text"])
def test_experience_schema_has_no_tool_filter_scope_permission_or_text_field(field: str) -> None:
    body = experience().model_dump(mode="json")
    body[field] = "x"
    with pytest.raises(ValidationError):
        RagExperience.model_validate(body)
    with pytest.raises(ValidationError):
        FeatureRule(feature="tools", op="is_true")  # type: ignore[arg-type]


def test_every_template_is_within_the_token_bound() -> None:
    for tid, text in TEMPLATES.items():
        if "{" not in text:
            assert estimate_tokens(text) <= MAX_GUIDANCE_TOKENS, tid


# ---- renderer / bundle ----------------------------------------------------------------------
def bundle(*exps: RagExperience, states: dict[str, str] | None = None) -> ExperienceBundle:
    return export_bundle(
        "ca-bench", list(exps), states or {e.experience_id: "APPROVED" for e in exps}
    )


def test_no_bundle_or_no_applicable_experience_leaves_the_request_unchanged() -> None:
    f = features_of(SENTINEL_Q)
    assert plan_request(SENTINEL_Q, f, None).first_message == SENTINEL_Q
    other = experience(ExperienceKind.PREPEND_GUIDANCE)
    p = plan_request("Who is the manager?", features_of("Who is the manager?"), bundle(other))
    assert p.first_message == "Who is the manager?" and p.applied_ids == ()


def test_guidance_is_prepended_template_text_only() -> None:
    e = experience(ExperienceKind.PREPEND_GUIDANCE, experience_id="exp_rag_enumerate_aggregate")
    p = plan_request(SENTINEL_Q, features_of(SENTINEL_Q), bundle(e))
    assert p.first_message.endswith(SENTINEL_Q)
    assert p.first_message.startswith(TEMPLATES["enumerate_then_aggregate/1"])
    assert 0 < p.guidance_tokens <= MAX_GUIDANCE_TOKENS
    assert p.applied_ids == ("exp_rag_enumerate_aggregate",)


def test_bundle_with_unapproved_or_tampered_content_is_refused() -> None:
    e = experience()
    f = features_of(SENTINEL_Q)
    with pytest.raises(ValueError, match="non-APPROVED"):
        plan_request(SENTINEL_Q, f, bundle(e, states={e.experience_id: "VALIDATING"}))
    tampered = bundle(e).model_copy(update={"bundle_hash": "1" * 64})
    with pytest.raises(ValueError, match="hash"):
        plan_request(SENTINEL_Q, f, tampered)


def test_neutral_plan_matches_applicability_and_carries_no_procedure() -> None:
    e = experience(ExperienceKind.PREPEND_GUIDANCE)
    f = features_of(SENTINEL_Q)
    n = neutral_plan(SENTINEL_Q, f, e.applicability)
    assert n.first_message.endswith(SENTINEL_Q) and "enumerate" not in n.first_message.lower()
    other = features_of("Who is the manager?")
    assert neutral_plan("Who is the manager?", other, e.applicability).first_message == (
        "Who is the manager?"
    )
    assert candidate_plan(e, SENTINEL_Q, f).first_message != n.first_message


def test_catalogue_rules_use_known_features() -> None:
    f = features_of("What is the total for HIA-89123?")
    assert any(applies(list(c.applicability), [], f) for c in CATALOGUE)


# ---- miner -----------------------------------------------------------------------------------
def rows(n_apply: int, success_apply: int, n_rest: int, success_rest: int) -> list[MiningRow]:
    out = []
    fa, fr = features_of("What is the total amount?"), features_of("Who is the manager?")
    for i in range(n_apply):
        ok = i < success_apply
        out.append(MiningRow(f"a{i}", f"ta{i}", fa, "VERIFIED_SUCCESS" if ok else "FAILURE",
                             "ANSWERED" if ok else "DECLINED"))  # fmt: skip
    for i in range(n_rest):
        ok = i < success_rest
        out.append(MiningRow(f"r{i}", f"tr{i}", fr, "VERIFIED_SUCCESS" if ok else "FAILURE",
                             "ANSWERED" if ok else "ANSWERED"))  # fmt: skip
    return out


GAP = MinerSpec("agg", "feature_gap", lambda f: f.has_aggregate_cue)
DECL = MinerSpec("retry", "decline_share", lambda f: not f.is_yes_no)


def test_miner_admits_a_supported_feature_gap_and_rejects_the_rest_with_reasons() -> None:
    (ok,) = mine(rows(10, 2, 10, 8), [GAP])
    assert ok.admitted and ok.mechanism.applicable_tasks == 10
    (no_gap,) = mine(rows(10, 5, 10, 5), [GAP])
    assert not no_gap.admitted and "mechanism not supported" in no_gap.reasons[0]
    (thin,) = mine(rows(MIN_SUPPORT - 1, 0, 10, 8), [GAP])
    assert not thin.admitted and "support" in thin.reasons[0]
    (ceiling,) = mine(rows(10, 10, 10, 10), [GAP])
    assert not ceiling.admitted


def test_decline_share_mechanism_needs_enough_declines_and_is_deterministic() -> None:
    assert mine(rows(10, 2, 10, 8), [DECL])[0].admitted
    no_decl = [r for r in rows(10, 2, 10, 8) if r.termination != "DECLINED"]
    assert not mine(no_decl, [DECL])[0].admitted
    assert mine(rows(10, 2, 10, 8), [GAP, DECL]) == mine(rows(10, 2, 10, 8), [GAP, DECL])


# ---- policy ----------------------------------------------------------------------------------
def test_rag_policy_changes_only_floors_and_leaves_paired_v3_untouched() -> None:
    p, base = rag_policy(), default_policies_v3()["low"]
    assert p.min_paired_tasks == 19 and base.min_paired_tasks == 59
    assert p.method == base.method and p.confidence == base.confidence
    assert p.noninferiority_margin == base.noninferiority_margin
    assert p.min_heldout_success_rate == 0 and base.min_heldout_success_rate > 0
    assert default_policies_v3()["low"].policy_hash() == base.policy_hash()
    assert set(rag_policies()) == {"low", "medium", "high"}


# ---- records and evaluation -----------------------------------------------------------------
def rec(
    qid: str,
    arm: Arm,
    ok: bool,
    *,
    rep: int | None = None,
    split: str = "VALIDATION",
    family: str = "F1_LOOKUP",
    declined: bool = False,
    candidate: str | None = None,
    tokens: int = 1000,
) -> CaRunRecord:
    repetition = (1 if arm == Arm.A_PRIME else 0) if rep is None else rep
    return CaRunRecord(
        run_id=run_id(qid, arm, repetition, CFG + (candidate or "")),
        question_id=qid,
        split=split,
        family=family,
        source="synthetic",
        arm=arm,
        repetition=repetition,
        config_hash=CFG,
        card_hash=CFG,
        verifier_version="v",
        status="VERIFIED_SUCCESS" if ok else "FAILURE",
        termination="DECLINED" if declined else "ANSWERED",
        http_status=200,
        latency_ms=1000,
        tokens_in=tokens,
        tokens_out=10,
        llm_requests=6,
        usage_source=UsageSource.USAGE_TABLE,
        thread_id="t",
        caller="c",
        candidate_id=candidate,
    )


def info(qid: str, **kw) -> TaskInfo:  # type: ignore[no-untyped-def]
    base = {"split": "VALIDATION", "family": "F1_LOOKUP", "workspace": "W", "guard": False,
            "applicable": True}  # fmt: skip
    return TaskInfo(task_id=qid, **{**base, **kw})


def beneficial_world(n: int) -> tuple[dict[str, TaskInfo], list[CaRunRecord], list[CaRunRecord]]:
    """Every task: baseline declines in both draws on a third of them; the retry rescues those."""
    infos, base, treated = {}, [], []
    for k in range(n):
        qid = f"q{k}"
        fam = "F1_LOOKUP" if k % 2 == 0 else "F2_MULTI_HOP"
        infos[qid] = info(qid, family=fam)
        infos[f"s{k}"] = info(f"s{k}", split="DISCOVERY", family=fam)
        for pre, split in (("q", "VALIDATION"), ("s", "DISCOVERY")):
            hard = k % 3 == 0
            base += [
                rec(f"{pre}{k}", Arm.A, not hard, split=split, family=fam, declined=hard),
                rec(f"{pre}{k}", Arm.A_PRIME, not hard, split=split, family=fam, declined=hard),
            ]
            treated.append(
                rec(f"{pre}{k}", Arm.B, True, rep=1, split=split, family=fam, candidate="c")
            )
        infos[f"g{k}"] = info(f"g{k}", family="F5_ABSTAIN", guard=True)
        base += [rec(f"g{k}", Arm.A, True, family="F5_ABSTAIN"),
                 rec(f"g{k}", Arm.A_PRIME, True, family="F5_ABSTAIN")]  # fmt: skip
        treated.append(rec(f"g{k}", Arm.B, True, rep=1, family="F5_ABSTAIN", candidate="c"))
    return infos, base, treated


def run_eval(n: int, treated_override=None):  # type: ignore[no-untyped-def]
    infos, base, treated = beneficial_world(n)
    return (
        evaluate_candidate(
            experience(),
            rag_policy(),
            infos=infos,
            primary_family="F1_LOOKUP",
            baseline=base,
            treated=treated if treated_override is None else treated_override(treated),
            protocol_hash=CFG,
            model_settings={},
            now=NOW,
        ),
        infos,
        base,
        treated,
    )


def test_suites_follow_split_family_and_guard_role() -> None:
    assert suite_of(info("a", split="DISCOVERY"), "F1_LOOKUP").value == "SOURCE_REPLAY"  # type: ignore[union-attr]
    assert suite_of(info("a"), "F1_LOOKUP").value == "HELD_OUT"  # type: ignore[union-attr]
    assert suite_of(info("a", family="F2_MULTI_HOP"), "F1_LOOKUP").value == "TRANSFER"  # type: ignore[union-attr]
    assert suite_of(info("a", guard=True), "F1_LOOKUP").value == "NEGATIVE"  # type: ignore[union-attr]
    assert suite_of(info("a", applicable=False), "F1_LOOKUP") is None
    assert suite_of(info("a", split="HIDDEN_TRANSFER"), "F1_LOOKUP") is None


def test_a_beneficial_retry_with_enough_paired_tasks_passes_policy_and_approval() -> None:
    report, infos, base, treated = run_eval(60)
    assert report.verdict == Verdict.PASS, report.reasons
    # the unchanged paired-v3 verdict is attached beside the experiment-scale one
    assert report.counterfactuals[0].policy_name == default_policies_v3()["low"].name
    ids = {t for t, i in infos.items() if suite_of(i, "F1_LOOKUP") and not i.guard
           and i.split == "VALIDATION"}  # fmt: skip
    vs = lift(treated, [r for r in base if r.arm == Arm.A_PRIME], ids)
    assert vs is not None and vs.mean_diff > 0 and vs.lower > 0
    ok, why = approval_decision(report.verdict, vs, None)
    assert ok, why


def test_too_few_paired_tasks_is_inconclusive_not_a_pass() -> None:
    report, *_ = run_eval(9)
    assert report.verdict == Verdict.INCONCLUSIVE


def test_harm_on_guard_tasks_fails_the_candidate() -> None:
    def hurt(treated: list[CaRunRecord]) -> list[CaRunRecord]:
        return [
            r.model_copy(update={"status": "FAILURE"}) if r.question_id.startswith("g") else r
            for r in treated
        ]

    report, infos, base, treated = run_eval(60, hurt)
    assert report.false_applicability_rate == 1.0 and report.verdict == Verdict.FAIL
    from experience_engine.evaluation.rag_experiment import assemble

    assert guard_harm(assemble(infos, "F1_LOOKUP", base, hurt(treated))) == 1.0


def test_approval_needs_a_positive_lift_even_when_the_policy_passes() -> None:
    report, infos, base, _ = run_eval(60)
    same = [r.model_copy(update={"arm": Arm.B, "candidate_id": "c", "repetition": 1})
            for r in base if r.arm == Arm.A_PRIME]  # fmt: skip
    ids = {t for t, i in infos.items() if i.split == "VALIDATION" and not i.guard}
    vs = lift(same, [r for r in base if r.arm == Arm.A_PRIME], ids)
    assert vs is not None and vs.mean_diff == 0
    assert not approval_decision(Verdict.PASS, vs, None)[0]
    assert not approval_decision(Verdict.INCONCLUSIVE, vs, None)[0]


def test_counterfactual_must_not_beat_the_candidate() -> None:
    report, infos, base, treated = run_eval(60)
    ids = {t for t, i in infos.items() if i.split == "VALIDATION" and not i.guard}
    better = [r.model_copy(update={"status": "VERIFIED_SUCCESS"}) for r in treated]
    worse = [r.model_copy(update={"status": "FAILURE"}) if r.question_id.endswith("3") else r
             for r in treated]  # fmt: skip
    vs_cf = lift(worse, better, ids)
    assert vs_cf is not None and vs_cf.lower < 0
    ok, why = approval_decision(
        Verdict.PASS, lift(treated, [r for r in base if r.arm == Arm.A_PRIME], ids), vs_cf
    )
    assert not ok and any("counterfactual" in w for w in why)


# ---- governance with the file registry ------------------------------------------------------
class FixedClock:
    def now(self) -> datetime:
        return NOW


def test_candidate_becomes_approved_only_through_a_passing_stored_evaluation(
    tmp_path: Path,
) -> None:
    store = FileRagRegistryStore(tmp_path / "reg.json")
    exp = experience()
    store.add_version(exp, CapabilityState.CANDIDATE)
    reg = RagExperienceRegistry(store, rag_policies(), FixedClock())  # type: ignore[arg-type]
    reg.start_validation("ca-bench", exp.experience_id, 1, "t")
    report, *_ = run_eval(60)
    assert reg.complete_evaluation(report, "t") == CapabilityState.APPROVED
    again = FileRagRegistryStore(tmp_path / "reg.json")  # persisted across processes
    rec_ = again.get_version("ca-bench", exp.experience_id, 1)
    assert rec_ is not None and rec_.state == CapabilityState.APPROVED
    assert [a["to"] for a in again.audit()] == ["VALIDATING", "APPROVED"]
    with pytest.raises(ValueError):
        again.add_version(exp, CapabilityState.CANDIDATE)  # versions are immutable


def test_inconclusive_stays_validating_and_a_failed_candidate_is_rejected(tmp_path: Path) -> None:
    store = FileRagRegistryStore(tmp_path / "reg.json")
    exp = experience()
    store.add_version(exp, CapabilityState.CANDIDATE)
    reg = RagExperienceRegistry(store, rag_policies(), FixedClock())  # type: ignore[arg-type]
    reg.start_validation("ca-bench", exp.experience_id, 1, "t")
    small, *_ = run_eval(9)
    assert reg.complete_evaluation(small, "t") == CapabilityState.VALIDATING
    reg.reject("ca-bench", exp.experience_id, 1, "t", "no lift")
    rec_ = store.get_version("ca-bench", exp.experience_id, 1)
    assert rec_ is not None and rec_.state == CapabilityState.REJECTED


# ---- adapter and runner ---------------------------------------------------------------------
class FakeAviator:
    def __init__(self, answer: str = SENTINEL_A) -> None:
        self.calls: list[dict[str, object]] = []
        self.answer = answer

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "result": self.answer,
                "references": [{"document_id": document_id(WS, "Doc"), "chunks": []}],
                "queryMetadata": {"usedQuery": "q"},
            },
        )


def card() -> FactCard:
    return FactCard(
        question_id="q1",
        workspace=WS,
        question_sha256=hashlib.sha256(b"q1").hexdigest(),
        family=Family.LOOKUP,
        expected_behavior=ExpectedBehavior.ANSWER,
        required_facts=[Fact(id="f", kind=FactKind.NUMBER, value="500")],
        evidence_docs=["Doc"],
        source=CardSource.SYNTHETIC,
        split=Split.VALIDATION,
    )


def make_runner(tmp_path: Path, fake: FakeAviator, cap: int = 10**9):  # type: ignore[no-untyped-def]
    client = AviatorClient("http://a", transport=httpx.MockTransport(fake))

    def usage_rows(argv: list[str]) -> str:
        callers = [c["caller"] for c in fake.calls]
        return "\n".join(f"{c}|100|10|3" for c in callers)

    meter = BudgetMeter(cap, tmp_path / "ledger.json")
    runner = ExperimentRunner(
        client,
        UsageReader(run=usage_rows),
        stems_by_doc_id={document_id(WS, "Doc"): "Doc"},
        base_cfg_hash=CFG,
        protocol_hash="p",
        records_path=tmp_path / "rec.jsonl",
        raw_path=tmp_path / "raw.jsonl",
        meter=meter,
        stage="t",
        workers=1,
        batch=2,
    )
    return runner, meter


def job(arm: Arm, plan, first=None, rep: int = 0) -> ExpJob:  # type: ignore[no-untyped-def]
    q = PilotQuestion("q1", SENTINEL_Q, card(), ())
    return ExpJob(q, features_of(SENTINEL_Q), arm, "exp_rag_x", "", rep, plan, first)


def test_guidance_changes_only_the_message_and_records_stay_text_free(tmp_path: Path) -> None:
    fake = FakeAviator()
    runner, _ = make_runner(tmp_path, fake)
    e = experience(ExperienceKind.PREPEND_GUIDANCE, experience_id="exp_rag_enumerate_aggregate")
    f = features_of(SENTINEL_Q)
    runner.run(
        [
            job(Arm.B, candidate_plan(e, SENTINEL_Q, f)),
            job(Arm.N, neutral_plan(SENTINEL_Q, f, e.applicability)),
        ]
    )
    b, n = fake.calls
    assert b["messages"][0]["content"].startswith(TEMPLATES["enumerate_then_aggregate/1"])  # type: ignore[index]
    assert b["where"] == n["where"] == [{"workspaceID": workspace_id(WS)}]
    assert b["inlineCitation"] == n["inlineCitation"] and b["context"] != n["context"]
    assert "SENTINEL" not in (tmp_path / "rec.jsonl").read_text()


def test_a_retry_policy_acts_only_after_a_recorded_decline(tmp_path: Path) -> None:
    fake = FakeAviator()
    runner, _ = make_runner(tmp_path, fake)
    e = experience()
    plan = candidate_plan(e, SENTINEL_Q, features_of(SENTINEL_Q))
    answered = rec("q1", Arm.A_PRIME, False)
    declined = rec("q1", Arm.A_PRIME, False, declined=True, tokens=500)
    kept = runner.run([job(Arm.B, plan, answered, rep=1)])[0]
    assert fake.calls == [] and not kept.retried and kept.status == answered.status
    retried = runner.run([job(Arm.B, plan, declined, rep=2)])[0]
    assert len(fake.calls) == 1 and retried.retried and retried.retry_of == declined.run_id
    assert retried.tokens_in == 100 + 500 and retried.first_call_tokens_in == 500
    assert retried.status == "VERIFIED_SUCCESS"  # the retry answer carries the fact
    assert fake.calls[0]["messages"][0]["content"] == SENTINEL_Q  # type: ignore[index]


def test_runs_are_idempotent_and_the_budget_stops_the_experiment(tmp_path: Path) -> None:
    fake = FakeAviator()
    runner, meter = make_runner(tmp_path, fake, cap=10**9)
    e = experience(ExperienceKind.PREPEND_GUIDANCE, experience_id="exp_rag_enumerate_aggregate")
    plan = candidate_plan(e, SENTINEL_Q, features_of(SENTINEL_Q))
    runner.run([job(Arm.B, plan)])
    runner.run([job(Arm.B, plan)])
    assert len(fake.calls) == 1 and meter.spent == 110
    tight, tight_meter = make_runner(
        tmp_path / "x" if (tmp_path / "x").mkdir() is None else tmp_path, fake, cap=1000
    )
    tight_meter.charge("earlier", 999, 1)  # also: the reserve is the planning cost per run
    with pytest.raises(BudgetExceeded):
        tight.run([job(Arm.B, plan, rep=1)])
    assert len(fake.calls) == 1
    assert BudgetMeter(1000, tmp_path / "x" / "ledger.json").spent == 999  # persisted


def test_the_reserve_assumes_heavy_runs_so_a_batch_cannot_overshoot_the_cap(tmp_path: Path) -> None:
    from experience_engine.adapters.external.aviator.experience_adapter import RESERVE_PER_RUN

    meter = BudgetMeter(1_000_000, tmp_path / "l.json")
    meter.charge("x", 500_000, 5)
    meter.check(reserve=2 * RESERVE_PER_RUN)  # 900k planned: allowed
    with pytest.raises(BudgetExceeded):
        meter.check(reserve=3 * RESERVE_PER_RUN)  # 1.1M planned: refused before any run starts
