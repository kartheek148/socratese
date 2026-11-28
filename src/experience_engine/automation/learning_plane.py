"""Learning-plane cycle (pure): completed runs -> experience cases -> CANDIDATE assets.

Holds no evaluator access and imports neither the registry nor the evaluation engine (an
architecture test enforces it): it can only *propose*. Candidate assets enter the lifecycle as
CANDIDATE and nothing here can approve, promote or activate them.

A cycle is cheap and idempotent: ingest drains the learning-job queue; compilation runs when
enough *new* verified experience has arrived since the last compilation (or when forced);
re-running with nothing new changes nothing.
"""

import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from experience_engine.automation.emitter import CycleEmitter, short_error
from experience_engine.domain.automation import (
    CycleRecord,
    CycleStatus,
    LoopPolicy,
    Outcome,
    Plane,
    Stage,
)
from experience_engine.ports.automation import (
    BuildResult,
    CandidateBuilder,
    CycleJournal,
    ExperienceIngest,
)
from experience_engine.ports.clock import Clock

log = logging.getLogger("experience_engine.loop.learning")


@dataclass
class LearningSummary:
    jobs_succeeded: int = 0
    jobs_retried: int = 0
    jobs_failed: int = 0
    eligible_cases: int = 0
    new_cases: int = 0
    compiled: bool = False
    candidates_registered: int = 0
    candidates_new_versions: int = 0
    memory_registered: int = 0
    failures: int = 0
    cases_at_last_compile: int = 0
    notes: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return dict(self.__dict__)

    def status(self) -> CycleStatus:
        return CycleStatus.PARTIAL if self.failures else CycleStatus.SUCCEEDED


class LearningPlaneCycle:
    def __init__(
        self,
        *,
        ingest: ExperienceIngest,
        builder: CandidateBuilder,
        journal: CycleJournal,
        clock: Clock,
        policy: LoopPolicy,
    ):
        self._ingest, self._builder = ingest, builder
        self._journal, self._clock, self._policy = journal, clock, policy

    def plan(self, tenant_id: str) -> dict[str, Any]:
        """What a cycle would do now (read-only)."""
        cases = self._ingest.eligible_cases(tenant_id)
        last = self._journal.last_success(tenant_id, Plane.LEARNING)
        before = int(last.summary.get("cases_at_last_compile", 0)) if last else 0
        return {
            "eligible_cases": cases,
            "new_cases": cases - before,
            "would_compile": cases > 0 and cases - before >= self._policy.min_new_cases_to_compile,
            "threshold": self._policy.min_new_cases_to_compile,
        }

    def run(self, cycle: CycleRecord) -> LearningSummary:
        """Runs one cycle; every outcome (including failures) is journaled, never raised."""
        tenant = cycle.tenant_id
        out = CycleEmitter(self._journal, self._clock, cycle)
        s = LearningSummary()
        last = self._journal.last_success(tenant, Plane.LEARNING)
        s.cases_at_last_compile = int(last.summary.get("cases_at_last_compile", 0)) if last else 0

        self._ingest_runs(out, s)
        try:
            s.eligible_cases = self._ingest.eligible_cases(tenant)
        except Exception as exc:  # noqa: BLE001 - journaled, not raised
            s.failures += 1
            out.emit(Stage.INGEST, Outcome.FAILED, "eligible_cases", error=short_error(exc))
            return s
        s.new_cases = s.eligible_cases - s.cases_at_last_compile
        force = bool(cycle.options.get("force"))
        if s.eligible_cases == 0:
            out.emit(Stage.COMPILE, Outcome.SKIPPED, "compile", reason="no eligible experience")
        elif not force and s.new_cases < self._policy.min_new_cases_to_compile:
            out.emit(
                Stage.COMPILE,
                Outcome.SKIPPED,
                "compile",
                reason="not enough new experience",
                new_cases=s.new_cases,
                threshold=self._policy.min_new_cases_to_compile,
            )
        else:
            self._compile(out, s)
        return s

    # ---- stages ---------------------------------------------------------------------------
    def _ingest_runs(self, out: CycleEmitter, s: LearningSummary) -> None:
        for _ in range(self._policy.max_job_batches):
            t0 = self._clock.monotonic_ms()
            try:
                counts = self._ingest.process_jobs(self._policy.job_batch)
            except Exception as exc:  # noqa: BLE001
                s.failures += 1
                out.emit(Stage.INGEST, Outcome.FAILED, "jobs", error=short_error(exc))
                return
            s.jobs_succeeded += counts.succeeded
            s.jobs_retried += counts.retried
            s.jobs_failed += counts.failed
            if counts.total == 0:
                return
            out.emit(
                Stage.INGEST,
                Outcome.OK if counts.failed == 0 else Outcome.FAILED,
                "jobs",
                wall_ms=max(0, self._clock.monotonic_ms() - t0),
                succeeded=counts.succeeded,
                retried=counts.retried,
                failed=counts.failed,
            )
            if counts.failed:
                s.failures += 1

    def _compile(self, out: CycleEmitter, s: LearningSummary) -> None:
        tenant = out.tenant_id
        steps: list[tuple[Stage, str, Callable[[str], BuildResult], bool]] = [
            (Stage.COMPILE, "capabilities", self._builder.compile_capabilities, True),
            (Stage.BUILD_MEMORY, "memory", self._builder.build_memory, self._policy.build_memory),
        ]
        ok_any = failed_any = False
        for stage, name, fn, enabled in steps:
            if not enabled:
                out.emit(stage, Outcome.SKIPPED, name, reason="disabled by policy")
                continue
            t0 = self._clock.monotonic_ms()
            try:
                res = fn(tenant)
            except Exception as exc:  # noqa: BLE001
                s.failures += 1
                failed_any = True
                out.emit(stage, Outcome.FAILED, name, error=short_error(exc))
                continue
            ok_any = True
            out.emit(
                stage,
                Outcome.OK,
                name,
                wall_ms=max(0, self._clock.monotonic_ms() - t0),
                registered=res.registered,
                new_versions=res.new_versions,
                skipped=res.skipped,
                notes=res.notes[:5],
            )
            if stage == Stage.COMPILE:
                s.candidates_registered += res.registered
                s.candidates_new_versions += res.new_versions
            else:
                s.memory_registered += res.registered
            s.notes += res.notes[:5]
        if ok_any:
            s.compiled = True
        if ok_any and not failed_any:
            # the baseline moves only when every enabled step succeeded; both steps are
            # idempotent, so a partly failed compile is simply attempted again next cycle
            s.cases_at_last_compile = s.eligible_cases
