"""Structural features of a question (CA-M2-EXP, pure and deterministic).

Experience applicability is decided from these features only: no model call, no document text, no
retrieval result. A feature is a coarse boolean or count, so applicability rules stay auditable and
cannot encode the answer to a question.
"""

import re

from experience_engine.domain.ca_experience import FEATURES_VERSION, QuestionFeatures

_IDENTIFIER = re.compile(r"\b(?:[A-Z]{1,5}-?\d[A-Z0-9-]{1,}|\d{4,})\b")
_ENTITY = re.compile(r"\b(?:[A-Z][\w&.'-]*)(?:\s+(?:[A-Z][\w&.'-]*|of|and|&))*")
_COMPARE = re.compile(
    r"\b(compare|difference|differ|earlier|earliest|later|latest|longer|shorter|higher|lower|"
    r"greater|more than|less than|which of|both|versus|vs\.?)\b|\bwhich\b[^?]{0,120}\bor\b",
    re.IGNORECASE,
)
_AGGREGATE = re.compile(
    r"\b(total|sum|combined|how many|average|number of|all of|each)\b", re.IGNORECASE
)
_YES_NO = re.compile(
    r"^\s*(is|are|was|were|does|do|did|can|could|has|have|had|will)\b", re.IGNORECASE
)
_STOP_ENTITIES = frozenset(
    {"what", "which", "who", "whom", "when", "where", "how", "why", "is", "are", "was", "were",
     "does", "do", "did", "the", "a", "an", "in", "on", "at", "for", "to", "of", "and", "or",
     "according", "based", "can", "could", "list", "provide", "give", "tell", "describe"}
)  # fmt: skip


def _entities(text: str) -> list[str]:
    out = []
    for m in _ENTITY.finditer(text):
        words = [w for w in m.group(0).split() if w.lower() not in _STOP_ENTITIES]
        if words and not (len(words) == 1 and m.start() == 0):
            out.append(" ".join(words))
    return out


def features_of(question: str) -> QuestionFeatures:
    return QuestionFeatures(
        version=FEATURES_VERSION,
        n_words=len(question.split()),
        has_identifier=bool(_IDENTIFIER.search(question)),
        n_entities=len(set(_entities(question))),
        has_compare_cue=bool(_COMPARE.search(question)),
        has_aggregate_cue=bool(_AGGREGATE.search(question)),
        is_yes_no=bool(_YES_NO.match(question)),
    )


def keyword_query(question: str) -> str:
    """The question reduced to its content-bearing tokens (entities, identifiers, numbers and
    nouns), used to reformulate a retrieval that found nothing. Deterministic; at most 12 tokens."""
    words = re.findall(r"[A-Za-z0-9][\w.'&-]*", question)
    drop = _STOP_ENTITIES | {
        "has", "had", "have", "that", "this", "these", "those", "with", "by", "from", "as",
        "their", "its", "it", "be", "been", "being", "there", "any", "some", "please",
        "specific", "particular", "respective", "following",
    }  # fmt: skip
    kept = [w for w in words if w.lower() not in drop]
    uniq: list[str] = []
    for w in kept:
        if w.lower() not in {u.lower() for u in uniq}:
            uniq.append(w)
    return " ".join(uniq[:12])
