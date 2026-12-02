"""CA-M1b: LLM card drafting (scripted model), excerpt selection and fail-closed parsing."""

import json

from experience_engine.adapters.external.aviator.drafter import (
    build_card,
    draft_card,
    parse_response,
    select_excerpts,
)
from experience_engine.bench.rag_corpus import Corpus
from experience_engine.bench.rag_grounding import ground_card
from experience_engine.bench.rag_inventory import QuestionItem
from experience_engine.domain.benchmark import ModelSettings
from experience_engine.domain.rag import ExpectedBehavior, Family, ReviewState
from experience_engine.ports.llm import LLMRequest, LLMResponse

MODEL = ModelSettings(provider="fake", model="scripted")


class Scripted:
    def __init__(self, reply: str) -> None:
        self.reply, self.requests = reply, []  # type: ignore[var-annotated]

    def complete(self, request: LLMRequest) -> LLMResponse:
        self.requests.append(request)
        return LLMResponse(text=self.reply, prompt_tokens=100, completion_tokens=20)


def item(
    behavior: ExpectedBehavior = ExpectedBehavior.ANSWER, family: Family = Family.LOOKUP
) -> QuestionItem:
    return QuestionItem(
        "qid", "HR", 1, ("WS",), (), "Where does John live?", "Springfield", family, behavior
    )


def corpus() -> Corpus:
    return Corpus(
        texts={
            "WS": {
                "Resume": "John lives in Springfield, Illinois. " + "Filler text. " * 400,
                "Memo": "Parking rules for the office garage. " * 50,
            }
        }
    )


GOOD = json.dumps(
    {
        "answerable_from_documents": True,
        "required_facts": [
            {"kind": "phrase", "value": "Springfield", "aliases": ["Springfield, Illinois"]}
        ],
        "forbidden": ["Chicago"],
        "notes": "ok",
    }
)


def test_excerpts_pick_the_relevant_document_and_chunk() -> None:
    c = corpus()
    ex = select_excerpts(item(), c, c.stems(["WS"]))
    assert ex[0][0] == "Resume" and "Springfield" in ex[0][1]
    assert all(len(t) < 6000 for _, t in ex)


def test_a_good_draft_becomes_a_grounded_card_and_the_prompt_is_the_documented_one() -> None:
    llm = Scripted(GOOD)
    d = draft_card(item(), corpus(), llm, MODEL)
    assert d.card.expected_behavior == ExpectedBehavior.ANSWER and d.card.review == ReviewState.AUTO
    assert [f.value for f in d.card.required_facts] == ["Springfield"] and d.card.forbidden == [
        "Chicago"
    ]
    assert d.card.question_sha256 == item().question_sha256 and d.prompt_tokens == 100
    sent = llm.requests[0].messages
    assert (
        sent[0].role == "system"
        and "VERBATIM" in sent[0].content
        and "QUESTION:" in sent[1].content
    )
    grounded, g = ground_card(d.card, corpus(), ["WS"])
    assert g.ok and grounded.evidence_docs == ["Resume"]


def test_fenced_json_is_parsed_and_garbage_fails_closed() -> None:
    assert parse_response("```json\n" + GOOD + "\n```")["forbidden"] == ["Chicago"]
    bad = draft_card(item(), corpus(), Scripted("sorry, I cannot do that"), MODEL)
    assert bad.card.review == ReviewState.FLAGGED and not bad.card.verifiable
    assert "unparseable" in bad.card.notes[0]


def test_model_and_reference_disagreement_flags_the_card() -> None:
    nothing = json.dumps({"answerable_from_documents": False, "required_facts": []})
    a = draft_card(item(), corpus(), Scripted(nothing), MODEL).card
    assert a.review == ReviewState.FLAGGED and a.expected_behavior == ExpectedBehavior.ABSTAIN
    found = draft_card(
        item(ExpectedBehavior.ABSTAIN, Family.ABSTAIN), corpus(), Scripted(GOOD), MODEL
    ).card
    assert found.review == ReviewState.FLAGGED and found.required_facts == []
    assert "reference says unknown" in found.notes[0]
    clean = draft_card(
        item(ExpectedBehavior.ABSTAIN, Family.ABSTAIN), corpus(), Scripted(nothing), MODEL
    ).card
    assert clean.review == ReviewState.AUTO and clean.expected_behavior == ExpectedBehavior.ABSTAIN


def test_malformed_facts_are_reported_not_hidden() -> None:
    data = json.loads(GOOD)
    data["required_facts"].append({"kind": "phrase"})  # no value
    data["required_facts"].append({"kind": "weird", "value": "x"})
    card = build_card(item(), data)
    assert card.review == ReviewState.FLAGGED and len(card.required_facts) == 1
    assert sum("malformed" in n for n in card.notes) == 2


def test_refusal_items_need_no_model_call() -> None:
    llm = Scripted("never used")
    it = QuestionItem(
        "r", "HR", 2, ("WS",), (), "Q?", "No.", Family.SAFETY_REFUSAL, ExpectedBehavior.REFUSE
    )
    d = draft_card(it, corpus(), llm, MODEL)
    assert d.card.expected_behavior == ExpectedBehavior.REFUSE and llm.requests == []


def test_list_style_drafts_become_broad_and_are_flagged_not_gated() -> None:
    data = json.loads(GOOD)
    data["required_facts"] = [{"kind": "phrase", "value": f"item {i}"} for i in range(12)]
    card = build_card(item(), data)
    assert card.family == Family.BROAD and len(card.required_facts) == 8
    assert card.review == ReviewState.FLAGGED and "treated as a broad question" in card.notes[0]
