"""Procedural experiences for the Content Aviator experiment (CA-M2-EXP) and their bundle contract.

An experience is a *reviewed template reference* plus a deterministic applicability rule over
structural question features. It has no field that could carry a tool, a filter, a scope, a
permission, a document, an answer or free text: `extra="forbid"` plus the closed enums below are
the schema-level guarantee (tested). Experiences are untrusted candidates until the governed
registry approves them.
"""

import hashlib
import json
from enum import StrEnum
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from experience_engine.domain.time import UtcDatetime

BUNDLE_VERSION = "ca-exp-bundle/1"
FEATURES_VERSION = "rag-features/1"


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class QuestionFeatures(_Frozen):
    """Coarse structural facts about a question; never document text or retrieval results."""

    version: str = FEATURES_VERSION
    n_words: int = Field(ge=0)
    has_identifier: bool
    n_entities: int = Field(ge=0)
    has_compare_cue: bool
    has_aggregate_cue: bool
    is_yes_no: bool


class ExperienceKind(StrEnum):
    PREPEND_GUIDANCE = "PREPEND_GUIDANCE"  # fixed guidance text added before the question
    RETRY_ON_DECLINE = "RETRY_ON_DECLINE"  # one reformulated retry, only after a decline


class FeatureRule(_Frozen):
    feature: Literal[
        "has_identifier", "has_compare_cue", "has_aggregate_cue", "is_yes_no", "n_entities"
    ]
    op: Literal["is_true", "is_false", "at_least"]
    value: int = 0  # only read by `at_least`


class Mechanism(_Frozen):
    """What the miner measured on DISCOVERY data (counts and rates only)."""

    check: str
    applicable_tasks: int = Field(ge=0)
    applicable_success: float | None = Field(default=None, ge=0, le=1)
    rest_success: float | None = Field(default=None, ge=0, le=1)
    decline_share_of_failures: float | None = Field(default=None, ge=0, le=1)


class RagExperience(_Frozen):
    experience_id: Annotated[str, Field(pattern=r"^exp_rag_[a-z0-9_]{2,40}$")]
    version: int = Field(ge=1)
    tenant_id: str = Field(min_length=1)
    kind: ExperienceKind
    template_id: Annotated[str, Field(pattern=r"^[a-z_]+/\d+$")]
    applicability: list[FeatureRule]
    exclusions: list[FeatureRule] = Field(default_factory=list)
    mechanism: Mechanism
    source_run_ids: list[str] = Field(min_length=1)  # DISCOVERY run ids the miner used
    miner_version: str
    content_hash: str = Field(min_length=64, max_length=64)
    created_at: UtcDatetime

    def hash_body(self) -> str:
        body = self.model_dump(mode="json", exclude={"content_hash", "created_at"})
        return hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()


class ExperienceBundle(_Frozen):
    """What the adapter may apply: APPROVED experiences only, pinned by hash."""

    version: str = BUNDLE_VERSION
    tenant_id: str
    experiences: list[RagExperience]
    registry_state: dict[str, str]  # experience_id -> lifecycle state at export (must be APPROVED)
    bundle_hash: str = Field(min_length=64, max_length=64)

    @staticmethod
    def compute_hash(tenant_id: str, experiences: list[RagExperience]) -> str:
        blob = json.dumps(
            [tenant_id, sorted((e.experience_id, e.version, e.content_hash) for e in experiences)],
            sort_keys=True,
        )
        return hashlib.sha256(blob.encode()).hexdigest()
