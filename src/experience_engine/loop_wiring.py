"""Composition root of the automated learning loop (M6.6; adapters are allowed here).

Builds the loop's ports from the existing SQL stores and services. Nothing in this module decides
anything: ingestion, compilation, validation, promotion and rollback are the unchanged services;
the registries still enforce every gate.
"""

import time
from collections.abc import Mapping
from typing import Any

import sqlalchemy as sa
from sqlalchemy import Engine

from experience_engine.adapters.db import tables as t
from experience_engine.adapters.db.capability_store import SqlCapabilityStore
from experience_engine.adapters.db.experience_store import SqlExperienceStore
from experience_engine.adapters.db.job_queue import SqlLearningJobQueue
from experience_engine.adapters.db.memory_registry_store import SqlMemoryRegistryStore
from experience_engine.adapters.db.memory_store import SqlMemoryStore
from experience_engine.adapters.db.reader import SqlRunReader
from experience_engine.adapters.db.registry_store import SqlRegistryStore
from experience_engine.automation.evaluator_plane import EvaluatorPlaneCycle
from experience_engine.automation.learning_plane import LearningPlaneCycle
from experience_engine.capabilities.registry import RegistryService
from experience_engine.domain.automation import AssetKind, AssetRef, LoopPolicy
from experience_engine.domain.capability import CapabilityDefinition, CapabilityState
from experience_engine.domain.evaluation import PromotionPolicy
from experience_engine.domain.experience import PIPELINE_VERSION, Trajectory
from experience_engine.domain.ids import new_id
from experience_engine.domain.memory import MemoryDefinition
from experience_engine.evaluation.arms import episodic_hint
from experience_engine.evaluation.runner import (
    CapabilityRunner,
    EpisodicHint,
    EvalKit,
    LearningCost,
    MemoryRunner,
)
from experience_engine.governance.memory import MemoryRegistryService
from experience_engine.governance.registry import GovernedRegistry
from experience_engine.learning.compiler import CompilerConfig
from experience_engine.learning.pipeline import (
    CandidateCompilerService,
    ExperiencePipeline,
    LearningJobProcessor,
)
from experience_engine.memory.service import build_memory, load_experience, register_candidates
from experience_engine.ports.artifacts import ArtifactStore
from experience_engine.ports.automation import (
    AssetView,
    BuildResult,
    CycleJournal,
    EvaluationOutcome,
    JobCounts,
    ObservationOutcome,
)
from experience_engine.ports.clock import Clock

EVALUATOR_ACTOR = "loop:evaluator"
_NEW = {"NEW_CAPABILITY", "NEW_VERSION", "NEW_MEMORY"}


# ---- learning plane ---------------------------------------------------------------------------
class SqlIngest:
    """Completed runs -> experience cases, through the existing job processor."""

    def __init__(self, processor: LearningJobProcessor, store: SqlExperienceStore):
        self._processor, self._store = processor, store

    def process_jobs(self, batch: int) -> JobCounts:
        res = self._processor.run_once(batch)
        return JobCounts(res.succeeded, res.retried, res.failed)

    def eligible_cases(self, tenant_id: str) -> int:
        return len(self._store.list_eligible_cases(tenant_id, PIPELINE_VERSION))


class ServiceBuilder:
    """Eligible experience -> CANDIDATE capabilities / memory. Never promotes."""

    def __init__(
        self,
        *,
        compiler: CandidateCompilerService,
        experience: SqlExperienceStore,
        capabilities: SqlCapabilityStore,
        memories: SqlMemoryStore,
        artifacts: ArtifactStore,
        clock: Clock,
    ):
        self._compiler, self._experience, self._capabilities = compiler, experience, capabilities
        self._memories, self._artifacts, self._clock = memories, artifacts, clock

    def compile_capabilities(self, tenant_id: str) -> BuildResult:
        summary = self._compiler.compile(tenant_id)
        changed = [r for r in summary.registered if r.kind.value != "NO_CHANGE"]
        return BuildResult(
            registered=len(changed),
            new_versions=sum(r.kind.value in _NEW for r in changed),
            skipped=len(summary.rejections),
            notes=[f"{r.family}: {r.reason}" for r in summary.rejections],
        )

    def build_memory(self, tenant_id: str) -> BuildResult:
        t0 = time.monotonic()
        trajectories, evidence = load_experience(self._experience, self._artifacts, tenant_id)
        built = build_memory(
            tenant_id=tenant_id,
            trajectories=trajectories,
            capabilities=[d for d, _ in self._capabilities.list_versions(tenant_id)],
            evidence=evidence,
            now=self._clock.now(),
        )
        regs = register_candidates(self._memories, built.definitions)
        self._experience.record_cost(
            tenant_id=tenant_id,
            pipeline="memory-builder",
            subject_type="memory_build",
            subject_id=f"{len(built.definitions)} candidates",
            tokens=0,
            tool_calls=0,
            wall_ms=int((time.monotonic() - t0) * 1000),
            correlation_id=new_id(),
            now=self._clock.now(),
        )
        changed = [r for r in regs if r.kind.value != "NO_CHANGE"]
        return BuildResult(
            registered=len(changed),
            new_versions=sum(r.kind.value in _NEW for r in changed),
            skipped=len(built.skipped),
            notes=list(built.skipped),
        )


def build_learning_cycle(
    *,
    engine: Engine,
    artifacts: ArtifactStore,
    clock: Clock,
    policy: LoopPolicy,
    journal: CycleJournal,
    min_support: int = 3,
) -> LearningPlaneCycle:
    """The learning plane: needs no evaluator access and takes none."""
    experience = SqlExperienceStore(engine)
    capabilities = SqlCapabilityStore(engine)
    pipeline = ExperiencePipeline(
        reader=SqlRunReader(engine), artifacts=artifacts, store=experience, clock=clock
    )
    processor = LearningJobProcessor(
        queue=SqlLearningJobQueue(engine), pipeline=pipeline, clock=clock
    )
    compiler = CandidateCompilerService(
        artifacts=artifacts,
        store=experience,
        capabilities=capabilities,
        clock=clock,
        config=CompilerConfig(min_support=min_support),
    )
    builder = ServiceBuilder(
        compiler=compiler,
        experience=experience,
        capabilities=capabilities,
        memories=SqlMemoryStore(engine),
        artifacts=artifacts,
        clock=clock,
    )
    return LearningPlaneCycle(
        ingest=SqlIngest(processor, experience),
        builder=builder,
        journal=journal,
        clock=clock,
        policy=policy,
    )


# ---- evaluator plane --------------------------------------------------------------------------
def _family_of(definition: CapabilityDefinition | MemoryDefinition) -> str | None:
    if isinstance(definition, MemoryDefinition):
        return definition.task_family
    return next((p.family for p in definition.preconditions if p.kind == "task_family_is"), None)


class Registries:
    """Both governed registries (capabilities and memory) over the same database."""

    def __init__(
        self,
        engine: Engine,
        policies: Mapping[str, PromotionPolicy],
        clock: Clock,
        artifacts: ArtifactStore,
    ):
        self.capability_store = SqlRegistryStore(engine)
        self.memory_store = SqlMemoryRegistryStore(engine)
        self.capabilities = RegistryService(self.capability_store, policies, clock, artifacts)
        self.memories = MemoryRegistryService(self.memory_store, policies, clock, artifacts)
        self._cap_defs = SqlCapabilityStore(engine)
        self._mem_defs = SqlMemoryStore(engine)

    def registry(self, kind: AssetKind) -> GovernedRegistry[Any]:
        return self.capabilities if kind is AssetKind.CAPABILITY else self.memories

    def store(self, kind: AssetKind) -> Any:
        return self.capability_store if kind is AssetKind.CAPABILITY else self.memory_store

    def record(self, tenant_id: str, ref: AssetRef) -> Any:
        rec = self.store(ref.kind).get_version(tenant_id, ref.asset_id, ref.version)
        if rec is None:
            raise LookupError(f"{ref.key()} not found for tenant {tenant_id}")
        return rec


class SqlCatalog:
    def __init__(self, regs: Registries, engine: Engine):
        self._regs = regs
        self._caps, self._mems = SqlCapabilityStore(engine), SqlMemoryStore(engine)

    def assets(self, tenant_id: str, states: frozenset[CapabilityState]) -> list[AssetView]:
        out: list[AssetView] = []
        for cap, state in self._caps.list_versions(tenant_id, states):
            ref = AssetRef(kind=AssetKind.CAPABILITY, asset_id=cap.id, version=cap.version)
            out.append(AssetView(ref, state, _family_of(cap), self._risk(tenant_id, ref)))
        for mem, state in self._mems.list_versions(tenant_id, states):
            ref = AssetRef(kind=AssetKind.MEMORY, asset_id=mem.memory_id, version=mem.version)
            out.append(AssetView(ref, state, _family_of(mem), self._risk(tenant_id, ref)))
        return out

    def _risk(self, tenant_id: str, ref: AssetRef) -> str:
        rec = self._regs.record(tenant_id, ref)
        return self._regs.registry(ref.kind).risk_class(rec)

    def state_of(self, tenant_id: str, ref: AssetRef) -> CapabilityState:
        state: CapabilityState = self._regs.record(tenant_id, ref).state
        return state


class RegistryGovernor:
    """Promotion steps through the registries; every gate is enforced there, not here."""

    def __init__(self, regs: Registries):
        self._regs = regs

    def start_shadow(self, tenant_id: str, ref: AssetRef, actor: str) -> None:
        self._regs.registry(ref.kind).start_shadow(tenant_id, ref.asset_id, ref.version, actor)

    def advance_to_canary(self, tenant_id: str, ref: AssetRef, actor: str) -> None:
        self._regs.registry(ref.kind).advance_to_canary(tenant_id, ref.asset_id, ref.version, actor)

    def activate(self, tenant_id: str, ref: AssetRef, actor: str) -> None:
        self._regs.registry(ref.kind).activate(tenant_id, ref.asset_id, ref.version, actor)

    def rollback(self, tenant_id: str, ref: AssetRef, actor: str, reason: str) -> None:
        self._regs.registry(ref.kind).rollback(tenant_id, ref.asset_id, ref.version, actor, reason)

    def observations_needed(self, tenant_id: str, ref: AssetRef, mode: str) -> int:
        reg = self._regs.registry(ref.kind)
        required = reg.required_observations(self._regs.record(tenant_id, ref), mode)
        have = reg.observation_count(tenant_id, ref.asset_id, ref.version, mode)
        return max(0, required - have)


class RunnerFacade:
    """`AssetEvaluator` and `AssetObserver` over the capability and memory runners."""

    def __init__(self, regs: Registries, kit: EvalKit, actor: str = EVALUATOR_ACTOR):
        self._caps = CapabilityRunner(regs.capability_store, regs.capabilities, kit, actor)
        self._mems = MemoryRunner(regs.memory_store, regs.memories, kit, actor)

    def evaluate(self, tenant_id: str, ref: AssetRef) -> EvaluationOutcome:
        runner = self._caps if ref.kind is AssetKind.CAPABILITY else self._mems
        res = runner.evaluate(tenant_id, ref.asset_id, ref.version)
        return EvaluationOutcome(
            verdict=res.report.verdict.value,
            state_after=res.state_after,
            tokens=res.tokens,
            reasons=list(res.report.reasons),
        )

    def observe(self, tenant_id: str, ref: AssetRef, mode: str, n: int) -> ObservationOutcome:
        runner = self._caps if ref.kind is AssetKind.CAPABILITY else self._mems
        recorded, tokens = runner.observe(tenant_id, ref.asset_id, ref.version, mode, n)
        return ObservationOutcome(recorded, tokens)


def sql_learning_cost(engine: Engine) -> LearningCost:
    c = t.cost_ledger

    def cost(tenant_id: str, run_ids: list[str]) -> tuple[int, int]:
        with engine.connect() as conn:
            row = conn.execute(
                sa.select(
                    sa.func.coalesce(sa.func.sum(c.c.tokens), 0),
                    sa.func.coalesce(sa.func.sum(c.c.wall_ms), 0),
                ).where(
                    c.c.tenant_id == tenant_id,
                    sa.or_(c.c.subject_id.in_(run_ids), c.c.subject_type == "compile"),
                )
            ).one()
        return int(row[0]), int(row[1])

    return cost


def sql_episodic_hint(engine: Engine, artifacts: ArtifactStore) -> EpisodicHint:
    store = SqlExperienceStore(engine)

    def hint(tenant_id: str, family: str) -> str | None:
        for case in store.list_eligible_cases(tenant_id, PIPELINE_VERSION):
            if (
                case.task_family == family
                and case.outcome_status.value == "VERIFIED_SUCCESS"
                and case.trajectory_sha256
            ):
                raw = artifacts.get(tenant_id, case.trajectory_sha256)
                return episodic_hint(Trajectory.model_validate_json(raw))
        return None

    return hint


def build_evaluator_cycle(
    *,
    engine: Engine,
    artifacts: ArtifactStore,
    clock: Clock,
    policy: LoopPolicy,
    journal: CycleJournal,
    kit: EvalKit,
    promotion_policies: Mapping[str, PromotionPolicy],
) -> EvaluatorPlaneCycle:
    """The evaluator plane: needs evaluator access (held by `kit.loader`)."""
    regs = Registries(engine, promotion_policies, clock, artifacts)
    facade = RunnerFacade(regs, kit)
    return EvaluatorPlaneCycle(
        catalog=SqlCatalog(regs, engine),
        evaluator=facade,
        observer=facade,
        governor=RegistryGovernor(regs),
        journal=journal,
        clock=clock,
        policy=policy,
    )
