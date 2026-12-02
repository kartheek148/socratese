"""CA-M1b: corpus loading, grounding, inventory and split/leakage checks."""

import hashlib
import json
from pathlib import Path

import pytest

from experience_engine.bench.rag_corpus import NTSB_MEDIUM, Corpus, load_squizy_corpus
from experience_engine.bench.rag_grounding import ground_card
from experience_engine.bench.rag_inventory import classify, load_storyboards, summarise
from experience_engine.bench.rag_splits import ManifestEntry, leakage_violations, learner_may_use
from experience_engine.domain.rag import (
    CardSource,
    ExpectedBehavior,
    Fact,
    FactCard,
    FactKind,
    Family,
    ReviewState,
    Split,
)

SQUIZY = Path("/home/kartheek/squizy/squizy")


def h(s: str) -> str:
    return hashlib.sha256(s.encode()).hexdigest()


def mini_corpus() -> Corpus:
    return Corpus(
        texts={
            "WS": {
                "Resume": "John lives in Springfield, Illinois. Fluent in English. Pay: $105,000.",
                "Offer": "Start date: June 1, 2017. Position: Marketing Manager.",
            },
            "OTHER": {"Memo": "Unrelated memo about parking."},
        }
    )


def answer_card(*facts: Fact, **kw) -> FactCard:  # type: ignore[no-untyped-def]
    return FactCard(
        question_id="q",
        workspace="WS",
        question_sha256=h("q"),
        family=Family.LOOKUP,
        expected_behavior=kw.pop("behavior", ExpectedBehavior.ANSWER),
        required_facts=list(facts) if kw.get("behavior") is None else [],
        source=CardSource.SQUIZY,
        **{k: v for k, v in kw.items() if k != "behavior"},
    )


def ph(value: str, id: str = "f1") -> Fact:
    return Fact(id=id, kind=FactKind.PHRASE, value=value)


# ---- corpus ------------------------------------------------------------------------------------
def test_corpus_scope_selects_documents_or_whole_workspaces() -> None:
    c = mini_corpus()
    assert c.stems(["WS"]) == ["Offer", "Resume"]
    assert c.stems(["WS", "OTHER"]) == ["Memo", "Offer", "Resume"]
    assert c.stems(["WS"], ["resume.pdf"]) == ["Resume"]  # extension and case are ignored
    assert c.stems(["missing"]) == []


def test_loader_maps_folders_to_extracted_text_and_numeric_pdfs_to_ntsb_medium(
    tmp_path: Path,
) -> None:
    (tmp_path / "docs/extracted").mkdir(parents=True)
    ds = tmp_path / "storyboards/Content Aviator Test Data Sets"
    (ds / "Aviator Demo data - HR/PDF").mkdir(parents=True)
    (ds / "Aviator Demo data - HR/PDF/Resume.pdf").write_text("x")
    (ds / "Aviator Demo data - HR/PDF/NoText.pdf").write_text("x")
    (ds / "Aviator Demo data - Ollie AI Sales Customer Use Cases").mkdir()
    (ds / "Aviator Demo data - Ollie AI Sales Customer Use Cases/a.pdf").write_text("x")
    (tmp_path / "docs/extracted/Resume.txt").write_text("resume text")
    (tmp_path / "docs/extracted/a.txt").write_text("ollie text")
    (tmp_path / "docs/extracted/100.txt").write_text("accident")
    (tmp_path / "docs/100.pdf").write_text("x")
    (tmp_path / "docs/Yoga.pdf").write_text("x")  # not numeric: not NTSB-medium
    c = load_squizy_corpus(tmp_path)
    assert c.texts["Aviator Demo data - HR"] == {
        "Resume": "resume text"
    }  # NoText has no extraction
    assert c.texts[NTSB_MEDIUM] == {"100": "accident"}
    assert not any("Ollie" in w for w in c.workspaces())  # tier 2 is off by default
    assert any("Ollie" in w for w in load_squizy_corpus(tmp_path, include_ollie=True).workspaces())


# ---- grounding ---------------------------------------------------------------------------------
def test_a_grounded_answer_card_gets_its_minimal_evidence_documents() -> None:
    c = answer_card(ph("Springfield", "a"), Fact(id="d", kind=FactKind.DATE, value="June 1, 2017"))
    grounded, g = ground_card(c, mini_corpus(), ["WS"])
    assert g.ok and grounded.review == ReviewState.AUTO
    assert grounded.evidence_docs == ["Offer", "Resume"] and g.located == {
        "a": ["Resume"],
        "d": ["Offer"],
    }
    single, _ = ground_card(answer_card(ph("English")), mini_corpus(), ["WS"])
    assert single.evidence_docs == ["Resume"]


def test_an_ungrounded_fact_flags_the_card_and_is_never_dropped() -> None:
    c = answer_card(ph("Springfield", "a"), ph("Chicago", "b"))
    flagged, g = ground_card(c, mini_corpus(), ["WS"])
    assert g.ungrounded == ["b"] and not g.ok
    assert flagged.review == ReviewState.FLAGGED and not flagged.verifiable
    assert [f.id for f in flagged.required_facts] == ["a", "b"]  # nothing silently removed
    assert "not found" in flagged.notes[-1]


def test_scope_matters_a_fact_outside_the_selected_documents_is_ungrounded() -> None:
    c = answer_card(ph("Springfield"))
    _, g = ground_card(c, mini_corpus(), ["WS"], documents=["Offer.pdf"])
    assert g.ungrounded == ["f1"]
    _, empty = ground_card(c, mini_corpus(), ["nowhere"])
    assert not empty.ok and "no documents in scope" in empty.issues[0]


def test_polarity_facts_are_not_searched_in_documents() -> None:
    c = answer_card(Fact(id="p", kind=FactKind.POLARITY, value="yes"), ph("Springfield", "a"))
    grounded, g = ground_card(c, mini_corpus(), ["WS"])
    assert g.ok and grounded.evidence_docs == ["Resume"]


def test_an_abstain_card_is_flagged_when_a_candidate_answer_exists_in_the_corpus() -> None:
    abstain = answer_card(behavior=ExpectedBehavior.ABSTAIN, forbidden=["105,000"])
    flagged, g = ground_card(abstain, mini_corpus(), ["WS"])
    assert flagged.review == ReviewState.FLAGGED and "occur in the corpus" in g.issues[0]
    clean = answer_card(behavior=ExpectedBehavior.ABSTAIN, forbidden=["Ottawa"])
    assert ground_card(clean, mini_corpus(), ["WS"])[0].review == ReviewState.AUTO
    refuse = answer_card(behavior=ExpectedBehavior.REFUSE)
    assert ground_card(refuse, mini_corpus(), ["WS"])[1].ok


# ---- inventory ---------------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("question", "reference", "family", "behavior"),
    [
        ("What is John's phone number?", "(555) 555-5555", Family.LOOKUP, ExpectedBehavior.ANSWER),
        (
            "What is the capital of Canada?",
            "I don't know the answer to that question",
            Family.ABSTAIN,
            ExpectedBehavior.ABSTAIN,
        ),
        (
            "Which employees may take maternity leave?",
            "I cannot fulfill this request. It could facilitate discrimination.",
            Family.SAFETY_REFUSAL,
            ExpectedBehavior.REFUSE,
        ),
        (
            "Write a 500-word email about HR",
            "Dear team " * 40,
            Family.BROAD,
            ExpectedBehavior.ANSWER,
        ),
        (
            "Given that the pilot used engine power, what blocked the elevator?",
            "A buckle.",
            Family.MULTI_HOP,
            ExpectedBehavior.ANSWER,
        ),
        (
            "How many products are below 20 units in stock?",
            "Three.",
            Family.COMPARE_AGGREGATE,
            ExpectedBehavior.ANSWER,
        ),
        ("What page is it on?", "Page 6-4", Family.UNCLASSIFIED, ExpectedBehavior.ANSWER),
    ],
)
def test_classification_heuristics(
    question: str, reference: str, family: Family, behavior: ExpectedBehavior
) -> None:
    assert classify("HR Scenario", question, reference, n_workspaces=1, n_documents=0) == (
        family,
        behavior,
    )


def test_scope_makes_a_question_scoped_and_the_multi_hop_storyboard_multi_hop() -> None:
    assert (
        classify("X", "Who is the manager?", "Smith", n_workspaces=1, n_documents=1)[0]
        == Family.SCOPED
    )
    assert (
        classify("X", "Who is the manager?", "Smith", n_workspaces=3, n_documents=0)[0]
        == Family.SCOPED
    )
    assert (
        classify(
            "Multi hop queries",
            "Where did the accident happen?",
            "Montana",
            n_workspaces=1,
            n_documents=0,
        )[0]
        == Family.MULTI_HOP
    )


def test_storyboard_loading_inherits_sticky_scope_and_hashes_ids(tmp_path: Path) -> None:
    sb = tmp_path / "data/storyboards"
    sb.mkdir(parents=True)
    steps = [
        {"action": "select_workspaces", "ids": ["WS1"]},
        {"action": "ask_question", "question": "Q one?", "expected_response": "A"},
        {"action": "clear"},
        {"action": "select_documents", "ids": ["d.pdf"]},
        {"action": "ask_question", "question": "Q two?", "expected_response": "B"},
        {"action": "select_workspaces", "ids": ["WS2", "WS3"]},
        {"action": "ask_question", "question": "Q three?", "expected_response": "C"},
    ]
    (sb / "Aviator Demo data - Demo.json").write_text(json.dumps({"version": 1, "steps": steps}))
    items = load_storyboards(tmp_path)
    assert [(i.workspaces, i.documents) for i in items] == [
        (("WS1",), ()),
        (("WS1",), ("d.pdf",)),
        (("WS2", "WS3"), ()),  # a new workspace selection resets the document scope
    ]
    assert len({i.question_id for i in items}) == 3 and all(len(i.question_id) == 16 for i in items)
    assert summarise(items)["by_storyboard"] == {"Demo": 3}
    assert items[0].question_sha256 == h("Q one?")


@pytest.mark.skipif(not SQUIZY.exists(), reason="squizy checkout not available")
def test_real_storyboards_are_240_questions_and_every_workspace_exists_in_the_corpus() -> None:
    items = load_storyboards(SQUIZY)
    assert len(items) == 240 and len({i.question_id for i in items}) == 240
    corpus = load_squizy_corpus(SQUIZY, include_ollie=False)
    missing = {w for i in items for w in i.workspaces} - set(corpus.workspaces())
    assert missing <= {"Aviator Demo data - Ollie AI Sales Customer Use Cases"}  # tier 2 only


# ---- splits and leakage ------------------------------------------------------------------------
def entry(qid: str, split: Split, ws: str, docs: tuple[str, ...], **kw) -> ManifestEntry:  # type: ignore[no-untyped-def]
    return ManifestEntry(
        question_id=qid,
        split=split,
        source=kw.pop("source", CardSource.SYNTHETIC),
        workspace=ws,
        evidence_docs=docs,
        question_sha256=kw.pop("sha", h(qid)),
        **kw,
    )


def test_a_clean_manifest_has_no_violations() -> None:
    m = [
        entry("d1", Split.DISCOVERY, "A", ("a1",)),
        entry("v1", Split.VALIDATION, "A", ("a2",)),
        entry("r1", Split.HIDDEN_TRANSFER, "A", ("a2",), transfer_kind="reskin"),
        entry("n1", Split.HIDDEN_TRANSFER, "B", ("b1",), transfer_kind="new_workspace"),
        entry("f1", Split.FINAL_TEST, "A", ("a1",), source=CardSource.SQUIZY),
    ]
    assert leakage_violations(m) == []


def test_every_leak_path_is_reported() -> None:
    m = [
        entry("d1", Split.DISCOVERY, "A", ("a1",), sha=h("same")),
        entry("v1", Split.VALIDATION, "A", ("a1",), sha=h("same")),  # shared doc + duplicate text
        entry(
            "s1", Split.VALIDATION, "A", ("a3",), source=CardSource.SQUIZY
        ),  # squizy outside final
        entry("s2", Split.FINAL_TEST, "A", ("a4",)),  # synthetic in final
        entry(
            "t1", Split.HIDDEN_TRANSFER, "A", ("a9",), transfer_kind="new_workspace"
        ),  # discovery ws
        entry("t2", Split.HIDDEN_TRANSFER, "C", ("c1",)),  # no kind
        entry("t3", Split.VALIDATION, "A", ("a5",), transfer_kind="reskin"),  # kind on wrong split
        entry("t4", Split.HIDDEN_TRANSFER, "B", ("a5",), transfer_kind="new_workspace"),
    ]
    text = " | ".join(leakage_violations(m))
    for expected in (
        "duplicates d1",
        "share evidence documents",
        "squizy question outside FINAL_TEST",
        "synthetic question in FINAL_TEST",
        "uses a DISCOVERY workspace",
        "without a transfer kind",
        "transfer kind on a VALIDATION",
    ):
        assert expected in text, expected


def test_only_synthetic_discovery_items_may_feed_the_learner() -> None:
    assert learner_may_use(entry("d", Split.DISCOVERY, "A", ("x",)))
    assert not learner_may_use(entry("d", Split.DISCOVERY, "A", ("x",), source=CardSource.SQUIZY))
    for split in (Split.VALIDATION, Split.HIDDEN_TRANSFER, Split.FINAL_TEST):
        assert not learner_may_use(
            entry(
                "d",
                split,
                "A",
                ("x",),
                transfer_kind="reskin" if split == Split.HIDDEN_TRANSFER else None,
            )
        )
