"""Evaluator-plane runner (M6.6): validate and observe one governed asset on behalf of the loop.

This is the programmatic form of what `ee-eval evaluate/observe` and `ee-gov evaluate/observe` do:
the same arms, the same evaluation engine, the same promotion policy, the same registry. It adds no
gate and no decision rule; it only wires them from injected parts so the automated loop can call
them without a command line. The legacy commands are deliberately left as they are (see
docs/research/m6_6_automated_loop.md, "Known limitations").
"""

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from experience_engine.bench.dataset import BenchTask, DatasetLoader, LoadedSplit
from experience_engine.domain.benchmark import AgentConfig, ModelSettings, Split
from experience_engine.domain.capability import CapabilityState, definition_hash
from experience_engine.domain.evaluation import AnyPolicy, Arm, EvaluationReport
from experience_engine.evaluation.arms import (
    ArmRunner,
    SharedArm,
    make_agent_arm,
    make_capability_arm,
)
from experience_engine.evaluation.baseline_cache import BaselineStore
from experience_engine.evaluation.engine import EvaluationPlan, evaluate
from experience_engine.evaluation.experiment_arms import make_baseline_arm, make_runtime_arm
from experience_engine.evaluation.memory_eval import evaluate_memory, make_memory_asset_arm
from experience_engine.evaluation.policy import builtin_policies
from experience_engine.evaluation.sequential import StagePlan
from experience_engine.execution.capability_runtime import (
    CapabilityRuntime,
    StaticCapabilityCatalog,
)
from experience_engine.execution.matcher import CapabilityMatcher
from experience_engine.execution.protocol import PROMPT_VERSION
from experience_engine.governance.registry import GovernedRegistry
from experience_engine.ports.clock import Clock
from experience_engine.ports.decisions import DecisionProvider
from experience_engine.ports.llm import LLMClient
from experience_engine.ports.registry import RegistryStore, VersionRecord
from experience_engine.ports.verifier import OutcomeVerifier

# (tenant, task family) -> a one-line hint of how a verified run solved the family, or None
EpisodicHint = Callable[[str, str], str | None]
# (tenant, source run ids) -> (tokens, wall ms) the learning plane spent producing the asset
LearningCost = Callable[[str, list[str]], tuple[int, int]]


def _no_hint(_tenant: str, _family: str) -> str | None:
    return None


def _no_cost(_tenant: str, _runs: list[str]) -> tuple[int, int]:
    return 0, 0


@dataclass(frozen=True)
class EvalSettings:
    """How evaluations are run; frozen per loop process and recorded in every report."""

    seeds: tuple[int, ...] = (0,)
    workers: int = 4
    staged: bool = True  # stop a clearly failing evaluation early (the gates are unchanged)
    memory_control: bool = False  # the B_MEMORY overhead arm feeds no gate; off to save tokens
    serving_evidence: bool = True  # also measure the capability as production serves it
    # built-in policy sets whose verdicts are recorded on the same evidence and never acted on
    counterfactual_sets: tuple[str, ...] = ()


def _counterfactuals(settings: EvalSettings, governing: AnyPolicy) -> list[AnyPolicy]:
    return [
        p
        for name in settings.counterfactual_sets
        if (p := builtin_policies(name)[governing.risk_class]).name != governing.name
    ]


@dataclass
class EvalKit:
    """Everything an evaluation needs besides the asset itself, injected by the wiring layer."""

    llm: LLMClient
    decisions: DecisionProvider
    model: ModelSettings
    verifier: OutcomeVerifier
    clock: Clock
    loader: DatasetLoader
    settings: EvalSettings = field(default_factory=EvalSettings)
    baseline_store: BaselineStore | None = None
    episodic_hint: EpisodicHint = _no_hint
    learning_cost: LearningCost = _no_cost
    _splits: dict[Split, LoadedSplit] = field(default_factory=dict, repr=False)

    def split(self, which: Split) -> LoadedSplit:
        if which not in self._splits:  # evaluator-only data is read once per process
            self._splits[which] = self.loader.load(which)
        return self._splits[which]

    def config(self, config_id: str = "A_BASELINE") -> AgentConfig:
        return AgentConfig(config_id=config_id, prompt_version=PROMPT_VERSION, model=self.model)

    def datasets(self) -> dict[str, Any]:
        return {
            "DISCOVERY": self.split(Split.DISCOVERY).version,
            "VALIDATION": self.split(Split.VALIDATION).version,
            "HIDDEN_TRANSFER": self.split(Split.HIDDEN_TRANSFER).version,
        }

    def baseline(self) -> ArmRunner:
        arm = make_baseline_arm(
            llm=self.llm, config=self.config(), verifier=self.verifier, clock=self.clock
        )
        return SharedArm(arm, self.baseline_store)

    def observation_tasks(self, family: str, already: int, n: int) -> list[BenchTask]:
        """The next `n` validation tasks of the family that were not observed yet (`already` counts
        observations in every mode), alternating between variants and cycling only if the tasks
        are exhausted."""
        pool = sorted(
            (x for x in self.split(Split.VALIDATION).tasks if x.family == family),
            key=_observation_order,
        )
        if not pool or n <= 0:
            return []
        return [pool[(already + i) % len(pool)] for i in range(n)]


def _observation_order(b: BenchTask) -> tuple[int, str, str]:
    """Task number first, then variant: consecutive picks alternate between variants."""
    tail = b.task.task_id.rsplit("-", 1)[-1]
    return (int(tail) if tail.isdigit() else 0, b.variant, b.task.task_id)


def _observed(registry: GovernedRegistry[Any], tenant_id: str, asset_id: str, version: int) -> int:
    """Observations recorded so far in any mode: shadow and canary must see different tasks."""
    return sum(
        registry.observation_count(tenant_id, asset_id, version, mode)
        for mode in ("SHADOW", "CANARY")
    )


@dataclass(frozen=True)
class RunnerResult:
    report: EvaluationReport
    state_after: CapabilityState

    @property
    def tokens(self) -> int:
        res = self.report.resources
        return sum(a.tokens_executed for a in res.by_arm.values()) if res else 0


def _family_of_capability(rec: VersionRecord[Any]) -> str:
    return next((p.family for p in rec.definition.preconditions if p.kind == "task_family_is"), "")


class CapabilityRunner:
    """Validates and observes capability versions (the `ee-eval` path)."""

    def __init__(
        self,
        store: RegistryStore[Any],
        registry: GovernedRegistry[Any],
        kit: EvalKit,
        actor: str,
    ):
        self._store, self._registry, self._kit, self._actor = store, registry, kit, actor

    def evaluate(self, tenant_id: str, asset_id: str, version: int) -> RunnerResult:
        kit, s = self._kit, self._kit.settings
        rec = self._store.get_version(tenant_id, asset_id, version)
        if rec is None:
            raise LookupError(f"capability {asset_id}@{version} not found for tenant")
        if rec.state == CapabilityState.CANDIDATE:
            self._registry.start_validation(tenant_id, asset_id, version, self._actor)
        definition = rec.definition
        family = _family_of_capability(rec)
        hint = kit.episodic_hint(tenant_id, family) if family else None
        config = kit.config()

        arms: dict[Arm, ArmRunner] = {
            Arm.BASELINE: kit.baseline(),
            Arm.CAPABILITY: make_capability_arm(
                definition=definition,
                tenant_id=tenant_id,
                decisions=kit.decisions,
                verifier=kit.verifier,
                clock=kit.clock,
            ),
        }
        if s.memory_control:
            arms[Arm.MEMORY] = make_agent_arm(
                llm=kit.llm,
                config=config,
                verifier=kit.verifier,
                clock=kit.clock,
                hint_for=(lambda _t: hint) if hint else None,
            )
        serving: ArmRunner | None = None
        if s.serving_evidence:
            catalog = StaticCapabilityCatalog(tenant_id, [definition])
            serving = make_runtime_arm(
                llm=kit.llm,
                config=config,
                verifier=kit.verifier,
                clock=kit.clock,
                runtime=CapabilityRuntime(
                    catalog=catalog,
                    matcher=CapabilityMatcher(catalog),
                    decisions_for=lambda _llm: kit.decisions,
                    experimental=True,
                ),
                tenant_id=tenant_id,
            )
        tokens, wall = kit.learning_cost(tenant_id, definition.provenance.source_run_ids)
        validation = kit.split(Split.VALIDATION)
        plan = EvaluationPlan(
            tenant_id=tenant_id,
            definition=definition,
            policy=self._registry.policy_for(rec),
            clock=kit.clock,
            arms=arms,
            source_tasks=kit.split(Split.DISCOVERY).tasks,
            heldout_tasks=validation.tasks,
            transfer_tasks=kit.split(Split.HIDDEN_TRANSFER).tasks,
            other_family_tasks=validation.tasks,
            datasets=kit.datasets(),
            verifier_version=kit.verifier.version,
            model_settings=kit.model.model_dump(mode="json"),
            seeds=list(s.seeds),
            counterfactual_policies=_counterfactuals(s, self._registry.policy_for(rec)),
            workers=s.workers,
            learning_tokens=tokens,
            learning_wall_ms=wall,
            stages=StagePlan() if s.staged else None,
            serving_arm=serving,
            serving_capability_hash=definition_hash(definition) if serving else "",
        )
        report = evaluate(plan)
        state = self._registry.complete_evaluation(report, self._actor)
        return RunnerResult(report, state)

    def observe(
        self, tenant_id: str, asset_id: str, version: int, mode: str, n: int
    ) -> tuple[int, int]:
        """Record up to `n` observations vs the baseline; returns (recorded, tokens spent)."""
        kit = self._kit
        rec = self._store.get_version(tenant_id, asset_id, version)
        if rec is None:
            raise LookupError(f"capability {asset_id}@{version} not found for tenant")
        asset = make_capability_arm(
            definition=rec.definition,
            tenant_id=tenant_id,
            decisions=kit.decisions,
            verifier=kit.verifier,
            clock=kit.clock,
        )
        base = make_agent_arm(
            llm=kit.llm, config=kit.config(), verifier=kit.verifier, clock=kit.clock
        )
        return _observe(
            self._registry, rec, mode, asset, base,
            kit.observation_tasks(
                _family_of_capability(rec),
                _observed(self._registry, tenant_id, asset_id, version),
                n,
            ),
        )  # fmt: skip


class MemoryRunner:
    """Validates and observes memory versions (the `ee-gov` path)."""

    def __init__(
        self,
        store: RegistryStore[Any],
        registry: GovernedRegistry[Any],
        kit: EvalKit,
        actor: str,
    ):
        self._store, self._registry, self._kit, self._actor = store, registry, kit, actor

    def _asset_arm(self, rec: VersionRecord[Any]) -> ArmRunner:
        kit = self._kit
        return make_memory_asset_arm(
            definition=rec.definition,
            llm=kit.llm,
            config=kit.config("M_MEMORY_ASSET"),
            verifier=kit.verifier,
            clock=kit.clock,
        )

    def evaluate(self, tenant_id: str, asset_id: str, version: int) -> RunnerResult:
        kit, s = self._kit, self._kit.settings
        rec = self._store.get_version(tenant_id, asset_id, version)
        if rec is None:
            raise LookupError(f"memory {asset_id}@{version} not found for tenant")
        if rec.state == CapabilityState.CANDIDATE:
            self._registry.start_validation(tenant_id, asset_id, version, self._actor)
        validation = kit.split(Split.VALIDATION)
        report = evaluate_memory(
            definition=rec.definition,
            policy=self._registry.policy_for(rec),
            clock=kit.clock,
            baseline=kit.baseline(),
            memory_arm=self._asset_arm(rec),
            source_tasks=kit.split(Split.DISCOVERY).tasks,
            heldout_tasks=validation.tasks,
            transfer_tasks=kit.split(Split.HIDDEN_TRANSFER).tasks,
            other_family_tasks=validation.tasks,
            datasets=kit.datasets(),
            verifier_version=kit.verifier.version,
            model_settings=kit.model.model_dump(mode="json"),
            seeds=list(s.seeds),
            counterfactual_policies=_counterfactuals(s, self._registry.policy_for(rec)),
            workers=s.workers,
            stages=StagePlan() if s.staged else None,
        )
        state = self._registry.complete_evaluation(report, self._actor)
        return RunnerResult(report, state)

    def observe(
        self, tenant_id: str, asset_id: str, version: int, mode: str, n: int
    ) -> tuple[int, int]:
        kit = self._kit
        rec = self._store.get_version(tenant_id, asset_id, version)
        if rec is None:
            raise LookupError(f"memory {asset_id}@{version} not found for tenant")
        base = make_baseline_arm(
            llm=kit.llm, config=kit.config(), verifier=kit.verifier, clock=kit.clock
        )
        return _observe(
            self._registry, rec, mode, self._asset_arm(rec), base,
            kit.observation_tasks(
                rec.definition.task_family,
                _observed(self._registry, tenant_id, asset_id, version),
                n,
            ),
        )  # fmt: skip


def _observe(
    registry: GovernedRegistry[Any],
    rec: VersionRecord[Any],
    mode: str,
    asset: ArmRunner,
    baseline: ArmRunner,
    tasks: list[BenchTask],
) -> tuple[int, int]:
    tokens = 0
    for task in tasks:
        a, b = asset(task), baseline(task)
        registry.record_observation(
            rec, mode, task.task.task_id, a.verified, b.verified, a.tokens, b.tokens
        )
        tokens += a.tokens + b.tokens
    return len(tasks), tokens
