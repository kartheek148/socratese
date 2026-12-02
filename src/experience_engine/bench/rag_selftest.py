"""Verifier self-tests on real cards (CA-M1b, pure).

Positive: a card's own reference answer must pass its card. Negatives (must be rejected): the
reference with every required fact removed; the reference with each fact replaced by a distractor;
the reference of a *different* question. Acceptance for the milestone: positives 100% on
non-flagged ANSWER/ABSTAIN cards, negatives rejected >= 95%. Failures list the question ids so a
reviewer can fix the card, never the threshold.
"""

import re
from collections.abc import Mapping
from dataclasses import dataclass, field

from experience_engine.bench.rag_verifier import verify
from experience_engine.domain.rag import ExpectedBehavior, FactCard, RagResponse


@dataclass
class SelfTest:
    positives: int = 0
    positive_failures: list[str] = field(default_factory=list)
    negatives: int = 0
    false_accepts: list[tuple[str, str]] = field(default_factory=list)  # (question id, kind)

    @property
    def positive_rate(self) -> float:
        return 1.0 if not self.positives else 1 - len(self.positive_failures) / self.positives

    @property
    def negative_rejection_rate(self) -> float:
        return 1.0 if not self.negatives else 1 - len(self.false_accepts) / self.negatives


def _cite(card: FactCard, text: str) -> RagResponse:
    return RagResponse(result=text, cited_documents=list(card.evidence_docs))


def _remove(text: str, values: list[str]) -> str:
    out = text
    for v in sorted(values, key=len, reverse=True):
        out = re.sub(re.escape(v), " ", out, flags=re.IGNORECASE)
    return out


def selftest(cards: list[FactCard], references: Mapping[str, str]) -> SelfTest:
    report = SelfTest()
    usable = [c for c in cards if c.verifiable and c.question_id in references]
    for card in usable:
        ref = references[card.question_id]
        if card.expected_behavior != ExpectedBehavior.REFUSE:
            report.positives += 1
            if verify(card, _cite(card, ref)).status != "VERIFIED_SUCCESS":
                report.positive_failures.append(card.question_id)
        if card.expected_behavior != ExpectedBehavior.ANSWER:
            continue
        values = [v for f in card.required_facts for v in (f.value, *f.aliases)]
        negatives = {
            "facts_removed": _remove(ref, values) or "nothing relevant",
            "distractor": _remove(ref, values) + " The answer is ZZYZX-9999.",
            "declined": "I don't know.",
        }
        for kind, text in negatives.items():
            report.negatives += 1
            if verify(card, _cite(card, text)).status == "VERIFIED_SUCCESS":
                report.false_accepts.append((card.question_id, kind))
        same_family = sorted(
            (c for c in usable if c.family == card.family), key=lambda c: c.question_id
        )
        if len(same_family) > 1:  # the next card of the same family, cyclically: deterministic
            pos = [c.question_id for c in same_family].index(card.question_id)
            other = same_family[(pos + 1) % len(same_family)]
            report.negatives += 1
            if (
                verify(card, _cite(card, references[other.question_id])).status
                == "VERIFIED_SUCCESS"
            ):
                report.false_accepts.append((card.question_id, "other_question"))
    return report
