"""CA-M1b: synthetic question generation, split assignment and the FINAL_TEST leakage rule."""

import hashlib
import json

from experience_engine.adapters.external.aviator.generator import (
    generate,
    jaccard,
    parse_items,
    to_generated,
)
from experience_engine.bench.rag_corpus import Corpus
from experience_engine.bench.rag_splits import (
    ManifestEntry,
    assign_split,
    leakage_violations,
)
from experience_engine.domain.benchmark import ModelSettings
from experience_engine.domain.rag import CardSource, ExpectedBehavior, Family, Split
from experience_engine.ports.llm import LLMRequest, LLMResponse

MODEL = ModelSettings(provider="fake", model="scripted")
CORPUS = Corpus(
    texts={
        "WS": {
            "Policy": "Dental coverage starts after 30 days. The deductible is $500. " * 5,
            "Memo": "The office closes at 6 pm on Fridays. Parking is free. " * 5,
        }
    }
)


class Scripted:
    def __init__(self, reply: str) -> None:
        self.reply = reply

    def complete(self, request: LLMRequest) -> LLMResponse:
        return LLMResponse(text=self.reply, prompt_tokens=10, completion_tokens=5)


def raw(**kw) -> dict[str, object]:  # type: ignore[no-untyped-def]
    base: dict[str, object] = {
        "question": "What is the deductible under the dental plan?",
        "reference": "The deductible is $500.",
        "facts": [{"kind": "number", "value": "500"}],
        "forbidden": ["30"],
    }
    base.update(kw)
    return base


def to_g(r: dict[str, object], family: Family = Family.LOOKUP, human: list[str] | None = None):  # type: ignore[no-untyped-def]
    return to_generated(r, family, "WS", ("Policy",), CORPUS, human or [])


def test_a_grounded_item_becomes_a_synthetic_card_with_evidence() -> None:
    g = to_g(raw())
    assert g is not None and g.grounded
    assert g.card.source == CardSource.SYNTHETIC and g.card.evidence_docs == ["Policy"]
    assert g.card.question_sha256 == hashlib.sha256(g.question.encode()).hexdigest()
    assert len(g.card.question_id) == 16


def test_an_item_whose_fact_is_not_in_the_documents_is_not_usable() -> None:
    g = to_g(raw(facts=[{"kind": "number", "value": "999"}], reference="It is 999."))
    assert g is not None and not g.grounded and not g.card.verifiable


def test_unstated_facts_and_stated_forbidden_values_are_repaired_by_anchoring() -> None:
    g = to_g(raw(reference="The deductible is $500 after 30 days.", forbidden=["30"]))
    assert g is not None and g.grounded and g.card.forbidden == []  # "30" is in the reference


def test_bad_questions_are_dropped() -> None:
    assert to_g(raw(question="short?")) is None
    assert to_g(raw(question="What does this document say about the deductible?")) is None
    assert to_g(raw(facts=[])) is None  # an ANSWER item without facts
    human = ["What is the deductible under the dental plan?"]
    assert to_g(raw(), human=human) is None  # resembles a squizy question
    assert to_g(raw(question="Which amount is the deductible for dental?"), human=human) is not None


def test_abstain_items_need_an_absent_term_that_is_really_absent() -> None:
    ok = to_g(
        {
            "question": "What is Jonathan Pierce's vision coverage?",
            "reference": "n/a",
            "absent_terms": ["Jonathan Pierce"],
        },
        Family.ABSTAIN,
    )
    assert ok is not None and ok.card.expected_behavior == ExpectedBehavior.ABSTAIN and ok.grounded
    assert ok.card.required_facts == [] and ok.card.forbidden == []
    present = to_g(
        {
            "question": "What is the dental deductible amount?",
            "reference": "n/a",
            "absent_terms": ["deductible"],
        },
        Family.ABSTAIN,
    )
    assert present is None  # the "absent" term occurs in the workspace
    assert (
        to_g({"question": "What is the vision plan limit?", "reference": "n/a"}, Family.ABSTAIN)
        is None
    )


def test_generate_parses_fenced_json_counts_tokens_and_survives_garbage() -> None:
    reply = "```json\n" + json.dumps({"items": [raw()]}) + "\n```"
    got, pt, ct = generate(Family.LOOKUP, "WS", ("Policy",), 3, CORPUS, Scripted(reply), MODEL, [])
    assert len(got) == 1 and (pt, ct) == (10, 5)
    none, _, _ = generate(
        Family.LOOKUP, "WS", ("Policy",), 3, CORPUS, Scripted("no json"), MODEL, []
    )
    assert none == []
    assert (
        parse_items(json.dumps({"items": [raw(), "junk"]}))[0]["reference"]
        == "The deductible is $500."
    )
    assert jaccard("a b c", "a b c") == 1.0 and jaccard("", "") == 0.0


def test_split_assignment_is_stable_and_keeps_final_test_documents_out_of_discovery() -> None:
    dev = frozenset({"DEV"})
    a = assign_split("DEV", "doc1", development=dev, final_test_docs=frozenset())
    assert a == assign_split("DEV", "doc1", development=dev, final_test_docs=frozenset())
    assert assign_split("OTHER", "x", development=dev, final_test_docs=frozenset()) == (
        Split.HIDDEN_TRANSFER,
        "new_workspace",
    )
    splits = {
        assign_split("DEV", f"d{i}", development=dev, final_test_docs=frozenset())[0]
        for i in range(60)
    }
    assert splits == {Split.DISCOVERY, Split.VALIDATION}
    for i in range(60):  # a document that supports a final-test item is never DISCOVERY
        s, _ = assign_split(
            "DEV", f"d{i}", development=dev, final_test_docs=frozenset({("DEV", f"d{i}")})
        )
        assert s == Split.VALIDATION


def test_discovery_and_final_test_must_not_share_evidence_documents() -> None:
    def e(qid: str, split: Split, src: CardSource, docs: tuple[str, ...]) -> ManifestEntry:
        return ManifestEntry(qid, split, src, "WS", docs, hashlib.sha256(qid.encode()).hexdigest())

    ok = [
        e("d", Split.DISCOVERY, CardSource.SYNTHETIC, ("a",)),
        e("f", Split.FINAL_TEST, CardSource.SQUIZY, ("b",)),
    ]
    assert leakage_violations(ok) == []
    bad = [
        e("d", Split.DISCOVERY, CardSource.SYNTHETIC, ("a",)),
        e("f", Split.FINAL_TEST, CardSource.SQUIZY, ("a",)),
    ]
    assert any("DISCOVERY and FINAL_TEST share" in v for v in leakage_violations(bad))
