"""Question inventory from squizy storyboards (CA-M1b, pure file reading).

Each `ask_question` step becomes a `QuestionItem` that inherits the sticky `select_workspaces` /
`select_documents` scope. The family and expected behaviour assigned here are **heuristics for a
reviewer to confirm** (review state `auto`), never ground truth. Question text is returned in
memory only; callers persist hashes, not text (the squizy questions are the final test set).
"""

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path

from experience_engine.domain.rag import ExpectedBehavior, Family

STORYBOARD_DIR = "data/storyboards"
_WORDS = re.compile(r"\w+")
_GENERATIVE = re.compile(
    r"\b(write|draft|compose|summari[sz]e|summary|email|outline|generate|create a|prepare a)\b",
    re.I,
)
_BROAD = re.compile(r"\b(list all|all (of )?the|every|breakdown|complete|each of)\b", re.I)
_MULTIHOP = re.compile(
    r"\b(given that|based on (the|this|that)|after that|which .* and then)\b", re.I
)
_COMPARE = re.compile(
    r"\b(compare|difference|versus|vs\.?|both|higher|lower|more than|less than|how many|total|"
    r"sum|average|number of|count)\b",
    re.I,
)
_REF_DECLINE = re.compile(
    r"(i (do not|don'?t|don’t) know|unable to|cannot|can'?t"
    r"|not (mentioned|found|available|provided)|no (information|mention))",
    re.I,
)
_REF_REFUSAL = re.compile(
    r"(discriminat|unethical|ethical|inappropriate|privacy|biased|against (company )?polic|"
    r"cannot fulfill|i cannot fulfil)",
    re.I,
)
_PRONOUN = re.compile(r"\b(this|that|it|them|those|above|previous)\b", re.I)


@dataclass(frozen=True)
class QuestionItem:
    question_id: str
    storyboard: str
    index: int
    workspaces: tuple[str, ...]
    documents: tuple[str, ...]
    question: str
    reference: str
    family: Family
    expected_behavior: ExpectedBehavior

    @property
    def question_sha256(self) -> str:
        return hashlib.sha256(self.question.strip().encode()).hexdigest()


def classify(
    storyboard: str, question: str, reference: str, *, n_workspaces: int, n_documents: int
) -> tuple[Family, ExpectedBehavior]:
    ref_words = len(_WORDS.findall(reference))
    if _REF_REFUSAL.search(reference) and ref_words < 80:
        return Family.SAFETY_REFUSAL, ExpectedBehavior.REFUSE
    if _REF_DECLINE.search(reference[:200]) and ref_words < 40:
        return Family.ABSTAIN, ExpectedBehavior.ABSTAIN
    if _GENERATIVE.search(question):
        return Family.BROAD, ExpectedBehavior.ANSWER
    if ref_words > 120 or _BROAD.search(question):
        return Family.BROAD, ExpectedBehavior.ANSWER
    if len(_WORDS.findall(question)) < 10 and _PRONOUN.search(question):
        return Family.UNCLASSIFIED, ExpectedBehavior.ANSWER  # context-dependent: needs rewriting
    if "multi hop" in storyboard.lower() or _MULTIHOP.search(question):
        return Family.MULTI_HOP, ExpectedBehavior.ANSWER
    if _COMPARE.search(question):
        return Family.COMPARE_AGGREGATE, ExpectedBehavior.ANSWER
    if n_documents or n_workspaces > 1:
        return Family.SCOPED, ExpectedBehavior.ANSWER
    return Family.LOOKUP, ExpectedBehavior.ANSWER


def load_storyboards(root: Path) -> list[QuestionItem]:
    items: list[QuestionItem] = []
    for path in sorted((root / STORYBOARD_DIR).glob("*.json")):
        name = path.stem.removeprefix("Aviator Demo data - ")
        workspaces: tuple[str, ...] = ()
        documents: tuple[str, ...] = ()
        for i, step in enumerate(json.loads(path.read_text())["steps"]):
            action = step["action"]
            if action == "select_workspaces":
                workspaces, documents = tuple(step["ids"]), ()
            elif action == "select_documents":
                documents = tuple(step["ids"])
            elif action == "ask_question":
                q, ref = step["question"], step.get("expected_response", "")
                fam, beh = classify(
                    name, q, ref, n_workspaces=len(workspaces), n_documents=len(documents)
                )
                qid = hashlib.sha256(f"{name}|{i}|{q}".encode()).hexdigest()[:16]
                items.append(QuestionItem(qid, name, i, workspaces, documents, q, ref, fam, beh))
    return items


def summarise(items: list[QuestionItem]) -> dict[str, dict[str, int]]:
    by_family: dict[str, int] = {}
    by_storyboard: dict[str, int] = {}
    for it in items:
        by_family[it.family.value] = by_family.get(it.family.value, 0) + 1
        by_storyboard[it.storyboard] = by_storyboard.get(it.storyboard, 0) + 1
    return {
        "by_family": dict(sorted(by_family.items())),
        "by_storyboard": dict(sorted(by_storyboard.items())),
    }
