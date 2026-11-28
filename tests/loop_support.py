"""In-memory fakes of the loop ports (unit tests): a journal, a clock and a small governed world."""

import uuid
from collections import defaultdict
from datetime import UTC, datetime, timedelta
from typing import Any

from experience_engine.domain.automation import (
    TERMINAL,
    AssetKind,
    AssetRef,
    CycleEvent,
    CycleRecord,
    CycleStatus,
    Plane,
    Trigger,
)
from experience_engine.domain.capability import CapabilityState
from experience_engine.governance.registry import IllegalTransitionError, PromotionBlockedError
from experience_engine.ports.automation import (
    AssetView,
    BuildResult,
    CycleAlreadyRunning,
    CycleNotRunning,
    EvaluationOutcome,
    JobCounts,
    ObservationOutcome,
)

S = CapabilityState
T0 = datetime(2026, 1, 1, tzinfo=UTC)


class FakeClock:
    def __init__(self, tick_ms: int = 0) -> None:
        self.ms = 0
        self.tick = tick_ms
        self._now = T0

    def now(self) -> datetime:
        self._now += timedelta(seconds=1)
        return self._now

    def monotonic_ms(self) -> int:
        self.ms += self.tick
        return self.ms


class FakeJournal:
    def __init__(self) -> None:
        self.cycles: dict[str, CycleRecord] = {}
        self.event_log: list[CycleEvent] = []
        self.beats: list[str] = []
        self._n = 0

    def _new(self, tenant: str, plane: Plane, status: CycleStatus, trigger: Trigger, by: str,
             policy_hash: str, options: dict[str, Any], now: datetime) -> CycleRecord:  # fmt: skip
        self._n += 1
        rec = CycleRecord(
            cycle_id=str(uuid.UUID(int=self._n)),  # like the real journal: UUIDs
            tenant_id=tenant,
            plane=plane,
            status=status,
            trigger=trigger,
            requested_by=by,
            requested_at=now,
            started_at=now if status == CycleStatus.RUNNING else None,
            policy_hash=policy_hash,
            options=options,
        )
        self.cycles[rec.cycle_id] = rec
        return rec

    def _find(self, tenant: str, plane: Plane, status: CycleStatus) -> CycleRecord | None:
        return next(
            (
                c
                for c in self.cycles.values()
                if (c.tenant_id, c.plane, c.status) == (tenant, plane, status)
            ),
            None,
        )

    def request(self, tenant_id: str, plane: Plane, trigger: Trigger, requested_by: str,
                options: dict[str, Any], now: datetime) -> CycleRecord:  # fmt: skip
        pending = self._find(tenant_id, plane, CycleStatus.REQUESTED)
        if pending is not None:
            return pending
        return self._new(
            tenant_id, plane, CycleStatus.REQUESTED, trigger, requested_by, "", options, now
        )

    def claim(self, tenant_id: str, plane: Plane, policy_hash: str,
              now: datetime) -> CycleRecord | None:  # fmt: skip
        if self._find(tenant_id, plane, CycleStatus.RUNNING) is not None:
            return None
        rec = self._find(tenant_id, plane, CycleStatus.REQUESTED)
        if rec is None:
            return None
        self.cycles[rec.cycle_id] = rec.model_copy(
            update={"status": CycleStatus.RUNNING, "started_at": now, "policy_hash": policy_hash}
        )
        return self.cycles[rec.cycle_id]

    def start(self, tenant_id: str, plane: Plane, trigger: Trigger, requested_by: str,
              policy_hash: str, options: dict[str, Any], now: datetime) -> CycleRecord:  # fmt: skip
        if self._find(tenant_id, plane, CycleStatus.RUNNING) is not None:
            raise CycleAlreadyRunning(f"{plane.value} cycle already running for {tenant_id}")
        return self._new(
            tenant_id, plane, CycleStatus.RUNNING, trigger, requested_by, policy_hash, options, now
        )

    def append(self, event: CycleEvent) -> None:
        self.event_log.append(event)

    def finish(self, tenant_id: str, cycle_id: str, status: str, summary: dict[str, Any],
               error: str | None, now: datetime) -> None:  # fmt: skip
        if CycleStatus(status) not in TERMINAL:
            raise ValueError(f"{status} is not a terminal cycle status")
        rec = self.cycles[cycle_id]
        assert rec.tenant_id == tenant_id
        if rec.status is not CycleStatus.RUNNING:
            raise CycleNotRunning(cycle_id)
        self.cycles[cycle_id] = rec.model_copy(
            update={
                "status": CycleStatus(status),
                "summary": summary,
                "error": error,
                "finished_at": now,
            }
        )

    def heartbeat(self, tenant_id: str, cycle_id: str, now: datetime) -> bool:
        self.beats.append(cycle_id)
        rec = self.cycles.get(cycle_id)
        return bool(rec and rec.tenant_id == tenant_id and rec.status is CycleStatus.RUNNING)

    def failed_attempts(self, tenant_id: str, subject: str, stage: str) -> int:
        want = (tenant_id, subject, stage, "FAILED")
        return sum(
            1
            for e in self.event_log
            if (e.tenant_id, e.subject, e.stage.value, e.outcome.value) == want
        )

    def last_success(self, tenant_id: str, plane: Plane) -> CycleRecord | None:
        done = [c for c in self.cycles.values() if (c.tenant_id, c.plane) == (tenant_id, plane)
                and c.status in (CycleStatus.SUCCEEDED, CycleStatus.PARTIAL)]  # fmt: skip
        return done[-1] if done else None

    def get(self, tenant_id: str, cycle_id: str) -> CycleRecord | None:
        rec = self.cycles.get(cycle_id)
        return rec if rec and rec.tenant_id == tenant_id else None

    def recent(self, tenant_id: str, limit: int) -> list[CycleRecord]:
        return [c for c in self.cycles.values() if c.tenant_id == tenant_id][::-1][:limit]

    def events(self, tenant_id: str, cycle_id: str) -> list[CycleEvent]:
        mine = [e for e in self.event_log if (e.tenant_id, e.cycle_id) == (tenant_id, cycle_id)]
        return sorted(mine, key=lambda e: e.seq)

    def stages(self, cycle_id: str | None = None) -> list[tuple[str, str, str | None]]:
        return [(e.stage.value, e.outcome.value, e.subject) for e in self.event_log
                if cycle_id in (None, e.cycle_id)]  # fmt: skip


class FakeIngest:
    def __init__(self, batches: list[JobCounts] | None = None, cases: int = 0) -> None:
        self.batches = list(batches or [])
        self.cases = cases
        self.calls = 0
        self.raise_on_jobs: Exception | None = None

    def process_jobs(self, batch: int) -> JobCounts:
        self.calls += 1
        if self.raise_on_jobs:
            raise self.raise_on_jobs
        return self.batches.pop(0) if self.batches else JobCounts()

    def eligible_cases(self, tenant_id: str) -> int:
        return self.cases


class FakeBuilder:
    def __init__(self) -> None:
        self.compiled = 0
        self.memory = 0
        self.fail_compile: Exception | None = None
        self.fail_memory: Exception | None = None

    def compile_capabilities(self, tenant_id: str) -> BuildResult:
        if self.fail_compile:
            raise self.fail_compile
        self.compiled += 1
        return BuildResult(registered=3, new_versions=2, skipped=1, notes=["family x: too few"])

    def build_memory(self, tenant_id: str) -> BuildResult:
        if self.fail_memory:
            raise self.fail_memory
        self.memory += 1
        return BuildResult(registered=6, new_versions=6, skipped=0)


def cap(asset_id: str, version: int = 1) -> AssetRef:
    return AssetRef(kind=AssetKind.CAPABILITY, asset_id=asset_id, version=version)


def mem(asset_id: str, version: int = 1) -> AssetRef:
    return AssetRef(kind=AssetKind.MEMORY, asset_id=asset_id, version=version)


class FakeWorld:
    """A governed world implementing catalog, governor, evaluator and observer.

    Legal transitions and gate checks mimic the registry: the loop can only move an asset through
    the same graph, and a gate that is not satisfied raises `PromotionBlockedError`."""

    LEGAL = {
        (S.CANDIDATE, S.VALIDATING), (S.VALIDATING, S.APPROVED), (S.VALIDATING, S.REJECTED),
        (S.APPROVED, S.SHADOW), (S.SHADOW, S.CANARY), (S.CANARY, S.ACTIVE),
        (S.SHADOW, S.ROLLED_BACK), (S.CANARY, S.ROLLED_BACK), (S.ACTIVE, S.ROLLED_BACK),
    }  # fmt: skip

    def __init__(self, required: int = 5, family: str | None = "pool") -> None:
        self.state: dict[str, CapabilityState] = {}
        self.refs: dict[str, AssetRef] = {}
        self.required = required
        self.family = family
        self.obs: dict[tuple[str, str], int] = defaultdict(int)
        self.verdicts: dict[str, str] = {}  # key -> PASS/FAIL/INCONCLUSIVE (default PASS)
        self.shadow_ok = True
        self.canary_ok = True
        self.eval_tokens = 1_000
        self.obs_tokens = 100
        self.calls: list[tuple[str, str]] = []
        self.eval_error: dict[str, Exception] = {}
        self.obs_error: dict[str, Exception] = {}
        self.transition_error: dict[str, Exception] = {}

    def add(self, ref: AssetRef, state: CapabilityState = S.CANDIDATE) -> AssetRef:
        self.state[ref.key()] = state
        self.refs[ref.key()] = ref
        return ref

    def _move(self, ref: AssetRef, to: CapabilityState) -> None:
        frm = self.state[ref.key()]
        if (frm, to) not in self.LEGAL:
            raise IllegalTransitionError(f"{frm.value} -> {to.value} is not allowed")
        self.state[ref.key()] = to

    # catalog
    def assets(self, tenant_id: str, states: frozenset[CapabilityState]) -> list[AssetView]:
        return [
            AssetView(self.refs[k], st, self.family, "low")
            for k, st in self.state.items()
            if st in states
        ]

    def state_of(self, tenant_id: str, ref: AssetRef) -> CapabilityState:
        return self.state[ref.key()]

    # evaluator
    def evaluate(self, tenant_id: str, ref: AssetRef) -> EvaluationOutcome:
        self.calls.append(("evaluate", ref.key()))
        if ref.key() in self.eval_error:
            raise self.eval_error[ref.key()]
        if self.state[ref.key()] == S.CANDIDATE:
            self._move(ref, S.VALIDATING)
        verdict = self.verdicts.get(ref.key(), "PASS")
        if verdict == "PASS":
            self._move(ref, S.APPROVED)
        elif verdict == "FAIL":
            self._move(ref, S.REJECTED)
        return EvaluationOutcome(
            verdict, self.state[ref.key()], self.eval_tokens, [f"verdict {verdict}"]
        )

    # observer
    def observe(self, tenant_id: str, ref: AssetRef, mode: str, n: int) -> ObservationOutcome:
        self.calls.append((f"observe-{mode}", ref.key()))
        if ref.key() in self.obs_error:
            raise self.obs_error[ref.key()]
        assert (
            self.state[ref.key()].value == mode
        )  # the registry only records for the current stage
        self.obs[(ref.key(), mode)] += n
        return ObservationOutcome(recorded=n, tokens=self.obs_tokens * n)

    # governor
    def observations_needed(self, tenant_id: str, ref: AssetRef, mode: str) -> int:
        return max(0, self.required - self.obs[(ref.key(), mode)])

    def _gate(self, ref: AssetRef, mode: str, ok: bool) -> None:
        if self.obs[(ref.key(), mode)] < self.required:
            raise PromotionBlockedError(
                f"{self.obs[(ref.key(), mode)]} observations < {self.required}"
            )
        if not ok:
            raise PromotionBlockedError(f"{mode.lower()} failure rate too high")

    def start_shadow(self, tenant_id: str, ref: AssetRef, actor: str) -> None:
        self.calls.append(("start_shadow", ref.key()))
        if ref.key() in self.transition_error:
            raise self.transition_error[ref.key()]
        self._move(ref, S.SHADOW)

    def advance_to_canary(self, tenant_id: str, ref: AssetRef, actor: str) -> None:
        self.calls.append(("advance_to_canary", ref.key()))
        self._gate(ref, "SHADOW", self.shadow_ok)
        self._move(ref, S.CANARY)

    def activate(self, tenant_id: str, ref: AssetRef, actor: str) -> None:
        self.calls.append(("activate", ref.key()))
        self._gate(ref, "CANARY", self.canary_ok)
        self._move(ref, S.ACTIVE)

    def rollback(self, tenant_id: str, ref: AssetRef, actor: str, reason: str) -> None:
        self.calls.append(("rollback", ref.key()))
        self._move(ref, S.ROLLED_BACK)
