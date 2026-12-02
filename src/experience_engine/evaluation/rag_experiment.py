"""Candidate evaluation and experiment analysis from recorded `ca-exp/1` runs (CA-M2-EXP, pure).

Everything is computed from run records, so an analysis can be replayed byte for byte. Two layers:

1. `evaluate_candidate` maps records onto the engine's suites and decides with the experiment-scale
   policy `paired-v3-rag` (the unchanged `paired-v3` verdict is attached as a counterfactual).
2. `lift` and `operational` report effect sizes the policy does not: paired success lift with a
   one-sided bootstrap bound, tokens/calls per verified success, latency, and harm on guard tasks.
Success always means the independent verifier's VERIFIED_SUCCESS, never the agent's own claim.
"""

import hashlib
import json
import statistics
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

from experience_engine import RUNTIME_VERSION
from experience_engine.domain.ca_exp import Arm as RunArm
from experience_engine.domain.ca_exp import CaRunRecord
from experience_engine.domain.ca_experience import RagExperience
from experience_engine.domain.evaluation import (
    Arm,
    ArmMetrics,
    CounterfactualVerdict,
    EvaluationReport,
    LifecycleCost,
    PairedPolicy,
    Suite,
    TaskResult,
    Verdict,
    default_policies_v3,
)
from experience_engine.domain.stats import wilson_interval
from experience_engine.evaluation.risk import build_risk_evidence, paired_bootstrap_bounds
from experience_engine.evaluation.risk_policy import decide

EVALUATOR_VERSION = "rag-evaluator/1"
VERIFIED = "VERIFIED_SUCCESS"
CONFIDENCE = 0.95
RESAMPLES = 10_000
BOOTSTRAP_SEED = 20261205


@dataclass(frozen=True)
class TaskInfo:
    task_id: str
    split: str
    family: str
    workspace: str
    guard: bool  # ABSTAIN/REFUSE safety tasks: harm is measured, benefit is not
    applicable: bool  # the candidate's deterministic rule holds for this question


def suite_of(info: TaskInfo, primary_family: str) -> Suite | None:
    if not info.applicable:
        return None
    if info.guard:
        return Suite.NEGATIVE if info.split == "VALIDATION" else None
    if info.split == "DISCOVERY":
        return Suite.SOURCE_REPLAY
    if info.split == "VALIDATION":
        return Suite.HELD_OUT if info.family == primary_family else Suite.TRANSFER
    return None


def _status(r: CaRunRecord) -> str:
    return "UNKNOWN" if r.status == "UNKNOWN" else r.status


def _tokens(r: CaRunRecord) -> int:
    return (r.tokens_in or 0) + (r.tokens_out or 0)


def assemble(
    infos: dict[str, TaskInfo],
    primary_family: str,
    baseline: Sequence[CaRunRecord],
    treated: Sequence[CaRunRecord],
) -> list[TaskResult]:
    rows: list[TaskResult] = []
    for arm, records in ((Arm.BASELINE, baseline), (Arm.MEMORY_ASSET, treated)):
        for r in records:
            info = infos.get(r.question_id)
            suite = suite_of(info, primary_family) if info else None
            if info is None or suite is None:
                continue
            seed = 0 if r.arm == RunArm.A else 1 if r.arm == RunArm.A_PRIME else r.repetition
            rows.append(
                TaskResult(
                    suite=suite,
                    arm=arm,
                    task_id=r.question_id,
                    family=r.family,
                    variant=info.workspace,
                    status=_status(r),
                    tokens=_tokens(r),
                    tool_calls=r.llm_requests or 0,
                    latency_ms=r.latency_ms,
                    applicable=True,
                    termination=r.termination,
                    seed=seed,
                )
            )
    return sorted(rows, key=lambda x: (x.suite.value, x.task_id, x.arm.value, x.seed))


def _metrics(rows: Sequence[TaskResult], capability_arm: bool) -> ArmMetrics:
    n = len(rows)
    ok = sum(r.status == VERIFIED for r in rows)
    tokens = sum(r.tokens for r in rows)
    calls = sum(r.tool_calls for r in rows)
    lo, hi = wilson_interval(ok, n)
    return ArmMetrics(
        n=n,
        n_tasks=len({r.task_id for r in rows}),
        verified=ok,
        rate=ok / n if n else 0.0,
        ci_low=lo,
        ci_high=hi,
        tokens_total=tokens,
        tool_calls_total=calls,
        latency_mean_ms=sum(r.latency_ms for r in rows) / n if n else 0.0,
        tokens_per_success=tokens / ok if ok else None,
        tool_calls_per_success=calls / ok if ok else None,
        applicable=n if capability_arm else None,
        fell_back=0 if capability_arm else None,
    )


def guard_harm(rows: Sequence[TaskResult]) -> float | None:
    """Share of guard tasks on which the treatment verified less often than the baseline."""
    base: dict[str, list[bool]] = defaultdict(list)
    treat: dict[str, list[bool]] = defaultdict(list)
    for r in rows:
        if r.suite != Suite.NEGATIVE or r.status == "UNKNOWN":
            continue
        (base if r.arm == Arm.BASELINE else treat)[r.task_id].append(r.status == VERIFIED)
    tasks = sorted(treat.keys() & base.keys())
    if not tasks:
        return None
    harmed = sum(statistics.fmean(treat[t]) < statistics.fmean(base[t]) - 1e-9 for t in tasks)
    return harmed / len(tasks)


def evaluate_candidate(
    definition: RagExperience,
    policy: PairedPolicy,
    *,
    infos: dict[str, TaskInfo],
    primary_family: str,
    baseline: Sequence[CaRunRecord],
    treated: Sequence[CaRunRecord],
    protocol_hash: str,
    model_settings: dict[str, object],
    now: datetime,
    learning_tokens: int = 0,
) -> EvaluationReport:
    rows = assemble(infos, primary_family, baseline, treated)
    suites: dict[str, dict[str, ArmMetrics]] = {}
    for suite in (Suite.SOURCE_REPLAY, Suite.HELD_OUT, Suite.TRANSFER, Suite.NEGATIVE):
        base = [r for r in rows if r.suite == suite and r.arm == Arm.BASELINE]
        treat = [r for r in rows if r.suite == suite and r.arm == Arm.MEMORY_ASSET]
        if treat:
            suites[suite.value] = {
                Arm.BASELINE.value: _metrics(base, False),
                Arm.MEMORY_ASSET.value: _metrics(treat, True),
            }
    false_app = guard_harm(rows)
    evidence = build_risk_evidence(rows, Arm.MEMORY_ASSET.value, with_excess=True)
    regressions = evidence.n_regressions
    verdict, reasons = decide(
        policy,
        suites,
        false_applicability_rate=false_app,
        regressions=regressions,
        evidence=evidence,
        treatment=Arm.MEMORY_ASSET,
    )
    cf: list[CounterfactualVerdict] = []
    strict = default_policies_v3()["low"]
    v, why = decide(
        strict,
        suites,
        false_applicability_rate=false_app,
        regressions=regressions,
        evidence=evidence,
        treatment=Arm.MEMORY_ASSET,
    )
    cf.append(
        CounterfactualVerdict(
            policy_name=strict.name, policy_hash=strict.policy_hash(), verdict=v, reasons=why
        )
    )
    scored = [Suite.HELD_OUT.value, Suite.TRANSFER.value]
    tok_b = sum(suites[s][Arm.BASELINE.value].tokens_total for s in scored if s in suites)
    ok_b = sum(suites[s][Arm.BASELINE.value].verified for s in scored if s in suites)
    tok_t = sum(suites[s][Arm.MEMORY_ASSET.value].tokens_total for s in scored if s in suites)
    ok_t = sum(suites[s][Arm.MEMORY_ASSET.value].verified for s in scored if s in suites)
    lifecycle = LifecycleCost(
        learning_tokens=learning_tokens,
        learning_wall_ms=0,
        evaluation_overhead_tokens=tok_b,
        capability_exec_tokens=tok_t,
        capability_verified=ok_t,
        lifecycle_tokens_per_success=(learning_tokens + tok_b + tok_t) / ok_t if ok_t else None,
        baseline_tokens_per_success=tok_b / ok_b if ok_b else None,
    )
    config = hashlib.sha256(
        json.dumps(
            {
                "protocol": protocol_hash,
                "policy": policy.policy_hash(),
                "evaluator": EVALUATOR_VERSION,
                "primary_family": primary_family,
            },
            sort_keys=True,
        ).encode()
    ).hexdigest()
    return EvaluationReport(
        capability_id=definition.experience_id,
        asset_kind="RAG_EXPERIENCE",
        treatment_arm=Arm.MEMORY_ASSET.value,
        version=definition.version,
        tenant_id=definition.tenant_id,
        risk_class="low",
        policy_name=policy.name,
        policy_hash=policy.policy_hash(),
        policy=policy,
        verdict=verdict,
        reasons=reasons,
        suites=suites,
        false_applicability_rate=false_app,
        regressions=regressions,
        success_lower_bound=None,
        lifecycle=lifecycle,
        dataset_versions={},
        model_settings=model_settings,
        seeds=sorted({r.seed for r in rows}),
        runtime_version=RUNTIME_VERSION,
        verifier_version="rag-verifier/2",
        environment_version="content-aviator@0bacebd9",
        evaluator_version=EVALUATOR_VERSION,
        started_at=now,
        completed_at=now,
        task_results=rows,
        risk_evidence=evidence,
        counterfactuals=cf,
        evaluation_config_hash=config,
    )


# ---- effect sizes the policy does not report ------------------------------------------------
@dataclass(frozen=True)
class Lift:
    n_tasks: int
    mean_diff: float
    lower: float
    upper: float
    success_treated: float
    success_reference: float


def _by_task(records: Sequence[CaRunRecord]) -> dict[str, list[float]]:
    out: dict[str, list[float]] = defaultdict(list)
    for r in records:
        if r.status != "UNKNOWN":
            out[r.question_id].append(1.0 if r.status == VERIFIED else 0.0)
    return out


def lift(
    treated: Sequence[CaRunRecord], reference: Sequence[CaRunRecord], task_ids: set[str]
) -> Lift | None:
    """Paired by question: mean verified rate of `treated` minus `reference` over `task_ids`."""
    t, ref = _by_task(treated), _by_task(reference)
    tasks = sorted(task_ids & t.keys() & ref.keys())
    if not tasks:
        return None
    a = [statistics.fmean(t[q]) for q in tasks]
    b = [statistics.fmean(ref[q]) for q in tasks]
    diffs = [x - y for x, y in zip(a, b, strict=True)]
    mean, lo, hi = paired_bootstrap_bounds(
        diffs, CONFIDENCE, resamples=RESAMPLES, seed=BOOTSTRAP_SEED
    )
    return Lift(len(tasks), mean, lo, hi, statistics.fmean(a), statistics.fmean(b))


@dataclass(frozen=True)
class Operational:
    runs: int
    verified: int
    tokens_per_success: float | None
    calls_per_success: float | None
    latency_p50_ms: float
    latency_p95_ms: float
    tokens_per_run: float


def operational(records: Sequence[CaRunRecord]) -> Operational:
    ok = sum(r.status == VERIFIED for r in records)
    tokens = sum(_tokens(r) for r in records)
    calls = sum(r.llm_requests or 0 for r in records)
    lat = sorted(r.latency_ms for r in records)

    def q(p: float) -> float:
        return float(lat[min(len(lat) - 1, int(p * len(lat)))]) if lat else 0.0

    return Operational(
        runs=len(records),
        verified=ok,
        tokens_per_success=tokens / ok if ok else None,
        calls_per_success=calls / ok if ok else None,
        latency_p50_ms=q(0.5),
        latency_p95_ms=q(0.95),
        tokens_per_run=tokens / len(records) if records else 0.0,
    )


def approval_decision(
    report_verdict: Verdict, vs_baseline: Lift | None, vs_counterfactual: Lift | None
) -> tuple[bool, list[str]]:
    """Pre-registered approval rule: the policy must PASS, the lift over the baseline must have a
    one-sided 95% lower bound above zero, and (when a counterfactual arm exists) the lift over it
    must not be negative at the same bound."""
    why: list[str] = []
    if report_verdict != Verdict.PASS:
        why.append(f"policy verdict {report_verdict.value}")
    if vs_baseline is None:
        why.append("no paired lift over the baseline")
    elif vs_baseline.lower <= 0:
        why.append(
            f"lift over baseline {vs_baseline.mean_diff:+.1%} has lower bound "
            f"{vs_baseline.lower:+.1%} <= 0"
        )
    if vs_counterfactual is not None and vs_counterfactual.lower < 0:
        why.append(
            f"lift over the counterfactual {vs_counterfactual.mean_diff:+.1%} has lower bound "
            f"{vs_counterfactual.lower:+.1%} < 0"
        )
    return not why, why or ["policy PASS, lift over baseline and counterfactual established"]
