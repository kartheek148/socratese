"""Markdown for the gate operating-characteristic study (pure; reads `policy_oc` results)."""

from collections.abc import Sequence

from experience_engine.domain.evaluation import Verdict
from experience_engine.evaluation.policy_oc import MUS, CellResult, SpecLine, check_spec

P, F, I = Verdict.PASS, Verdict.FAIL, Verdict.INCONCLUSIVE  # noqa: E741


def _pct(x: float) -> str:
    return f"{x:.1%}"


def _gate_rate(r: CellResult, gate: str, status: str = "pass") -> float:
    return r.gates[gate].get(status, 0) / r.n_sim


def spec_section(lines: Sequence[SpecLine]) -> list[str]:
    out = [
        "| id | requirement | cell | observed | 95% CI | met |",
        "|---|---|---|---|---|---|",
    ]
    for ln in lines:
        shown = f"{ln.observed:+.4f}" if ln.id == "S7" else _pct(ln.observed)
        ci = "" if ln.id == "S7" else f"[{_pct(ln.lo)}, {_pct(ln.hi)}]"
        out.append(
            f"| {ln.id} | {ln.requirement} | `{ln.cell}` | {shown} | {ci} | "
            f"{'**yes**' if ln.met else '**NO**'} |"
        )
    return out


def verdict_by_spec(lines: Sequence[SpecLine]) -> list[str]:
    ids = sorted({ln.id for ln in lines}, key=lambda s: (s[:2], s))
    out = ["| id | cells | met | not met |", "|---|---|---|---|"]
    for i in ids:
        sel = [ln for ln in lines if ln.id == i]
        bad = [ln.cell for ln in sel if not ln.met]
        out.append(f"| {i} | {len(sel)} | {len(sel) - len(bad)} | {len(bad)} |")
    return out


def grid_tables(results: Sequence[CellResult], *, tasks: int, reps: int) -> list[str]:
    out: list[str] = []
    for mu in MUS:
        rows = sorted(
            (r for r in results if r.cell.mu == mu and r.cell.tasks == tasks
             and r.cell.reps == reps and r.cell.rho == 0.15 and r.cell.tau == 0.0),
            key=lambda r: r.cell.delta,
        )  # fmt: skip
        if not rows:
            continue
        out += [
            f"**mu = {mu:.2f}** (T = {tasks}, R = {reps}; n_sim = {rows[0].n_sim:,}+)",
            "",
            "| asset effect | realised | count: PASS | v2: PASS / FAIL | v3: PASS / OPEN / FAIL "
            "| v3 excess gate pass | v3 NI gate pass |",
            "|---|---|---|---|---|---|---|",
        ]
        for r in rows:
            out.append(
                f"| {r.cell.delta:+.2f} | {r.mean_realised_effect:+.3f} | {_pct(r.p('count', P))} "
                f"| {_pct(r.p('v2', P))} / {_pct(r.p('v2', F))} "
                f"| **{_pct(r.p('v3', P))}** / {_pct(r.p('v3', I))} / {_pct(r.p('v3', F))} "
                f"| {_pct(_gate_rate(r, 'v3:excess'))} "
                f"| {_pct(_gate_rate(r, 'v3:noninferiority'))} |"
            )
        out.append("")
    return out


def sensitivity_table(results: Sequence[CellResult]) -> list[str]:
    rows = [
        r for r in results
        if (r.cell.rho, r.cell.tau, r.cell.tasks, r.cell.reps) != (0.15, 0.0, 80, 2)
        and (r.cell.tasks, r.cell.reps) != (24, 1)
    ]  # fmt: skip
    out = [
        "| mu | asset effect | variation | v3: PASS / OPEN / FAIL | v2: PASS / FAIL "
        "| count: PASS |",
        "|---|---|---|---|---|---|",
    ]
    for r in sorted(
        rows, key=lambda r: (r.cell.mu, r.cell.rho, r.cell.tau, r.cell.tasks, r.cell.delta)
    ):
        what = []
        if r.cell.rho != 0.15:
            what.append(f"rho = {r.cell.rho:.2f}")
        if r.cell.tau:
            what.append(f"tau = {r.cell.tau:.2f}")
        if r.cell.tasks != 80:
            what.append(f"T = {r.cell.tasks}")
        out.append(
            f"| {r.cell.mu:.2f} | {r.cell.delta:+.2f} | {', '.join(what)} "
            f"| {_pct(r.p('v3', P))} / {_pct(r.p('v3', I))} / {_pct(r.p('v3', F))} "
            f"| {_pct(r.p('v2', P))} / {_pct(r.p('v2', F))} | {_pct(r.p('count', P))} |"
        )
    return out


def sized_table(rows: Sequence[dict[str, float | int | str]]) -> list[str]:
    out = [
        "| rule | n | accept iff >= k | alpha | false accept (exact / MC) | beta "
        "| false reject (exact / MC) |",
        "|---|---|---|---|---|---|---|",
    ]
    for r in rows:
        out.append(
            f"| {r['rule']} | {r['n']} | {r['k']} | {r['alpha']} "
            f"| {float(r['false_accept_exact']):.3f} / {float(r['false_accept_mc']):.3f} "
            f"| {r['beta']} "
            f"| {float(r['false_reject_exact']):.3f} / {float(r['false_reject_mc']):.3f} |"
        )
    return out


def render_oc(
    meta: dict[str, object],
    results: Sequence[CellResult],
    sized: Sequence[dict[str, float | int | str]],
) -> str:
    lines = check_spec(results)
    s6_ok = all(
        float(r["false_accept_exact"]) <= float(r["alpha"])
        and float(r["false_reject_exact"]) <= float(r["beta"])
        and abs(float(r["false_accept_mc"]) - float(r["false_accept_exact"])) <= 0.02
        and abs(float(r["false_reject_mc"]) - float(r["false_reject_exact"])) <= 0.02
        for r in sized
    )
    out = [
        "# Gate operating characteristics (M6.7, simulation)",
        "",
        "Generated by `ee-policy oc`; the gates are the production functions run on simulated "
        "`TaskResult` rows. Absolute success floors are excluded (unchanged). "
        "Specification: `docs/experiments/gate-calibration-design.md` section 5.",
        "",
        "```json",
        __import__("json").dumps(meta, indent=1, sort_keys=True),
        "```",
        "",
        "## Pre-registered requirements",
        "",
        *verdict_by_spec(lines),
        f"| S6 | 6 | {6 if s6_ok else 'see table'} | {0 if s6_ok else 'see table'} |",
        "",
        "<details><summary>every cell</summary>",
        "",
        *spec_section(lines),
        "",
        "</details>",
        "",
        "## Main grid: T = 80 tasks x R = 2 repetitions",
        "",
        "`count` = `default-low` regression rule (at most 1 regression); "
        "`v2` = G1 (CP bound) + G2; "
        "`v3` = excess gate + G2' (floors in force). `realised` = mean q' - q after clipping. "
        "PASS probability for a harmful asset (effect <= -0.05) is the error to read; "
        "for a good asset (+0.10) the power.",
        "",
        *grid_tables(results, tasks=80, reps=2),
        "## Small evidence: T = 24 tasks x R = 1 (the M6.5 gate size)",
        "",
        *grid_tables(results, tasks=24, reps=1),
        "## Sensitivity (descriptive, no criterion)",
        "",
        *sensitivity_table(results),
        "",
        "## Sized shadow and canary rules (S6)",
        "",
        *sized_table(sized),
        "",
    ]
    return "\n".join(out)
