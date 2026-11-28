"""Plane worker (pure): turns journal state into running cycles.

One worker per plane. A tick claims a cycle that was requested (for example through the API) or,
when the plane is due, starts a scheduled one; runs it with the plane's cycle function while a
heartbeat keeps its lease alive; and always records how it ended. Concurrency is decided by the
journal (one running cycle per tenant and plane), never here.
"""

import logging
import threading
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any, Protocol

from experience_engine.automation.emitter import short_error
from experience_engine.domain.automation import CycleRecord, CycleStatus, LoopPolicy, Plane, Trigger
from experience_engine.ports.automation import CycleAlreadyRunning, CycleJournal, CycleNotRunning
from experience_engine.ports.clock import Clock

log = logging.getLogger("experience_engine.loop.worker")


class CycleSummary(Protocol):
    def as_dict(self) -> dict[str, Any]: ...

    def status(self) -> CycleStatus: ...


class Heartbeat:
    """Calls `journal.heartbeat` every `every_s` seconds while a cycle runs; stops when told."""

    def __init__(self, journal: CycleJournal, clock: Clock, cycle: CycleRecord, every_s: float):
        self._journal, self._clock, self._cycle, self._every = journal, clock, cycle, every_s
        self._stop = threading.Event()
        self._thread = threading.Thread(
            target=self._beat, name=f"heartbeat-{cycle.cycle_id[:8]}", daemon=True
        )

    def __enter__(self) -> "Heartbeat":
        self._thread.start()
        return self

    def __exit__(self, *_exc: object) -> None:
        self._stop.set()
        self._thread.join(timeout=5)

    def _beat(self) -> None:
        while not self._stop.wait(self._every):
            try:
                alive = self._journal.heartbeat(
                    self._cycle.tenant_id, self._cycle.cycle_id, self._clock.now()
                )
            except Exception:  # noqa: BLE001 - one missed beat must not kill the cycle
                log.warning("heartbeat failed for cycle %s", self._cycle.cycle_id, exc_info=True)
                continue
            if not alive:
                log.error("cycle %s is no longer running", self._cycle.cycle_id)
                return


@dataclass(frozen=True)
class WorkerConfig:
    interval_seconds: float | None = 300.0  # None: only run requested cycles
    heartbeat_seconds: float = 60.0  # must stay well below the journal's lease


class PlaneWorker:
    def __init__(
        self,
        *,
        plane: Plane,
        journal: CycleJournal,
        clock: Clock,
        policy: LoopPolicy,
        run: Callable[[CycleRecord], CycleSummary],
        config: WorkerConfig = WorkerConfig(),
    ):
        self._plane, self._journal, self._clock = plane, journal, clock
        self._policy, self._run, self._config = policy, run, config

    @property
    def plane(self) -> Plane:
        return self._plane

    def tick(self, tenant_id: str) -> CycleRecord | None:
        """Run at most one cycle for the tenant; None when there was nothing to do."""
        now = self._clock.now()
        cycle = self._journal.claim(tenant_id, self._plane, self._policy.policy_hash(), now)
        if cycle is None and self._due(tenant_id):
            try:
                cycle = self._journal.start(
                    tenant_id,
                    self._plane,
                    Trigger.SCHEDULE,
                    f"loop:{self._plane.value.lower()}",
                    self._policy.policy_hash(),
                    {},
                    now,
                )
            except CycleAlreadyRunning:
                return None
        return self._execute(cycle) if cycle is not None else None

    def tick_all(self, tenants: Iterable[str]) -> list[CycleRecord]:
        done: list[CycleRecord] = []
        for tenant in tenants:
            rec = self.tick(tenant)
            if rec is not None:
                done.append(rec)
        return done

    def _due(self, tenant_id: str) -> bool:
        every = self._config.interval_seconds
        if every is None:
            return False
        mine = [c for c in self._journal.recent(tenant_id, 50) if c.plane is self._plane]
        if not mine:
            return True
        latest = max(c.requested_at for c in mine)
        return (self._clock.now() - latest).total_seconds() >= every

    def _execute(self, cycle: CycleRecord) -> CycleRecord | None:
        status, summary, error = CycleStatus.FAILED, {}, None
        try:
            with Heartbeat(self._journal, self._clock, cycle, self._config.heartbeat_seconds):
                result = self._run(cycle)
            status, summary = result.status(), result.as_dict()
        except Exception as exc:  # noqa: BLE001 - the cycle's failure is its recorded outcome
            log.exception("%s cycle %s failed", self._plane.value, cycle.cycle_id)
            error = short_error(exc)
        try:
            self._journal.finish(
                cycle.tenant_id, cycle.cycle_id, status.value, summary, error, self._clock.now()
            )
        except CycleNotRunning:
            log.error("cycle %s was reclaimed before it finished; result dropped", cycle.cycle_id)
        return self._journal.get(cycle.tenant_id, cycle.cycle_id)
