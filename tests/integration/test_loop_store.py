"""M6.6 integration (real PostgreSQL): the cycle journal honours the shared contract, the database
(not convention) keeps one running cycle per plane, dead workers are reclaimed, and the event trail
is append-only and idempotent-safe."""

import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import pytest
import sqlalchemy as sa
from sqlalchemy import Engine
from sqlalchemy.exc import DBAPIError, IntegrityError

from experience_engine.adapters.db.loop_store import LEASE_EXPIRED, SqlCycleJournal
from experience_engine.domain.automation import CycleStatus, Outcome, Plane, Stage, Trigger
from experience_engine.ports.automation import CycleAlreadyRunning, CycleNotRunning
from journal_contract import CONTRACT, T0, _event

pytestmark = pytest.mark.integration


def tenant() -> str:
    return f"loop-{uuid.uuid4().hex[:10]}"  # unique per test: the cycle tables are never truncated


@pytest.mark.parametrize("check", CONTRACT, ids=lambda f: f.__name__)
def test_sql_journal_honours_the_journal_contract(engine: Engine, check) -> None:  # type: ignore[no-untyped-def]
    check(SqlCycleJournal(engine), tenant())


def test_a_cycle_whose_worker_died_is_reclaimed_after_its_lease(engine: Engine) -> None:
    j, t = SqlCycleJournal(engine, lease_seconds=60), tenant()
    dead = j.start(t, Plane.LEARNING, Trigger.SCHEDULE, "loop", "h", {}, T0)
    with pytest.raises(CycleAlreadyRunning):  # inside the lease it still counts as running
        j.start(t, Plane.LEARNING, Trigger.SCHEDULE, "loop", "h", {}, T0 + timedelta(seconds=60))

    j.append(_event(dead.cycle_id, t, 1, Stage.INGEST, Outcome.OK, None))  # event = heartbeat
    beat = _event(dead.cycle_id, t, 1, Stage.INGEST, Outcome.OK, None).created_at
    with pytest.raises(CycleAlreadyRunning):
        j.start(t, Plane.LEARNING, Trigger.SCHEDULE, "loop", "h", {}, beat + timedelta(seconds=60))

    later = beat + timedelta(seconds=61)
    fresh = j.start(t, Plane.LEARNING, Trigger.SCHEDULE, "loop", "h", {}, later)
    assert fresh.cycle_id != dead.cycle_id and fresh.status is CycleStatus.RUNNING
    reclaimed = j.get(t, dead.cycle_id)
    assert reclaimed is not None and reclaimed.status is CycleStatus.FAILED
    assert reclaimed.error == LEASE_EXPIRED and reclaimed.finished_at == later
    with pytest.raises(CycleNotRunning):  # a late worker cannot overwrite the reclaimed outcome
        j.finish(t, dead.cycle_id, "SUCCEEDED", {}, None, later)


def test_heartbeats_keep_a_long_silent_cycle_alive(engine: Engine) -> None:
    j, t = SqlCycleJournal(engine, lease_seconds=60), tenant()
    live = j.start(t, Plane.EVALUATOR, Trigger.SCHEDULE, "loop", "h", {}, T0)
    assert j.heartbeat(t, live.cycle_id, T0 + timedelta(seconds=50))
    with pytest.raises(CycleAlreadyRunning):  # 100s after start, but only 50s after the heartbeat
        j.start(t, Plane.EVALUATOR, Trigger.SCHEDULE, "loop", "h", {}, T0 + timedelta(seconds=100))
    j.start(t, Plane.EVALUATOR, Trigger.SCHEDULE, "loop", "h", {}, T0 + timedelta(seconds=111))
    assert not j.heartbeat(t, live.cycle_id, T0 + timedelta(seconds=112))  # reclaimed: stop


def test_a_late_event_does_not_revive_a_finished_cycles_heartbeat(engine: Engine) -> None:
    j, t = SqlCycleJournal(engine), tenant()
    c = j.start(t, Plane.LEARNING, Trigger.SCHEDULE, "loop", "h", {}, T0)
    j.finish(t, c.cycle_id, "SUCCEEDED", {}, None, T0 + timedelta(seconds=1))

    def beat() -> object:
        with engine.connect() as conn:
            return conn.execute(
                sa.text("SELECT heartbeat_at FROM learning_cycles WHERE cycle_id = :c"),
                {"c": c.cycle_id},
            ).scalar_one()

    before = beat()
    j.append(_event(c.cycle_id, t, 1, Stage.INGEST, Outcome.OK, None))  # arrives after the finish
    assert beat() == before


def test_a_claim_also_reclaims_a_dead_runner(engine: Engine) -> None:
    j, t = SqlCycleJournal(engine, lease_seconds=60), tenant()
    j.start(t, Plane.EVALUATOR, Trigger.SCHEDULE, "loop", "h", {}, T0)
    queued = j.request(t, Plane.EVALUATOR, Trigger.API, "api:k", {}, T0 + timedelta(seconds=1))
    assert j.claim(t, Plane.EVALUATOR, "h", T0 + timedelta(seconds=30)) is None
    claimed = j.claim(t, Plane.EVALUATOR, "h", T0 + timedelta(seconds=61))
    assert claimed is not None and claimed.cycle_id == queued.cycle_id


def test_events_are_append_only_and_a_replayed_event_is_rejected(engine: Engine) -> None:
    j, t = SqlCycleJournal(engine), tenant()
    c = j.start(t, Plane.LEARNING, Trigger.SCHEDULE, "loop", "h", {}, T0)
    ev = _event(c.cycle_id, t, 1, Stage.INGEST, Outcome.OK, None)
    j.append(ev)
    with pytest.raises(IntegrityError):  # the same (cycle, seq) can never be written twice
        j.append(ev)
    assert len(j.events(t, c.cycle_id)) == 1
    with pytest.raises(DBAPIError), engine.begin() as conn:
        conn.execute(sa.text("UPDATE learning_cycle_events SET outcome = 'FAILED'"))
    with pytest.raises(DBAPIError), engine.begin() as conn:
        conn.execute(sa.text("DELETE FROM learning_cycle_events"))
    other = tenant()
    with pytest.raises(IntegrityError):  # an event cannot be attached to another tenant's cycle
        j.append(_event(c.cycle_id, other, 2, Stage.INGEST, Outcome.OK, None))


def test_concurrent_workers_cannot_run_the_same_plane_twice(engine: Engine) -> None:
    j, t = SqlCycleJournal(engine), tenant()
    q = j.request(t, Plane.LEARNING, Trigger.API, "api:k", {}, T0)

    def claim(_: int) -> str | None:
        got = j.claim(t, Plane.LEARNING, "h", T0 + timedelta(seconds=1))
        return got.cycle_id if got else None

    with ThreadPoolExecutor(8) as pool:
        won = [c for c in pool.map(claim, range(8)) if c is not None]
    assert won == [q.cycle_id]  # exactly one worker got the request

    j.finish(t, q.cycle_id, "SUCCEEDED", {}, None, T0 + timedelta(seconds=2))

    def start(_: int) -> bool:
        try:
            j.start(t, Plane.LEARNING, Trigger.SCHEDULE, "loop", "h", {}, T0 + timedelta(seconds=3))
        except CycleAlreadyRunning:
            return False
        return True

    with ThreadPoolExecutor(8) as pool:
        assert sum(pool.map(start, range(8))) == 1


def test_concurrent_requests_collapse_into_one_pending_cycle(engine: Engine) -> None:
    j, t = SqlCycleJournal(engine), tenant()

    def ask(i: int) -> str:
        return j.request(t, Plane.EVALUATOR, Trigger.API, f"api:{i}", {}, T0).cycle_id

    with ThreadPoolExecutor(8) as pool:
        ids = set(pool.map(ask, range(8)))
    assert len(ids) == 1
    assert len(j.recent(t, 50)) == 1
