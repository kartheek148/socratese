"""Exploratory replay of recorded evaluations under `paired-v3` (pure).

EXPLORATORY: `paired-v3` was designed after the M6.5 data existed. Two analyses, both offline:

* `replay_reports`: what the recorded gate evidence says under `paired-v3` (what it can and cannot
  show at that evidence size) next to the recorded verdict;
* `excess_check`: the replicate-calibrated excess statistic on recorded *comparison* rows, with two
  baseline draws per task. A second run of the baseline arm must show about zero excess (it is a
  no-op), which checks the estimator on real, non-simulated draws.
"""

import statistics
from collections.abc import Sequence
from dataclasses import dataclass

from experience_engine.domain.evaluation import (
    Arm,
    EvaluationReport,
    PairedPolicy,
    Suite,
    TaskResult,
    default_policies_v3,
)
from experience_engine.domain.experiment import RunRow
from experience_engine.evaluation.power import required_tasks
from experience_engine.evaluation.risk import (
    build_excess_evidence,
    build_risk_evidence,
    paired_bootstrap_bounds,
)
from experience_engine.evaluation.risk_policy import (
    decide,
    excess_regression_gate,
    paired_noninferiority_gate,
)


@dataclass(frozen=True)
class ReplayRow:
    asset: str
    kind: str
    family: str
    recorded_policy: str
    recorded_verdict: str
    recorded_reason: str
    n_paired: int
    seeds: int
    mean_diff: float | None
    lo: float | None
    hi: float | None
    ni_status: str
    excess_status: str
    v3_verdict: str
    v3_reason: str
    tasks_for_power: int | None


def _family(report: EvaluationReport) -> str:
    return next((r.family for r in report.task_results if r.suite == Suite.HELD_OUT), "")


def replay_reports(reports: Sequence[EvaluationReport]) -> list[ReplayRow]:
    out: list[ReplayRow] = []
    policies = default_policies_v3()
    for rep in sorted(reports, key=lambda r: (r.asset_kind, r.capability_id)):
        policy: PairedPolicy = policies[rep.risk_class]
        treatment = Arm(rep.treatment_arm)
        ev = build_risk_evidence(rep.task_results, treatment.value, with_excess=True)
        ni = paired_noninferiority_gate(policy, ev)
        ex = excess_regression_gate(policy, ev)
        diffs = ev.paired_diffs
        mean = lo = hi = None
        need = None
        if diffs:
            mean, lo, hi = paired_bootstrap_bounds(
                diffs, policy.confidence, resamples=policy.bootstrap_resamples,
                seed=policy.bootstrap_seed,
            )  # fmt: skip
            sd = statistics.pstdev(diffs) if len(diffs) > 1 else 0.0
            if sd > 0 and mean + policy.noninferiority_margin > 0:
                need = required_tasks(mean, sd, margin=policy.noninferiority_margin)
        if rep.early_stopped:
            v3_verdict, v3_reason = "(early stop)", rep.reasons[0] if rep.reasons else ""
        else:
            v, why = decide(
                policy, rep.suites, false_applicability_rate=rep.false_applicability_rate,
                regressions=rep.regressions, evidence=ev, treatment=treatment,
            )  # fmt: skip
            v3_verdict, v3_reason = v.value, why[0] if why else ""
        out.append(
            ReplayRow(
                asset=rep.capability_id, kind=rep.asset_kind, family=_family(rep),
                recorded_policy=rep.policy_name, recorded_verdict=rep.verdict.value,
                recorded_reason=rep.reasons[0] if rep.reasons else "", n_paired=len(diffs),
                seeds=len(rep.seeds), mean_diff=mean, lo=lo, hi=hi, ni_status=ni[0],
                excess_status=ex[0], v3_verdict=v3_verdict, v3_reason=v3_reason,
                tasks_for_power=need,
            )
        )  # fmt: skip
    return out


def render_replay(rows: Sequence[ReplayRow]) -> str:
    out = [
        "| asset | family | recorded (`default-low`) | paired tasks "
        "| paired difference [95% bounds] "
        "| tasks for 80% power at that effect | G2' | G1' | `paired-v3` |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for r in rows:
        diff = (
            "n/a" if r.mean_diff is None
            else f"{r.mean_diff:+.1%} [{r.lo:+.1%}, {r.hi:+.1%}]"
        )  # fmt: skip
        need = "n/a" if r.tasks_for_power is None else f"{r.tasks_for_power:,}"
        out.append(
            f"| {r.kind[:3]} `{r.asset[:30]}` | {r.family} | {r.recorded_verdict} | {r.n_paired} "
            f"| {diff} | {need} | {r.ni_status} | {r.excess_status} | {r.v3_verdict} |"
        )
    return "\n".join(out) + "\n"


# ---- the estimator on recorded comparison rows -------------------------------------------------
@dataclass(frozen=True)
class ExcessCheck:
    group: str
    n_tasks: int
    n_selected: int
    mean: float
    lo: float
    hi: float


def _as_results(rows: Sequence[RunRow], arm: Arm, seed: int) -> list[TaskResult]:
    return [
        TaskResult(
            suite=Suite.HELD_OUT, arm=arm, task_id=r.task_id, family=r.family, variant=r.variant,
            status=r.status, tokens=r.tokens, tool_calls=r.tool_calls, latency_ms=r.latency_ms,
            seed=seed * 100 + r.rep,
        )
        for r in rows
    ]  # fmt: skip


def excess_check(
    baseline_draws: Sequence[Sequence[RunRow]], treatment: Sequence[RunRow], *, seed: int = 20260101
) -> list[ExcessCheck]:
    """Excess of `treatment` over the baseline draws, per family and overall. Each element of
    `baseline_draws` is one full draw of the baseline (for example arm A and the empty-registry
    control F of one run); the first one only selects."""
    results: list[TaskResult] = []
    for i, draw in enumerate(baseline_draws):
        results += _as_results(draw, Arm.BASELINE, i)
    results += _as_results(treatment, Arm.CAPABILITY, 0)
    groups = sorted({r.family for r in results})
    out: list[ExcessCheck] = []
    for label in (*groups, "ALL"):
        sel = [r for r in results if label == "ALL" or r.family == label]
        ev = build_excess_evidence(sel, Arm.CAPABILITY.value)
        if not ev.excess:
            continue
        mean, lo, hi = paired_bootstrap_bounds(ev.excess, 0.95, resamples=10_000, seed=seed)
        out.append(ExcessCheck(label, len(ev.excess), ev.n_selected, mean, lo, hi))
    return out


def render_excess_check(title: str, checks: Sequence[ExcessCheck]) -> str:
    out = [
        f"**{title}**",
        "",
        "| group | tasks | baseline-solved on the selection draw | mean excess "
        "(share of tasks broken beyond the baseline's re-draw) | 95% bounds |",
        "|---|---|---|---|---|",
    ]
    for c in checks:
        out.append(
            f"| {c.group} | {c.n_tasks} | {c.n_selected} | {c.mean:+.1%} "
            f"| [{c.lo:+.1%}, {c.hi:+.1%}] |"
        )
    return "\n".join(out) + "\n"
