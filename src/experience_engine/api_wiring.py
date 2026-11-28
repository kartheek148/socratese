"""Composition root of the HTTP layer (adapters are allowed here): the production execution path
and the SQL read side, behind the API's ports."""

from collections.abc import Callable, Mapping

import sqlalchemy as sa
from sqlalchemy import Engine

from experience_engine.adapters.clock import SystemClock
from experience_engine.adapters.db.catalog import SqlExecutableCatalog
from experience_engine.adapters.db.loop_store import SqlCycleJournal
from experience_engine.adapters.db.reader import SqlRunReader
from experience_engine.adapters.db.run_lifecycle import SqlRunLifecycle
from experience_engine.api.app import ApiServices
from experience_engine.bench.environment import EnvironmentSpec
from experience_engine.bench.fs_environment import EnvironmentSetupError, FsEnvironment
from experience_engine.bench.verifier import SimulationVerifier
from experience_engine.domain.benchmark import AgentConfig, ModelSettings
from experience_engine.domain.outcome import OutcomeStatus
from experience_engine.domain.redaction import Redactor
from experience_engine.domain.task import TaskSpec
from experience_engine.execution.capability_runtime import CapabilityRuntime
from experience_engine.execution.controller import RuleCapabilityPolicy
from experience_engine.execution.matcher import CapabilityMatcher
from experience_engine.execution.orchestrator import TaskOrchestrator
from experience_engine.execution.protocol import PROMPT_VERSION
from experience_engine.loop_wiring import Registries, RegistryGovernor, SqlCatalog
from experience_engine.ports.api import InvalidTask, RunView
from experience_engine.ports.artifacts import ArtifactStore
from experience_engine.ports.decisions import DecisionProvider
from experience_engine.ports.llm import LLMClient

API_RUN_TAGS = {"source": "api"}


class SqlTaskExecutor:
    """Runs a submitted task through the production path in a fresh real sandbox: a matched ACTIVE
    capability when the controller allows it, general planning otherwise; verified independently."""

    def __init__(
        self,
        *,
        engine: Engine,
        artifacts: ArtifactStore,
        llm: LLMClient,
        decisions_for: Callable[[LLMClient], DecisionProvider],
        model: ModelSettings,
    ):
        catalog = SqlExecutableCatalog(engine)
        runtime = CapabilityRuntime(
            catalog=catalog, matcher=CapabilityMatcher(catalog), decisions_for=decisions_for
        )
        self._llm = llm
        self._orchestrator = TaskOrchestrator(
            controller=RuleCapabilityPolicy(),
            verifier=SimulationVerifier(),
            clock=SystemClock(),
            config=AgentConfig(config_id="C_CAPABILITIES", prompt_version=PROMPT_VERSION,
                               model=model),
            lifecycle=SqlRunLifecycle(engine),
            artifacts=artifacts,
            redactor=Redactor(known_secrets=[]),
            capabilities=runtime,
        )  # fmt: skip

    def execute(self, tenant_id: str, task: TaskSpec, files: Mapping[str, str]) -> RunView:
        if task.tenant_id != tenant_id:
            raise InvalidTask("task tenant does not match the caller")
        try:
            session = FsEnvironment(EnvironmentSpec(files=dict(files)), task.allowed_tools)
        except EnvironmentSetupError as exc:
            raise InvalidTask(str(exc)) from exc
        try:
            result = self._orchestrator.execute(task, session, self._llm, run_tags=API_RUN_TAGS)
        finally:
            session.close()
        o = result.outcome
        return RunView(
            run_id=result.run_id,
            task_id=task.task_id,
            tenant_id=tenant_id,
            status=o.status.value,
            verified=o.status is OutcomeStatus.VERIFIED_SUCCESS,
            termination=result.runtime.termination,
            policy_version=o.policy_version,
            capability_version=o.capability_version,
            tokens=o.tokens_used,
            tool_calls=o.tool_calls,
            wall_ms=o.execution_time_ms,
            failure_reasons=list(o.failure_reasons),
            started_at=result.started_at,
            ended_at=result.ended_at,
        )


class SqlRunQuery:
    """Tenant-scoped read of a stored run (a foreign tenant's run looks non-existent)."""

    def __init__(self, engine: Engine):
        self._reader = SqlRunReader(engine)

    def get(self, tenant_id: str, run_id: str) -> RunView | None:
        rec = self._reader.reconstruct(tenant_id, run_id)
        if rec is None:
            return None
        o = rec.outcome
        return RunView(
            run_id=rec.run.run_id,
            task_id=rec.run.task_id,
            tenant_id=rec.run.tenant_id,
            status=o.status.value if o else rec.run.status.value,
            verified=bool(o and o.status is OutcomeStatus.VERIFIED_SUCCESS),
            termination=None,
            policy_version=rec.run.policy_version,
            capability_version=o.capability_version if o else None,
            tokens=o.tokens_used if o else 0,
            tool_calls=o.tool_calls if o else 0,
            wall_ms=o.execution_time_ms if o else 0,
            failure_reasons=list(o.failure_reasons) if o else [],
            started_at=rec.run.started_at,
            ended_at=rec.run.ended_at,
        )


def database_probe(engine: Engine) -> Callable[[], bool]:
    def ready() -> bool:
        with engine.connect() as conn:
            return bool(conn.execute(sa.text("SELECT 1")).scalar_one() == 1)

    return ready


def build_services(
    *,
    engine: Engine,
    artifacts: ArtifactStore,
    executor: SqlTaskExecutor,
    regs: Registries,
    lease_seconds: int = 900,
) -> ApiServices:
    return ApiServices(
        executor=executor,
        runs=SqlRunQuery(engine),
        catalog=SqlCatalog(regs, engine),
        governor=RegistryGovernor(regs),
        cycles=SqlCycleJournal(engine, lease_seconds),
        clock=SystemClock(),
        ready=database_probe(engine),
    )
