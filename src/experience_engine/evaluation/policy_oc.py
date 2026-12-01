"""Operating characteristics of promotion gates on a generative model (pure, stdlib).

Task latent q_t ~ Beta(mean mu, intraclass correlation rho); baseline draws b_tj ~ Bernoulli(q_t);
the asset's latent is clip(q_t + delta + tau z_t, 0, 1) with draws a_tj ~ Bernoulli(q'_t). The
gates are the production functions applied to real `TaskResult` rows (`risk.build_risk_evidence`
and `risk_policy.relative_gates`), so the study measures the shipped code, not a re-implementation.
Absolute success floors are excluded: they are unchanged and decide on the asset alone.
Specification: docs/experiments/gate-calibration-design.md section 5.
"""

import hashlib
import json
import random
from collections import Counter
from collections.abc import Sequence
from concurrent.futures import ProcessPoolExecutor
from dataclasses import asdict, dataclass

from experience_engine.domain.evaluation import (
    Arm,
    Suite,
    TaskResult,
    Verdict,
    default_policies_v2,
    default_policies_v3,
)
from experience_engine.evaluation.power import Acceptance, acceptance_prob, sized_acceptance
from experience_engine.evaluation.risk import build_risk_evidence, cp_lower, cp_upper
from experience_engine.evaluation.risk_policy import Gate, relative_gates

RULES = ("count", "v2", "v3")
TREATMENT = Arm.CAPABILITY
MASTER_SEED = 20260607


@dataclass(frozen=True)
class Cell:
    mu: float
    delta: float
    tasks: int = 80
    reps: int = 2
    rho: float = 0.15
    tau: float = 0.0

    @property
    def label(self) -> str:
        return (
            f"mu={self.mu:.2f}|delta={self.delta:+.2f}|T={self.tasks}|R={self.reps}"
            f"|rho={self.rho:.2f}|tau={self.tau:.2f}"
        )


@dataclass(frozen=True)
class CellResult:
    cell: Cell
    n_sim: int
    resamples: int
    verdicts: dict[str, dict[str, int]]  # rule -> verdict -> count
    gates: dict[str, dict[str, int]]  # "v3:excess" | "v3:noninferiority" -> status -> count
    mean_excess: float  # mean over simulations of the mean per-task excess (v3 statistic)
    mean_diff: float  # mean over simulations of the mean paired success difference
    mean_realised_effect: float  # mean over tasks and simulations of q' - q (after clipping)

    def p(self, rule: str, verdict: Verdict) -> float:
        return self.verdicts[rule].get(verdict.value, 0) / self.n_sim


def cell_seed(cell: Cell, master: int = MASTER_SEED, salt: str = "") -> int:
    return int.from_bytes(
        hashlib.sha256(f"{master}|{cell.label}|{salt}".encode()).digest()[:8], "big"
    )


def beta_params(mu: float, rho: float) -> tuple[float, float]:
    k = (1.0 - rho) / rho
    return mu * k, (1.0 - mu) * k


def draw_rows(cell: Cell, rng: random.Random) -> tuple[list[TaskResult], float]:
    """Rows for one simulated evaluation and the mean realised effect q' - q."""
    a, b = beta_params(cell.mu, cell.rho)
    rows: list[TaskResult] = []
    shift = 0.0
    for t in range(cell.tasks):
        q = rng.betavariate(a, b)
        q2 = min(
            1.0, max(0.0, q + cell.delta + (cell.tau * rng.gauss(0.0, 1.0) if cell.tau else 0.0))
        )
        shift += q2 - q
        for seed in range(cell.reps):
            for arm, p in ((Arm.BASELINE, q), (TREATMENT, q2)):
                ok = rng.random() < p
                rows.append(
                    TaskResult(
                        suite=Suite.HELD_OUT if t % 2 == 0 else Suite.TRANSFER,
                        arm=arm,
                        task_id=f"t{t}",
                        family="sim",
                        variant="v",
                        status="VERIFIED_SUCCESS" if ok else "FAILURE",
                        tokens=0,
                        tool_calls=0,
                        latency_ms=0,
                        seed=seed,
                    )
                )
    return rows, shift / cell.tasks


def verdict_of(gates: Sequence[Gate | None]) -> Verdict:
    statuses = [g[0] for g in gates if g is not None]
    if "fail" in statuses:
        return Verdict.FAIL
    return Verdict.INCONCLUSIVE if "open" in statuses else Verdict.PASS


def evaluate_cell(cell: Cell, n_sim: int, *, resamples: int = 1000, master: int = MASTER_SEED,
                  salt: str = "") -> CellResult:  # fmt: skip
    rng = random.Random(cell_seed(cell, master, salt))
    v2 = default_policies_v2()["low"].model_copy(update={"bootstrap_resamples": resamples})
    v3 = default_policies_v3()["low"].model_copy(update={"bootstrap_resamples": resamples})
    v1_limit = 1  # default-low: at most one regression (task, repetition) pair
    verdicts: dict[str, Counter[str]] = {r: Counter() for r in RULES}
    gates: dict[str, Counter[str]] = {"v3:excess": Counter(), "v3:noninferiority": Counter()}
    sum_excess = sum_diff = sum_shift = 0.0
    for _ in range(n_sim):
        rows, shift = draw_rows(cell, rng)
        ev = build_risk_evidence(rows, TREATMENT.value, with_excess=True)
        verdicts["count"][
            (Verdict.PASS if ev.n_regressions <= v1_limit else Verdict.FAIL).value
        ] += 1
        verdicts["v2"][verdict_of(relative_gates(v2, ev)).value] += 1
        g3 = relative_gates(v3, ev)
        verdicts["v3"][verdict_of(g3).value] += 1
        gates["v3:excess"][g3[0][0] if g3[0] else "none"] += 1
        gates["v3:noninferiority"][g3[1][0] if g3[1] else "none"] += 1
        assert ev.excess is not None
        sum_excess += sum(ev.excess.excess) / max(1, len(ev.excess.excess))
        sum_diff += sum(ev.paired_diffs) / max(1, len(ev.paired_diffs))
        sum_shift += shift
    return CellResult(
        cell=cell,
        n_sim=n_sim,
        resamples=resamples,
        verdicts={k: dict(v) for k, v in verdicts.items()},
        gates={k: dict(v) for k, v in gates.items()},
        mean_excess=sum_excess / n_sim,
        mean_diff=sum_diff / n_sim,
        mean_realised_effect=sum_shift / n_sim,
    )


def _run(args: tuple[Cell, int, int, int, str]) -> CellResult:
    cell, n_sim, resamples, master, salt = args
    return evaluate_cell(cell, n_sim, resamples=resamples, master=master, salt=salt)


def run_grid(jobs: Sequence[tuple[Cell, int]], *, resamples: int = 1000, master: int = MASTER_SEED,
             workers: int = 1, salt: str = "") -> list[CellResult]:  # fmt: skip
    args = [(cell, n, resamples, master, salt) for cell, n in jobs]
    if workers <= 1:
        return [_run(a) for a in args]
    with ProcessPoolExecutor(max_workers=workers) as pool:
        return list(pool.map(_run, args, chunksize=1))


# ---- the pre-registered grid ------------------------------------------------------------------
MUS = (0.30, 0.60, 0.90, 0.98)
DELTAS = (-0.20, -0.15, -0.10, -0.05, 0.0, 0.05, 0.10, 0.20)


def specification_grid(n_sim: int = 1000, n_sim_bias: int = 2000) -> list[tuple[Cell, int]]:
    jobs: list[tuple[Cell, int]] = []
    for mu in MUS:
        for d in DELTAS:
            jobs.append((Cell(mu, d), n_sim_bias if d == 0.0 else n_sim))
    for mu in MUS:  # S5: the M6.5 evidence size
        for d in (-0.05, 0.0, 0.10):
            jobs.append((Cell(mu, d, tasks=24, reps=1), n_sim))
    return jobs


def sensitivity_grid(n_sim: int = 500) -> list[tuple[Cell, int]]:
    jobs: list[tuple[Cell, int]] = []
    for mu in (0.60, 0.90):
        for d in (-0.15, -0.05, 0.0, 0.10):
            jobs.append((Cell(mu, d, rho=0.40), n_sim))
            jobs.append((Cell(mu, d, tau=0.15), n_sim))
        for d in (-0.05, 0.0, 0.10):
            jobs.append((Cell(mu, d, tasks=40), n_sim))
            jobs.append((Cell(mu, d, tasks=120), n_sim))
    return jobs


# ---- specification check ------------------------------------------------------------------------
@dataclass(frozen=True)
class SpecLine:
    id: str
    requirement: str
    cell: str
    observed: float
    lo: float
    hi: float
    met: bool


def _ci(k: int, n: int) -> tuple[float, float]:
    return (cp_lower(k, n, 0.975) if k > 0 else 0.0, cp_upper(k, n, 0.975) if k < n else 1.0)


def check_spec(results: Sequence[CellResult]) -> list[SpecLine]:
    by = {r.cell.label: r for r in results}
    out: list[SpecLine] = []

    def add(sid: str, req: str, cell: Cell, verdict: Verdict, ok) -> None:  # type: ignore[no-untyped-def]
        r = by.get(cell.label)
        if r is None:
            return
        k = r.verdicts["v3"].get(verdict.value, 0)
        lo, hi = _ci(k, r.n_sim)
        out.append(SpecLine(sid, req, cell.label, k / r.n_sim, lo, hi, ok(k / r.n_sim)))

    for mu in MUS:
        for d in (-0.15, -0.20):
            add("S1", "P(PASS) <= 0.05", Cell(mu, d), Verdict.PASS, lambda p: p <= 0.05)
        add("S1b", "P(PASS) <= 0.07", Cell(mu, -0.05), Verdict.PASS, lambda p: p <= 0.07)
        add("S4", "P(FAIL) <= 0.05", Cell(mu, 0.0), Verdict.FAIL, lambda p: p <= 0.05)
        for d in (-0.05, 0.0):
            c = Cell(mu, d, tasks=24, reps=1)
            add("S5", "P(PASS) = 0", c, Verdict.PASS, lambda p: p == 0.0)
            add("S5", "P(FAIL) <= 0.05", c, Verdict.FAIL, lambda p: p <= 0.05)
        add("S5", "P(PASS) = 0", Cell(mu, 0.10, tasks=24, reps=1), Verdict.PASS, lambda p: p == 0.0)
    for mu in (0.30, 0.60, 0.90):
        add("S2", "P(PASS) >= 0.80", Cell(mu, 0.10), Verdict.PASS, lambda p: p >= 0.80)
    add("S3", "P(PASS) >= 0.80", Cell(0.98, 0.0), Verdict.PASS, lambda p: p >= 0.80)
    for mu in MUS:  # S7: unbiased statistic
        r = by.get(Cell(mu, 0.0).label)
        if r is not None:
            out.append(
                SpecLine(
                    "S7",
                    "|mean excess| <= 0.01",
                    r.cell.label,
                    r.mean_excess,
                    r.mean_excess,
                    r.mean_excess,
                    abs(r.mean_excess) <= 0.01,
                )  # fmt: skip
            )
    return out


def sized_rule_table(
    mc: int = 20000, seed: int = MASTER_SEED
) -> list[dict[str, float | int | str]]:
    """S6: realised error rates of the six sized rules, exact and by Monte Carlo."""
    specs = {
        ("low", "shadow"): (0.50, 0.85, 0.10, 0.15),
        ("low", "canary"): (0.60, 0.85, 0.10, 0.10),
        ("medium", "shadow"): (0.60, 0.90, 0.10, 0.10),
        ("medium", "canary"): (0.70, 0.92, 0.05, 0.10),
        ("high", "shadow"): (0.70, 0.95, 0.05, 0.10),
        ("high", "canary"): (0.80, 0.97, 0.025, 0.10),
    }
    rng = random.Random(seed)
    rows: list[dict[str, float | int | str]] = []
    for (risk, stage), spec in specs.items():
        a: Acceptance = sized_acceptance(*spec)

        def mc_accept(p: float, n: int = a.n, k: int = a.k) -> float:
            return sum(sum(rng.random() < p for _ in range(n)) >= k for _ in range(mc)) / mc

        rows.append(
            {
                "rule": f"{risk} {stage}", "n": a.n, "k": a.k,
                "false_accept_exact": acceptance_prob(a.n, a.k, a.p_bad),
                "false_accept_mc": mc_accept(a.p_bad),
                "false_reject_exact": 1 - acceptance_prob(a.n, a.k, a.p_good),
                "false_reject_mc": 1 - mc_accept(a.p_good),
                "alpha": spec[2], "beta": spec[3],
            }
        )  # fmt: skip
    return rows


def results_to_json(results: Sequence[CellResult], meta: dict[str, object]) -> str:
    return json.dumps(
        {"meta": meta, "cells": [asdict(r) for r in results]}, indent=1, sort_keys=True
    )


def results_from_json(text: str) -> tuple[dict[str, object], list[CellResult]]:
    raw = json.loads(text)
    cells = [CellResult(**{**c, "cell": Cell(**c["cell"])}) for c in raw["cells"]]
    return raw["meta"], cells
