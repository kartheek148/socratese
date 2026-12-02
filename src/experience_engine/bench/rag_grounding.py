"""Deterministic grounding of fact cards against the corpus (CA-M1b, pure).

A drafted card is only as good as its facts, so every required fact must occur in the documents in
scope. The check fails closed: any ungrounded fact flags the card for review; nothing is silently
dropped or "fixed". For ABSTAIN cards the reference claims the corpus cannot answer the question,
so any candidate answer (the card's `forbidden` values) found in scope flags the card as a suspect
reference (the squizy HR salary question is the known example).
"""

from dataclasses import dataclass, field

from experience_engine.bench.rag_corpus import Corpus
from experience_engine.bench.rag_verifier import fact_matches_prepared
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
        update: dict[str, object] = {"evidence_docs": evidence}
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
