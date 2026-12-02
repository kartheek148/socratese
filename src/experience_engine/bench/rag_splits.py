"""Split manifest and leakage checks for the RAG benchmark (CA-M1b, pure).

Rules (plan section 4.4): the squizy questions are the FINAL TEST and are never used to learn;
synthetic questions fill DISCOVERY / VALIDATION / HIDDEN_TRANSFER with disjoint evidence documents;
a question text appears once in the whole manifest. `learner_may_use` is the only gate the
learning code consults.
"""

from dataclasses import dataclass
from typing import Literal

from experience_engine.domain.rag import CardSource, Split


@dataclass(frozen=True)
class ManifestEntry:
    question_id: str
    split: Split
    source: CardSource
    workspace: str
    evidence_docs: tuple[str, ...]
    question_sha256: str
    # HIDDEN_TRANSFER only: a re-skin of a VALIDATION item, or an item on a workspace that
    # DISCOVERY never saw
    transfer_kind: Literal["reskin", "new_workspace"] | None = None


def learner_may_use(entry: ManifestEntry) -> bool:
    """Experience may be extracted only from synthetic DISCOVERY items."""
    return entry.split == Split.DISCOVERY and entry.source == CardSource.SYNTHETIC


def leakage_violations(entries: list[ManifestEntry]) -> list[str]:
    out: list[str] = []
    seen: dict[str, str] = {}
    for e in entries:
        if e.question_sha256 in seen:
            out.append(f"{e.question_id}: question text duplicates {seen[e.question_sha256]}")
        seen.setdefault(e.question_sha256, e.question_id)
        if e.source == CardSource.SQUIZY and e.split != Split.FINAL_TEST:
            out.append(f"{e.question_id}: a squizy question outside FINAL_TEST ({e.split.value})")
        if e.source == CardSource.SYNTHETIC and e.split == Split.FINAL_TEST:
            out.append(f"{e.question_id}: a synthetic question in FINAL_TEST")
        if e.split == Split.HIDDEN_TRANSFER and e.transfer_kind is None:
            out.append(f"{e.question_id}: HIDDEN_TRANSFER entry without a transfer kind")
        if e.split != Split.HIDDEN_TRANSFER and e.transfer_kind is not None:
            out.append(f"{e.question_id}: transfer kind on a {e.split.value} entry")

    def docs(split: Split, kind: str | None = None) -> set[tuple[str, str]]:
        return {
            (e.workspace, d)
            for e in entries
            if e.split == split and (kind is None or e.transfer_kind == kind)
            for d in e.evidence_docs
        }

    def workspaces(split: Split, kind: str | None = None) -> set[str]:
        return {
            e.workspace
            for e in entries
            if e.split == split and (kind is None or e.transfer_kind == kind)
        }

    disc = docs(Split.DISCOVERY)
    for name, other in (
        ("VALIDATION", docs(Split.VALIDATION)),
        ("HIDDEN_TRANSFER", docs(Split.HIDDEN_TRANSFER)),
    ):
        if shared := sorted(disc & other):
            out.append(f"DISCOVERY and {name} share evidence documents, e.g. {shared[0]}")
    if shared_ws := sorted(
        workspaces(Split.DISCOVERY) & workspaces(Split.HIDDEN_TRANSFER, "new_workspace")
    ):
        out.append(f"a new-workspace transfer item uses a DISCOVERY workspace: {shared_ws[0]}")
    val = docs(Split.VALIDATION)
    if shared := sorted(val & docs(Split.HIDDEN_TRANSFER, "new_workspace")):
        out.append(
            f"VALIDATION and new-workspace transfer share evidence documents, e.g. {shared[0]}"
        )
    return out
