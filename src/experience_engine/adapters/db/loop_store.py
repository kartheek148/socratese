"""SQL journal of learning-loop cycles (M6.6).

`learning_cycles` is both the work queue (REQUESTED rows) and the run record; PostgreSQL itself
guarantees at most one RUNNING cycle and one waiting request per (tenant, plane) through partial
unique indexes, so two workers can never run the same plane for a tenant. A RUNNING cycle whose
worker died (no event or heartbeat within the lease) is failed and reclaimed. Events are
append-only.
"""

from datetime import datetime, timedelta
from typing import Any

import sqlalchemy as sa
from sqlalchemy import Engine
from sqlalchemy.dialects import postgresql as pg
from sqlalchemy.engine import Connection, RowMapping

from experience_engine.adapters.db import tables as t
from experience_engine.domain.automation import (
    TERMINAL,
    CycleEvent,
    CycleRecord,
    CycleStatus,
    Outcome,
    Plane,
    Stage,
    Trigger,
)
from experience_engine.domain.ids import new_id
from experience_engine.ports.automation import CycleAlreadyRunning, CycleNotRunning

C = t.learning_cycles
E = t.learning_cycle_events

ONE_RUNNING = "uq_learning_cycles_one_running"
LEASE_EXPIRED = "lease expired: the worker stopped reporting; cycle reclaimed"


def _record(r: RowMapping) -> CycleRecord:
    return CycleRecord(
        cycle_id=r["cycle_id"],
        tenant_id=r["tenant_id"],
        plane=Plane(r["plane"]),
        status=CycleStatus(r["status"]),
        trigger=Trigger(r["trigger"]),
        requested_by=r["requested_by"],
        requested_at=r["requested_at"],
        started_at=r["started_at"],
        finished_at=r["finished_at"],
        policy_hash=r["policy_hash"],
        options=dict(r["options"]),
        summary=dict(r["summary"]),
        error=r["error"],
    )


def _event(r: RowMapping) -> CycleEvent:
    return CycleEvent(
        cycle_id=r["cycle_id"],
        tenant_id=r["tenant_id"],
        seq=r["seq"],
        stage=Stage(r["stage"]),
        outcome=Outcome(r["outcome"]),
        subject=r["subject"],
        tokens=r["tokens"],
        wall_ms=r["wall_ms"],
        detail=dict(r["detail"]),
        correlation_id=r["correlation_id"],
        created_at=r["created_at"],
    )


class SqlCycleJournal:
    def __init__(self, engine: Engine, lease_seconds: int = 900):
        if lease_seconds < 1:
            raise ValueError("lease_seconds must be positive")
        self._engine = engine
        self._lease = timedelta(seconds=lease_seconds)

    # ---- queue -----------------------------------------------------------------------------
    def request(
        self,
        tenant_id: str,
        plane: Plane,
        trigger: Trigger,
        requested_by: str,
        options: dict[str, Any],
        now: datetime,
    ) -> CycleRecord:
        insert = (
            pg.insert(C)
            .values(
                cycle_id=new_id(),
                tenant_id=tenant_id,
                plane=plane.value,
                status=CycleStatus.REQUESTED.value,
                trigger=trigger.value,
                requested_by=requested_by,
                requested_at=now,
                options=options,
                summary={},
            )
            .on_conflict_do_nothing(
                index_elements=[C.c.tenant_id, C.c.plane],
                index_where=C.c.status == CycleStatus.REQUESTED.value,
            )
        )
        pending = (
            sa.select(C)
            .where(
                C.c.tenant_id == tenant_id,
                C.c.plane == plane.value,
                C.c.status == CycleStatus.REQUESTED.value,
            )
            .limit(1)
        )
        for _ in range(3):  # a concurrent claim can consume the pending row between the two steps
            with self._engine.begin() as conn:
                conn.execute(insert)
                row = conn.execute(pending).mappings().first()
            if row is not None:
                return _record(row)
        raise RuntimeError("could not queue a learning cycle request")

    def claim(
        self, tenant_id: str, plane: Plane, policy_hash: str, now: datetime
    ) -> CycleRecord | None:
        waiting = (
            sa.select(C.c.cycle_id)
            .where(
                C.c.tenant_id == tenant_id,
                C.c.plane == plane.value,
                C.c.status == CycleStatus.REQUESTED.value,
            )
            .order_by(C.c.requested_at)
            .limit(1)
            .with_for_update(skip_locked=True)
            .scalar_subquery()
        )
        update = (
            sa.update(C)
            .where(C.c.cycle_id == waiting)
            .values(
                status=CycleStatus.RUNNING.value,
                started_at=now,
                heartbeat_at=now,
                policy_hash=policy_hash,
            )
            .returning(*C.c)
        )
        try:
            with self._engine.begin() as conn:
                self._reclaim(conn, tenant_id, plane, now)
                row = conn.execute(update).mappings().first()
        except sa.exc.IntegrityError as exc:
            if ONE_RUNNING in str(exc):
                return None  # another cycle of this plane is running
            raise
        return _record(row) if row is not None else None

    def start(
        self,
        tenant_id: str,
        plane: Plane,
        trigger: Trigger,
        requested_by: str,
        policy_hash: str,
        options: dict[str, Any],
        now: datetime,
    ) -> CycleRecord:
        insert = (
            sa.insert(C)
            .values(
                cycle_id=new_id(),
                tenant_id=tenant_id,
                plane=plane.value,
                status=CycleStatus.RUNNING.value,
                trigger=trigger.value,
                requested_by=requested_by,
                requested_at=now,
                started_at=now,
                heartbeat_at=now,
                policy_hash=policy_hash,
                options=options,
                summary={},
            )
            .returning(*C.c)
        )
        try:
            with self._engine.begin() as conn:
                self._reclaim(conn, tenant_id, plane, now)
                row = conn.execute(insert).mappings().one()
        except sa.exc.IntegrityError as exc:
            if ONE_RUNNING in str(exc):
                raise CycleAlreadyRunning(
                    f"{plane.value} cycle already running for {tenant_id}"
                ) from exc
            raise
        return _record(row)

    def _reclaim(self, conn: Connection, tenant_id: str, plane: Plane, now: datetime) -> None:
        conn.execute(
            sa.update(C)
            .where(
                C.c.tenant_id == tenant_id,
                C.c.plane == plane.value,
                C.c.status == CycleStatus.RUNNING.value,
                sa.func.coalesce(C.c.heartbeat_at, C.c.started_at) < now - self._lease,
            )
            .values(status=CycleStatus.FAILED.value, finished_at=now, error=LEASE_EXPIRED)
        )

    # ---- progress --------------------------------------------------------------------------
    def append(self, event: CycleEvent) -> None:
        with self._engine.begin() as conn:
            conn.execute(
                sa.insert(E).values(
                    event_id=new_id(),
                    tenant_id=event.tenant_id,
                    cycle_id=event.cycle_id,
                    seq=event.seq,
                    stage=event.stage.value,
                    outcome=event.outcome.value,
                    subject=event.subject,
                    tokens=event.tokens,
                    wall_ms=event.wall_ms,
                    detail=event.detail,
                    correlation_id=event.correlation_id,
                    created_at=event.created_at,
                )
            )
            conn.execute(
                sa.update(C)
                .where(
                    C.c.tenant_id == event.tenant_id,
                    C.c.cycle_id == event.cycle_id,
                    C.c.status == CycleStatus.RUNNING.value,
                )
                .values(heartbeat_at=event.created_at)
            )

    def heartbeat(self, tenant_id: str, cycle_id: str, now: datetime) -> bool:
        with self._engine.begin() as conn:
            done = conn.execute(
                sa.update(C)
                .where(
                    C.c.tenant_id == tenant_id,
                    C.c.cycle_id == cycle_id,
                    C.c.status == CycleStatus.RUNNING.value,
                )
                .values(heartbeat_at=now)
            )
        return done.rowcount == 1

    def finish(
        self,
        tenant_id: str,
        cycle_id: str,
        status: str,
        summary: dict[str, Any],
        error: str | None,
        now: datetime,
    ) -> None:
        if CycleStatus(status) not in TERMINAL:
            raise ValueError(f"{status} is not a terminal cycle status")
        with self._engine.begin() as conn:
            done = conn.execute(
                sa.update(C)
                .where(
                    C.c.tenant_id == tenant_id,
                    C.c.cycle_id == cycle_id,
                    C.c.status == CycleStatus.RUNNING.value,
                )
                .values(status=status, summary=summary, error=error, finished_at=now)
            )
        if done.rowcount != 1:
            raise CycleNotRunning(cycle_id)

    # ---- reads -----------------------------------------------------------------------------
    def failed_attempts(self, tenant_id: str, subject: str, stage: str) -> int:
        q = sa.select(sa.func.count()).where(
            E.c.tenant_id == tenant_id,
            E.c.subject == subject,
            E.c.stage == stage,
            E.c.outcome == Outcome.FAILED.value,
        )
        with self._engine.connect() as conn:
            return int(conn.execute(q).scalar_one())

    def last_success(self, tenant_id: str, plane: Plane) -> CycleRecord | None:
        q = (
            sa.select(C)
            .where(
                C.c.tenant_id == tenant_id,
                C.c.plane == plane.value,
                C.c.status.in_([CycleStatus.SUCCEEDED.value, CycleStatus.PARTIAL.value]),
            )
            .order_by(C.c.finished_at.desc())
            .limit(1)
        )
        with self._engine.connect() as conn:
            row = conn.execute(q).mappings().first()
        return _record(row) if row is not None else None

    def get(self, tenant_id: str, cycle_id: str) -> CycleRecord | None:
        q = sa.select(C).where(C.c.tenant_id == tenant_id, C.c.cycle_id == cycle_id)
        with self._engine.connect() as conn:
            row = conn.execute(q).mappings().first()
        return _record(row) if row is not None else None

    def recent(self, tenant_id: str, limit: int) -> list[CycleRecord]:
        q = (
            sa.select(C)
            .where(C.c.tenant_id == tenant_id)
            .order_by(C.c.requested_at.desc(), C.c.cycle_id.desc())
            .limit(limit)
        )
        with self._engine.connect() as conn:
            return [_record(r) for r in conn.execute(q).mappings().all()]

    def events(self, tenant_id: str, cycle_id: str) -> list[CycleEvent]:
        q = (
            sa.select(E)
            .where(E.c.tenant_id == tenant_id, E.c.cycle_id == cycle_id)
            .order_by(E.c.seq)
        )
        with self._engine.connect() as conn:
            return [_event(r) for r in conn.execute(q).mappings().all()]
