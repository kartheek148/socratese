"""Benchmark corpus from a squizy checkout (CA-M1b; reads files, no network).

Workspaces are the dataset folders under `storyboards/Content Aviator Test Data Sets`; their text is
the Tika extraction squizy keeps in `docs/extracted/<stem>.txt` (the same text the benchmark
ingests into Aviator, so the verifier searches what the vector store saw). The NTSB-medium
workspace is the numeric-stem PDFs in `docs/` (assumption A1: squizy keeps workspace membership in
a local database that is not in the repository; the grounding check tests this empirically).
"""

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

from experience_engine.bench.rag_verifier import Prepared, prepare

DATASETS_DIR = "storyboards/Content Aviator Test Data Sets"
NTSB_MEDIUM = "Aviator Demo data - NTSB-Medium Dataset"
OLLIE = (
    "Aviator Demo data - Ollie AI Sales Customer Use Cases"  # tier 2: 1.1 GB, excluded by default
)
_DOC_SUFFIXES = (".pdf", ".docx", ".doc", ".pptx", ".txt", ".csv", ".msg")
_NUMERIC = re.compile(r"^\d+$")


@dataclass
class Corpus:
    # workspace -> stem -> text
    texts: dict[str, dict[str, str]] = field(default_factory=dict)
    _prepared: dict[tuple[str, str], Prepared] = field(default_factory=dict, repr=False)

    def workspaces(self) -> list[str]:
        return sorted(self.texts)

    def stems(self, workspaces: list[str], documents: list[str] | None = None) -> list[str]:
        """Document stems in scope: the selected documents, else all documents of the workspaces."""
        pool = sorted({s for w in workspaces for s in self.texts.get(w, {})})
        if not documents:
            return pool
        wanted = {_stem(d).lower() for d in documents}
        return [s for s in pool if s.lower() in wanted]

    def prepared(self, workspace: str, stem: str) -> Prepared:
        key = (workspace, stem)
        if key not in self._prepared:
            self._prepared[key] = prepare(self.texts[workspace][stem])
        return self._prepared[key]

    def scope_docs(
        self, workspaces: list[str], documents: list[str] | None = None
    ) -> Mapping[str, tuple[str, str]]:
        """stem -> (workspace, stem) for every in-scope document (first workspace wins)."""
        out: dict[str, tuple[str, str]] = {}
        for w in workspaces:
            for s in self.texts.get(w, {}):
                if s in self.stems([w], documents):
                    out.setdefault(s, (w, s))
        return out


def _stem(name: str) -> str:
    base = name.rsplit("/", 1)[-1]
    for suf in _DOC_SUFFIXES:
        if base.lower().endswith(suf):
            return base[: -len(suf)]
    return base


def load_squizy_corpus(root: Path, *, include_ollie: bool = False) -> Corpus:
    extracted = {p.stem.lower(): p for p in (root / "docs/extracted").glob("*.txt")}
    corpus = Corpus()
    base = root / DATASETS_DIR
    for ws_dir in sorted(p for p in base.iterdir() if p.is_dir() and not p.name.startswith(".")):
        if ws_dir.name == OLLIE and not include_ollie:
            continue
        docs: dict[str, str] = {}
        for f in ws_dir.rglob("*"):
            if f.is_file() and f.suffix.lower() in _DOC_SUFFIXES and not f.name.startswith("."):
                src = extracted.get(f.stem.lower())
                if src is not None:
                    docs[f.stem] = src.read_text(encoding="utf-8", errors="ignore")
        if docs:
            corpus.texts[ws_dir.name] = docs
    ntsb = {
        p.stem: extracted[p.stem.lower()].read_text(encoding="utf-8", errors="ignore")
        for p in sorted((root / "docs").glob("*.pdf"))
        if _NUMERIC.match(p.stem) and p.stem.lower() in extracted
    }
    if ntsb:
        corpus.texts[NTSB_MEDIUM] = ntsb
    return corpus
