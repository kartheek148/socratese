"""Request and response bodies. Requests forbid unknown fields and bound every size; none of them
can carry a tenant."""

from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from experience_engine.domain.automation import CycleEvent, CycleRecord, Plane
from experience_engine.domain.task import SuccessCriterion
from experience_engine.ports.api import RunView
from experience_engine.ports.automation import AssetView

MAX_FILES = 64
MAX_FILE_BYTES = 64 * 1024
MAX_BODY_BYTES = 1024 * 1024
Token = Annotated[str, StringConstraints(min_length=1, max_length=120)]


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid")


class TaskRequest(_In):
    objective: Annotated[str, StringConstraints(min_length=1, max_length=4000)]
    task_family: Token | None = None
    inputs: dict[str, object] = Field(default_factory=dict)
    allowed_tools: list[Token] = Field(default_factory=list, max_length=16)
    success_criteria: list[SuccessCriterion] = Field(min_length=1, max_length=32)
    risk_level: Literal["low", "medium", "high"] = "low"
    max_tokens: int = Field(default=60_000, gt=0, le=200_000)
    max_steps: int = Field(default=12, gt=0, le=50)
    max_tool_calls: int = Field(default=24, gt=0, le=100)
    deadline_ms: int = Field(default=300_000, gt=0, le=900_000)
    files: dict[str, str] = Field(default_factory=dict, max_length=MAX_FILES)

    @model_validator(mode="after")
    def _bounded_files(self) -> "TaskRequest":
        for path, content in self.files.items():
            if len(content.encode()) > MAX_FILE_BYTES:
                raise ValueError(f"file {path!r} exceeds {MAX_FILE_BYTES} bytes")
        return self


class CycleRequest(_In):
    plane: Plane
    force: bool = False  # LEARNING only: compile even below the new-experience threshold


class RollbackRequest(_In):
    reason: Annotated[str, StringConstraints(min_length=1, max_length=500)]


class RunResponse(BaseModel):
    run_id: str
    task_id: str
    status: str
    verified: bool
    termination: str | None
    policy_version: str
    capability_version: str | None
    tokens: int
    tool_calls: int
    wall_ms: int
    failure_reasons: list[str]
    started_at: datetime | None
    ended_at: datetime | None

    @staticmethod
    def of(v: RunView) -> "RunResponse":
        return RunResponse(
            run_id=v.run_id,
            task_id=v.task_id,
            status=v.status,
            verified=v.verified,
            termination=v.termination,
            policy_version=v.policy_version,
            capability_version=v.capability_version,
            tokens=v.tokens,
            tool_calls=v.tool_calls,
            wall_ms=v.wall_ms,
            failure_reasons=v.failure_reasons,
            started_at=v.started_at,
            ended_at=v.ended_at,
        )


class AssetResponse(BaseModel):
    kind: str
    asset_id: str
    version: int
    state: str
    family: str | None
    risk_class: str

    @staticmethod
    def of(a: AssetView) -> "AssetResponse":
        return AssetResponse(
            kind=a.ref.kind.value,
            asset_id=a.ref.asset_id,
            version=a.ref.version,
            state=a.state.value,
            family=a.family,
            risk_class=a.risk_class,
        )


class CycleResponse(BaseModel):
    cycle_id: str
    plane: str
    status: str
    trigger: str
    requested_by: str
    requested_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    summary: dict[str, object]
    error: str | None

    @staticmethod
    def of(c: CycleRecord) -> "CycleResponse":
        return CycleResponse(
            cycle_id=c.cycle_id,
            plane=c.plane.value,
            status=c.status.value,
            trigger=c.trigger.value,
            requested_by=c.requested_by,
            requested_at=c.requested_at,
            started_at=c.started_at,
            finished_at=c.finished_at,
            summary=c.summary,
            error=c.error,
        )


class EventResponse(BaseModel):
    seq: int
    stage: str
    outcome: str
    subject: str | None
    tokens: int
    wall_ms: int
    detail: dict[str, object]
    created_at: datetime

    @staticmethod
    def of(e: CycleEvent) -> "EventResponse":
        return EventResponse(
            seq=e.seq,
            stage=e.stage.value,
            outcome=e.outcome.value,
            subject=e.subject,
            tokens=e.tokens,
            wall_ms=e.wall_ms,
            detail=e.detail,
            created_at=e.created_at,
        )
