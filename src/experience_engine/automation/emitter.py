"""Sequenced, journaled events of one cycle (shared by both planes)."""

from typing import Any

from experience_engine.domain.automation import CycleEvent, CycleRecord, Outcome, Stage
from experience_engine.ports.automation import CycleJournal
from experience_engine.ports.clock import Clock

MAX_ERROR = 300


def short_error(exc: BaseException) -> str:
    return f"{type(exc).__name__}: {exc}"[:MAX_ERROR]


class CycleEmitter:
    def __init__(self, journal: CycleJournal, clock: Clock, cycle: CycleRecord):
        self._journal, self._clock, self._cycle = journal, clock, cycle
        self._seq = 0

    @property
    def tenant_id(self) -> str:
        return self._cycle.tenant_id

    @property
    def cycle_id(self) -> str:
        return self._cycle.cycle_id

    def emit(
        self,
        stage: Stage,
        outcome: Outcome,
        subject: str | None = None,
        *,
        tokens: int = 0,
        wall_ms: int = 0,
        **detail: Any,
    ) -> CycleEvent:
        self._seq += 1
        event = CycleEvent(
            cycle_id=self._cycle.cycle_id,
            tenant_id=self._cycle.tenant_id,
            seq=self._seq,
            stage=stage,
            outcome=outcome,
            subject=subject,
            tokens=tokens,
            wall_ms=wall_ms,
            detail=detail,
            correlation_id=self._cycle.cycle_id,
            created_at=self._clock.now(),
        )
        self._journal.append(event)
        return event
