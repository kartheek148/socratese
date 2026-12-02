"""ee-aviator: the Content Aviator benchmark tooling (CA-M1b).

  ee-aviator inventory   --squizy DIR                      counts by family (no text printed)
  ee-aviator draft-cards --squizy DIR --private DIR [--llm vertex|fake] [--workers N] [--limit N]
  ee-aviator selftest    --squizy DIR --private DIR        verifier self-tests on the drafted cards
  ee-aviator review      --squizy DIR --private DIR        write the human review sheet
  ee-aviator generate    --squizy DIR --private DIR [--scale 1.0]   synthetic questions + manifest
  ee-aviator reground    --squizy DIR --private DIR        re-apply anchoring/grounding (no model)
  ee-aviator ingest      --base-url URL [--workspace NAME ...] [--all]   load documents into Aviator
  ee-aviator pilot       --base-url URL --prefix P [--per-family N]      baseline arms A and A'
  ee-aviator spotcheck   --prefix P [--n 80]                            LLM judge vs verifier
  ee-aviator reverify    --prefix P                                      recompute verdicts
  ee-aviator report      --records FILE [--token-cap N] [--out FILE]     summary + go/stop gate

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
from experience_engine.adapters.external.aviator.generator import GENERATOR_VERSION, generate
from experience_engine.bench.rag_corpus import load_squizy_corpus
from experience_engine.bench.rag_grounding import anchor_to_reference, ground_card
from experience_engine.bench.rag_inventory import QuestionItem, load_storyboards, summarise
from experience_engine.bench.rag_selftest import selftest
from experience_engine.bench.rag_splits import ManifestEntry, assign_split, leakage_violations
from experience_engine.bench.rag_verifier import VERIFIER_VERSION
from experience_engine.domain.rag import (
    LEARNABLE_FAMILIES,
    CardSource,
    FactCard,
    Family,
    ReviewState,
    Split,
)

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
    synthetic = private / "synthetic.jsonl"
    n_syn = 0
    if synthetic.exists():
        srows = [json.loads(x) for x in synthetic.read_text().splitlines() if x.strip()]
        for row in srows:
            card, _g = ground_card(
                FactCard.model_validate(row["card"]),
                corpus,
                [row["documents"][0]],
                list(row["documents"][1:]),
            )
            row["card"] = card.model_dump(mode="json")
            row["usable"] = card.review != ReviewState.FLAGGED
            n_syn += 1
        synthetic.write_text("".join(json.dumps(r, sort_keys=True) + "\n" for r in srows))
    print(f"re-grounded {len(out)} cards and {n_syn} synthetic cards")
    return 0


def _reverify(args: argparse.Namespace) -> int:
    """Recompute verdicts from stored answers and citations (the verdict is a pure function)."""
    from experience_engine.adapters.external.aviator.runner import load_questions
    from experience_engine.bench.rag_verifier import verify
    from experience_engine.domain.ca_exp import CaRunRecord
    from experience_engine.domain.rag import RagResponse

    root, private = Path(args.squizy), _private(args)
    questions = {q.question_id: q for q in load_questions(private, load_storyboards(root))}
    answers = {
        r["run_id"]: r["answer"]
        for r in map(json.loads, (private / f"{args.prefix}-raw.jsonl").read_text().splitlines())
    }
    path = private / f"{args.prefix}-records.jsonl"
    recs = [CaRunRecord.model_validate_json(x) for x in path.read_text().splitlines() if x.strip()]
    out, changed = [], 0
    for r in recs:
        card = questions[r.question_id].card
        v = verify(
            card,
            RagResponse(
                result=answers.get(r.run_id),
                cited_documents=r.cited_documents,
                http_status=r.http_status,
                latency_ms=r.latency_ms,
            ),
        )
        new = r.model_copy(
            update={
                "status": v.status,
                "termination": v.termination.value,
                "coverage": v.coverage,
                "card_hash": card.card_hash(),
                "verifier_version": v.verifier_version,
            }
        )
        changed += new.status != r.status
        out.append(new)
    path.with_suffix(".prev.jsonl").write_text(path.read_text())
    path.write_text("".join(x.model_dump_json() + "\n" for x in out))
    print(f"re-verified {len(out)} records; {changed} verdicts changed")
    return 0


DEVELOPMENT = frozenset(
    f"Aviator Demo data - {n}"
    for n in ("NTSB-Medium Dataset", "insurance workspace V1", "Empire Clothing", "Innovate Inn V1")
)
MIN_DOC_CHARS = 1500
QUOTAS = {Split.DISCOVERY: 60, Split.VALIDATION: 40, Split.HIDDEN_TRANSFER: 40}
PER_CALL = {
    Family.LOOKUP: 3,
    Family.MULTI_HOP: 2,
    Family.COMPARE_AGGREGATE: 2,
    Family.ABSTAIN: 2,
}


def _final_test_docs(private: Path) -> frozenset[tuple[str, str]]:
    out: set[tuple[str, str]] = set()
    for r in _load_cards(private / "cards.jsonl").values():
        c = r["card"]
        out |= {(c["workspace"], d) for d in c["evidence_docs"]}
        for w in {c["workspace"]}:
            out |= {(w, d) for d in c["scope_documents"]}
    return frozenset(out)


def _generate(args: argparse.Namespace) -> int:
    import hashlib
    import random

    from experience_engine.eval_cli import _build_llm

    root, private = Path(args.squizy), _private(args)
    corpus = load_squizy_corpus(root)
    items = load_storyboards(root)
    human = [i.question for i in items]
    final_docs = _final_test_docs(private)
    out_path = private / "synthetic.jsonl"
    rows = (
        [json.loads(x) for x in out_path.read_text().splitlines() if x.strip()]
        if out_path.exists()
        else []
    )
    rows = [r for r in rows if r.get("generator") == GENERATOR_VERSION]
    have: Counter[tuple[str, str]] = Counter(
        (r["split"], r["card"]["family"]) for r in rows if r["usable"]
    )
    llm, _d, model = _build_llm(args.llm, 0)
    quota = {k: int(v * args.scale) for k, v in QUOTAS.items()}
    pools: dict[tuple[Split, str], list[tuple[str, str]]] = {}
    for w in sorted(corpus.texts):
        for stem, text in sorted(corpus.texts[w].items()):
            if len(text) < MIN_DOC_CHARS:
                continue
            split, _kind = assign_split(
                w, stem, development=DEVELOPMENT, final_test_docs=final_docs
            )
            pools.setdefault((split, w), []).append((w, stem))
    rng = random.Random(args.seed)
    for docs in pools.values():
        rng.shuffle(docs)
    totals = [0, 0]
    seen_text = {r["card"]["question_sha256"] for r in rows}
    used: set[tuple[str, ...]] = {tuple(r["documents"]) for r in rows}

    for round_no in range(args.max_rounds):
        jobs: list[tuple[Family, str, tuple[str, ...], Split, str | None]] = []
        for split, target in quota.items():
            for fam in PER_CALL:
                need = target - have[(split.value, fam.value)]
                if need <= 0:
                    continue
                need_docs = 2 if fam == Family.COMPARE_AGGREGATE else 1
                cand = [(k, v) for k, v in pools.items() if k[0] == split and len(v) >= need_docs]
                if not cand:
                    continue
                for _ in range(max(1, min(args.batch, -(-need // PER_CALL[fam])))):
                    (_, w), docs = cand[rng.randrange(len(cand))]
                    pick = tuple(rng.sample([s for _, s in docs], min(need_docs, len(docs))))
                    if len(pick) < need_docs or (w, *pick) in used:
                        continue
                    used.add((w, *pick))
                    kind = "new_workspace" if split == Split.HIDDEN_TRANSFER else None
                    jobs.append((fam, w, pick, split, kind))
        if not jobs:
            break

        def work(
            job: tuple[Family, str, tuple[str, ...], Split, str | None],
        ) -> list[dict[str, Any]]:
            fam, w, docs, split, kind = job
            try:
                gens, pt, ct = generate(fam, w, docs, PER_CALL[fam], corpus, llm, model, human)
            except Exception as e:  # a provider error costs one call, not the run
                return [{"error": str(e)[:200]}]
            totals[0] += pt
            totals[1] += ct
            return [
                {
                    "generator": GENERATOR_VERSION,
                    "split": split.value,
                    "transfer_kind": kind,
                    "documents": [w, *docs],
                    "question": g.question,
                    "reference": g.reference,
                    "card": g.card.model_dump(mode="json"),
                    "usable": g.grounded,
                }
                for g in gens
            ]

        with ThreadPoolExecutor(args.workers) as pool, out_path.open("a") as fh:
            for batch in pool.map(work, jobs):
                for r in batch:
                    if "error" in r or r["card"]["question_sha256"] in seen_text:
                        continue
                    seen_text.add(r["card"]["question_sha256"])
                    fh.write(json.dumps(r, sort_keys=True) + "\n")
                    rows.append(r)
                    if r["usable"]:
                        have[(r["split"], r["card"]["family"])] += 1
        print(
            f"round {round_no + 1}: "
            + json.dumps({f"{s}/{f}": n for (s, f), n in sorted(have.items())})
        )
        if all(have[(s.value, f.value)] >= quota[s] for s in quota for f in PER_CALL):
            break

    usable = [r for r in rows if r["usable"]]
    entries = [
        ManifestEntry(
            question_id=r["card"]["question_id"],
            split=Split(r["split"]),
            source=CardSource.SYNTHETIC,
            workspace=r["documents"][0],
            evidence_docs=tuple(r["documents"][1:]),
            question_sha256=r["card"]["question_sha256"],
            transfer_kind=r["transfer_kind"],
        )
        for r in usable
    ]
    for c in _load_cards(private / "cards.jsonl").values():
        card = c["card"]
        if card["review"] != "flagged":
            entries.append(
                ManifestEntry(
                    question_id=card["question_id"],
                    split=Split.FINAL_TEST,
                    source=CardSource.SQUIZY,
                    workspace=card["workspace"],
                    evidence_docs=tuple(card["evidence_docs"]),
                    question_sha256=card["question_sha256"],
                )
            )
    violations = leakage_violations(entries)
    summary = {
        "generator_version": GENERATOR_VERSION,
        "generated": len(rows),
        "usable": len(usable),
        "by_split_family": {f"{s}/{f}": n for (s, f), n in sorted(have.items())},
        "quotas_per_family": {k.value: v for k, v in quota.items()},
        "leakage_violations": len(violations),
        "leakage_examples": violations[:5],
        "tokens_this_run": {"prompt": totals[0], "completion": totals[1]},
        "manifest_sha256": hashlib.sha256(
            "\n".join(sorted(f"{e.split.value}|{e.question_id}" for e in entries)).encode()
        ).hexdigest(),
    }
    print(json.dumps(summary, indent=1))
    if args.summary:
        Path(args.summary).write_text(json.dumps(summary, indent=1) + "\n")
    return 1 if violations else 0


FROZEN_SETTINGS: dict[str, object] = {
    "provider": "google_genai",
    "model": "gemini-3.5-flash-lite",
    "temperature": 0.0,
    "embeddings": "text-multilingual-embedding-002",
    "rag_default_limit": 20,
    "planner": True,
    "aviator_commit": "0bacebd9",
}
DEFAULT_SKIP = ("Aviator Demo data - NTSB-Medium Dataset",)


def _image_id(container: str) -> str:
    import subprocess

    out = subprocess.run(
        ["docker", "inspect", "-f", "{{.Image}}", container], capture_output=True, text=True
    )
    return out.stdout.strip() or "unknown"


def _stems_by_doc_id(corpus: Any) -> dict[str, str]:
    from experience_engine.adapters.external.aviator.client import document_id

    return {document_id(w, stem): stem for w, docs in corpus.texts.items() for stem in docs}


def _ingest(args: argparse.Namespace) -> int:
    import time

    from experience_engine.adapters.external.aviator.client import (
        AviatorClient,
        UsageReader,
        document_id,
        workspace_id,
    )

    corpus = load_squizy_corpus(Path(args.squizy))
    names = args.workspace or [w for w in corpus.workspaces() if args.all or w not in DEFAULT_SKIP]
    client, usage = AviatorClient(args.base_url, timeout=120), UsageReader(args.db_container)
    present = usage.chunk_documents()
    jobs = [
        (workspace_id(w), document_id(w, stem), text)
        for w in names
        for stem, text in sorted(corpus.texts[w].items())
        if present.get(workspace_id(w), 0) == 0 or args.force
    ]
    print(f"{len(names)} workspaces, {len(jobs)} documents to send")
    with ThreadPoolExecutor(args.workers) as pool:
        codes = list(pool.map(lambda j: client.ingest(*j), jobs))
    bad = [c for c in codes if c != 202]
    print(f"sent {len(codes)} documents, {len(bad)} not accepted")
    expected = {workspace_id(w): len(corpus.texts[w]) for w in names}
    deadline = time.monotonic() + args.wait
    while time.monotonic() < deadline:
        have = usage.chunk_documents()
        missing = {k: v - have.get(k, 0) for k, v in expected.items() if have.get(k, 0) < v}
        print(f"embedded documents missing: {sum(missing.values())}")
        if not missing:
            return 0
        time.sleep(15)
    return 1 if bad or missing else 0


def _pilot(args: argparse.Namespace) -> int:
    from experience_engine.adapters.external.aviator.client import (
        AviatorClient,
        UsageReader,
        config_fingerprint,
    )
    from experience_engine.adapters.external.aviator.runner import (
        load_questions,
        make_jobs,
        resolve_scope,
        run_pilot,
        sample,
        split_of,
    )
    from experience_engine.domain.ca_exp import Arm, config_hash

    root, private = Path(args.squizy), _private(args)
    corpus = load_squizy_corpus(root)
    questions = sample(
        resolve_scope(load_questions(private, load_storyboards(root)), corpus),
        per_family_synthetic=args.per_family,
        seed=args.seed,
    )
    if args.extra_per_family:
        base_ids = {q.question_id for q in questions}
        extra = sample(
            resolve_scope(load_questions(private, load_storyboards(root)), corpus),
            per_family_synthetic=args.extra_per_family,
            seed=args.seed,
        )
        skip = tuple(args.extra_exclude or ())
        questions += [
            q
            for q in extra
            if q.question_id not in base_ids
            and q.card.source == CardSource.SYNTHETIC
            and (not args.extra_splits or split_of(q.card) in args.extra_splits)
            and not any(w in q.card.workspace for w in skip)
        ]
        questions = sorted(questions, key=lambda q: q.question_id)
    if args.limit:
        questions = questions[: args.limit]
    cfg = config_hash(config_fingerprint(args.image_id or _image_id("ca-aviator"), FROZEN_SETTINGS))
    jobs = make_jobs(questions, [Arm.A, Arm.A_PRIME], cfg, args.prefix)
    print(f"{len(questions)} questions, {len(jobs)} runs, config {cfg[:12]}")
    recs = run_pilot(
        AviatorClient(args.base_url),
        UsageReader(args.db_container),
        jobs,
        stems_by_doc_id=_stems_by_doc_id(corpus),
        cfg_hash=cfg,
        records_path=private / f"{args.prefix}-records.jsonl",
        raw_path=private / f"{args.prefix}-raw.jsonl",
        workers=args.workers,
        on_batch=lambda done, total: print(f"  {done}/{total} runs"),
    )
    print(f"{len(recs)} records in {private / (args.prefix + '-records.jsonl')}")
    return 0


def _report(args: argparse.Namespace) -> int:
    from experience_engine.domain.ca_exp import CaRunRecord
    from experience_engine.evaluation.rag_pilot import evaluate_gate, render, summarize

    recs = [
        CaRunRecord.model_validate_json(x)
        for x in Path(args.records).read_text().splitlines()
        if x.strip()
    ]
    if args.family:
        recs = [r for r in recs if r.family in args.family]
    if args.source:
        recs = [r for r in recs if r.source == args.source]
    s = summarize(recs)
    gate = evaluate_gate(
        s,
        planned_runs=args.planned_runs,
        token_cap=args.token_cap,
        spot_check_agreement=args.spot_check,
        sentinel_test_passed=args.sentinel_passed,
    )
    text = render(s, gate)
    print(text)
    if args.out:
        Path(args.out).write_text(text)
    return 0


def _spotcheck(args: argparse.Namespace) -> int:
    import random

    from experience_engine.adapters.external.aviator.judge import JUDGE_VERSION, judge
    from experience_engine.adapters.external.aviator.runner import load_questions
    from experience_engine.domain.ca_exp import CaRunRecord
    from experience_engine.eval_cli import _build_llm

    root, private = Path(args.squizy), _private(args)
    questions = {q.question_id: q for q in load_questions(private, load_storyboards(root))}
    answers = {
        r["run_id"]: r["answer"]
        for r in map(json.loads, (private / f"{args.prefix}-raw.jsonl").read_text().splitlines())
    }
    recs = [
        CaRunRecord.model_validate_json(x)
        for x in (private / f"{args.prefix}-records.jsonl").read_text().splitlines()
    ]
    recs = [r for r in recs if r.status != "UNKNOWN" and r.run_id in answers]
    rng = random.Random(args.seed)
    by_status: dict[str, list[CaRunRecord]] = {}
    for r in sorted(recs, key=lambda r: r.run_id):
        by_status.setdefault("ok" if r.status == "VERIFIED_SUCCESS" else "not_ok", []).append(r)
    chosen = []
    for group in by_status.values():
        rng.shuffle(group)
        chosen += group[: args.n // 2]
    llm, _d, model = _build_llm("vertex", 0)

    def work(r: CaRunRecord) -> tuple[CaRunRecord, bool | None]:
        q = questions[r.question_id]
        return r, judge(llm, model, q.card, q.text, answers[r.run_id] or "")

    with ThreadPoolExecutor(args.workers) as pool:
        out = list(pool.map(work, chosen))
    scored = [(r, j) for r, j in out if j is not None]
    agree = [(r.status == "VERIFIED_SUCCESS") == j for r, j in scored]
    disagreements = [
        {"run_id": r.run_id, "family": r.family, "verifier": r.status, "judge_correct": j}
        for r, j in scored
        if (r.status == "VERIFIED_SUCCESS") != j
    ]
    (private / f"{args.prefix}-spotcheck.json").write_text(json.dumps(disagreements, indent=1))
    summary = {
        "judge_version": JUDGE_VERSION,
        "sampled": len(chosen),
        "judged": len(scored),
        "agreement": sum(agree) / max(1, len(agree)),
        "disagreements": len(disagreements),
        "by_family": {
            f: {
                "n": sum(1 for r, _ in scored if r.family == f),
                "agree": sum(
                    1 for r, j in scored if r.family == f and (r.status == "VERIFIED_SUCCESS") == j
                ),
            }
            for f in sorted({r.family for r, _ in scored})
        },
    }
    print(json.dumps(summary, indent=1))
    if args.summary:
        Path(args.summary).write_text(json.dumps(summary, indent=1) + "\n")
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
        ("generate", _generate),
        ("ingest", _ingest),
        ("pilot", _pilot),
        ("report", _report),
        ("spotcheck", _spotcheck),
        ("reverify", _reverify),
    ):
        s = sub.add_parser(name)
        s.add_argument("--squizy", default="/home/kartheek/squizy/squizy")
        s.add_argument("--private", default=None)
        s.set_defaults(func=fn)
        if name == "generate":
            s.add_argument("--llm", choices=["fake", "vertex"], default="vertex")
            s.add_argument("--workers", type=int, default=6)
            s.add_argument("--scale", type=float, default=1.0)
            s.add_argument("--batch", type=int, default=12)
            s.add_argument("--max-rounds", type=int, default=12)
            s.add_argument("--seed", type=int, default=20261202)
            s.add_argument("--summary", default=None)
        if name in {"ingest", "pilot"}:
            s.add_argument("--base-url", default="http://127.0.0.1:33000")
            s.add_argument("--db-container", default="ca-db")
            s.add_argument("--workers", type=int, default=4)
        if name == "ingest":
            s.add_argument("--workspace", action="append", default=None)
            s.add_argument(
                "--all", action="store_true", help="include the 865-document NTSB-Medium"
            )
            s.add_argument("--force", action="store_true")
            s.add_argument("--wait", type=int, default=900)
        if name == "pilot":
            s.add_argument("--prefix", required=True)
            s.add_argument("--per-family", type=int, default=20)
            s.add_argument("--seed", type=int, default=20261203)
            s.add_argument("--limit", type=int, default=0)
            s.add_argument("--image-id", default=None)
            s.add_argument("--extra-per-family", type=int, default=0)
            s.add_argument("--extra-exclude", action="append", default=None)
            s.add_argument("--extra-splits", action="append", default=None)
        if name == "reverify":
            s.add_argument("--prefix", required=True)
        if name == "spotcheck":
            s.add_argument("--prefix", required=True)
            s.add_argument("--n", type=int, default=80)
            s.add_argument("--seed", type=int, default=20261204)
            s.add_argument("--workers", type=int, default=6)
            s.add_argument("--summary", default=None)
        if name == "report":
            s.add_argument("--records", required=True)
            s.add_argument("--out", default=None)
            s.add_argument("--family", action="append", default=None)
            s.add_argument("--source", default=None)
            s.add_argument("--planned-runs", type=int, default=4500)
            s.add_argument("--token-cap", type=int, default=None)
            s.add_argument("--spot-check", type=float, default=None)
            s.add_argument("--sentinel-passed", action="store_true")
        if name == "selftest":
            s.add_argument("--summary", default=None)
        if name == "draft-cards":
            s.add_argument("--llm", choices=["fake", "vertex"], default="vertex")
            s.add_argument("--workers", type=int, default=4)
            s.add_argument("--limit", type=int, default=0)
            s.add_argument("--summary", default=None)
    from experience_engine.aviator_exp import add_parsers

    add_parsers(sub)
    args = p.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    sys.exit(main())
