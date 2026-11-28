"""Behaviour every `CycleJournal` must have; run against the in-memory fake and the SQL adapter so
the fake the loop tests rely on cannot drift from the real journal."""

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from experience_engine.domain.automation import (
    CycleEvent,
    CycleStatus,
    Outcome,
    Plane,
    Stage,
    Trigger,
)
from experience_engine.ports.automation import CycleAlreadyRunning, CycleJournal, CycleNotRunning

T0 = datetime(2026, 3, 1, 12, tzinfo=UTC)
L, E = Plane.LEARNING, Plane.EVALUATOR


def _event(
    cycle_id: str, tenant: str, seq: int, stage: Stage, outcome: Outcome, subject: str | None
) -> CycleEvent:
    return CycleEvent(
        cycle_id=cycle_id,
        tenant_id=tenant,
        seq=seq,
        stage=stage,
        outcome=outcome,
        subject=subject,
        tokens=7,
        wall_ms=3,
        detail={"k": seq},
        correlation_id=f"corr-{cycle_id}",
        created_at=T0 + timedelta(seconds=seq),
    )


def _start(j: CycleJournal, tenant: str, plane: Plane = L, at: datetime = T0) -> Any:
    return j.start(tenant, plane, Trigger.SCHEDULE, "loop", "hash-1", {}, at)


def check_request_is_idempotent_while_pending_and_claim_runs_it_once(
    j: CycleJournal, t: str
) -> None:
    a = j.request(t, L, Trigger.API, "api:k", {"force": True}, T0)
    b = j.request(t, L, Trigger.API, "api:other", {}, T0 + timedelta(seconds=1))
    assert a.status is CycleStatus.REQUESTED and b.cycle_id == a.cycle_id
    assert a.options == {"force": True} and a.started_at is None

    assert j.claim(t, E, "h", T0) is None  # the other plane has nothing queued
    claimed = j.claim(t, L, "hash-9", T0 + timedelta(seconds=2))
    assert claimed is not None and claimed.cycle_id == a.cycle_id
    assert claimed.status is CycleStatus.RUNNING and claimed.policy_hash == "hash-9"
    assert claimed.started_at == T0 + timedelta(seconds=2)
    assert j.claim(t, L, "hash-9", T0) is None  # nothing else is queued

    c = j.request(t, L, Trigger.API, "api:k", {}, T0 + timedelta(seconds=3))
    assert c.cycle_id != a.cycle_id  # a request made while one runs is queued behind it
    assert j.claim(t, L, "hash-9", T0) is None  # ... and must wait: one running cycle per plane
    j.finish(t, a.cycle_id, "SUCCEEDED", {}, None, T0 + timedelta(seconds=4))
    again = j.claim(t, L, "hash-9", T0 + timedelta(seconds=5))
    assert again is not None and again.cycle_id == c.cycle_id


def check_only_one_cycle_of_a_plane_runs_per_tenant(j: CycleJournal, t: str) -> None:
    first = _start(j, t)
    with pytest.raises(CycleAlreadyRunning):
        _start(j, t)
    other_plane = _start(j, t, E)  # another plane runs alongside
    other_tenant = _start(j, t + "-b")  # another tenant runs alongside
    assert len({first.cycle_id, other_plane.cycle_id, other_tenant.cycle_id}) == 3

    j.finish(t, first.cycle_id, "PARTIAL", {"failures": 1}, None, T0 + timedelta(seconds=9))
    second = _start(j, t, L, T0 + timedelta(seconds=10))  # free again once finished
    assert second.cycle_id != first.cycle_id and second.status is CycleStatus.RUNNING


def check_finish_is_terminal_and_validated(j: CycleJournal, t: str) -> None:
    cycle = _start(j, t)
    with pytest.raises(ValueError):
        j.finish(t, cycle.cycle_id, "RUNNING", {}, None, T0)
    j.finish(t, cycle.cycle_id, "FAILED", {"n": 1}, "boom", T0 + timedelta(seconds=5))
    got = j.get(t, cycle.cycle_id)
    assert got is not None and got.status is CycleStatus.FAILED
    assert got.error == "boom" and got.summary == {"n": 1}
    assert got.finished_at == T0 + timedelta(seconds=5)
    with pytest.raises(CycleNotRunning):
        j.finish(t, cycle.cycle_id, "SUCCEEDED", {}, None, T0 + timedelta(seconds=6))
    after = j.get(t, cycle.cycle_id)
    assert after is not None and after.status is CycleStatus.FAILED  # the first result stands


def check_events_are_ordered_counted_and_tenant_scoped(j: CycleJournal, t: str) -> None:
    cycle = _start(j, t)
    subject = "CAPABILITY:cap-x@1"
    j.append(_event(cycle.cycle_id, t, 2, Stage.VALIDATE, Outcome.FAILED, subject))
    j.append(_event(cycle.cycle_id, t, 1, Stage.INGEST, Outcome.OK, None))
    j.append(_event(cycle.cycle_id, t, 3, Stage.VALIDATE, Outcome.FAILED, subject))
    j.append(_event(cycle.cycle_id, t, 4, Stage.SHADOW, Outcome.FAILED, subject))
    j.append(_event(cycle.cycle_id, t, 5, Stage.VALIDATE, Outcome.OK, subject))
    j.append(_event(cycle.cycle_id, t, 6, Stage.VALIDATE, Outcome.SKIPPED, subject))
    j.append(_event(cycle.cycle_id, t, 7, Stage.VALIDATE, Outcome.BLOCKED, subject))

    events = j.events(t, cycle.cycle_id)
    assert [e.seq for e in events] == [1, 2, 3, 4, 5, 6, 7]
    assert events[0].subject is None and events[1].tokens == 7 and events[1].detail == {"k": 2}
    assert j.failed_attempts(t, subject, "VALIDATE") == 2  # only FAILED (not OK/SKIPPED/BLOCKED)
    assert j.failed_attempts(t, subject, "SHADOW") == 1
    assert j.failed_attempts(t, subject, "CANARY") == 0
    assert j.failed_attempts(t, "CAPABILITY:cap-x@2", "VALIDATE") == 0  # a new version starts clean
    assert j.failed_attempts(t + "-b", subject, "VALIDATE") == 0  # tenants are isolated
    assert j.events(t + "-b", cycle.cycle_id) == []
    assert j.get(t + "-b", cycle.cycle_id) is None


def check_heartbeat_reports_whether_the_cycle_is_still_running(j: CycleJournal, t: str) -> None:
    cycle = _start(j, t)
    assert j.heartbeat(t, cycle.cycle_id, T0 + timedelta(seconds=5)) is True
    assert j.heartbeat(t + "-b", cycle.cycle_id, T0) is False  # not another tenant's cycle
    assert j.heartbeat(t, "00000000-0000-7000-8000-000000000000", T0) is False
    j.finish(t, cycle.cycle_id, "SUCCEEDED", {}, None, T0 + timedelta(seconds=6))
    assert j.heartbeat(t, cycle.cycle_id, T0 + timedelta(seconds=7)) is False


def check_history_reads(j: CycleJournal, t: str) -> None:
    assert j.last_success(t, L) is None and j.recent(t, 5) == []
    ids = []
    for i, status in enumerate(["SUCCEEDED", "FAILED", "PARTIAL", "FAILED"]):
        c = _start(j, t, L, T0 + timedelta(minutes=i))
        j.finish(t, c.cycle_id, status, {"i": i}, None, T0 + timedelta(minutes=i, seconds=30))
        ids.append(c.cycle_id)
    last = j.last_success(t, L)
    assert last is not None and last.cycle_id == ids[2]  # FAILED never counts as a success
    assert j.last_success(t, E) is None
    assert [c.cycle_id for c in j.recent(t, 3)] == ids[::-1][:3]  # newest first, bounded
    assert j.recent(t + "-b", 5) == []


CONTRACT = [
    check_request_is_idempotent_while_pending_and_claim_runs_it_once,
    check_only_one_cycle_of_a_plane_runs_per_tenant,
    check_finish_is_terminal_and_validated,
    check_events_are_ordered_counted_and_tenant_scoped,
    check_heartbeat_reports_whether_the_cycle_is_still_running,
    check_history_reads,
]
