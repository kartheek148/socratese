"""Ports of the automated learning loop. The loop core depends only on these; the adapters wrap the
existing services (job processor, compiler, registries, evaluation engine) and PostgreSQL."""

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Protocol

from experience_engine.domain.automation import (
    AssetRef,
    CycleEvent,
    CycleRecord,
    Plane,
    Trigger,
)
from experience_engine.domain.capability import CapabilityState


@dataclass(frozen=True)
class JobCounts:
    succeeded: int = 0
    retried: int = 0
    failed: int = 0

    @property
    def total(self) -> int:
        return self.succeeded + self.retried + self.failed


@dataclass(frozen=True)
class BuildResult:
    registered: int  # candidates written (new versions or evidence added to an existing one)
    new_versions: int
    skipped: int  # rejections / skipped families, with reasons in `notes`
    notes: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class AssetView:
    ref: AssetRef
    state: CapabilityState
    family: str | None
    risk_class: str


@dataclass(frozen=True)
class EvaluationOutcome:
    verdict: str  # PASS | FAIL | INCONCLUSIVE
    state_after: CapabilityState
    tokens: int
    reasons: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class ObservationOutcome:
    recorded: int
    tokens: int


class ExperienceIngest(Protocol):
    """Learning plane: completed runs -> experience cases."""

    def process_jobs(self, batch: int) -> JobCounts: ...

    def eligible_cases(self, tenant_id: str) -> int: ...


class CandidateBuilder(Protocol):
    """Learning plane: eligible experience -> CANDIDATE capabilities / memory. Never promotes."""

    def compile_capabilities(self, tenant_id: str) -> BuildResult: ...

    def build_memory(self, tenant_id: str) -> BuildResult: ...


class AssetCatalog(Protocol):
    """Evaluator plane: governed assets (both kinds) and their lifecycle state."""

    def assets(self, tenant_id: str, states: frozenset[CapabilityState]) -> list[AssetView]: ...

    def state_of(self, tenant_id: str, ref: AssetRef) -> CapabilityState: ...


class AssetGovernor(Protocol):
    """Evaluator plane: promotion steps through the unchanged registries (all gates enforced there;
    `PromotionBlockedError` is raised when a gate is not satisfied)."""

    def start_shadow(self, tenant_id: str, ref: AssetRef, actor: str) -> None: ...

    def advance_to_canary(self, tenant_id: str, ref: AssetRef, actor: str) -> None: ...

    def activate(self, tenant_id: str, ref: AssetRef, actor: str) -> None: ...

    def rollback(self, tenant_id: str, ref: AssetRef, actor: str, reason: str) -> None: ...

    def observations_needed(self, tenant_id: str, ref: AssetRef, mode: str) -> int: ...


class AssetEvaluator(Protocol):
    """Evaluator plane: validate one CANDIDATE/VALIDATING asset (moves it to VALIDATING and applies
    the verdict through the registry: APPROVED / REJECTED / stays VALIDATING)."""

    def evaluate(self, tenant_id: str, ref: AssetRef) -> EvaluationOutcome: ...


class AssetObserver(Protocol):
    """Evaluator plane: record `n` shadow/canary observations (asset vs baseline) for one asset."""

    def observe(self, tenant_id: str, ref: AssetRef, mode: str, n: int) -> ObservationOutcome: ...


class CycleJournal(Protocol):
    """Append-only audit of cycles and their actions (tenant scoped)."""

    def request(
        self,
        tenant_id: str,
        plane: Plane,
        trigger: Trigger,
        requested_by: str,
        options: dict[str, Any],
        now: datetime,
    ) -> CycleRecord:
        """Queue a cycle. At most one request is pending per (tenant, plane): asking again while
        one is pending returns that request (idempotent)."""
        ...  # fmt: skip

    def claim(
        self, tenant_id: str, plane: Plane, policy_hash: str, now: datetime
    ) -> CycleRecord | None:
        """REQUESTED -> RUNNING for the pending request, or None when there is none or another
        cycle of this plane is running."""
        ...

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
        """Begin a scheduled cycle; raises `CycleAlreadyRunning` if one is running (a cycle whose
        worker died is reclaimed once its lease has expired)."""
        ...  # fmt: skip

    def append(self, event: CycleEvent) -> None: ...

    def finish(
        self,
        tenant_id: str,
        cycle_id: str,
        status: str,
        summary: dict[str, Any],
        error: str | None,
        now: datetime,
    ) -> None:
        """RUNNING -> a terminal status; raises `CycleNotRunning` if the cycle is not running (for
        example its lease expired and it was reclaimed), so a result is never silently lost."""
        ...  # fmt: skip

    def heartbeat(self, tenant_id: str, cycle_id: str, now: datetime) -> bool:
        """Prove a RUNNING cycle's worker is alive (a long evaluation emits no events for a while).
        Returns False when the cycle is no longer running, which tells the worker to stop."""
        ...

    def failed_attempts(self, tenant_id: str, subject: str, stage: str) -> int:
        """FAILED events recorded for this (subject, stage); it never decreases, and a new asset
        version is a new subject."""
        ...

    def last_success(self, tenant_id: str, plane: Plane) -> CycleRecord | None: ...

    def get(self, tenant_id: str, cycle_id: str) -> CycleRecord | None: ...

    def recent(self, tenant_id: str, limit: int) -> list[CycleRecord]: ...

    def events(self, tenant_id: str, cycle_id: str) -> list[CycleEvent]: ...


class CycleNotRunning(Exception):
    """The cycle being finished is not RUNNING."""


class CycleAlreadyRunning(Exception):
    """Another cycle of this plane is running for the tenant (and its lease has not expired)."""


__all__ = [
    "AssetCatalog",
    "AssetEvaluator",
    "AssetGovernor",
    "AssetObserver",
    "AssetView",
    "BuildResult",
    "CandidateBuilder",
    "CycleAlreadyRunning",
    "CycleJournal",
    "CycleNotRunning",
    "EvaluationOutcome",
    "ExperienceIngest",
    "JobCounts",
    "ObservationOutcome",
]
