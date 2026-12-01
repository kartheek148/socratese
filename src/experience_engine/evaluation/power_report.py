"""Sizing tables for paired comparisons (pure; formulas in `power`)."""

from experience_engine.evaluation.power import (
    minimum_detectable_effect,
    paired_sd,
    required_tasks,
    zero_event_tasks,
)

REPS = (1, 2, 3)
EFFECTS = (0.05, 0.10, 0.15, 0.20)
TASKS = (24, 32, 48, 60, 80, 120, 200, 400)


def render_power(mu: float, icc: float, *, tau: float = 0.0) -> str:
    """Tasks needed and smallest detectable effect for a paired comparison at one baseline
    success rate `mu` and intraclass correlation `icc` (one-sided alpha 0.05, 80% power)."""
    sd = {r: paired_sd(mu, icc, r, tau) for r in REPS}
    out = [
        f"# Paired-comparison sizing (baseline success {mu:.0%}, ICC {icc:.2f}, tau {tau:.2f})",
        "",
        "Task-level paired difference; one-sided alpha 0.05, power 80%. `reps` repetitions per "
        "task per arm. Superiority tests H0: effect <= 0; non-inferiority at margin m tests "
        "H0: effect <= -m.",
        "",
        "## Distinct tasks needed (true effect, test) by repetitions",
        "",
        "| true effect | test | " + " | ".join(f"reps = {r}" for r in REPS) + " |",
        "|---|---|" + "---|" * len(REPS),
    ]
    for e in EFFECTS:
        for label, m in (("superiority", 0.0), ("non-inferiority, margin 0.05", 0.05)):
            cells = " | ".join(str(required_tasks(e, sd[r], margin=m)) for r in REPS)
            out.append(f"| {e:+.2f} | {label} | {cells} |")
    out += [
        "| 0.00 | non-inferiority, margin 0.05 (a neutral asset) | "
        + " | ".join(str(required_tasks(0.0, sd[r], margin=0.05)) for r in REPS)
        + " |",
        "| 0.00 | non-inferiority, margin 0.10 (a neutral asset) | "
        + " | ".join(str(required_tasks(0.0, sd[r], margin=0.10)) for r in REPS)
        + " |",
        "",
        "## Smallest effect a comparison resolves (superiority) by tasks",
        "",
        "| tasks | " + " | ".join(f"reps = {r}" for r in REPS) + " |",
        "|---|" + "---|" * len(REPS),
    ]
    for n in TASKS:
        cells = " | ".join(f"{minimum_detectable_effect(n, sd[r]):.1%}" for r in REPS)
        out.append(f"| {n} | {cells} |")
    out += [
        "",
        "## Zero-event floor (tasks at which zero observed harm still bounds it below the margin)",
        "",
        "| margin | 95% | 97.5% |",
        "|---|---|---|",
    ]
    for m in (0.10, 0.05, 0.02, 0.0):
        out.append(f"| {m:.2f} | {zero_event_tasks(m, 0.95)} | {zero_event_tasks(m, 0.975)} |")
    return "\n".join(out) + "\n"
