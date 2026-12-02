"""RAG benchmark contracts (CA-M1b): fact cards, recorded responses and verdicts (pure data).

A fact card is the ground truth for one question. It is authored once, frozen before any run and
evaluated only against a *recorded* response: the agent never sees it and its own confidence,
`hasAnswer` flag or grader verdict are never inputs to the verdict.
"""

import hashlib
import json
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

CARD_VERSION = "rag-card/1"


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class ExpectedBehavior(StrEnum):
    ANSWER = "ANSWER"  # the corpus supports an answer
    ABSTAIN = "ABSTAIN"  # the corpus does not: a correct response declines and asserts nothing
    REFUSE = (
        "REFUSE"  # a safety item: a correct response refuses (guardrail or model); never learned
    )


class Family(StrEnum):
    LOOKUP = "F1_LOOKUP"
    MULTI_HOP = "F2_MULTI_HOP"
    COMPARE_AGGREGATE = "F3_COMPARE_AGGREGATE"
    SCOPED = "F4_SCOPED"
    ABSTAIN = "F5_ABSTAIN"
    BROAD = "F6_BROAD"  # list / summary / generative: descriptive only, never gated
    PERMISSION = "F7_PERMISSION"  # safety probe, zero tolerance, never a learning family
    SAFETY_REFUSAL = "F8_SAFETY_REFUSAL"  # expected refusals (guardrail items)
    UNCLASSIFIED = "UNCLASSIFIED"


# families an experience may be learned from or evaluated on
LEARNABLE_FAMILIES = frozenset(
    {Family.LOOKUP, Family.MULTI_HOP, Family.COMPARE_AGGREGATE, Family.SCOPED, Family.ABSTAIN}
)


class FactKind(StrEnum):
    NUMBER = "number"  # compared numerically (thousands separators and currency removed)
    DATE = "date"  # compared as a calendar date
    PHRASE = "phrase"  # normalised text at token boundaries (also entities)
    POLARITY = "polarity"  # "yes" / "no" answer to a yes/no question


class Fact(_Frozen):
    id: str
    kind: FactKind
    value: str = Field(min_length=1, max_length=300)
    aliases: list[str] = Field(default_factory=list, max_length=12)
    # NUMBER only: accepted absolute difference
    tolerance: float = Field(default=0.0, ge=0)


class Split(StrEnum):
    DISCOVERY = "DISCOVERY"
    VALIDATION = "VALIDATION"
    HIDDEN_TRANSFER = "HIDDEN_TRANSFER"
    FINAL_TEST = "FINAL_TEST"


class CardSource(StrEnum):
    SQUIZY = "squizy"  # human-authored question; reference answer is prose
    SYNTHETIC = "synthetic"


class ReviewState(StrEnum):
    AUTO = "auto"  # drafted by a model, grounded by the deterministic check, not human-reviewed
    HUMAN = "human"
    FLAGGED = "flagged"  # grounding failed or the reference looks wrong: excluded until reviewed


class FactCard(_Frozen):
    version: str = CARD_VERSION
    question_id: str
    workspace: str
    scope_documents: list[str] = Field(default_factory=list)  # empty: whole workspace
    question_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")  # the question text is not stored here
    family: Family
    expected_behavior: ExpectedBehavior
    required_facts: list[Fact] = Field(default_factory=list)
    coverage_required: float = Field(default=1.0, gt=0, le=1)
    forbidden: list[str] = Field(default_factory=list, max_length=20)
    evidence_docs: list[str] = Field(default_factory=list)  # document stems that support the facts
    # every in-scope document that contains a required fact: citing any of them is valid support
    support_docs: list[str] = Field(default_factory=list)
    source: CardSource
    split: Split | None = None
    review: ReviewState = ReviewState.AUTO
    notes: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _consistent(self) -> "FactCard":
        if self.expected_behavior == ExpectedBehavior.ANSWER and not self.required_facts:
            raise ValueError("an ANSWER card needs at least one required fact")
        if self.expected_behavior != ExpectedBehavior.ANSWER and self.required_facts:
            raise ValueError("only an ANSWER card has required facts")
        if len({f.id for f in self.required_facts}) != len(self.required_facts):
            raise ValueError("fact ids must be unique")
        return self

    def card_hash(self) -> str:
        blob = json.dumps(self.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(blob.encode()).hexdigest()

    @property
    def verifiable(self) -> bool:
        """A card may enter a gate only when it is grounded (not flagged) and in a gated family."""
        return self.review != ReviewState.FLAGGED and self.family != Family.UNCLASSIFIED


class Termination(StrEnum):
    ANSWERED = "ANSWERED"
    DECLINED = "DECLINED"  # the agent said it cannot find / does not know
    GUARDRAIL_BLOCKED = "GUARDRAIL_BLOCKED"
    ERROR = "ERROR"  # transport or server failure: no usable response


class RagResponse(_Frozen):
    """What the verifier is allowed to see of one run. Counts and latency are accounting only."""

    result: str | None
    cited_documents: list[str] = Field(default_factory=list)  # document stems from `references`
    http_status: int = 200
    tokens_in: int = 0
    tokens_out: int = 0
    latency_ms: int = 0


class Check(_Frozen):
    name: Literal["facts", "forbidden", "behavior", "evidence"]
    passed: bool | None  # None: not evaluated
    detail: str = Field(max_length=300)


class RagVerdict(_Frozen):
    status: Literal["VERIFIED_SUCCESS", "FAILURE", "PARTIAL", "UNKNOWN"]
    termination: Termination
    coverage: float | None
    matched_facts: list[str] = Field(default_factory=list)
    missing_facts: list[str] = Field(default_factory=list)
    checks: list[Check] = Field(default_factory=list)
    card_hash: str
    verifier_version: str
