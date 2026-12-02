"""ee-aviator: the Content Aviator benchmark tooling (CA-M1b).

  ee-aviator inventory   --squizy DIR                      counts by family (no text printed)
  ee-aviator draft-cards --squizy DIR --private DIR [--llm vertex|fake] [--workers N] [--limit N]
  ee-aviator selftest    --squizy DIR --private DIR        verifier self-tests on the drafted cards
  ee-aviator review      --squizy DIR --private DIR        write the human review sheet
  ee-aviator reground    --squizy DIR --private DIR        re-apply anchoring/grounding (no model)

Question text, reference answers and card facts are the FINAL TEST set: written only under
`--private` (default ~/.ee-private/aviator), never into the repository. Only aggregate counts and
card hashes are printed or committed. Drafting is resumable (a card is drafted once per drafter
version).
"""

import argparse
import json
import os
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from experience_engine.adapters.external.aviator.drafter import DRAFTER_VERSION, draft_card
from experience_engine.bench.rag_corpus import load_squizy_corpus
from experience_engine.bench.rag_grounding import anchor_to_reference, ground_card
from experience_engine.bench.rag_inventory import QuestionItem, load_storyboards, summarise
from experience_engine.bench.rag_selftest import selftest
from experience_engine.bench.rag_verifier import VERIFIER_VERSION
from experience_engine.domain.rag import LEARNABLE_FAMILIES, FactCard, Family, ReviewState

DRAFTED_FAMILIES = {
    Family.LOOKUP,
    Family.MULTI_HOP,
    Family.COMPARE_AGGREGATE,
    Family.SCOPED,
    Family.ABSTAIN,
    Family.SAFETY_REFUSAL,
}


def _private(args: argparse.Namespace) -> Path:
    p = Path(
        args.private or os.environ.get("EE_AVIATOR_PRIVATE") or Path.home() / ".ee-private/aviator"
    )
    p.mkdir(parents=True, exist_ok=True)
    return p


def _inventory(args: argparse.Namespace) -> int:
    items = load_storyboards(Path(args.squizy))
    print(json.dumps({"questions": len(items), **summarise(items)}, indent=1))
    return 0


def _load_cards(path: Path) -> dict[str, dict[str, Any]]:
    if not path.exists():
        return {}
    rows = [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
    return {r["card"]["question_id"]: r for r in rows if r.get("drafter") == DRAFTER_VERSION}


def _draft(args: argparse.Namespace) -> int:
    from experience_engine.eval_cli import _build_llm

    root, private = Path(args.squizy), _private(args)
    items = [i for i in load_storyboards(root) if i.family in DRAFTED_FAMILIES]
    corpus = load_squizy_corpus(root)
    out = private / "cards.jsonl"
    done = _load_cards(out)
    skipped: Counter[str] = Counter()
    todo: list[QuestionItem] = []
    for it in items:
        if it.question_id in done:
            skipped["already drafted"] += 1
        elif not it.workspaces or any(w not in corpus.texts for w in it.workspaces):
            skipped["workspace not in the tier-1 corpus"] += 1
        else:
            todo.append(it)
    if args.limit:
        todo = todo[: args.limit]
    llm, _decisions, model = _build_llm(args.llm, 0)
    tokens = [0, 0]

    def work(it: QuestionItem) -> dict[str, Any]:
        d = draft_card(it, corpus, llm, model)
        anchored = anchor_to_reference(d.card, it.reference)
        card, g = ground_card(anchored, corpus, list(it.workspaces), list(it.documents) or None)
        tokens[0] += d.prompt_tokens
        tokens[1] += d.completion_tokens
        return {
            "drafter": DRAFTER_VERSION,
            "card": card.model_dump(mode="json"),
            "card_hash": card.card_hash(),
            "grounding": {"located": g.located, "ungrounded": g.ungrounded, "issues": g.issues},
        }

    with ThreadPoolExecutor(args.workers) as pool, out.open("a") as fh:
        for row in pool.map(work, todo):
            fh.write(json.dumps(row, sort_keys=True) + "\n")
            fh.flush()
    rows = list(_load_cards(out).values())
    cards = [FactCard.model_validate(r["card"]) for r in rows]
    summary = {
        "drafter_version": DRAFTER_VERSION,
        "verifier_version": VERIFIER_VERSION,
        "cards": len(cards),
        "by_family": dict(Counter(c.family.value for c in cards)),
        "by_behavior": dict(Counter(c.expected_behavior.value for c in cards)),
        "by_review": dict(Counter(c.review.value for c in cards)),
        "verifiable": sum(c.verifiable for c in cards),
        "skipped": dict(skipped),
        "tokens_this_run": {"prompt": tokens[0], "completion": tokens[1]},
    }
    print(json.dumps(summary, indent=1))
    if args.summary:
        Path(args.summary).write_text(json.dumps(summary, indent=1) + "\n")
    return 0


def _reground(args: argparse.Namespace) -> int:
    """Re-apply the deterministic steps (anchoring, grounding) to stored drafts: no model call."""
    root, private = Path(args.squizy), _private(args)
    items = {i.question_id: i for i in load_storyboards(root)}
    corpus = load_squizy_corpus(root)
    path = private / "cards.jsonl"
    rows = _load_cards(path)
    out: list[dict[str, Any]] = []
    for qid, row in rows.items():
        it = items[qid]
        card = anchor_to_reference(FactCard.model_validate(row["card"]), it.reference)
        card, g = ground_card(card, corpus, list(it.workspaces), list(it.documents) or None)
        out.append(
            {
                **row,
                "card": card.model_dump(mode="json"),
                "card_hash": card.card_hash(),
                "grounding": {"located": g.located, "ungrounded": g.ungrounded, "issues": g.issues},
            }
        )
    path.write_text("".join(json.dumps(r, sort_keys=True) + "\n" for r in out))
    print(f"re-grounded {len(out)} cards")
    return 0


def _references(root: Path) -> dict[str, str]:
    return {i.question_id: i.reference for i in load_storyboards(root)}


def _selftest(args: argparse.Namespace) -> int:
    root, private = Path(args.squizy), _private(args)
    rows = _load_cards(private / "cards.jsonl")
    cards = [FactCard.model_validate(r["card"]) for r in rows.values()]
    rep = selftest(cards, _references(root))
    (private / "selftest.json").write_text(
        json.dumps(
            {"positive_failures": rep.positive_failures, "false_accepts": rep.false_accepts},
            indent=1,
        )
    )
    gated = [c for c in cards if c.verifiable and c.family in LEARNABLE_FAMILIES]
    summary = {
        "drafter_version": DRAFTER_VERSION,
        "verifier_version": VERIFIER_VERSION,
        "cards": len(cards),
        "by_family": dict(sorted(Counter(c.family.value for c in cards).items())),
        "by_behavior": dict(sorted(Counter(c.expected_behavior.value for c in cards).items())),
        "by_review": dict(sorted(Counter(c.review.value for c in cards).items())),
        "verifiable": sum(c.verifiable for c in cards),
        "gated_family_verifiable": dict(sorted(Counter(c.family.value for c in gated).items())),
        "human_reviewed": sum(c.review == ReviewState.HUMAN for c in cards),
        "selftest": {
            "usable_cards": sum(c.verifiable for c in cards),
            "positives": rep.positives,
            "positive_rate": round(rep.positive_rate, 4),
            "negatives": rep.negatives,
            "negative_rejection_rate": round(rep.negative_rejection_rate, 4),
            "false_accepts_by_kind": dict(Counter(k for _, k in rep.false_accepts)),
        },
        "note": "counts only; questions, references and facts are private (final test set)",
    }
    print(json.dumps(summary, indent=1))
    if args.summary:
        Path(args.summary).write_text(json.dumps(summary, indent=1) + "\n")
    return 0


def _review(args: argparse.Namespace) -> int:
    root, private = Path(args.squizy), _private(args)
    items = {i.question_id: i for i in load_storyboards(root)}
    rows = _load_cards(private / "cards.jsonl")
    lines = ["# Fact-card review sheet (PRIVATE: contains the final-test questions)", ""]
    order = sorted(
        rows.values(), key=lambda r: (r["card"]["review"] != "flagged", r["card"]["family"])
    )
    for r in order:
        c, it = r["card"], items.get(r["card"]["question_id"])
        if it is None:
            continue
        lines += [
            f"## [{c['review'].upper()}] {it.storyboard} #{it.index} — {c['family']} "
            f"/ {c['expected_behavior']}",
            f"- id `{c['question_id']}`  workspace: {', '.join(it.workspaces)}"
            + (f"  documents: {', '.join(it.documents)}" if it.documents else ""),
            f"- **Q:** {it.question}",
            f"- **Reference:** {it.reference[:500]}",
            "- **Required facts:** "
            + ("; ".join(f"`{f['kind']}:{f['value']}`" for f in c["required_facts"]) or "(none)"),
            f"- **Forbidden:** {c['forbidden']}   **Evidence docs:** {c['evidence_docs']}",
            f"- **Grounding:** ungrounded={r['grounding']['ungrounded']} "
            f"issues={r['grounding']['issues']}",
            f"- **Notes:** {c['notes']}",
            "- [ ] behaviour ok  [ ] facts ok  [ ] evidence ok  [ ] family ok"
            "   decision: accept / fix / drop",
            "",
        ]
    (private / "review-sheet.md").write_text("\n".join(lines))
    print(f"wrote {private / 'review-sheet.md'} ({len(order)} cards)")
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="ee-aviator")
    sub = p.add_subparsers(dest="command", required=True)
    for name, fn in (
        ("inventory", _inventory),
        ("draft-cards", _draft),
        ("selftest", _selftest),
        ("review", _review),
        ("reground", _reground),
    ):
        s = sub.add_parser(name)
        s.add_argument("--squizy", default="/home/kartheek/squizy/squizy")
        s.add_argument("--private", default=None)
        s.set_defaults(func=fn)
        if name == "selftest":
            s.add_argument("--summary", default=None)
        if name == "draft-cards":
            s.add_argument("--llm", choices=["fake", "vertex"], default="vertex")
            s.add_argument("--workers", type=int, default=4)
            s.add_argument("--limit", type=int, default=0)
            s.add_argument("--summary", default=None)
    args = p.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    sys.exit(main())
