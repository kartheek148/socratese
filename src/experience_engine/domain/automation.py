"""Automated learning loop: contracts and policy (pure data).

The loop turns the manual lifecycle (process jobs -> compile -> validate -> shadow -> canary ->
activate) into background *cycles*. Two planes, never merged:

* LEARNING   - holds no evaluator access: ingests completed runs, compiles capability and memory
               CANDIDATES. It cannot read validation/hidden data or touch the registry.
* EVALUATOR  - holds evaluator access: validates candidates with the unchanged evaluation engine
               and promotion policy, runs shadow/canary observations, activates or rolls back.

Every cycle and every action is journaled (append-only events) with correlation ids, tokens and
wall time, so the automation is auditable and its cost is part of the lifecycle cost.
"""

import hashlib
import json
from datetime import datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

LOOP_VERSION = "loop/1"


class _F(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class Plane(StrEnum):
    LEARNING = "LEARNING"
    EVALUATOR = "EVALUATOR"


class CycleStatus(StrEnum):
    REQUESTED = "REQUESTED"
    RUNNING = "RUNNING"
    SUCCEEDED = "SUCCEEDED"
    PARTIAL = "PARTIAL"  # finished, but at least one action failed
    FAILED = "FAILED"  # the cycle itself could not run


TERMINAL = frozenset({CycleStatus.SUCCEEDED, CycleStatus.PARTIAL, CycleStatus.FAILED})


class Trigger(StrEnum):
    SCHEDULE = "SCHEDULE"
    API = "API"
    MANUAL = "MANUAL"


class Stage(StrEnum):
    INGEST = "INGEST"
    COMPILE = "COMPILE"
    BUILD_MEMORY = "BUILD_MEMORY"
    VALIDATE = "VALIDATE"
    SHADOW = "SHADOW"
    CANARY = "CANARY"
    ACTIVATE = "ACTIVATE"
    ROLLBACK = "ROLLBACK"


class Outcome(StrEnum):
    OK = "OK"
    SKIPPED = "SKIPPED"  # nothing to do, or a budget/threshold said not now
    BLOCKED = "BLOCKED"  # a promotion gate or retry limit says no (needs more evidence or a human)
    FAILED = "FAILED"  # the action raised; retried in a later cycle up to the attempt limit


class AssetKind(StrEnum):
    CAPABILITY = "CAPABILITY"
    MEMORY = "MEMORY"


class AssetRef(_F):
    kind: AssetKind
    asset_id: str
    version: int = Field(ge=1)

    def key(self) -> str:
        return f"{self.kind.value}:{self.asset_id}@{self.version}"


class CycleRecord(_F):
    cycle_id: str
    tenant_id: str
    plane: Plane
    status: CycleStatus
    trigger: Trigger
    requested_by: str
    requested_at: datetime
    started_at: datetime | None = None
    finished_at: datetime | None = None
    policy_hash: str = ""
    options: dict[str, Any] = Field(default_factory=dict)  # e.g. {"force": true}
    summary: dict[str, Any] = Field(default_factory=dict)
    error: str | None = None


class CycleEvent(_F):
    """One audited action of one cycle. Append-only."""

    cycle_id: str
    tenant_id: str
    seq: int = Field(ge=1)
    stage: Stage
    outcome: Outcome
    subject: str | None = None  # `AssetRef.key()` or a pipeline name
    tokens: int = Field(default=0, ge=0)
    wall_ms: int = Field(default=0, ge=0)
    detail: dict[str, Any] = Field(default_factory=dict)
    correlation_id: str
    created_at: datetime


# ---- loop policy -------------------------------------------------------------------------------
# When to compile, how much to spend, how often to retry. Frozen and hashed so a cycle records
# exactly which configuration it ran under. It never overrides a promotion gate: the promotion
# policy (`default-low`, ...) alone decides APPROVED/REJECTED and shadow/canary advancement; the
# loop only decides *when to ask* and bounds the cost of asking.
class LoopPolicy(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    # ---- learning plane ----
    min_new_cases_to_compile: int = Field(default=8, ge=1)  # new eligible cases since last compile
    job_batch: int = Field(default=50, ge=1)
    max_job_batches: int = Field(default=20, ge=1)
    build_memory: bool = True
    # ---- evaluator plane ----
    max_evaluations_per_cycle: int = Field(default=6, ge=1)
    max_tokens_per_cycle: int | None = Field(default=None, ge=1)  # stops *starting* new work
    max_cycle_seconds: float | None = Field(default=None, gt=0)
    max_attempts_per_stage: int = Field(default=3, ge=1)  # failed attempts before "needs attention"
    observation_batch: int = Field(default=10, ge=1)  # observations recorded per asset and cycle
    auto_shadow: bool = True  # APPROVED -> SHADOW
    auto_activate: bool = True  # CANARY -> ACTIVE once the (unchanged) canary gate passes
    rollback_on_blocked_gate: bool = True  # a gate that fails with all its evidence in rolls back

    def config(self) -> dict[str, object]:
        return {"version": LOOP_VERSION, **self.model_dump(mode="json")}

    def policy_hash(self) -> str:
        blob = json.dumps(self.config(), sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(blob.encode()).hexdigest()
