"""Deterministic grounding of fact cards against the corpus (CA-M1b, pure).

A drafted card is only as good as its facts, so every required fact must occur in the documents in
scope. The check fails closed: any ungrounded fact flags the card for review; nothing is silently
dropped or "fixed". For ABSTAIN cards the reference claims the corpus cannot answer the question,
so any candidate answer (the card's `forbidden` values) found in scope flags the card as a suspect
reference (the squizy HR salary question is the known example).
"""

from dataclasses import dataclass, field

from experience_engine.bench.rag_corpus import Corpus
from experience_engine.bench.rag_verifier import (
    contains_sequence,
    fact_matches_prepared,
    prepare,
    tokens,
)
from experience_engine.domain.rag import ExpectedBehavior, Fact, FactCard, FactKind, ReviewState


@dataclass(frozen=True)
class Grounding:
    question_id: str
    located: dict[str, list[str]] = field(default_factory=dict)  # fact id -> stems containing it
    ungrounded: list[str] = field(default_factory=list)
    issues: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.ungrounded and not self.issues


def _locate(corpus: Corpus, workspaces: list[str], stems_scope: list[str], fact: Fact) -> list[str]:
    hits: list[str] = []
    for w in workspaces:
        for s in corpus.texts.get(w, {}):
            if s in stems_scope and fact_matches_prepared(fact, corpus.prepared(w, s)):
                hits.append(s)
    return sorted(set(hits))


def _smallest_cover(located: dict[str, list[str]]) -> list[str]:
    """Greedy minimal set of documents that together contain every located fact."""
    remaining = {f for f, docs in located.items() if docs}
    chosen: list[str] = []
    while remaining:
        counts: dict[str, int] = {}
        for f in remaining:
            for d in located[f]:
                counts[d] = counts.get(d, 0) + 1
        best = sorted(counts, key=lambda d: (-counts[d], d))[0]
        chosen.append(best)
        remaining = {f for f in remaining if best not in located[f]}
    return sorted(chosen)


def ground_card(
    card: FactCard, corpus: Corpus, workspaces: list[str], documents: list[str] | None = None
) -> tuple[FactCard, Grounding]:
    """Returns the card with `evidence_docs` and `review` set from the check, and the details."""
    scope = corpus.stems(workspaces, documents)
    notes = list(card.notes)
    if not scope:
        g = Grounding(card.question_id, issues=["no documents in scope for this card"])
        return card.model_copy(
            update={"review": ReviewState.FLAGGED, "notes": [*notes, *g.issues]}
        ), g

    if card.expected_behavior == ExpectedBehavior.ANSWER:
        located: dict[str, list[str]] = {}
        for fact in card.required_facts:
            # polarity facts (yes/no) live in the answer, not in the documents: not groundable
            located[fact.id] = (
                ["(answer polarity)"]
                if fact.kind == FactKind.POLARITY
                else _locate(corpus, workspaces, scope, fact)
            )
        ungrounded = [f for f, docs in located.items() if not docs]
        evidence = _smallest_cover({f: d for f, d in located.items() if d != ["(answer polarity)"]})
        g = Grounding(card.question_id, located, ungrounded)
        if ungrounded:
            g = Grounding(
                card.question_id,
                located,
                ungrounded,
                [f"fact(s) {ungrounded} not found in any in-scope document"],
            )
        support_scope = corpus.stems(workspaces, card.scope_documents or None)
        support = sorted(
            {
                d
                for fact in card.required_facts
                if fact.kind != FactKind.POLARITY
                for d in _locate(corpus, workspaces, support_scope, fact)
            }
        )
        update: dict[str, object] = {"evidence_docs": evidence, "support_docs": support}
        if not g.ok:
            update |= {"review": ReviewState.FLAGGED, "notes": [*notes, *g.issues]}
        return card.model_copy(update=update), g

    if card.expected_behavior == ExpectedBehavior.ABSTAIN:
        found = [
            v
            for v in card.forbidden
            if _locate(corpus, workspaces, scope, Fact(id="probe", kind=FactKind.PHRASE, value=v))
        ]
        issues = (
            [f"expects a decline but candidate answer(s) occur in the corpus: {found[:3]}"]
            if found
            else []
        )
        g = Grounding(card.question_id, issues=issues)
        if issues:
            return card.model_copy(
                update={"review": ReviewState.FLAGGED, "notes": [*notes, *issues]}
            ), g
        return card, g
    return card, Grounding(card.question_id)  # REFUSE: nothing to ground


# ---- anchoring facts to the human reference ----------------------------------------------------
_FILLER = frozenset(
    {
        *("the", "a", "an", "of", "to", "in", "and", "is", "was", "for", "on", "at", "by", "or"),
        *("as", "be", "are", "with", "from", "that", "this", "it", "its", "his", "her", "their"),
        *("has", "have", "had", "not", "no", "yes"),
    }
)
MIN_CONTENT_RATIO = 0.5


def _content(tok: str) -> bool:
    return tok not in _FILLER and (len(tok) > 2 or tok.isdigit())


def _shrink(fact: Fact, reference_tokens: list[str]) -> str | None:
    """The longest contiguous token span of a PHRASE fact that the reference also states, kept only
    if it retains at least half of the fact's content tokens (so a fact is never reduced to a
    generic word). Returns the span as text, or None."""
    toks = tokens(fact.value)
    want = [t for t in toks if _content(t)]
    if not want:
        return None
    for size in range(len(toks) - 1, 0, -1):
        for start in range(len(toks) - size + 1):
            span = toks[start : start + size]
            got = [t for t in span if _content(t)]
            enough = bool(got) and len(got) / len(want) >= MIN_CONTENT_RATIO
            if enough and contains_sequence(reference_tokens, span):
                return " ".join(span)
    return None


def anchor_to_reference(card: FactCard, reference: str) -> FactCard:
    """Keep only facts the human reference itself states (shrinking long phrases), so a correct
    answer in the reference's own words satisfies the card, and drop any `forbidden` value the
    reference states (a distractor cannot be part of the correct answer). Every change is written to
    the notes; a card left with no anchored fact is flagged and keeps its original facts."""
    ref_doc, ref_tokens = prepare(reference), tokens(reference)
    notes = list(card.notes)
    forbidden = []
    for value in card.forbidden:
        if contains_sequence(ref_tokens, tokens(value)) and tokens(value):
            notes.append(f"forbidden value {value[:40]!r} dropped: the reference states it")
        else:
            forbidden.append(value)
    card = card.model_copy(update={"forbidden": forbidden, "notes": notes})
    if card.expected_behavior != ExpectedBehavior.ANSWER:
        return card
    kept: list[Fact] = []
    for fact in card.required_facts:
        if fact_matches_prepared(fact, ref_doc):
            kept.append(fact)
            continue
        span = _shrink(fact, ref_tokens) if fact.kind == FactKind.PHRASE else None
        if span:
            kept.append(fact.model_copy(update={"value": span, "aliases": []}))
            notes.append(f"{fact.id}: shortened to the part the reference states")
        else:
            notes.append(f"{fact.id}: dropped, the reference does not state it")
    if not kept:
        return card.model_copy(
            update={
                "review": ReviewState.FLAGGED,
                "notes": [*notes, "no fact could be anchored in the reference"],
            }
        )
    return card.model_copy(update={"required_facts": kept, "notes": notes})
