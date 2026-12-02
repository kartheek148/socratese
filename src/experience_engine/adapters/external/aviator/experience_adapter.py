"""Experimental adapter: applies experiences to requests sent to a frozen Content Aviator.

Aviator is not modified. The adapter changes only the message text, from fixed reviewed templates:
the `where` scope, the thread id convention, the caller tag and every other request field are the
same as the baseline's. A guidance experience prepends template text; a retry experience re-asks
once, only when the recorded first answer was a decline. Every run is recorded as `ca-exp/1`
(ids, hashes, counts, verdicts; never question or answer text) and charged to a token budget that
stops the experiment at its cap.
"""

import json
import threading
from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

from pydantic import ValidationError

from experience_engine.adapters.external.aviator.client import (
    AviatorClient,
    ChatResult,
    Usage,
    UsageReader,
)
from experience_engine.adapters.external.aviator.runner import (
    Job,
    PilotQuestion,
    build_record,
    where_of,
)
from experience_engine.bench.rag_features import keyword_query
from experience_engine.domain.ca_exp import Arm, CaRunRecord, UsageSource, run_id
from experience_engine.domain.ca_experience import QuestionFeatures
from experience_engine.memory.rag_experience import Plan, estimate_tokens, retry_text

# worst-case planning cost of one run: guidance runs on large workspaces averaged ~190k tokens
RESERVE_PER_RUN = 200_000


class BudgetExceeded(Exception):
    pass


class BudgetMeter:
    """Hard token cap shared by every stage; persisted so a restart cannot spend it twice."""

    def __init__(self, cap: int, ledger: Path) -> None:
        self.cap = cap
        self._ledger = ledger
        self._lock = threading.Lock()
        self.entries: list[dict[str, object]] = (
            json.loads(ledger.read_text()) if ledger.exists() else []
        )

    @property
    def spent(self) -> int:
        return sum(int(e["tokens"]) for e in self.entries)  # type: ignore[call-overload]

    def charge(self, stage: str, tokens: int, runs: int) -> None:
        with self._lock:
            self.entries.append({"stage": stage, "tokens": tokens, "runs": runs})
            self._ledger.write_text(json.dumps(self.entries, indent=1))

    def check(self, reserve: int = 0) -> None:
        if self.spent + reserve > self.cap:
            raise BudgetExceeded(f"spent {self.spent:,} + reserve {reserve:,} exceeds {self.cap:,}")


@dataclass(frozen=True)
class ExpJob:
    question: PilotQuestion
    features: QuestionFeatures
    arm: Arm  # B or N
    candidate_id: str
    bundle_hash: str
    repetition: int
    plan: Plan  # what to send
    first: CaRunRecord | None = None  # retry policies replay this recorded first call


class ExperimentRunner:
    def __init__(
        self,
        client: AviatorClient,
        usage: UsageReader,
        *,
        stems_by_doc_id: dict[str, str],
        base_cfg_hash: str,
        protocol_hash: str,
        records_path: Path,
        raw_path: Path,
        meter: BudgetMeter,
        stage: str,
        workers: int = 4,
        batch: int = 24,
        caller_prefix: str = "capm2",
        on_batch: Callable[[int, int], None] | None = None,
    ) -> None:
        self._c, self._u = client, usage
        self._stems, self._cfg, self._proto = stems_by_doc_id, base_cfg_hash, protocol_hash
        self._rec, self._raw, self._meter, self._stage = records_path, raw_path, meter, stage
        self._workers, self._batch, self._prefix, self._on = workers, batch, caller_prefix, on_batch

    def _cfg_for(self, job: ExpJob) -> str:
        import hashlib

        blob = f"{self._cfg}|{self._proto}|{job.candidate_id}|{job.bundle_hash}"
        return hashlib.sha256(blob.encode()).hexdigest()

    def _load(self) -> dict[str, CaRunRecord]:
        done: dict[str, CaRunRecord] = {}
        if self._rec.exists():
            for line in self._rec.read_text().splitlines():
                if line.strip():
                    try:
                        r = CaRunRecord.model_validate_json(line)
                    except ValidationError:
                        continue
                    done[r.run_id] = r
        return done

    def run(self, jobs: list[ExpJob]) -> list[CaRunRecord]:
        done = self._load()
        ids = {
            id(j): run_id(j.question.question_id, j.arm, j.repetition, self._cfg_for(j))
            for j in jobs
        }
        todo = [j for j in jobs if ids[id(j)] not in done]
        for start in range(0, len(todo), self._batch):
            part = todo[start : start + self._batch]
            self._meter.check(reserve=len(part) * RESERVE_PER_RUN)
            with ThreadPoolExecutor(self._workers) as pool:
                results = list(pool.map(self._ask, part, [ids[id(j)] for j in part]))
            prefix = f"{self._prefix}-"
            usage = self._u.usage_by_caller(prefix.rstrip("-"))
            charged = 0
            with self._rec.open("a") as fh, self._raw.open("a") as raw:
                for job, rid, res, extra_latency in results:
                    rec = self._record(job, rid, res, usage, extra_latency)
                    done[rid] = rec
                    own = usage.get(f"{self._prefix}-{rid[:20]}")
                    charged += (own.tokens_in + own.tokens_out) if own else 0
                    fh.write(rec.model_dump_json() + "\n")
                    raw.write(
                        json.dumps({"run_id": rid, "answer": res.raw_result if res else None})
                        + "\n"
                    )
            self._meter.charge(self._stage, charged, len(part))
            if self._on:
                self._on(min(start + self._batch, len(todo)), len(todo))
        return [
            done[run_id(j.question.question_id, j.arm, j.repetition, self._cfg_for(j))]
            for j in jobs
        ]

    def _ask(self, job: ExpJob, rid: str) -> tuple[ExpJob, str, ChatResult | None, int]:
        q = job.question
        first = job.first
        if first is not None and first.termination != "DECLINED":
            return job, rid, None, 0  # replayed first call stands: no retry, nothing sent
        message = job.plan.first_message
        if first is not None:
            message = retry_text(job.plan.retry_template or "", q.text, keyword_query(q.text))
        thread = f"{rid[:8]}-0000-4000-8000-{rid[8:20]}"
        res = self._c.chat(
            message,
            where_of(q),
            thread_id=thread,
            caller=f"{self._prefix}-{rid[:20]}",
            stems_by_doc_id=self._stems,
        )
        return job, rid, res, first.latency_ms if first else 0

    def _record(
        self,
        job: ExpJob,
        rid: str,
        res: ChatResult | None,
        usage: Mapping[str, Usage],
        extra_latency: int,
    ) -> CaRunRecord:
        cfg = self._cfg_for(job)
        first = job.first
        meta = {
            "candidate_id": job.candidate_id,
            "bundle_hash": job.bundle_hash,
            "applied_experience_ids": list(job.plan.applied_ids),
            "guidance_tokens": job.plan.guidance_tokens,
        }
        if first is not None and res is None:  # replayed, not retried
            return first.model_copy(
                update={
                    "run_id": rid,
                    "arm": job.arm,
                    "repetition": job.repetition,
                    "config_hash": cfg,
                    "retry_of": first.run_id,
                    "retried": False,
                    "first_call_tokens_in": first.tokens_in,
                    "applied_experience_ids": [],
                    "candidate_id": job.candidate_id,
                    "bundle_hash": job.bundle_hash,
                    "guidance_tokens": 0,
                }
            )
        assert res is not None
        caller = f"{self._prefix}-{rid[:20]}"
        thread = f"{rid[:8]}-0000-4000-8000-{rid[8:20]}"
        pj = Job(job.question, job.arm, job.repetition, rid, thread, caller)
        rec = build_record(pj, res, usage.get(caller), cfg).model_copy(update=meta)
        if first is None:
            return rec
        tin = None if rec.tokens_in is None else rec.tokens_in + (first.tokens_in or 0)
        tout = None if rec.tokens_out is None else rec.tokens_out + (first.tokens_out or 0)
        return rec.model_copy(
            update={
                "tokens_in": tin,
                "tokens_out": tout,
                "llm_requests": (rec.llm_requests or 0) + (first.llm_requests or 0),
                "latency_ms": rec.latency_ms + extra_latency,
                "retry_of": first.run_id,
                "retried": True,
                "first_call_tokens_in": first.tokens_in,
                "usage_source": rec.usage_source if tin is not None else UsageSource.MISSING,
            }
        )


__all__ = ["BudgetExceeded", "BudgetMeter", "ExpJob", "ExperimentRunner", "estimate_tokens"]
