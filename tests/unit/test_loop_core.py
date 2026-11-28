"""Automated learning loop core: both planes against in-memory ports. The properties that matter:
the loop never bypasses a gate, never promotes without the registry's own checks, is idempotent,
bounded (budgets, retries), plane-separated, and journals everything."""

import ast
from pathlib import Path

import pytest

from experience_engine.automation.evaluator_plane import ACTOR, EvaluatorPlaneCycle
from experience_engine.automation.learning_plane import LearningPlaneCycle
from experience_engine.domain.automation import (
    CycleStatus,
    LoopPolicy,
    Outcome,
    Plane,
    Trigger,
)
from experience_engine.domain.capability import CapabilityState
from experience_engine.governance.registry import RegistryError
from experience_engine.ports.automation import JobCounts
from experience_engine.ports.registry import StaleStateError
from loop_support import (
    T0,
    FakeBuilder,
    FakeClock,
    FakeIngest,
    FakeJournal,
    FakeWorld,
    cap,
    mem,
)

S = CapabilityState
TENANT = "bench"


def learning(ingest: FakeIngest, builder: FakeBuilder, journal: FakeJournal | None = None,
             **policy: object) -> tuple[LearningPlaneCycle, FakeJournal]:  # fmt: skip
    j = journal or FakeJournal()
    return LearningPlaneCycle(ingest=ingest, builder=builder, journal=j, clock=FakeClock(),
                              policy=LoopPolicy(**policy)), j  # type: ignore[arg-type]  # fmt: skip


def run_learning(loop: LearningPlaneCycle, j: FakeJournal, **options: object):  # type: ignore[no-untyped-def]
    cycle = j.start(TENANT, Plane.LEARNING, Trigger.MANUAL, "t", "h", dict(options), T0)
    summary = loop.run(cycle)
    j.finish(TENANT, cycle.cycle_id, summary.status().value, summary.as_dict(), None, T0)
    return summary, cycle


def evaluator(world: FakeWorld, journal: FakeJournal | None = None, clock: FakeClock | None = None,
              **policy: object) -> tuple[EvaluatorPlaneCycle, FakeJournal]:  # fmt: skip
    j = journal or FakeJournal()
    return EvaluatorPlaneCycle(
        catalog=world, evaluator=world, observer=world, governor=world, journal=j,
        clock=clock or FakeClock(), policy=LoopPolicy(**policy),  # type: ignore[arg-type]
    ), j  # fmt: skip


def run_eval(loop: EvaluatorPlaneCycle, j: FakeJournal):  # type: ignore[no-untyped-def]
    cycle = j.start(TENANT, Plane.EVALUATOR, Trigger.SCHEDULE, "t", "h", {}, T0)
    summary = loop.run(cycle)
    j.finish(TENANT, cycle.cycle_id, summary.status().value, summary.as_dict(), None, T0)
    return summary, cycle


# ---- learning plane ------------------------------------------------------------------------------
def test_jobs_are_drained_in_batches_until_the_queue_is_empty() -> None:
    ing = FakeIngest([JobCounts(20), JobCounts(5, 1), JobCounts()], cases=2)
    loop, j = learning(ing, FakeBuilder())
    s, cycle = run_learning(loop, j)
    assert (s.jobs_succeeded, s.jobs_retried, s.jobs_failed) == (25, 1, 0)
    assert ing.calls == 3  # the empty batch ended it
    assert [e.outcome for e in j.events(TENANT, cycle.cycle_id)][:2] == [Outcome.OK, Outcome.OK]


def test_draining_is_bounded() -> None:
    ing = FakeIngest([JobCounts(1)] * 50)
    loop, j = learning(ing, FakeBuilder(), max_job_batches=4)
    run_learning(loop, j)
    assert ing.calls == 4


def test_compilation_waits_for_enough_new_verified_experience() -> None:
    ing, builder = FakeIngest(cases=7), FakeBuilder()
    loop, j = learning(ing, builder, min_new_cases_to_compile=8)
    s, cycle = run_learning(loop, j)
    assert not s.compiled and builder.compiled == 0
    skip = [e for e in j.events(TENANT, cycle.cycle_id) if e.stage.value == "COMPILE"][0]
    assert skip.outcome == Outcome.SKIPPED and skip.detail["new_cases"] == 7
    ing.cases = 8
    s2, _ = run_learning(loop, j)
    assert s2.compiled and builder.compiled == 1 and builder.memory == 1
    assert (s2.candidates_registered, s2.candidates_new_versions, s2.memory_registered) == (3, 2, 6)


def test_a_cycle_with_nothing_new_is_idempotent() -> None:
    ing, builder = FakeIngest(cases=10), FakeBuilder()
    loop, j = learning(ing, builder, min_new_cases_to_compile=5)
    run_learning(loop, j)
    run_learning(loop, j)
    run_learning(loop, j)
    assert builder.compiled == 1  # compiled once; later cycles see no *new* experience
    ing.cases = 14
    run_learning(loop, j)
    assert builder.compiled == 1  # +4 < 5
    ing.cases = 15
    run_learning(loop, j)
    assert builder.compiled == 2


def test_force_compiles_regardless_of_the_threshold_but_never_without_experience() -> None:
    ing, builder = FakeIngest(cases=2), FakeBuilder()
    loop, j = learning(ing, builder, min_new_cases_to_compile=50)
    run_learning(loop, j, force=True)
    assert builder.compiled == 1
    ing.cases = 0
    s, cycle = run_learning(loop, j, force=True)
    assert builder.compiled == 1 and not s.compiled
    assert j.events(TENANT, cycle.cycle_id)[-1].detail["reason"] == "no eligible experience"


def test_memory_building_can_be_disabled_and_a_compile_failure_does_not_stop_it() -> None:
    ing, builder = FakeIngest(cases=9), FakeBuilder()
    loop, j = learning(ing, builder, build_memory=False)
    s, _ = run_learning(loop, j)
    assert s.compiled and builder.memory == 0
    builder2 = FakeBuilder()
    builder2.fail_compile = RuntimeError("compiler exploded")
    loop2, j2 = learning(FakeIngest(cases=9), builder2)
    s2, cycle = run_learning(loop2, j2)
    assert s2.failures == 1 and s2.compiled and builder2.memory == 1  # memory still built
    assert s2.status() == CycleStatus.PARTIAL
    failed = [e for e in j2.events(TENANT, cycle.cycle_id) if e.outcome == Outcome.FAILED]
    assert failed[0].stage.value == "COMPILE" and "compiler exploded" in failed[0].detail["error"]


def test_a_failed_compile_does_not_advance_the_baseline_so_it_is_retried() -> None:
    builder = FakeBuilder()
    builder.fail_compile = RuntimeError("x")
    builder.fail_memory = RuntimeError("y")
    ing = FakeIngest(cases=9)
    loop, j = learning(ing, builder)
    s, _ = run_learning(loop, j)
    assert not s.compiled and s.failures == 2 and s.cases_at_last_compile == 0
    builder.fail_compile = builder.fail_memory = None
    s2, _ = run_learning(loop, j)
    assert s2.compiled and builder.compiled == 1  # nothing was lost: the next cycle compiles


def test_a_partly_failed_compile_is_retried_next_cycle_without_waiting_for_new_experience() -> None:
    builder = FakeBuilder()
    builder.fail_compile = RuntimeError("compiler exploded")  # memory still succeeds
    ing = FakeIngest(cases=9)
    loop, j = learning(ing, builder)
    s, _ = run_learning(loop, j)
    assert s.failures == 1 and builder.memory == 1 and s.status() == CycleStatus.PARTIAL
    assert s.cases_at_last_compile == 0  # the baseline moves only when every step succeeded
    builder.fail_compile = None
    s2, _ = run_learning(loop, j)  # no new cases, yet the failed step is attempted again
    assert builder.compiled == 1 and s2.compiled and s2.cases_at_last_compile == 9
    s3, _ = run_learning(loop, j)  # and once everything succeeded the baseline holds
    assert not s3.compiled and builder.compiled == 1


def test_failed_jobs_make_the_cycle_partial() -> None:
    loop, j = learning(FakeIngest([JobCounts(3, 0, 2)], cases=0), FakeBuilder())
    s, cycle = run_learning(loop, j)
    assert (s.jobs_succeeded, s.jobs_failed, s.failures) == (3, 2, 1)
    assert s.status() == CycleStatus.PARTIAL
    assert j.events(TENANT, cycle.cycle_id)[0].outcome == Outcome.FAILED


def test_ingest_failures_are_journaled_not_raised() -> None:
    ing = FakeIngest(cases=0)
    ing.raise_on_jobs = ConnectionError("db down")
    loop, j = learning(ing, FakeBuilder())
    s, cycle = run_learning(loop, j)
    assert s.failures == 1 and s.status() == CycleStatus.PARTIAL
    assert j.events(TENANT, cycle.cycle_id)[0].outcome == Outcome.FAILED


def test_the_learning_plan_is_read_only() -> None:
    ing, builder = FakeIngest(cases=12), FakeBuilder()
    loop, j = learning(ing, builder, min_new_cases_to_compile=5)
    plan = loop.plan(TENANT)
    assert plan["would_compile"] and plan["new_cases"] == 12
    assert builder.compiled == 0 and ing.calls == 0 and j.event_log == []


# ---- evaluator plane: the full chain -------------------------------------------------------------
def test_one_cycle_carries_a_good_candidate_all_the_way_to_active() -> None:
    w = FakeWorld(required=5)
    a = w.add(cap("pool.a"))
    loop, j = evaluator(w)
    s, cycle = run_eval(loop, j)
    assert w.state[a.key()] == S.ACTIVE
    assert (s.evaluated, s.approved, s.shadow_started, s.canary_reached, s.activated) == (
        1,
        1,
        1,
        1,
        1,
    )
    assert s.observations == 10 and s.tokens == 1_000 + 10 * 100 and s.activated_assets == [a.key()]
    kinds = [(e.stage.value, e.outcome.value) for e in j.events(TENANT, cycle.cycle_id)]
    assert kinds == [
        ("VALIDATE", "OK"), ("SHADOW", "OK"), ("SHADOW", "OK"),
        ("CANARY", "OK"), ("CANARY", "OK"), ("ACTIVATE", "OK"),
    ]  # fmt: skip
    assert [c for c, _ in w.calls] == [
        "evaluate", "start_shadow", "observe-SHADOW",
        "advance_to_canary", "observe-CANARY", "activate",
    ]  # fmt: skip


def test_the_loop_cannot_skip_a_stage() -> None:
    """Every call goes through the registry's graph; an asset never reaches ACTIVE without having
    been validated, shadowed and canaried in that order."""
    w = FakeWorld(required=5)
    refs = [w.add(cap(f"c{i}")) for i in range(3)] + [w.add(mem("m0"))]
    loop, j = evaluator(w, max_evaluations_per_cycle=10)
    run_eval(loop, j)
    for ref in refs:
        seq = [c for c, k in w.calls if k == ref.key()]
        assert seq == ["evaluate", "start_shadow", "observe-SHADOW", "advance_to_canary",
                       "observe-CANARY", "activate"], ref  # fmt: skip


def test_a_failed_validation_ends_in_rejected_and_nothing_more_happens() -> None:
    w = FakeWorld()
    a = w.add(cap("bad"))
    w.verdicts[a.key()] = "FAIL"
    loop, j = evaluator(w)
    s, _ = run_eval(loop, j)
    assert w.state[a.key()] == S.REJECTED and (s.rejected, s.approved, s.shadow_started) == (
        1,
        0,
        0,
    )
    s2, _ = run_eval(loop, j)  # a rejected asset is never picked up again
    assert s2.assets_seen == 0 and [c for c, _ in w.calls] == ["evaluate"]


def test_an_inconclusive_evaluation_stays_validating_and_is_asked_again_next_cycle() -> None:
    w = FakeWorld()
    a = w.add(cap("meh"))
    w.verdicts[a.key()] = "INCONCLUSIVE"
    loop, j = evaluator(w)
    s, _ = run_eval(loop, j)
    assert w.state[a.key()] == S.VALIDATING and s.inconclusive == 1 and s.shadow_started == 0
    w.verdicts[a.key()] = "PASS"
    run_eval(loop, j)
    assert w.state[a.key()] == S.ACTIVE


def test_automatic_shadow_and_activation_can_be_switched_off() -> None:
    w = FakeWorld()
    a = w.add(cap("a"))
    loop, j = evaluator(w, auto_shadow=False)
    s, cycle = run_eval(loop, j)
    assert w.state[a.key()] == S.APPROVED and s.shadow_started == 0
    assert j.events(TENANT, cycle.cycle_id)[-1].detail["reason"] == "auto_shadow disabled"
    w2 = FakeWorld()
    b = w2.add(cap("b"))
    loop2, j2 = evaluator(w2, auto_activate=False)
    s2, _ = run_eval(loop2, j2)
    assert w2.state[b.key()] == S.CANARY and s2.activated == 0  # waits for a human


# ---- gates are never bypassed --------------------------------------------------------------------
def test_a_gate_that_needs_more_observations_waits_without_rolling_back() -> None:
    w = FakeWorld(required=25)  # more than one cycle's batch of 10
    a = w.add(cap("slow"))
    loop, j = evaluator(w, observation_batch=10)
    s1, _ = run_eval(loop, j)
    assert w.state[a.key()] == S.SHADOW and s1.observations == 10 and s1.rolled_back == 0
    run_eval(loop, j)
    s3, c3 = run_eval(loop, j)
    assert w.state[a.key()] == S.CANARY  # 25 shadow observations gathered over three cycles
    run_eval(loop, j)
    run_eval(loop, j)
    run_eval(loop, j)
    assert w.state[a.key()] == S.ACTIVE
    assert not any(c == "rollback" for c, _ in w.calls) and s3.blocked == 0


@pytest.mark.parametrize(("stage", "attr"), [("SHADOW", "shadow_ok"), ("CANARY", "canary_ok")])
def test_a_gate_that_fails_with_all_its_evidence_in_rolls_back(stage: str, attr: str) -> None:
    w = FakeWorld(required=5)
    a = w.add(cap("regressing"))
    setattr(w, attr, False)
    loop, j = evaluator(w)
    s, cycle = run_eval(loop, j)
    assert w.state[a.key()] == S.ROLLED_BACK and (s.blocked, s.rolled_back) == (1, 1)
    assert s.rolled_back_assets == [a.key()] and s.activated == 0
    kinds = [(e.stage.value, e.outcome.value) for e in j.events(TENANT, cycle.cycle_id)]
    assert (stage, "BLOCKED") in kinds and ("ROLLBACK", "OK") in kinds
    s2, _ = run_eval(loop, j)  # terminal: never retried
    assert s2.assets_seen == 0


def test_rollback_on_a_failed_gate_can_be_switched_off_and_the_asset_is_left_for_a_human() -> None:
    w = FakeWorld(required=5)
    a = w.add(cap("hold"))
    w.shadow_ok = False
    loop, j = evaluator(w, rollback_on_blocked_gate=False)
    s, _ = run_eval(loop, j)
    assert w.state[a.key()] == S.SHADOW and s.blocked == 1 and s.rolled_back == 0
    assert "rollback" not in [c for c, _ in w.calls]


def test_the_loop_acts_as_a_named_non_human_actor() -> None:
    assert ACTOR == "loop:evaluator"


# ---- budgets and retries -------------------------------------------------------------------------
def test_the_per_cycle_evaluation_budget_defers_the_rest_to_the_next_cycle() -> None:
    w = FakeWorld()
    refs = [w.add(cap(f"c{i}")) for i in range(5)]
    loop, j = evaluator(w, max_evaluations_per_cycle=2)
    s, _ = run_eval(loop, j)
    assert s.evaluated == 2 and s.skipped_budget == 3
    assert sum(w.state[r.key()] == S.CANDIDATE for r in refs) == 3
    run_eval(loop, j)
    run_eval(loop, j)
    assert all(w.state[r.key()] == S.ACTIVE for r in refs)


def test_the_token_budget_stops_starting_new_work() -> None:
    w = FakeWorld(required=1)
    w.eval_tokens = 5_000
    refs = [w.add(cap(f"c{i}")) for i in range(3)]
    loop, j = evaluator(w, max_tokens_per_cycle=5_000)
    s, _ = run_eval(loop, j)
    assert s.evaluated == 1 and s.skipped_budget >= 2  # the first evaluation used the budget
    assert sum(w.state[r.key()] == S.CANDIDATE for r in refs) == 2


def test_the_time_budget_stops_starting_new_work() -> None:
    w = FakeWorld()
    for i in range(4):
        w.add(cap(f"c{i}"))
    clock = FakeClock(tick_ms=400)
    loop, j = evaluator(w, clock=clock, max_cycle_seconds=1.0, max_evaluations_per_cycle=10)
    s, _ = run_eval(loop, j)
    assert 0 < s.evaluated < 4 and s.skipped_budget >= 1


def test_the_time_budget_is_spent_at_exactly_the_limit() -> None:
    w = FakeWorld()
    w.add(cap("only"))
    clock = FakeClock(tick_ms=1000)  # the first check sees exactly one second elapsed
    loop, j = evaluator(w, clock=clock, max_cycle_seconds=1.0)
    s, _ = run_eval(loop, j)
    assert s.evaluated == 0 and s.skipped_budget == 1 and not w.calls


def test_the_last_missing_observation_is_still_recorded() -> None:
    w = FakeWorld(required=5)
    a = w.add(cap("almost"), S.SHADOW)
    w.obs[(a.key(), "SHADOW")] = 4  # one short of the gate
    loop, j = evaluator(w)
    s, _ = run_eval(loop, j)
    assert w.obs[(a.key(), "SHADOW")] == 5 and w.state[a.key()] == S.ACTIVE
    assert s.observations == 6  # 1 shadow + 5 canary


def test_work_closest_to_done_goes_first_so_a_budget_never_starves_a_nearly_active_asset() -> None:
    w = FakeWorld(required=2)
    cand = w.add(cap("new"))
    canary = w.add(cap("almost"), S.CANARY)
    shadow = w.add(cap("mid"), S.SHADOW)
    loop, j = evaluator(w, max_evaluations_per_cycle=1)
    run_eval(loop, j)
    order = [k for _, k in w.calls]
    assert order.index(canary.key()) < order.index(shadow.key()) < order.index(cand.key())
    assert w.state[canary.key()] == S.ACTIVE and w.state[shadow.key()] == S.ACTIVE


def test_a_failing_action_is_retried_then_marked_as_needing_attention() -> None:
    w = FakeWorld()
    a = w.add(cap("flaky"))
    ok = w.add(cap("fine"))
    w.eval_error[a.key()] = ConnectionError("model endpoint down")
    loop, j = evaluator(w, max_attempts_per_stage=3)
    for expected in (1, 2, 3):
        s, cycle = run_eval(loop, j)
        assert s.failures == 1 and w.state[ok.key()] == S.ACTIVE  # the healthy asset is unaffected
        failed = [e for e in j.events(TENANT, cycle.cycle_id) if e.outcome == Outcome.FAILED]
        assert failed[0].detail["attempt"] == expected
    s4, c4 = run_eval(loop, j)  # the limit is reached: no more calls, an explicit marker
    assert s4.needs_attention == 1 and s4.failures == 0
    assert sum(1 for c, k in w.calls if c == "evaluate" and k == a.key()) == 3
    blocked = [e for e in j.events(TENANT, c4.cycle_id) if e.outcome == Outcome.BLOCKED]
    assert "needs attention" in blocked[0].detail["reason"]
    assert w.state[a.key()] == S.CANDIDATE  # nothing was forced through


def test_an_observation_failure_leaves_the_asset_where_it_is() -> None:
    w = FakeWorld()
    a = w.add(cap("obs"))
    w.obs_error[a.key()] = TimeoutError("slow")
    loop, j = evaluator(w)
    s, _ = run_eval(loop, j)
    assert s.failures == 1 and w.state[a.key()] == S.SHADOW and s.activated == 0
    del w.obs_error[a.key()]
    run_eval(loop, j)
    assert w.state[a.key()] == S.ACTIVE


@pytest.mark.parametrize("exc", [RegistryError("moved"), StaleStateError("changed")])
def test_a_concurrent_change_by_an_operator_is_a_skip_not_a_failure(exc: Exception) -> None:
    w = FakeWorld()
    a = w.add(cap("raced"), S.APPROVED)
    w.transition_error[a.key()] = exc
    loop, j = evaluator(w)
    s, cycle = run_eval(loop, j)
    assert s.failures == 0 and w.state[a.key()] == S.APPROVED
    assert j.events(TENANT, cycle.cycle_id)[-1].detail["reason"] == "state changed"


def test_an_unexpected_bug_in_one_asset_does_not_stop_the_others() -> None:
    w = FakeWorld()
    a = w.add(cap("a"))
    b = w.add(cap("b"))
    w.eval_error[a.key()] = ZeroDivisionError("bug")
    loop, j = evaluator(w)
    s, _ = run_eval(loop, j)
    assert s.failures == 1 and w.state[b.key()] == S.ACTIVE


def test_the_catalog_failing_is_journaled_not_raised() -> None:
    class Broken(FakeWorld):
        def assets(self, tenant_id, states):  # type: ignore[no-untyped-def]
            raise ConnectionError("db")

    loop, j = evaluator(Broken())
    s, _ = run_eval(loop, j)
    assert s.failures == 1 and s.status() == CycleStatus.PARTIAL


def test_the_evaluator_plan_is_ordered_and_read_only() -> None:
    w = FakeWorld()
    w.add(cap("c"))
    w.add(cap("s"), S.SHADOW)
    w.add(cap("r"), S.REJECTED)
    loop, j = evaluator(w)
    plan = loop.plan(TENANT)
    assert [(p.ref.asset_id, p.state) for p in plan] == [("s", S.SHADOW), ("c", S.CANDIDATE)]
    assert plan[1].next_action == "validate" and w.calls == [] and j.event_log == []


def test_cycles_are_deterministic() -> None:
    def trace() -> list[tuple[str, str, str | None]]:
        w = FakeWorld(required=3)
        for i in range(3):
            w.add(cap(f"c{i}"))
        w.verdicts["CAPABILITY:c1@1"] = "FAIL"
        loop, j = evaluator(w)
        run_eval(loop, j)
        return j.stages()

    assert trace() == trace()


# ---- plane separation (architecture) -------------------------------------------------------------
SRC = Path(__file__).resolve().parents[2] / "src" / "experience_engine"


def _imports(path: Path) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module)
        elif isinstance(node, ast.Import):
            names |= {a.name for a in node.names}
    return names


def test_the_learning_plane_cannot_reach_the_evaluator_registry_or_data() -> None:
    forbidden = (
        "experience_engine.automation.evaluator_plane",
        "experience_engine.governance",
        "experience_engine.evaluation",
        "experience_engine.bench",
        "experience_engine.capabilities.registry",
    )
    for name in ("learning_plane.py", "emitter.py"):
        for imp in _imports(SRC / "automation" / name):
            assert not imp.startswith(forbidden), f"{name} imports {imp}"


def test_the_evaluator_plane_cannot_compile_or_ingest() -> None:
    for imp in _imports(SRC / "automation" / "evaluator_plane.py"):
        assert "learning_plane" not in imp and not imp.startswith("experience_engine.learning")
