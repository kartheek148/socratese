"""Candidate mining for RAG procedural experiences from DISCOVERY traces (CA-M2-EXP, pure).

The miner never invents a procedure: it decides which entries of a reviewed catalogue are
supported by the discovery evidence. It receives only structural features, outcomes and ids (no
text, no documents, no other split), applies pre-registered admission thresholds, and returns every
decision, including rejections with their reasons, so the report can show what was *not* learned.
"""

from collections import defaultdict
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from experience_engine.domain.ca_experience import Mechanism, QuestionFeatures

MINER_VERSION = "rag-miner/1"
MIN_SUPPORT = 8  # applicable discovery tasks
MIN_FEATURE_GAP = 0.15  # applicable success must be this far below the rest
MIN_DECLINE_SHARE = 0.25  # declines among failed runs
MAX_APPLICABLE_SUCCESS = 0.85  # no headroom above this
VERIFIED = "VERIFIED_SUCCESS"


@dataclass(frozen=True)
class MiningRow:
    run_id: str
    task_id: str
    features: QuestionFeatures
    status: str
    termination: str


@dataclass(frozen=True)
class MinerSpec:
    spec_id: str
    mechanism: str  # "feature_gap" | "decline_share"
    applies: Callable[[QuestionFeatures], bool]


@dataclass(frozen=True)
class Candidate:
    spec_id: str
    admitted: bool
    reasons: list[str]
    mechanism: Mechanism
    applicable_task_ids: list[str]
    source_run_ids: list[str]


def _task_rates(rows: Sequence[MiningRow]) -> dict[str, float]:
    by: dict[str, list[bool]] = defaultdict(list)
    for r in rows:
        by[r.task_id].append(r.status == VERIFIED)
    return {t: sum(v) / len(v) for t, v in sorted(by.items())}


def _mean(values: list[float]) -> float | None:
    return sum(values) / len(values) if values else None


def mine(rows: Sequence[MiningRow], specs: Sequence[MinerSpec]) -> list[Candidate]:
    rows = sorted(rows, key=lambda r: (r.task_id, r.run_id))
    out: list[Candidate] = []
    failed = [r for r in rows if r.status != VERIFIED]
    for spec in specs:
        app_rows = [r for r in rows if spec.applies(r.features)]
        app_ids = sorted({r.task_id for r in app_rows})
        rest_ids = sorted({r.task_id for r in rows} - set(app_ids))
        rates = _task_rates(rows)
        app_success = _mean([rates[t] for t in app_ids])
        rest_success = _mean([rates[t] for t in rest_ids])
        declines = sum(1 for r in failed if r.termination == "DECLINED")
        decline_share = declines / len(failed) if failed else None
        reasons: list[str] = []
        if len(app_ids) < MIN_SUPPORT:
            reasons.append(f"support {len(app_ids)} applicable tasks < {MIN_SUPPORT}")
        if app_success is not None and app_success > MAX_APPLICABLE_SUCCESS:
            reasons.append(f"applicable success {app_success:.0%} > {MAX_APPLICABLE_SUCCESS:.0%}")
        if spec.mechanism == "feature_gap":
            gap_ok = (
                app_success is not None
                and rest_success is not None
                and rest_success - app_success >= MIN_FEATURE_GAP
            )
            if not gap_ok:
                reasons.append(
                    "mechanism not supported: applicable tasks are not at least "
                    f"{MIN_FEATURE_GAP:.0%} less successful than the rest"
                )
        else:
            if decline_share is None or decline_share < MIN_DECLINE_SHARE:
                reasons.append(
                    f"mechanism not supported: declines are below {MIN_DECLINE_SHARE:.0%} "
                    "of failed runs"
                )
        out.append(
            Candidate(
                spec_id=spec.spec_id,
                admitted=not reasons,
                reasons=reasons or ["admitted"],
                mechanism=Mechanism(
                    check=spec.mechanism,
                    applicable_tasks=len(app_ids),
                    applicable_success=app_success,
                    rest_success=rest_success,
                    decline_share_of_failures=decline_share,
                ),
                applicable_task_ids=app_ids,
                source_run_ids=sorted(r.run_id for r in app_rows)
                or sorted(r.run_id for r in rows)[:1],
            )
        )
    return out
