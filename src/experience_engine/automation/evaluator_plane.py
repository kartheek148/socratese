"""Evaluator-plane cycle (pure): CANDIDATE -> VALIDATING -> APPROVED -> SHADOW -> CANARY -> ACTIVE.

Holds evaluator access (the adapters behind the ports read validation/hidden data) and is the only
automation that can change an asset's lifecycle state - and only through the unchanged registries:
the evaluation engine decides PASS/FAIL, the promotion policy gates every shadow/canary/activate
step, and a gate that is not satisfied is reported, never bypassed. The loop decides *when to ask*
and bounds the cost; it never relaxes a criterion.

One cycle advances every asset as far as its evidence allows within the configured budgets. Work
is ordered closest-to-done first, a failing action is journaled and retried in a later cycle up to
`max_attempts_per_stage`, and an action that keeps failing marks the asset "needs attention"
instead of looping forever.
"""

import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, TypeVar

from experience_engine.automation.emitter import CycleEmitter, short_error
from experience_engine.domain.automation import (
    AssetRef,
    CycleRecord,
    CycleStatus,
    LoopPolicy,
    Outcome,
    Stage,
)
from experience_engine.domain.capability import CapabilityState
from experience_engine.governance.registry import PromotionBlockedError, RegistryError
from experience_engine.ports.automation import (
    AssetCatalog,
    AssetEvaluator,
    AssetGovernor,
    AssetObserver,
    AssetView,
    CycleJournal,
)
from experience_engine.ports.clock import Clock
from experience_engine.ports.registry import StaleStateError

log = logging.getLogger("experience_engine.loop.evaluator")
S = CapabilityState
ACTOR = "loop:evaluator"
WORK_STATES = frozenset({S.CANDIDATE, S.VALIDATING, S.APPROVED, S.SHADOW, S.CANARY})
_ORDER = {S.CANARY: 0, S.SHADOW: 1, S.APPROVED: 2, S.VALIDATING: 3, S.CANDIDATE: 4}
T = TypeVar("T")


class _Stop(Exception):
    """An action did not complete; already journaled."""


@dataclass
class EvaluatorSummary:
    assets_seen: int = 0
    evaluated: int = 0
    approved: int = 0
    rejected: int = 0
    inconclusive: int = 0
    shadow_started: int = 0
    canary_reached: int = 0
    activated: int = 0
    rolled_back: int = 0
    observations: int = 0
    blocked: int = 0
    skipped_budget: int = 0
    needs_attention: int = 0
    failures: int = 0
    tokens: int = 0
    activated_assets: list[str] = field(default_factory=list)
    rolled_back_assets: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return dict(self.__dict__)

    def status(self) -> CycleStatus:
        return CycleStatus.PARTIAL if self.failures else CycleStatus.SUCCEEDED


@dataclass(frozen=True)
class PlannedAction:
    ref: AssetRef
    state: CapabilityState
    next_action: str


class EvaluatorPlaneCycle:
    def __init__(
        self,
        *,
        catalog: AssetCatalog,
        evaluator: AssetEvaluator,
        observer: AssetObserver,
        governor: AssetGovernor,
        journal: CycleJournal,
        clock: Clock,
        policy: LoopPolicy,
    ):
        self._catalog, self._evaluator, self._observer = catalog, evaluator, observer
        self._governor, self._journal, self._clock, self._policy = governor, journal, clock, policy

    # ---- read-only plan -------------------------------------------------------------------
    def plan(self, tenant_id: str) -> list[PlannedAction]:
        nxt = {
            S.CANDIDATE: "validate",
            S.VALIDATING: "validate",
            S.APPROVED: "start shadow" if self._policy.auto_shadow else "(manual) start shadow",
            S.SHADOW: "observe, then advance to canary",
            S.CANARY: "observe, then activate"
            if self._policy.auto_activate
            else "observe (activation is manual)",
        }
        return [
            PlannedAction(v.ref, v.state, nxt[v.state])
            for v in self._ordered(self._catalog.assets(tenant_id, WORK_STATES))
        ]

    @staticmethod
    def _ordered(views: list[AssetView]) -> list[AssetView]:
        return sorted(views, key=lambda v: (_ORDER[v.state], v.ref.kind.value, v.ref.asset_id,
                                            v.ref.version))  # fmt: skip

    # ---- the cycle ------------------------------------------------------------------------
    def run(self, cycle: CycleRecord) -> EvaluatorSummary:
        tenant = cycle.tenant_id
        out = CycleEmitter(self._journal, self._clock, cycle)
        s = EvaluatorSummary()
        started = self._clock.monotonic_ms()
        try:
            views = self._ordered(self._catalog.assets(tenant, WORK_STATES))
        except Exception as exc:  # noqa: BLE001 - journaled, not raised
            s.failures += 1
            out.emit(Stage.VALIDATE, Outcome.FAILED, "catalog", error=short_error(exc))
            return s
        s.assets_seen = len(views)
        for view in views:
            if self._time_exhausted(started):
                s.skipped_budget += 1
                out.emit(
                    Stage.VALIDATE, Outcome.SKIPPED, view.ref.key(), reason="cycle time budget"
                )
                continue
            self._advance(view, out, s)
        return s

    # ---- budgets ----------------------------------------------------------------------------
    def _time_exhausted(self, started_ms: int) -> bool:
        limit = self._policy.max_cycle_seconds
        return limit is not None and self._clock.monotonic_ms() - started_ms >= limit * 1000

    def _tokens_exhausted(self, s: EvaluatorSummary) -> bool:
        limit = self._policy.max_tokens_per_cycle
        return limit is not None and s.tokens >= limit

    # ---- one asset --------------------------------------------------------------------------
    def _advance(self, view: AssetView, out: CycleEmitter, s: EvaluatorSummary) -> None:
        tenant, ref = out.tenant_id, view.ref
        state = view.state
        try:
            while state in WORK_STATES:
                if state in (S.CANDIDATE, S.VALIDATING):
                    state = self._validate(tenant, ref, out, s)
                    if state in (S.CANDIDATE, S.VALIDATING):
                        return  # inconclusive: more evidence is needed, nothing more to do now
                elif state == S.APPROVED:
                    state = self._start_shadow(tenant, ref, out, s)
                else:
                    state = self._observe_and_advance(tenant, ref, state, out, s)
        except _Stop:
            return
        except Exception as exc:  # noqa: BLE001 - an unexpected bug must not stop the cycle
            s.failures += 1
            out.emit(
                Stage.VALIDATE, Outcome.FAILED, ref.key(), error=short_error(exc), unexpected=True
            )

    def _guard(
        self,
        stage: Stage,
        ref: AssetRef,
        out: CycleEmitter,
        s: EvaluatorSummary,
        action: Callable[[], T],
    ) -> T:
        """Runs one action. A registry refusal (state changed under us) is a skip; a gate refusal
        is handled by the caller; anything else is a journaled failure that counts toward the
        attempt limit. Raises `_Stop` unless the action succeeded."""
        key = ref.key()
        t0 = self._clock.monotonic_ms()
        try:
            return action()
        except PromotionBlockedError:
            raise
        except (RegistryError, StaleStateError) as exc:
            out.emit(stage, Outcome.SKIPPED, key, reason="state changed", error=short_error(exc))
            raise _Stop from exc
        except Exception as exc:  # noqa: BLE001
            s.failures += 1
            attempts = self._journal.failed_attempts(out.tenant_id, key, stage.value) + 1
            out.emit(
                stage,
                Outcome.FAILED,
                key,
                wall_ms=max(0, self._clock.monotonic_ms() - t0),
                error=short_error(exc),
                attempt=attempts,
                max_attempts=self._policy.max_attempts_per_stage,
            )
            raise _Stop from exc

    def _needs_attention(
        self, stage: Stage, ref: AssetRef, out: CycleEmitter, s: EvaluatorSummary
    ) -> bool:
        key = ref.key()
        n = self._journal.failed_attempts(out.tenant_id, key, stage.value)
        if n < self._policy.max_attempts_per_stage:
            return False
        s.needs_attention += 1
        out.emit(
            stage,
            Outcome.BLOCKED,
            key,
            reason="needs attention: retry limit reached",
            failed_attempts=n,
        )
        return True

    # ---- stages -----------------------------------------------------------------------------
    def _validate(
        self, tenant: str, ref: AssetRef, out: CycleEmitter, s: EvaluatorSummary
    ) -> CapabilityState:
        key = ref.key()
        if self._needs_attention(Stage.VALIDATE, ref, out, s):
            raise _Stop
        if s.evaluated >= self._policy.max_evaluations_per_cycle or self._tokens_exhausted(s):
            s.skipped_budget += 1
            out.emit(
                Stage.VALIDATE, Outcome.SKIPPED, key, reason="evaluation budget for this cycle"
            )
            raise _Stop
        t0 = self._clock.monotonic_ms()
        res = self._guard(
            Stage.VALIDATE, ref, out, s, lambda: self._evaluator.evaluate(tenant, ref)
        )
        s.evaluated += 1
        s.tokens += res.tokens
        out.emit(
            Stage.VALIDATE,
            Outcome.OK,
            key,
            tokens=res.tokens,
            wall_ms=max(0, self._clock.monotonic_ms() - t0),
            verdict=res.verdict,
            state=res.state_after.value,
            reasons=res.reasons[:6],
        )
        if res.state_after == S.APPROVED:
            s.approved += 1
        elif res.state_after == S.REJECTED:
            s.rejected += 1
        else:
            s.inconclusive += 1
        return res.state_after

    def _start_shadow(
        self, tenant: str, ref: AssetRef, out: CycleEmitter, s: EvaluatorSummary
    ) -> CapabilityState:
        key = ref.key()
        if not self._policy.auto_shadow:
            out.emit(Stage.SHADOW, Outcome.SKIPPED, key, reason="auto_shadow disabled")
            raise _Stop
        if self._needs_attention(Stage.SHADOW, ref, out, s):
            raise _Stop
        self._guard(
            Stage.SHADOW, ref, out, s, lambda: self._governor.start_shadow(tenant, ref, ACTOR)
        )
        s.shadow_started += 1
        out.emit(Stage.SHADOW, Outcome.OK, key, action="started")
        return S.SHADOW

    def _observe_and_advance(
        self,
        tenant: str,
        ref: AssetRef,
        state: CapabilityState,
        out: CycleEmitter,
        s: EvaluatorSummary,
    ) -> CapabilityState:
        key = ref.key()
        mode = state.value
        stage = Stage.SHADOW if state == S.SHADOW else Stage.CANARY
        if self._needs_attention(stage, ref, out, s):
            raise _Stop
        need = self._governor.observations_needed(tenant, ref, mode)
        if need > 0:
            if self._tokens_exhausted(s):
                s.skipped_budget += 1
                out.emit(
                    stage, Outcome.SKIPPED, key, reason="token budget for this cycle", need=need
                )
                raise _Stop
            t0 = self._clock.monotonic_ms()
            n = min(need, self._policy.observation_batch)
            res = self._guard(
                stage, ref, out, s, lambda: self._observer.observe(tenant, ref, mode, n)
            )
            s.observations += res.recorded
            s.tokens += res.tokens
            out.emit(
                stage,
                Outcome.OK,
                key,
                tokens=res.tokens,
                wall_ms=max(0, self._clock.monotonic_ms() - t0),
                action="observed",
                recorded=res.recorded,
                requested=n,
            )
        if state == S.CANARY and not self._policy.auto_activate:
            out.emit(Stage.ACTIVATE, Outcome.SKIPPED, key, reason="auto_activate disabled")
            raise _Stop
        step = self._governor.advance_to_canary if state == S.SHADOW else self._governor.activate
        target = S.CANARY if state == S.SHADOW else S.ACTIVE
        try:
            self._guard(stage, ref, out, s, lambda: step(tenant, ref, ACTOR))
        except PromotionBlockedError as exc:
            self._blocked(tenant, ref, stage, str(exc), out, s)
            raise _Stop from exc
        if target == S.CANARY:
            s.canary_reached += 1
            out.emit(Stage.CANARY, Outcome.OK, key, action="advanced from shadow")
            return S.CANARY
        s.activated += 1
        s.activated_assets.append(key)
        out.emit(Stage.ACTIVATE, Outcome.OK, key, action="activated")
        return S.ACTIVE

    def _blocked(
        self,
        tenant: str,
        ref: AssetRef,
        stage: Stage,
        reasons: str,
        out: CycleEmitter,
        s: EvaluatorSummary,
    ) -> None:
        key = ref.key()
        mode = "SHADOW" if stage == Stage.SHADOW else "CANARY"
        need = self._governor.observations_needed(tenant, ref, mode)
        if need > 0:  # the gate is simply waiting for more evidence
            out.emit(
                stage,
                Outcome.SKIPPED,
                key,
                reason="more observations needed",
                need=need,
                gate=reasons[:300],
            )
            return
        s.blocked += 1
        out.emit(
            stage,
            Outcome.BLOCKED,
            key,
            reason="gate not satisfied with all evidence in",
            gate=reasons[:300],
        )
        if not self._policy.rollback_on_blocked_gate:
            return
        try:
            self._governor.rollback(
                tenant, ref, ACTOR, f"loop: {mode} gate failed: {reasons}"[:480]
            )
        except (RegistryError, StaleStateError) as exc:
            out.emit(
                Stage.ROLLBACK, Outcome.SKIPPED, key, reason="state changed", error=short_error(exc)
            )
            return
        s.rolled_back += 1
        s.rolled_back_assets.append(key)
        out.emit(Stage.ROLLBACK, Outcome.OK, key, from_state=mode, gate=reasons[:300])
