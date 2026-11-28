"""Ports of the HTTP layer (M6.6). The API depends only on these (plus the loop ports); the
adapters wrap the orchestrator and the SQL read side."""

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Protocol

from experience_engine.domain.task import TaskSpec


@dataclass(frozen=True)
class RunView:
    run_id: str
    task_id: str
    tenant_id: str
    status: str  # the verifier's outcome status, never the agent's own claim
    verified: bool
    termination: str | None
    policy_version: str
    capability_version: str | None
    tokens: int
    tool_calls: int
    wall_ms: int
    failure_reasons: list[str] = field(default_factory=list)
    started_at: datetime | None = None
    ended_at: datetime | None = None


class InvalidTask(Exception):
    """The task cannot be run as submitted (for example an unsafe environment file path)."""


class TaskExecutor(Protocol):
    """Runs one task through the production path (matched ACTIVE capability, else planning), in a
    fresh isolated session, independently verified. The tenant is the caller's, never the body's."""

    def execute(self, tenant_id: str, task: TaskSpec, files: Mapping[str, str]) -> RunView: ...


class RunQuery(Protocol):
    def get(self, tenant_id: str, run_id: str) -> RunView | None:
        """A run of this tenant, or None (another tenant's run looks like a missing one)."""
        ...


ReadinessProbe = Callable[[], bool]
