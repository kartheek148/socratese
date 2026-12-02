"""LLM drafting of fact cards (CA-M1b adapter).

The model proposes atomic, verbatim facts from the reference answer and document excerpts; it never
decides a verdict. Every draft is then checked by the deterministic grounding step, which fails
closed. A disagreement between the model and the heuristic behaviour flags the card for review.
Prompt and parser are versioned: a changed prompt is a new drafter version.
"""

import json
import math
import re
from collections import Counter
from dataclasses import dataclass
from typing import Any

from experience_engine.bench.rag_corpus import Corpus
from experience_engine.bench.rag_inventory import QuestionItem
from experience_engine.bench.rag_verifier import tokens
from experience_engine.domain.benchmark import ModelSettings
from experience_engine.domain.rag import (
    CardSource,
    ExpectedBehavior,
    Fact,
    FactCard,
    FactKind,
    Family,
    ReviewState,
)
from experience_engine.ports.llm import ChatMessage, LLMClient, LLMRequest

DRAFTER_VERSION = "rag-card-drafter/4"
MAX_FACTS = 8
MAX_DOCS = 3
CHUNK_CHARS = 1400
CHUNKS_PER_DOC = 4

SYSTEM = """You prepare ground truth for testing a document question-answering assistant.
You are given a QUESTION, a REFERENCE answer written by a person, and EXCERPTS from the documents.
Return ONLY a JSON object:
{"answerable_from_documents": true|false,
 "required_facts": [{"kind": "number"|"date"|"phrase"|"polarity", "value": "...",
                     "aliases": ["..."]}],
 "forbidden": ["..."],
 "notes": "..."}
Rules:
- required_facts are the at most 6 ESSENTIAL facts a correct answer must contain, as the SHORTEST
  distinguishing strings (1 to 4 words: a name, number, date or key term, never a label or a
  sentence) copied VERBATIM from the excerpts AND stated in the REFERENCE. One fact per list
  element. Do not include facts the question does not ask for.
- kind "number" for amounts and counts (digits only, no currency symbol or unit), "date" for dates,
  "polarity" with value "yes" or "no" for yes/no questions, otherwise "phrase".
- aliases: other spellings that appear in the excerpts.
- forbidden: plausible WRONG answers that appear in the excerpts (distractor values), or, when
  the REFERENCE says the answer is unknown, any value in the excerpts that WOULD answer it.
- answerable_from_documents is false only when the excerpts contain no answer to the QUESTION.
- If answerable_from_documents is false, required_facts must be empty."""


@dataclass(frozen=True)
class Draft:
    card: FactCard
    prompt_tokens: int
    completion_tokens: int
    raw: str


def _chunks(text: str) -> list[str]:
    return [text[i : i + CHUNK_CHARS] for i in range(0, max(1, len(text)), CHUNK_CHARS)]


_STOP = frozenset(
    [
        "the",
        "a",
        "an",
        "of",
        "to",
        "in",
        "and",
        "is",
        "was",
        "for",
        "on",
        "what",
        "which",
        "that",
        "it",
        "as",
        "by",
        "with",
        "from",
        "at",
        "be",
        "this",
        "were",
        "are",
        "his",
        "he",
        "she",
        "they",
        "their",
        "about",
        "how",
        "why",
        "when",
        "where",
        "who",
        "whom",
        "does",
        "did",
        "do",
        "has",
        "have",
        "had",
    ]
)
K1, B = 1.5, 0.75


def select_excerpts(item: QuestionItem, corpus: Corpus, scope: list[str]) -> list[tuple[str, str]]:
    """Top documents by BM25 against the question and reference, then the best chunks of each."""
    query = {
        t for t in tokens(item.question + " " + item.reference) if t not in _STOP and len(t) > 1
    }
    keys = [(w, s) for w in item.workspaces for s in corpus.texts.get(w, {}) if s in scope]
    counts = {k: corpus.term_counts(*k) for k in keys}
    n = max(1, len(keys))
    df = Counter(t for c in counts.values() for t in query if t in c)
    avg = sum(sum(c.values()) for c in counts.values()) / n or 1.0

    def bm25(key: tuple[str, str]) -> float:
        c, length = counts[key], sum(counts[key].values()) or 1
        score = 0.0
        for t in query:
            f = c.get(t, 0)
            if f:
                idf = math.log(1 + (n - df[t] + 0.5) / (df[t] + 0.5))
                score += idf * f * (K1 + 1) / (f + K1 * (1 - B + B * length / avg))
        return score

    def chunk_score(text: str) -> float:
        toks = set(tokens(text))
        return sum(1.0 / (1 + df[t]) for t in query if t in toks)

    ranked = sorted(keys, key=lambda k: (-bm25(k), k))[:MAX_DOCS]
    out: list[tuple[str, str]] = []
    for w, s in ranked:
        best = sorted(_chunks(corpus.texts[w][s]), key=lambda c: -chunk_score(c))[:CHUNKS_PER_DOC]
        out.append((s, "\n...\n".join(best)))
    return out


def build_prompt(item: QuestionItem, excerpts: list[tuple[str, str]]) -> str:
    docs = "\n\n".join(f"[DOCUMENT {s}]\n{t}" for s, t in excerpts)
    return f"QUESTION: {item.question}\n\nREFERENCE: {item.reference}\n\nEXCERPTS:\n{docs}"


def _as_list(value: object) -> list[Any]:
    return list(value) if isinstance(value, list) else []


def parse_response(text: str) -> dict[str, object]:
    t = re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip())
    start, end = t.find("{"), t.rfind("}")
    if start < 0 or end < start:
        raise ValueError("no JSON object in the model reply")
    data = json.loads(t[start : end + 1])
    if not isinstance(data, dict):
        raise ValueError("the model reply is not a JSON object")
    return data


def build_card(item: QuestionItem, data: dict[str, object]) -> FactCard:
    notes: list[str] = []
    answerable = bool(data.get("answerable_from_documents", True))
    behavior = item.expected_behavior
    review = ReviewState.AUTO
    facts: list[Fact] = []
    for i, raw in enumerate(_as_list(data.get("required_facts")), start=1):
        try:
            facts.append(
                Fact(
                    id=f"f{i}",
                    kind=FactKind(str(raw.get("kind", "phrase"))),
                    value=str(raw["value"]).strip(),
                    aliases=[str(a) for a in _as_list(raw.get("aliases")) if str(a).strip()][:12],
                )
            )
        except (KeyError, ValueError):
            notes.append(f"dropped a malformed fact from the draft: {str(raw)[:80]}")
            review = ReviewState.FLAGGED
    family = item.family
    if behavior == ExpectedBehavior.ANSWER and len(facts) > MAX_FACTS:
        # a list-style answer: kept for description, never gated, and said so on the card
        notes.append(f"{len(facts)} facts proposed (> {MAX_FACTS}): treated as a broad question")
        facts, family = facts[:MAX_FACTS], Family.BROAD
        review = ReviewState.FLAGGED
    if behavior == ExpectedBehavior.ANSWER and (not answerable or not facts):
        review = ReviewState.FLAGGED
        notes.append("the model found no answer in the excerpts, or proposed no facts")
        behavior, facts = ExpectedBehavior.ABSTAIN, []
    elif behavior == ExpectedBehavior.ABSTAIN and answerable and facts:
        review = ReviewState.FLAGGED
        notes.append("reference says unknown but the model found an answer in the excerpts")
        facts = []
    elif behavior == ExpectedBehavior.REFUSE:
        facts = []
    if behavior != ExpectedBehavior.ANSWER:
        facts = []
    forbidden = [str(f).strip() for f in _as_list(data.get("forbidden")) if str(f).strip()][:20]
    if data.get("notes"):
        notes.append(f"drafter: {str(data['notes'])[:200]}")
    if behavior != item.expected_behavior:
        family = Family.UNCLASSIFIED
    return FactCard(
        question_id=item.question_id,
        workspace=item.workspaces[0] if item.workspaces else "",
        scope_documents=list(item.documents),
        question_sha256=item.question_sha256,
        family=family,
        expected_behavior=behavior,
        required_facts=facts,
        forbidden=forbidden,
        source=CardSource.SQUIZY,
        review=review,
        notes=notes,
    )


def draft_card(item: QuestionItem, corpus: Corpus, llm: LLMClient, model: ModelSettings) -> Draft:
    if item.expected_behavior == ExpectedBehavior.REFUSE:
        card = FactCard(
            question_id=item.question_id,
            workspace=item.workspaces[0] if item.workspaces else "",
            scope_documents=list(item.documents),
            question_sha256=item.question_sha256,
            family=item.family,
            expected_behavior=ExpectedBehavior.REFUSE,
            source=CardSource.SQUIZY,
        )
        return Draft(card, 0, 0, "")
    scope = corpus.stems(list(item.workspaces), list(item.documents) or None)
    prompt = build_prompt(item, select_excerpts(item, corpus, scope))
    reply = llm.complete(
        LLMRequest(
            messages=[
                ChatMessage(role="system", content=SYSTEM),
                ChatMessage(role="user", content=prompt),
            ],
            model=model,
        )
    )
    try:
        card = build_card(item, parse_response(reply.text))
    except (ValueError, json.JSONDecodeError) as e:
        card = FactCard(
            question_id=item.question_id,
            workspace=item.workspaces[0] if item.workspaces else "",
            scope_documents=list(item.documents),
            question_sha256=item.question_sha256,
            family=Family.UNCLASSIFIED,
            expected_behavior=ExpectedBehavior.ABSTAIN,
            source=CardSource.SQUIZY,
            review=ReviewState.FLAGGED,
            notes=[f"unparseable draft: {e}"[:200]],
        )
    return Draft(card, reply.prompt_tokens, reply.completion_tokens, reply.text)
