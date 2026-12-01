"""Run-to-run noise of one procedure, measured from two draws on the same tasks (pure).

A "regression" is defined against a *single* baseline draw: the asset fails on a task the
baseline solved. Even an asset identical to the baseline regresses, because a second draw of the
baseline itself fails on some tasks the first draw solved. That null regression rate (and the
intraclass correlation behind it) is what regression gates and sample sizes must be calibrated
against; this module measures it.
"""

from collections.abc import Mapping
from dataclasses import dataclass

from experience_engine.evaluation.power import ReplicateCalibration, calibrate_replicates

SOLVED = 0.5  # a task counts as solved in a draw when it was verified in at least half of its runs


@dataclass(frozen=True)
class NoiseRow:
    group: str
    calibration: ReplicateCalibration
    solved_first: int
    null_regressions: int


def noise_table(
    first: Mapping[str, float],
    second: Mapping[str, float],
    group_of: Mapping[str, str],
) -> list[NoiseRow]:
    """One row per group plus an `ALL` row. `first`/`second` map task id -> verified rate."""
    tasks = sorted(first.keys() & second.keys())
    groups = sorted({group_of[t] for t in tasks})
    rows: list[NoiseRow] = []
    for label, members in [*[(g, [t for t in tasks if group_of[t] == g]) for g in groups],
                           ("ALL", tasks)]:  # fmt: skip
        if len(members) < 2:
            continue
        pairs = [(first[t] >= SOLVED, second[t] >= SOLVED) for t in members]
        cal = calibrate_replicates(pairs)
        solved = sum(a for a, _ in pairs)
        rows.append(NoiseRow(label, cal, solved, sum(1 for a, b in pairs if a and not b)))
    return rows


def render_noise(rows: list[NoiseRow], *, title: str = "Run-to-run noise") -> str:
    out = [
        f"# {title}",
        "",
        "Two draws of one procedure on the same tasks. *Null regression rate* = share of tasks "
        "solved in draw 1 that draw 2 fails: the regression rate of an asset that changes nothing.",
        "",
        "| group | tasks | mean success | draw-to-draw agreement | ICC | solved in draw 1 "
        "| null regressions | null regression rate |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for r in rows:
        c = r.calibration
        out.append(
            f"| {r.group} | {c.n_tasks} | {c.mean:.1%} | {c.agreement:.1%} | {c.icc:.2f} "
            f"| {r.solved_first} | {r.null_regressions} | {c.null_regression_rate:.1%} |"
        )
    return "\n".join(out) + "\n"
