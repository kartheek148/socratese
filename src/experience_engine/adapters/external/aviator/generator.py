"""Synthetic benchmark questions generated from the corpus (CA-M1b adapter, S2).

A model writes questions with a reference answer and verbatim facts from document text; nothing it
writes is trusted. Each item becomes a fact card that passes the same deterministic anchoring and
grounding as the human questions, and items that resemble a squizy question are dropped. ABSTAIN
items invent a key term that must not occur anywhere in the workspace (checked deterministically).
"""

import hashlib
import json
import re
from dataclasses import dataclass
from typing import Any

from experience_engine.bench.rag_corpus import Corpus
from experience_engine.bench.rag_grounding import anchor_to_reference, ground_card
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

GENERATOR_VERSION = "rag-question-generator/1"
DOC_CHARS = 9000
SIMILARITY_LIMIT = 0.8

FAMILY_BRIEF = {
    Family.LOOKUP: (
        "single-fact lookup questions: each asks for one specific fact stated in the document"
    ),
    Family.MULTI_HOP: (
        "two-step questions: the question describes an entity indirectly through one fact, and "
        "asks for a second fact about that entity (the answerer must first identify the entity)"
    ),
    Family.COMPARE_AGGREGATE: (
        "questions that need BOTH documents: compare a value between them or combine values from "
        "both (a difference, a total, which is higher)"
    ),
    Family.ABSTAIN: (
        "questions that sound natural for these documents but ask about a specific named person, "
        "product, number or clause that does NOT appear in them: invent an absent name or term"
    ),
}

SYSTEM = """You write test questions for a document question-answering assistant.
You are given one or two DOCUMENTS. Return ONLY a JSON object:
{"items": [{"question": "...", "reference": "...",
            "facts": [{"kind": "number"|"date"|"phrase"|"polarity", "value": "...",
                       "aliases": ["..."]}],
            "forbidden": ["..."], "absent_terms": ["..."]}]}
Rules:
- Write the requested number of questions of the requested kind, each answerable from the
  DOCUMENTS only (except abstain questions, which must NOT be answerable).
- The question must be self-contained: never say "this document", "the above" or use a bare
  pronoun; name the entity.
- reference is a short correct answer written in your own words, 1-2 sentences.
- facts are the at most 4 essential values, each 1 to 4 words, copied VERBATIM from the DOCUMENTS
  and also stated in your reference (kind "number" for amounts: digits only).
- forbidden: plausible wrong values that appear in the DOCUMENTS but are not the answer.
- For abstain questions leave facts empty and list in absent_terms the invented names or terms
  (1 to 3) that the question depends on; they must not occur in the DOCUMENTS."""


@dataclass(frozen=True)
class Generated:
    question: str
    reference: str
    card: FactCard
    documents: tuple[str, ...]
    grounded: bool


def build_prompt(family: Family, docs: list[tuple[str, str]], n: int) -> str:
    body = "\n\n".join(f"[DOCUMENT {s}]\n{t[:DOC_CHARS]}" for s, t in docs)
    return f"Write {n} {FAMILY_BRIEF[family]}.\n\n{body}"


def parse_items(text: str) -> list[dict[str, object]]:
    t = re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip())
    start, end = t.find("{"), t.rfind("}")
    if start < 0 or end < start:
        raise ValueError("no JSON object in the model reply")
    data = json.loads(t[start : end + 1])
    items = data.get("items") if isinstance(data, dict) else None
    if not isinstance(items, list):
        raise ValueError("no items list in the model reply")
    return [i for i in items if isinstance(i, dict)]


def jaccard(a: str, b: str) -> float:
    x, y = set(tokens(a)), set(tokens(b))
    return len(x & y) / len(x | y) if x | y else 0.0


def _as_list(value: object) -> list[Any]:
    return list(value) if isinstance(value, list) else []


def _facts(raw: object) -> list[Fact]:
    out: list[Fact] = []
    for i, f in enumerate(_as_list(raw), start=1):
        try:
            out.append(
                Fact(
                    id=f"f{i}",
                    kind=FactKind(str(f.get("kind", "phrase"))),
                    value=str(f["value"]).strip(),
                    aliases=[str(a) for a in _as_list(f.get("aliases")) if str(a).strip()][:12],
                )
            )
        except (KeyError, ValueError, AttributeError):
            continue
    return out


def to_generated(
    raw: dict[str, object],
    family: Family,
    workspace: str,
    docs: tuple[str, ...],
    corpus: Corpus,
    human_questions: list[str],
) -> Generated | None:
    question, reference = (
        str(raw.get("question", "")).strip(),
        str(raw.get("reference", "")).strip(),
    )
    if len(question) < 15 or not reference:
        return None
    if re.search(r"\b(this document|the above|the document)\b", question, re.I):
        return None
    if any(jaccard(question, h) >= SIMILARITY_LIMIT for h in human_questions):
        return None
    qid = hashlib.sha256(f"{GENERATOR_VERSION}|{workspace}|{'|'.join(docs)}|{question}".encode())
    behavior = ExpectedBehavior.ABSTAIN if family == Family.ABSTAIN else ExpectedBehavior.ANSWER
    facts = [] if behavior == ExpectedBehavior.ABSTAIN else _facts(raw.get("facts"))
    if behavior == ExpectedBehavior.ANSWER and not facts:
        return None
    forbidden = [str(f).strip() for f in _as_list(raw.get("forbidden")) if str(f).strip()][:20]
    card = FactCard(
        question_id=qid.hexdigest()[:16],
        workspace=workspace,
        scope_documents=[],
        question_sha256=hashlib.sha256(question.encode()).hexdigest(),
        family=family,
        expected_behavior=behavior,
        required_facts=facts,
        forbidden=forbidden,
        source=CardSource.SYNTHETIC,
        review=ReviewState.AUTO,
        notes=[f"generated by {GENERATOR_VERSION}"],
    )
    if behavior == ExpectedBehavior.ABSTAIN:
        absent = [str(t).strip() for t in _as_list(raw.get("absent_terms")) if str(t).strip()]
        scope = corpus.stems([workspace])
        present = [
            t for t in absent if any(t.lower() in corpus.texts[workspace][s].lower() for s in scope)
        ]
        if not absent or present:
            return None  # an "absent" term occurs in the workspace: the question may be answerable
        return Generated(question, reference, card.model_copy(update={"forbidden": []}), docs, True)
    card = anchor_to_reference(card, reference)
    card, g = ground_card(card, corpus, [workspace], list(docs))
    return Generated(question, reference, card, docs, g.ok and card.verifiable)


def generate(
    family: Family,
    workspace: str,
    docs: tuple[str, ...],
    n: int,
    corpus: Corpus,
    llm: LLMClient,
    model: ModelSettings,
    human_questions: list[str],
) -> tuple[list[Generated], int, int]:
    texts = [(s, corpus.texts[workspace][s]) for s in docs]
    reply = llm.complete(
        LLMRequest(
            messages=[
                ChatMessage(role="system", content=SYSTEM),
                ChatMessage(role="user", content=build_prompt(family, texts, n)),
            ],
            model=model,
        )
    )
    try:
        raws = parse_items(reply.text)
    except (ValueError, json.JSONDecodeError):
        return [], reply.prompt_tokens, reply.completion_tokens
    out = [
        g
        for r in raws[:n]
        if (g := to_generated(r, family, workspace, docs, corpus, human_questions)) is not None
    ]
    return out, reply.prompt_tokens, reply.completion_tokens
