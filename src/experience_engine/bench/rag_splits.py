"""Split manifest and leakage checks for the RAG benchmark (CA-M1b, pure).

Rules (plan section 4.4): the squizy questions are the FINAL TEST and are never used to learn;
synthetic questions fill DISCOVERY / VALIDATION / HIDDEN_TRANSFER with disjoint evidence documents;
a question text never appears in two different splits. `learner_may_use` is the only gate the
learning code consults.
"""

import hashlib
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
    seen: dict[str, tuple[str, Split]] = {}
    for e in entries:
        first = seen.setdefault(e.question_sha256, (e.question_id, e.split))
        if first[1] != e.split:  # a repeat inside one split is harmless; across splits it leaks
            out.append(f"{e.question_id}: question text duplicates {first[0]} in {first[1].value}")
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
    if shared := sorted(disc & docs(Split.FINAL_TEST)):
        out.append(f"DISCOVERY and FINAL_TEST share evidence documents, e.g. {shared[0]}")
    val = docs(Split.VALIDATION)
    if shared := sorted(val & docs(Split.HIDDEN_TRANSFER, "new_workspace")):
        out.append(
            f"VALIDATION and new-workspace transfer share evidence documents, e.g. {shared[0]}"
        )
    return out


DEVELOPMENT_SHARE = 6  # of 10 hash buckets of a development workspace's documents go to DISCOVERY


def assign_split(
    workspace: str,
    stem: str,
    *,
    development: frozenset[str],
    final_test_docs: frozenset[tuple[str, str]],
) -> tuple[Split, Literal["new_workspace"] | None]:
    """Split of a synthetic item by its evidence document: development workspaces are divided by a
    stable hash of the document (60% DISCOVERY, 40% VALIDATION); every other workspace is
    HIDDEN_TRANSFER (new workspace). A document supporting a FINAL_TEST item is never DISCOVERY."""
    if workspace not in development:
        return Split.HIDDEN_TRANSFER, "new_workspace"
    bucket = int(hashlib.sha256(f"{workspace}|{stem}".encode()).hexdigest(), 16) % 10
    if bucket < DEVELOPMENT_SHARE and (workspace, stem) not in final_test_docs:
        return Split.DISCOVERY, None
    return Split.VALIDATION, None
