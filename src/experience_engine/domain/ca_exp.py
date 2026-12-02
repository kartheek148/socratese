"""`ca-exp/1`: the run record exchanged between Content Aviator runs and the Experience Engine.

One record per Aviator request. It carries identifiers, hashes, counts and the verdict, never
question text, answer text, document text or retrieved chunks (the final-test data and tenant
content stay in the private store). Content Aviator needs none of the engine's internals to
produce it: every field is observable from the chat request, the chat response and the usage row.
"""

import hashlib
import json
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field

CA_EXP_VERSION = "ca-exp/1"


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class Arm(StrEnum):
    A = "A"  # frozen Aviator, first draw
    A_PRIME = "A_PRIME"  # the same frozen Aviator, independent second draw (noise control)
    B = "B"  # frozen Aviator plus an APPROVED (or, in validation, candidate) experience
    N = "N"  # counterfactual for B: same mechanism class, no learned procedure


class UsageSource(StrEnum):
    USAGE_TABLE = "usage_table"  # read from Aviator's usage_transactions row, joined by `caller`
    MISSING = "missing"  # the row was not found: tokens are unknown, never imputed as zero


class CaRunRecord(_Frozen):
    version: str = CA_EXP_VERSION
    run_id: str
    question_id: str
    split: str
    family: str
    source: str  # squizy | synthetic
    arm: Arm
    repetition: int = Field(ge=0)
    config_hash: str = Field(pattern=r"^[0-9a-f]{64}$")  # frozen Aviator configuration + image id
    card_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    verifier_version: str
    status: str  # VERIFIED_SUCCESS | FAILURE | PARTIAL | UNKNOWN
    termination: str
    coverage: float | None = Field(default=None, ge=0, le=1)
    http_status: int
    latency_ms: int = Field(ge=0)
    tokens_in: int | None = Field(default=None, ge=0)
    tokens_out: int | None = Field(default=None, ge=0)
    llm_requests: int | None = Field(default=None, ge=0)
    usage_source: UsageSource
    cited_documents: list[str] = Field(default_factory=list)
    used_query_words: int | None = Field(default=None, ge=0)  # the planner's rewrite, length only
    used_query_sha256: str | None = None
    answer_sha256: str | None = None
    thread_id: str
    caller: str
    # CA-M2-EXP (absent on baseline records)
    candidate_id: str | None = None  # experience id under test (arms B and N)
    bundle_hash: str | None = None
    applied_experience_ids: list[str] = Field(default_factory=list)
    guidance_tokens: int | None = Field(default=None, ge=0)
    retry_of: str | None = None  # run id of the recorded first call a retry policy replays
    retried: bool = False
    first_call_tokens_in: int | None = Field(default=None, ge=0)

    @property
    def verified(self) -> bool | None:
        """True / False when the verifier reached a verdict; None for PARTIAL and UNKNOWN."""
        if self.status == "VERIFIED_SUCCESS":
            return True
        if self.status == "FAILURE":
            return False
        return None


def config_hash(config: dict[str, object]) -> str:
    blob = json.dumps(config, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(blob.encode()).hexdigest()


def run_id(question_id: str, arm: Arm, repetition: int, cfg_hash: str) -> str:
    """Stable id: a repeated run of the same (question, arm, repetition, config) is the same run."""
    return hashlib.sha256(
        f"{question_id}|{arm.value}|{repetition}|{cfg_hash}".encode()
    ).hexdigest()[:24]
