from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor

from experience_engine import RUNTIME_VERSION
from experience_engine.bench.dataset import BenchTask
from experience_engine.bench.session import current_environment_version, new_session
from experience_engine.domain.benchmark import AgentConfig, BenchmarkRunRecord, DatasetVersion
from experience_engine.domain.redaction import Redactor
from experience_engine.execution.capability_runtime import CapabilityRuntime
from experience_engine.execution.controller import Controller
from experience_engine.execution.orchestrator import TaskOrchestrator
from experience_engine.ports.artifacts import ArtifactStore
from experience_engine.ports.clock import Clock
from experience_engine.ports.llm import LLMClient
from experience_engine.ports.persistence import RunLifecycle
from experience_engine.ports.store import ResultStore
from experience_engine.ports.verifier import OutcomeVerifier

LLMFactory = Callable[[BenchTask, int], LLMClient]


def run_benchmark(
    tasks: Sequence[BenchTask],
    *,
    dataset: DatasetVersion,
    seed: int,
    config: AgentConfig,
    llm_factory: LLMFactory,
    controller: Controller,
    verifier: OutcomeVerifier,
    clock: Clock,
    store: ResultStore,
    lifecycle: RunLifecycle | None = None,
    artifacts: ArtifactStore | None = None,
    redactor: Redactor | None = None,
    capabilities: CapabilityRuntime | None = None,
    shadow: Controller | None = None,
    workers: int = 1,
) -> list[BenchmarkRunRecord]:
    """Run each task in a fresh session (new environment, new LLM client, no carried state).

    This is the no-learning baseline path: nothing is read from or written to any memory.
    Optional lifecycle/artifacts additionally persist traces, outcomes and outbox events (M2);
    they never influence execution. With `capabilities` the controller may serve a task from a
    matched capability (M5); without it this is exactly the baseline path.

    `workers > 1` runs independent tasks concurrently (each still in its own fresh session); the
    returned and saved records keep the order of `tasks`. The default (1) is the original serial
    path.
    """
    orchestrator = TaskOrchestrator(
        controller=controller,
        verifier=verifier,
        clock=clock,
        config=config,
        lifecycle=lifecycle,
        artifacts=artifacts,
        redactor=redactor,
        capabilities=capabilities,
        shadow=shadow,
    )

    def run_one(bench_task: BenchTask) -> BenchmarkRunRecord:
        task = bench_task.task
        session = new_session(bench_task.environment, task.allowed_tools)
        result = orchestrator.execute(
            task,
            session,
            llm_factory(bench_task, seed),
            run_tags={
                "dataset_name": dataset.name,
                "dataset_version": dataset.version,
                "dataset_split": dataset.split.value,
                "dataset_content_hash": dataset.content_hash,
                "variant": bench_task.variant,
                "seed": str(seed),
            },
        )
        return BenchmarkRunRecord(
            tenant_id=task.tenant_id,
            run_id=result.run_id,
            correlation_id=result.run_id,
            dataset=dataset,
            seed=seed,
            config=config,
            runtime_version=RUNTIME_VERSION,
            verifier_version=verifier.version,
            environment_version=current_environment_version(),
            tags={
                "family": bench_task.family,
                "variant": bench_task.variant,
                "task_id": task.task_id,
                **(
                    {"capability_fallback": result.runtime.fallback_reason[:200]}
                    if result.runtime.fallback_reason
                    else {}
                ),
                **(
                    {"capability_catalog": "experimental"}
                    if capabilities is not None and capabilities.experimental
                    else {}
                ),
            },
            decision=result.decision,
            outcome=result.outcome,
            termination=result.runtime.termination,
            agent_claimed_done=result.runtime.agent_claimed_done,
            steps=result.runtime.steps,
            started_at=result.started_at,
            ended_at=result.ended_at,
        )

    records: list[BenchmarkRunRecord] = []
    if workers <= 1:
        for bench_task in tasks:
            record = run_one(bench_task)
            store.save_run(record)
            records.append(record)
        return records
    with ThreadPoolExecutor(workers) as pool:
        for record in pool.map(run_one, tasks):  # yields in task order as results complete
            store.save_run(record)
            records.append(record)
    return records
