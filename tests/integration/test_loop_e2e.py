"""M6.6 integration (real PostgreSQL, fake model): the automated loop takes persisted runs to
governed assets with no manual step, while the unchanged registries and promotion policy keep
every gate."""

import uuid
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy import Engine
from test_learning_e2e import Env
from test_registry_e2e import COMMITTED, Oracle

from experience_engine.adapters.clock import SystemClock
from experience_engine.adapters.db import tables as t
from experience_engine.adapters.db.loop_store import SqlCycleJournal
from experience_engine.adapters.llm.fake import HeuristicFakeLLM
from experience_engine.automation.worker import PlaneWorker, WorkerConfig
from experience_engine.bench.dataset import (
    BenchTask,
    DatasetLoader,
    EvaluatorAccess,
    LoadedSplit,
    write_private_dataset,
)
from experience_engine.bench.verifier import SimulationVerifier
from experience_engine.domain.automation import (
    CycleStatus,
    LoopPolicy,
    Outcome,
    Plane,
    Stage,
    Trigger,
)
from experience_engine.domain.benchmark import ModelSettings, Split
from experience_engine.evaluation.policy import builtin_policies
from experience_engine.evaluation.runner import EvalKit, EvalSettings
from experience_engine.loop_wiring import (
    build_evaluator_cycle,
    build_learning_cycle,
    sql_episodic_hint,
    sql_learning_cost,
)

pytestmark = pytest.mark.integration
ACTOR = "loop:evaluator"
LIVE = ("APPROVED", "SHADOW", "CANARY", "ACTIVE")


class TenantLoader(DatasetLoader):
    """Benchmark tasks belong to the `bench` tenant and a capability refuses other tenants' tasks
    (correctly). Tests isolate themselves with a unique tenant, so they re-tenant what they load."""

    def __init__(self, tenant: str, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._tenant = tenant

    def load(self, split: Split) -> LoadedSplit:
        loaded = super().load(split)
        tasks = [
            BenchTask(
                task=b.task.model_copy(update={"tenant_id": self._tenant}),
                environment=b.environment,
                family=b.family,
                variant=b.variant,
            )
            for b in loaded.tasks
        ]
        return LoadedSplit(version=loaded.version, tasks=tasks)


class Loop:
    """The two workers over one database, as `ee-loop` wires them (fake model, v1 dataset)."""

    def __init__(self, env: Env, tmp_path: Path, policy: LoopPolicy) -> None:
        self.env, self.engine = env, env.engine
        self.tenant = f"loop-{uuid.uuid4().hex[:8]}"
        self.clock = SystemClock()
        self.journal = SqlCycleJournal(self.engine)
        private = tmp_path / "private"
        write_private_dataset(private, seed=424242)
        learning = build_learning_cycle(
            engine=self.engine,
            artifacts=env.artifacts,
            clock=self.clock,
            policy=policy,
            journal=self.journal,
        )
        kit = EvalKit(
            llm=HeuristicFakeLLM(),
            decisions=Oracle(),
            model=ModelSettings(provider="fake", model="heuristic-fake/1"),
            verifier=SimulationVerifier(),
            clock=self.clock,
            loader=TenantLoader(self.tenant, COMMITTED, EvaluatorAccess(), private_root=private),
            settings=EvalSettings(seeds=(0,), workers=2, serving_evidence=False),
            episodic_hint=sql_episodic_hint(self.engine, env.artifacts),
            learning_cost=sql_learning_cost(self.engine),
        )
        self.evaluator_kit = kit
        evaluator = build_evaluator_cycle(
            engine=self.engine,
            artifacts=env.artifacts,
            clock=self.clock,
            policy=policy,
            journal=self.journal,
            kit=kit,
            promotion_policies=builtin_policies("default"),
        )
        cfg = WorkerConfig(interval_seconds=None, heartbeat_seconds=30)
        self.learner = PlaneWorker(
            plane=Plane.LEARNING,
            journal=self.journal,
            clock=self.clock,
            policy=policy,
            run=learning.run,
            config=cfg,
        )
        self.evaluator = PlaneWorker(
            plane=Plane.EVALUATOR,
            journal=self.journal,
            clock=self.clock,
            policy=policy,
            run=evaluator.run,
            config=cfg,
        )

    def request(self, plane: Plane, **options: object) -> None:
        self.journal.request(
            self.tenant, plane, Trigger.API, "api:test", dict(options), self.clock.now()
        )

    def learn(self) -> dict[str, object]:
        self.request(Plane.LEARNING)
        rec = self.learner.tick(self.tenant)
        assert rec is not None and rec.status is CycleStatus.SUCCEEDED, rec
        return rec.summary

    def evaluate(self) -> dict[str, object]:
        self.request(Plane.EVALUATOR)
        rec = self.evaluator.tick(self.tenant)
        assert rec is not None and rec.status in (CycleStatus.SUCCEEDED, CycleStatus.PARTIAL), rec
        return rec.summary

    def states(self) -> dict[str, str]:
        out: dict[str, str] = {}
        with self.engine.connect() as conn:
            for table, col, kind in (
                (t.capability_versions, t.capability_versions.c.capability_id, "CAPABILITY"),
                (t.memory_versions, t.memory_versions.c.memory_id, "MEMORY"),
            ):
                q = sa.select(col, table.c.version, table.c.state).where(
                    table.c.tenant_id == self.tenant
                )
                for asset, version, state in conn.execute(q):
                    out[f"{kind}:{asset}@{version}"] = state
        return out

    def transitions(self) -> list[tuple[str, str, str]]:
        with self.engine.connect() as conn:
            rows = []
            for tr, col in (
                (t.capability_transitions, "capability_id"),
                (t.memory_transitions, "memory_id"),
            ):
                q = sa.select(tr.c[col], tr.c.to_state, tr.c.actor).where(
                    tr.c.tenant_id == self.tenant
                )
                rows += [tuple(r) for r in conn.execute(q)]
        return rows

    def evaluations(self) -> dict[str, str]:
        out: dict[str, str] = {}
        with self.engine.connect() as conn:
            for ev, col, kind in (
                (t.capability_evaluations, "capability_id", "CAPABILITY"),
                (t.memory_evaluations, "memory_id", "MEMORY"),
            ):
                q = sa.select(ev.c[col], ev.c.version, ev.c.verdict).where(
                    ev.c.tenant_id == self.tenant
                )
                for asset, version, verdict in conn.execute(q):
                    out[f"{kind}:{asset}@{version}"] = verdict
        return out


@pytest.fixture
def loop(engine: Engine, tmp_path: Path) -> Loop:
    env = Env(engine, tmp_path)
    lp = Loop(env, tmp_path, LoopPolicy(min_new_cases_to_compile=1))
    env.persist(Split.DISCOVERY, tenant=lp.tenant)
    env.deliver_events()
    return lp


def counts(engine: Engine, table: sa.Table, tenant: str, *where: sa.ColumnElement[bool]) -> int:
    q = sa.select(sa.func.count()).select_from(table).where(table.c.tenant_id == tenant, *where)
    with engine.connect() as conn:
        return int(conn.execute(q).scalar_one())


def test_the_loop_takes_experience_to_governed_assets_without_a_manual_step(loop: Loop) -> None:
    learned = loop.learn()
    assert learned["jobs_succeeded"] == 12 and learned["eligible_cases"] == 12
    assert learned["compiled"] and learned["candidates_registered"] == 2
    assert learned["memory_registered"] == 6 and learned["failures"] == 0
    # the learning plane only proposes: nothing is promoted by it
    assert set(loop.states().values()) == {"CANDIDATE"} and len(loop.states()) == 8
    assert loop.transitions() == []

    first = loop.evaluate()
    # the per-cycle evaluation budget defers the rest to the next cycle
    assert first["evaluated"] == 6 and first["skipped_budget"] == 2
    assert first["approved"] == 2 and first["activated"] == 2 and first["rejected"] == 4
    assert first["observations"] == 20 and first["failures"] == 0 and first["tokens"] > 0
    second = loop.evaluate()
    assert second["evaluated"] == 2 and second["assets_seen"] == 2 and second["activated"] == 0
    third = loop.evaluate()  # nothing is left to do: running again changes nothing
    assert third["assets_seen"] == 0 and third["tokens"] == 0
    transitions_after = loop.transitions()

    # independent evidence, read from the audit tables (not from the loop's own summary)
    states, verdicts = loop.states(), loop.evaluations()
    active = {a for a, s in states.items() if s == "ACTIVE"}
    assert {a.split(":")[0] for a in active} == {"CAPABILITY"} and len(active) == 2
    for asset, state in states.items():
        assert state in ("ACTIVE", "REJECTED")
        assert verdicts[asset] == ("PASS" if state == "ACTIVE" else "FAIL")  # state follows verdict
    assert {actor for _, _, actor in transitions_after} == {ACTOR}
    for cap in active:
        asset_id = cap.split(":")[1].split("@")[0]
        path = [to for a, to, _ in transitions_after if a == asset_id]
        assert path == ["VALIDATING", "APPROVED", "SHADOW", "CANARY", "ACTIVE"]  # no stage skipped
    ro = t.rollout_observations
    for mode in ("SHADOW", "CANARY"):
        assert counts(loop.engine, ro, loop.tenant, ro.c.mode == mode) == 10  # 5 per capability
    with loop.engine.connect() as conn:  # canary continues where shadow stopped
        for cap in active:
            asset_id = cap.split(":")[1].split("@")[0]
            seen = {
                mode: sorted(
                    r[0]
                    for r in conn.execute(
                        sa.select(ro.c.task_id).where(
                            ro.c.tenant_id == loop.tenant,
                            ro.c.capability_id == asset_id,
                            ro.c.mode == mode,
                        )
                    )
                )
                for mode in ("SHADOW", "CANARY")
            }
            # the family has only four validation tasks here, so five observations wrap around;
            # starting canary at the first task again would repeat shadow's draws exactly
            assert len(seen["SHADOW"]) == 5 and seen["SHADOW"] != seen["CANARY"]
    # only the promoted capabilities can now be executed
    executable = {d.id for d in loop.env.caps.list_executable(loop.tenant)}
    assert executable == {a.split(":")[1].split("@")[0] for a in active}

    # every action is journaled, with its cost
    events = [e for c in loop.journal.recent(loop.tenant, 10) for e in loop.journal.events(
        loop.tenant, c.cycle_id)]  # fmt: skip
    activated = {e.subject for e in events if e.stage is Stage.ACTIVATE and e.outcome is Outcome.OK}
    assert activated == active
    assert sum(e.tokens for e in events) == first["tokens"] + second["tokens"]
    assert events and all(e.correlation_id for e in events)

    # the second pass over a quiet system creates nothing new
    again = loop.learn()
    assert again["compiled"] is False and again["candidates_registered"] == 0
    assert len(loop.states()) == 8 and loop.transitions() == transitions_after


def test_a_failing_evaluation_is_retried_a_bounded_number_of_times_then_left_for_a_human(
    loop: Loop,
) -> None:
    loop.learn()

    class Broken(DatasetLoader):
        def load(self, split: Split) -> LoadedSplit:
            raise RuntimeError("private store unavailable")

    kit = loop.evaluator_kit
    object.__setattr__(kit, "loader", Broken(COMMITTED, EvaluatorAccess()))
    runs = [loop.evaluate() for _ in range(5)]
    # a failed evaluation spends no evaluation budget, so every asset is attempted each cycle
    assert [r["failures"] for r in runs[:3]] == [8, 8, 8]
    assert runs[3]["failures"] == 0 and runs[3]["needs_attention"] == 8  # then it stops trying
    attempts = [loop.journal.failed_attempts(loop.tenant, key, "VALIDATE") for key in loop.states()]
    assert attempts == [3] * 8  # bounded: never a fourth attempt
    assert "ACTIVE" not in loop.states().values()
    assert not loop.env.caps.list_executable(loop.tenant)  # a failure never exposes anything


def test_requests_made_through_the_journal_run_once_and_are_attributed(loop: Loop) -> None:
    a = loop.journal.request(
        loop.tenant, Plane.LEARNING, Trigger.API, "api:key-1", {}, loop.clock.now()
    )
    b = loop.journal.request(
        loop.tenant, Plane.LEARNING, Trigger.API, "api:key-2", {}, loop.clock.now()
    )
    assert a.cycle_id == b.cycle_id and a.status is CycleStatus.REQUESTED
    done = loop.learner.tick(loop.tenant)
    assert done is not None and done.cycle_id == a.cycle_id
    assert (done.status, done.trigger, done.requested_by) == (
        CycleStatus.SUCCEEDED,
        Trigger.API,
        "api:key-1",
    )
    assert done.policy_hash and done.finished_at is not None
    assert loop.learner.tick(loop.tenant) is None  # nothing is queued any more
    assert [c.cycle_id for c in loop.journal.recent(loop.tenant, 5)] == [a.cycle_id]
