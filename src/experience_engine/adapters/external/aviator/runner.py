"""CA-M1c baseline runner: ask the frozen Aviator the benchmark questions and record `ca-exp/1`.

Questions and answers are FINAL-TEST / benchmark data: the question text is read from the private
store, the raw answers are written to a private log, and the public records (`CaRunRecord`) carry
only ids, hashes, counts and verdicts. A run is identified by (question, arm, repetition, config)
so an interrupted pilot resumes without repeating or double-counting runs.
"""

import json
import random
import uuid
from collections import defaultdict
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from experience_engine.adapters.external.aviator.client import (
    AviatorClient,
    ChatResult,
    UsageReader,
    document_id,
    sha,
    workspace_id,
)
from experience_engine.bench.rag_corpus import Corpus
from experience_engine.bench.rag_inventory import QuestionItem
from experience_engine.bench.rag_verifier import VERIFIER_VERSION, verify
from experience_engine.domain.ca_exp import Arm, CaRunRecord, UsageSource, run_id
from experience_engine.domain.rag import FactCard, ReviewState, Split


def split_of(card: FactCard) -> str:
    if card.split:
        return card.split.value
    return "FINAL_TEST" if card.source.value == "squizy" else "UNASSIGNED"


@dataclass(frozen=True)
class PilotQuestion:
    question_id: str
    text: str
    card: FactCard
    documents_in_scope: tuple[str, ...]  # stems the question is scoped to; empty = whole workspace


def load_questions(
    private: Path, squizy_items: list[QuestionItem], *, include_squizy: bool = True
) -> list[PilotQuestion]:
    text_of = {i.question_id: i.question for i in squizy_items}
    out: list[PilotQuestion] = []
    cards = private / "cards.jsonl"
    if include_squizy and cards.exists():
        for line in cards.read_text().splitlines():
            if not line.strip():
                continue
            card = FactCard.model_validate(json.loads(line)["card"])
            if (
                card.verifiable
                and card.review != ReviewState.FLAGGED
                and card.question_id in text_of
            ):
                out.append(
                    PilotQuestion(
                        card.question_id,
                        text_of[card.question_id],
                        card,
                        tuple(card.scope_documents),
                    )
                )
    synthetic = private / "synthetic.jsonl"
    if synthetic.exists():
        for line in synthetic.read_text().splitlines():
            if not line.strip():
                continue
            row = json.loads(line)
            if row["usable"]:
                card = FactCard.model_validate(row["card"]).model_copy(
                    update={"split": Split(row["split"])}
                )
                out.append(PilotQuestion(card.question_id, row["question"], card, ()))
    return out


def resolve_scope(questions: list[PilotQuestion], corpus: Corpus) -> list[PilotQuestion]:
    """Map scoped questions' document names ('x.pdf') to the corpus stems ingested into Aviator.

    A question whose scope resolves to no ingested document is dropped (fail closed): asking it
    would filter on an unknown id and the empty answer would be misread as an agent failure."""
    out: list[PilotQuestion] = []
    for q in questions:
        if not q.documents_in_scope:
            out.append(q)
            continue
        stems = corpus.stems([q.card.workspace], list(q.documents_in_scope))
        if stems:
            out.append(replace(q, documents_in_scope=tuple(stems)))
    return out


def sample(
    questions: list[PilotQuestion], *, per_family_synthetic: int, seed: int
) -> list[PilotQuestion]:
    """All squizy questions; a seeded, stratified (split, family) sample of the synthetic ones."""
    keep = [q for q in questions if q.card.source.value == "squizy"]
    groups: dict[tuple[str, str], list[PilotQuestion]] = defaultdict(list)
    for q in questions:
        if q.card.source.value == "synthetic":
            groups[(split_of(q.card), q.card.family.value)].append(q)
    rng = random.Random(seed)
    for key in sorted(groups):
        pool = sorted(groups[key], key=lambda q: q.question_id)
        rng.shuffle(pool)
        keep += pool[:per_family_synthetic]
    return sorted(keep, key=lambda q: q.question_id)


@dataclass(frozen=True)
class Job:
    question: PilotQuestion
    arm: Arm
    repetition: int
    rid: str
    thread_id: str
    caller: str


def make_jobs(
    questions: list[PilotQuestion], arms: list[Arm], cfg_hash: str, caller_prefix: str
) -> list[Job]:
    jobs = []
    for q in questions:
        for arm in arms:
            rid = run_id(q.question_id, arm, 0, cfg_hash)
            thread = str(uuid.uuid5(uuid.UUID(int=0), rid))
            jobs.append(Job(q, arm, 0, rid, thread, f"{caller_prefix}-{rid[:20]}"))
    return jobs


def where_of(q: PilotQuestion) -> list[dict[str, str]]:
    ws = workspace_id(q.card.workspace)
    if q.documents_in_scope:
        return [{"documentID": document_id(q.card.workspace, s)} for s in q.documents_in_scope]
    return [{"workspaceID": ws}]


def run_pilot(
    client: AviatorClient,
    usage: UsageReader,
    jobs: list[Job],
    *,
    stems_by_doc_id: dict[str, str],
    cfg_hash: str,
    records_path: Path,
    raw_path: Path,
    workers: int = 4,
    batch: int = 48,
    on_batch: Callable[[int, int], None] | None = None,
) -> list[CaRunRecord]:
    """Runs the jobs not yet recorded; returns every record (old and new)."""
    from pydantic import ValidationError

    done: dict[str, CaRunRecord] = {}
    if records_path.exists():
        for line in records_path.read_text().splitlines():
            if line.strip():
                try:
                    rec = CaRunRecord.model_validate_json(line)
                except ValidationError:
                    continue
                done[rec.run_id] = rec
    todo = [j for j in jobs if j.rid not in done]

    def ask(job: Job) -> tuple[Job, ChatResult]:
        q = job.question
        return job, client.chat(
            q.text,
            where_of(q),
            thread_id=job.thread_id,
            caller=job.caller,
            stems_by_doc_id=stems_by_doc_id,
        )

    for start in range(0, len(todo), batch):
        part = todo[start : start + batch]
        with ThreadPoolExecutor(workers) as pool:
            results = list(pool.map(ask, part))
        prefix = part[0].caller.rsplit("-", 1)[0]
        rows = usage.usage_by_caller(prefix)
        with records_path.open("a") as rec_fh, raw_path.open("a") as raw_fh:
            for job, res in results:
                rec = build_record(job, res, rows.get(job.caller), cfg_hash)
                done[rec.run_id] = rec
                rec_fh.write(rec.model_dump_json() + "\n")
                raw_fh.write(
                    json.dumps(
                        {
                            "run_id": job.rid,
                            "answer": res.raw_result,
                            "used_query": res.used_query,
                        },
                        sort_keys=True,
                    )
                    + "\n"
                )
        if on_batch:
            on_batch(min(start + batch, len(todo)), len(todo))
    return [done[j.rid] for j in jobs if j.rid in done]


def build_record(job: Job, res: ChatResult, usage: Any, cfg_hash: str) -> CaRunRecord:
    card = job.question.card
    verdict = verify(card, res.response)
    used = res.used_query
    return CaRunRecord(
        run_id=job.rid,
        question_id=job.question.question_id,
        split=split_of(card),
        family=card.family.value,
        source=card.source.value,
        arm=job.arm,
        repetition=job.repetition,
        config_hash=cfg_hash,
        card_hash=card.card_hash(),
        verifier_version=VERIFIER_VERSION,
        status=verdict.status,
        termination=verdict.termination.value,
        coverage=verdict.coverage,
        http_status=res.response.http_status,
        latency_ms=res.response.latency_ms,
        tokens_in=None if usage is None else usage.tokens_in,
        tokens_out=None if usage is None else usage.tokens_out,
        llm_requests=None if usage is None else usage.llm_requests,
        usage_source=UsageSource.MISSING if usage is None else UsageSource.USAGE_TABLE,
        cited_documents=res.response.cited_documents,
        used_query_words=None if used is None else len(used.split()),
        used_query_sha256=None if used is None else sha(used),
        answer_sha256=None if res.raw_result is None else sha(res.raw_result),
        thread_id=job.thread_id,
        caller=job.caller,
    )
