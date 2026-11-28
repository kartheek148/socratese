"""PlaneWorker: claims requested cycles, starts due scheduled ones, always records the outcome."""

import time
from datetime import timedelta

from experience_engine.automation.worker import PlaneWorker, WorkerConfig
from experience_engine.domain.automation import CycleRecord, CycleStatus, LoopPolicy, Plane, Trigger
from loop_support import T0, FakeClock, FakeJournal

POLICY = LoopPolicy()
L, E = Plane.LEARNING, Plane.EVALUATOR


class Summary:
    def __init__(self, status: CycleStatus = CycleStatus.SUCCEEDED, **data: int) -> None:
        self._status, self._data = status, data

    def as_dict(self) -> dict[str, int]:
        return dict(self._data)

    def status(self) -> CycleStatus:
        return self._status


def worker(journal: FakeJournal, run, plane: Plane = L, **cfg) -> PlaneWorker:  # type: ignore[no-untyped-def]
    return PlaneWorker(
        plane=plane,
        journal=journal,
        clock=FakeClock(),
        policy=POLICY,
        run=run,
        config=WorkerConfig(**cfg),
    )


def test_a_requested_cycle_is_claimed_run_and_recorded_with_its_summary() -> None:
    j, seen = FakeJournal(), []

    def run(c: CycleRecord) -> Summary:
        seen.append((c.status, c.trigger, c.policy_hash, c.options))
        return Summary(CycleStatus.PARTIAL, failures=1)

    queued = j.request("t", L, Trigger.API, "api:k", {"force": True}, T0)
    done = worker(j, run, interval_seconds=None).tick("t")

    assert seen == [(CycleStatus.RUNNING, Trigger.API, POLICY.policy_hash(), {"force": True})]
    assert done is not None and done.cycle_id == queued.cycle_id
    assert done.status is CycleStatus.PARTIAL and done.summary == {"failures": 1}
    assert done.finished_at is not None and done.error is None


def test_without_a_schedule_only_requested_cycles_run() -> None:
    j, runs = FakeJournal(), []
    w = worker(j, lambda c: runs.append(c) or Summary(), interval_seconds=None)
    assert w.tick("t") is None and runs == [] and j.cycles == {}


def test_a_scheduled_cycle_starts_when_the_plane_has_never_run_or_is_due() -> None:
    j, runs = FakeJournal(), []
    w = worker(j, lambda c: runs.append(c.trigger) or Summary(), interval_seconds=3600)

    first = w.tick("t")  # never ran
    assert first is not None and first.trigger is Trigger.SCHEDULE
    assert first.requested_by == "loop:learning" and runs == [Trigger.SCHEDULE]
    assert w.tick("t") is None  # ran moments ago: not due

    old = j.start("t2", L, Trigger.SCHEDULE, "loop", "h", {}, T0 - timedelta(hours=2))
    j.finish("t2", old.cycle_id, "SUCCEEDED", {}, None, T0 - timedelta(hours=2))
    assert w.tick("t2") is not None  # two hours ago with a one hour interval: due again
    assert w.tick("t") is None  # other tenants are unaffected


def test_the_schedule_is_per_plane() -> None:
    j = FakeJournal()
    done = j.start("t", E, Trigger.SCHEDULE, "loop", "h", {}, T0)
    j.finish("t", done.cycle_id, "SUCCEEDED", {}, None, T0)
    ran = []
    w = worker(j, lambda c: ran.append(c.plane) or Summary(), L, interval_seconds=3600)
    assert w.tick("t") is not None and ran == [L]  # the evaluator's recent run is not ours


def test_a_failing_cycle_is_recorded_not_raised() -> None:
    j = FakeJournal()

    def boom(_c: CycleRecord) -> Summary:
        raise RuntimeError("database went away " + "x" * 2000)

    j.request("t", L, Trigger.API, "api:k", {}, T0)
    done = worker(j, boom, interval_seconds=None).tick("t")
    assert done is not None and done.status is CycleStatus.FAILED
    assert done.error is not None and done.error.startswith("RuntimeError: database went away")
    assert len(done.error) < 600  # bounded
    assert done.summary == {}


def test_another_runner_of_the_same_plane_makes_the_tick_a_no_op() -> None:
    j, runs = FakeJournal(), []
    j.start("t", L, Trigger.SCHEDULE, "other-worker", "h", {}, T0)
    j.request("t", L, Trigger.API, "api:k", {}, T0)  # waits behind the running cycle
    w = worker(j, lambda c: runs.append(c) or Summary(), interval_seconds=1)
    assert w.tick("t") is None and runs == []
    assert [c.status for c in j.cycles.values()] == [CycleStatus.RUNNING, CycleStatus.REQUESTED]


def test_a_long_cycle_keeps_beating_and_stops_beating_when_it_ends() -> None:
    j = FakeJournal()

    def slow(_c: CycleRecord) -> Summary:
        time.sleep(0.25)
        return Summary()

    j.request("t", E, Trigger.API, "api:k", {}, T0)
    w = worker(j, slow, E, interval_seconds=None, heartbeat_seconds=0.02)
    done = w.tick("t")
    assert done is not None and done.status is CycleStatus.SUCCEEDED
    assert len(j.beats) >= 3
    settled = len(j.beats)
    time.sleep(0.1)
    assert len(j.beats) == settled  # the beat thread is gone once the cycle is finished


def test_a_cycle_reclaimed_while_running_does_not_overwrite_the_reclaimed_outcome() -> None:
    j = FakeJournal()

    def reclaimed_midway(c: CycleRecord) -> Summary:
        j.cycles[c.cycle_id] = c.model_copy(
            update={"status": CycleStatus.FAILED, "error": "lease expired", "finished_at": T0}
        )
        return Summary(evaluated=1)

    j.request("t", L, Trigger.API, "api:k", {}, T0)
    done = worker(j, reclaimed_midway, interval_seconds=None).tick("t")
    assert done is not None and done.status is CycleStatus.FAILED and done.error == "lease expired"


def test_tick_all_serves_each_tenant_independently() -> None:
    j = FakeJournal()
    j.request("a", L, Trigger.API, "api", {}, T0)
    j.request("b", L, Trigger.API, "api", {}, T0)
    w = worker(j, lambda c: Summary(n=1), interval_seconds=None)
    assert sorted(c.tenant_id for c in w.tick_all(["a", "b", "c"])) == ["a", "b"]
