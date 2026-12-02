"""CA-M1c pilot analysis: baseline success, run-to-run noise, power and the go/stop gate (pure).

Inputs are `ca-exp/1` records of arm A and arm A' (two independent draws of the frozen agent on the
same questions). Nothing here judges an asset; it answers whether the benchmark can show an
improvement at all, using the same noise/power code as the earlier engine experiments.
"""

import statistics
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass

from experience_engine.domain.ca_exp import Arm, CaRunRecord
from experience_engine.evaluation.noise import NoiseRow, noise_table
from experience_engine.evaluation.power import minimum_detectable_effect, paired_sd

GATED_FAMILIES = ("F1_LOOKUP", "F2_MULTI_HOP", "F3_COMPARE_AGGREGATE", "F4_SCOPED", "F5_ABSTAIN")
SUCCESS_BAND = (0.25, 0.85)  # a family with a baseline outside it cannot show improvement
MDE_LIMIT = 0.15
MDE_TASKS = 120
MIN_PILOT_TASKS = 30  # fewer tasks give a degenerate ICC/MDE estimate (clarified after the pilot)
REPS = 2
MAX_VERIFIER_UNKNOWN = 0.02
SPOT_CHECK_AGREEMENT = 0.95


@dataclass(frozen=True)
class FamilyStats:
    family: str
    tasks: int
    success_a: float
    success_a_prime: float
    mean_success: float
    icc: float
    agreement: float
    null_regression_rate: float
    mde_at_120: float | None
    mde_at_120_tau10: float | None  # sensitivity: asset effect varies across tasks (SD 0.10)
    partial_share: float
    tokens_in_median: float | None
    tokens_in_mean: float | None


@dataclass(frozen=True)
class PilotSummary:
    runs: int
    questions: int
    families: list[FamilyStats]
    unknown_share: float
    tokens_in_per_run: float | None
    tokens_out_per_run: float | None
    usage_missing_share: float
    latency_p50_ms: float
    latency_p95_ms: float
    noise: list[NoiseRow]


@dataclass(frozen=True)
class GateLine:
    criterion: str
    requirement: str
    observed: str
    passed: bool | None  # None: cannot be evaluated from the pilot alone (needs a human)


def task_rates(records: Sequence[CaRunRecord], arm: Arm) -> dict[str, float]:
    """question id -> 1.0 when verified in this arm's run, 0.0 when not (PARTIAL/UNKNOWN: not)."""
    out: dict[str, list[float]] = defaultdict(list)
    for r in records:
        if r.arm == arm:
            out[r.question_id].append(1.0 if r.status == "VERIFIED_SUCCESS" else 0.0)
    return {q: sum(v) / len(v) for q, v in out.items()}


def _percentile(values: list[int], q: float) -> float:
    s = sorted(values)
    return float(s[min(len(s) - 1, int(q * len(s)))])


def summarize(records: Sequence[CaRunRecord]) -> PilotSummary:
    first, second = task_rates(records, Arm.A), task_rates(records, Arm.A_PRIME)
    both = sorted(first.keys() & second.keys())
    family_of = {r.question_id: r.family for r in records}
    noise = noise_table(first, second, family_of)
    by_family = {n.group: n for n in noise}
    partial: dict[str, list[bool]] = defaultdict(list)
    for r in records:
        partial[r.family].append(r.status == "PARTIAL")
    fams: list[FamilyStats] = []
    for fam in sorted({family_of[q] for q in both}):
        n = by_family.get(fam)
        if n is None:
            continue
        c = n.calibration
        mde = mde10 = None
        if 0.0 < c.mean < 1.0:
            mde = minimum_detectable_effect(MDE_TASKS, paired_sd(c.mean, c.icc, REPS))
            mde10 = minimum_detectable_effect(MDE_TASKS, paired_sd(c.mean, c.icc, REPS, tau=0.10))
        toks = [r.tokens_in for r in records if r.family == fam and r.tokens_in is not None]
        members = [q for q in both if family_of[q] == fam]
        fams.append(
            FamilyStats(
                family=fam,
                tasks=len(members),
                success_a=sum(first[q] for q in members) / len(members),
                success_a_prime=sum(second[q] for q in members) / len(members),
                mean_success=c.mean,
                icc=c.icc,
                agreement=c.agreement,
                null_regression_rate=c.null_regression_rate,
                mde_at_120=mde,
                mde_at_120_tau10=mde10,
                partial_share=sum(partial[fam]) / len(partial[fam]),
                tokens_in_median=statistics.median(toks) if toks else None,
                tokens_in_mean=statistics.fmean(toks) if toks else None,
            )
        )
    tin = [r.tokens_in for r in records if r.tokens_in is not None]
    tout = [r.tokens_out for r in records if r.tokens_out is not None]
    lat = [r.latency_ms for r in records]
    return PilotSummary(
        runs=len(records),
        questions=len(both),
        families=fams,
        unknown_share=sum(r.status == "UNKNOWN" for r in records) / max(1, len(records)),
        tokens_in_per_run=statistics.fmean(tin) if tin else None,
        tokens_out_per_run=statistics.fmean(tout) if tout else None,
        usage_missing_share=sum(r.tokens_in is None for r in records) / max(1, len(records)),
        latency_p50_ms=_percentile(lat, 0.5) if lat else 0.0,
        latency_p95_ms=_percentile(lat, 0.95) if lat else 0.0,
        noise=noise,
    )


def evaluate_gate(
    s: PilotSummary,
    *,
    planned_runs: int,
    token_cap: int | None,
    spot_check_agreement: float | None,
    sentinel_test_passed: bool,
) -> list[GateLine]:
    """The five pre-registered go/stop criteria (plan section 9). `None` = needs a human."""
    in_band = [
        f.family
        for f in s.families
        if f.family in GATED_FAMILIES and SUCCESS_BAND[0] <= f.mean_success <= SUCCESS_BAND[1]
    ]
    powered = [
        f.family
        for f in s.families
        if f.family in in_band
        and f.tasks >= MIN_PILOT_TASKS
        and f.mde_at_120 is not None
        and f.mde_at_120 <= MDE_LIMIT
    ]
    projected = (
        None
        if s.tokens_in_per_run is None
        else int((s.tokens_in_per_run + (s.tokens_out_per_run or 0)) * planned_runs)
    )
    budget_ok: bool | None = (
        None if token_cap is None or projected is None else projected <= token_cap
    )
    agreement_text = (
        "not measured" if spot_check_agreement is None else f"{spot_check_agreement:.1%}"
    )
    return [
        GateLine(
            "G1 headroom",
            f">= 2 gated families with baseline success in {SUCCESS_BAND[0]:.0%}-"
            f"{SUCCESS_BAND[1]:.0%}",
            f"{len(in_band)}: {', '.join(in_band) or 'none'}",
            len(in_band) >= 2,
        ),
        GateLine(
            "G2 power",
            f">= 2 of those (>= {MIN_PILOT_TASKS} pilot tasks each) with MDE <= "
            f"{MDE_LIMIT:.0%} at {MDE_TASKS} tasks, R = {REPS}",
            f"{len(powered)}: {', '.join(powered) or 'none'}",
            len(powered) >= 2,
        ),
        GateLine(
            "G3 verifier trust",
            f"spot-check agreement >= {SPOT_CHECK_AGREEMENT:.0%} and verifier-caused UNKNOWN "
            f"<= {MAX_VERIFIER_UNKNOWN:.0%}",
            f"agreement {agreement_text}; UNKNOWN {s.unknown_share:.1%}",
            None
            if spot_check_agreement is None
            else spot_check_agreement >= SPOT_CHECK_AGREEMENT
            and s.unknown_share <= MAX_VERIFIER_UNKNOWN,
        ),
        GateLine(
            "G4 budget",
            "projected tokens for the full plan within a cap the user signs off (D6)",
            f"{planned_runs} runs x {s.tokens_in_per_run or 0:.0f}+{s.tokens_out_per_run or 0:.0f} "
            f"tokens = {'n/a' if projected is None else f'{projected / 1e6:.1f} M'}; "
            f"cap {'NOT SET' if token_cap is None else f'{token_cap / 1e6:.0f} M'}",
            budget_ok,
        ),
        GateLine(
            "G5 isolation",
            "sentinel isolation test passes (no question/answer/document text in any record)",
            "passed" if sentinel_test_passed else "FAILED",
            sentinel_test_passed,
        ),
    ]


def render(s: PilotSummary, gate: list[GateLine]) -> str:
    out = [
        "# CA-M1c baseline pilot (arms A and A')",
        "",
        f"{s.runs} runs on {s.questions} questions (two independent draws of the frozen agent). "
        f"Tokens/run {s.tokens_in_per_run or 0:.0f} in + {s.tokens_out_per_run or 0:.0f} out; "
        f"latency p50 {s.latency_p50_ms / 1000:.1f} s, p95 {s.latency_p95_ms / 1000:.1f} s; "
        f"UNKNOWN {s.unknown_share:.1%}; usage rows missing {s.usage_missing_share:.1%}.",
        "",
        "| family | tasks | success A | success A' | ICC | draw agreement | null regression "
        "| MDE @120 tasks, R=2 | MDE if effect SD 0.10 | PARTIAL share "
        "| input tokens/run median (mean) |",
        "|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for f in s.families:
        mde = "n/a" if f.mde_at_120 is None else f"{f.mde_at_120:.1%}"
        mde10 = "n/a" if f.mde_at_120_tau10 is None else f"{f.mde_at_120_tau10:.1%}"
        tok = (
            "n/a"
            if f.tokens_in_median is None or f.tokens_in_mean is None
            else f"{f.tokens_in_median:,.0f} ({f.tokens_in_mean:,.0f})"
        )
        out.append(
            f"| {f.family} | {f.tasks} | {f.success_a:.1%} | {f.success_a_prime:.1%} "
            f"| {f.icc:.2f} | {f.agreement:.1%} | {f.null_regression_rate:.1%} | {mde} "
            f"| {mde10} | {f.partial_share:.1%} | {tok} |"
        )
    out += [
        "",
        "## Go/stop gate (pre-registered)",
        "",
        "| criterion | requirement | observed | result |",
    ]
    out.append("|---|---|---|---|")
    for g in gate:
        res = "needs human" if g.passed is None else ("PASS" if g.passed else "FAIL")
        out.append(f"| {g.criterion} | {g.requirement} | {g.observed} | {res} |")
    return "\n".join(out) + "\n"
