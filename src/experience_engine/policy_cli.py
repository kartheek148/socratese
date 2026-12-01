"""ee-policy: export recorded evaluations and run the policy-confirmation analysis.

  ee-policy collect --tenant T --out reports.json     (EE_DATABASE_URL, EE_ARTIFACT_ROOT)
  ee-policy confirm --set A reports_a.json results_a.json --set B ... --out report.md

  ee-policy noise --draw RESULTS.json:ARM --draw RESULTS.json:ARM [--out noise.md]

  ee-policy oc --out-json oc.json --report oc.md [--workers N] [--n-sim 1000]
  ee-policy power [--mu 0.6] [--icc 0.15]

  ee-policy replay --reports reports.json [--baseline RESULTS.json:ARM ...]
                   [--treatment RESULTS.json:ARM ...] [--out replay.md]

`replay` is EXPLORATORY: it re-reads recorded evaluations under paired-v3 (what the recorded gate
evidence can show) and, given two or more baseline draws, checks the excess statistic on recorded
comparison rows (a second run of the baseline must show about zero).

`oc` runs the pre-registered operating-characteristic study of the count, v2 and paired-v3 gates
(simulation, no model calls); `power` prints sizing tables from `evaluation/power.py`.

`noise` measures run-to-run noise from two draws of one procedure on the same tasks (for example
arm A of two runs, or arm A and the empty-registry control F of one run): the null regression
rate and intraclass correlation that regression gates and sample sizes must be calibrated against.

`collect` reads the stored evaluation reports (with their per-task rows) from the artifact store;
`confirm` re-reads nothing from the database and decides nothing: it analyses recorded data.
"""

import argparse
import json
import sys
from pathlib import Path

import sqlalchemy as sa

from experience_engine.adapters.artifacts.local_fs import LocalFsArtifactStore
from experience_engine.adapters.db import tables as t
from experience_engine.adapters.db.engine import InfraSettings, make_engine
from experience_engine.adapters.db.experience_store import SqlExperienceStore
from experience_engine.bench.dataset import EvaluatorAccess, SplitAccessError
from experience_engine.domain.evaluation import EvaluationReport
from experience_engine.domain.experiment import ExperimentResult, RunRow
from experience_engine.evaluation.noise import noise_table, render_noise
from experience_engine.evaluation.paired import task_rates
from experience_engine.evaluation.policy_confirmation_report import SetInputs, render_confirmation
from experience_engine.evaluation.policy_oc import (
    MASTER_SEED,
    results_to_json,
    run_grid,
    sensitivity_grid,
    sized_rule_table,
    specification_grid,
)
from experience_engine.evaluation.policy_oc_report import render_oc
from experience_engine.evaluation.policy_replay import (
    excess_check,
    render_excess_check,
    render_replay,
    replay_reports,
)
from experience_engine.experiment_cli import load_discovery_experience


def _collect(args: argparse.Namespace) -> int:
    infra = InfraSettings.from_env()
    engine = make_engine(infra.database_url)
    artifacts = LocalFsArtifactStore(infra.artifact_root)
    reports: list[EvaluationReport] = []
    with engine.connect() as conn:
        for table, id_col in (
            (t.memory_evaluations, "memory_id"),
            (t.capability_evaluations, "capability_id"),
        ):
            latest: dict[tuple[str, int], tuple[object, str]] = {}
            for row in conn.execute(
                sa.select(
                    table.c[id_col], table.c.version, table.c.report_sha256, table.c.completed_at
                )
                .where(table.c.tenant_id == args.tenant)
                .order_by(table.c.completed_at)
            ).all():
                latest[(row[0], row[1])] = (
                    row[3],
                    row[2],
                )  # keep the newest evaluation per version
            for _key, (_when, sha) in sorted(latest.items(), key=lambda kv: kv[0]):
                reports.append(
                    EvaluationReport.model_validate_json(artifacts.get(args.tenant, sha))
                )
    trajectories = load_discovery_experience(SqlExperienceStore(engine), artifacts, args.tenant)
    payload = {
        "discovery_tokens": sum(x.tokens_used for x in trajectories),
        "reports": [r.model_dump(mode="json") for r in reports],
    }
    Path(args.out).write_text(json.dumps(payload, sort_keys=True))
    print(f"wrote {args.out}: {len(reports)} evaluation reports")
    return 0


def _confirm(args: argparse.Namespace) -> int:
    sets = []
    for name, reports_path, results_path in args.set:
        data = json.loads(Path(reports_path).read_text())
        result = ExperimentResult.model_validate_json(Path(results_path).read_text())
        sets.append(
            SetInputs(
                name=name,
                reports=[EvaluationReport.model_validate(x) for x in data["reports"]],
                rows=result.rows,
                discovery_tokens=int(data["discovery_tokens"]),
            )
        )
    Path(args.out).write_text(render_confirmation(sets, args.title))
    print(f"wrote {args.out}")
    return 0


def _noise(args: argparse.Namespace) -> int:
    if len(args.draw) != 2:
        print("give exactly two --draw RESULTS.json:ARM", file=sys.stderr)
        return 2
    draws, group_of = [], {}
    for spec in args.draw:
        path, _, arm = spec.rpartition(":")
        result = ExperimentResult.model_validate_json(Path(path).read_text())
        rows = [r for r in result.rows if r.arm == arm]
        if not rows:
            print(f"no rows for arm {arm!r} in {path}", file=sys.stderr)
            return 2
        group_of.update({r.task_id: r.family for r in rows})
        draws.append(task_rates(rows, arm))
    text = render_noise(noise_table(draws[0], draws[1], group_of))
    if args.out:
        Path(args.out).write_text(text)
    print(text)
    return 0


def _oc(args: argparse.Namespace) -> int:
    resamples = args.resamples
    jobs = specification_grid(args.n_sim, 2 * args.n_sim)
    if not args.no_sensitivity:
        jobs += sensitivity_grid(max(1, args.n_sim // 2))
    results = run_grid(jobs, resamples=resamples, workers=args.workers)
    sized = sized_rule_table()
    meta = {
        "master_seed": MASTER_SEED,
        "n_sim": args.n_sim,
        "bootstrap_resamples": resamples,
        "cells": len(results),
        "simulations": sum(r.n_sim for r in results),
        "design": "docs/experiments/gate-calibration-design.md",
    }
    Path(args.out_json).write_text(results_to_json(results, meta) + "\n")
    text = render_oc(meta, results, sized)
    if args.report:
        Path(args.report).write_text(text)
    print(text[: text.index("## Main grid")])
    return 0


def _load_arm(spec: str) -> list[RunRow]:
    path, _, arm = spec.rpartition(":")
    rows = [
        r for r in ExperimentResult.model_validate_json(Path(path).read_text()).rows if r.arm == arm
    ]
    if not rows:
        raise SystemExit(f"no rows for arm {arm!r} in {path}")
    return rows


def _replay(args: argparse.Namespace) -> int:
    parts = ["# Exploratory replay under paired-v3", ""]
    if args.reports:
        data = json.loads(Path(args.reports).read_text())
        reports = [EvaluationReport.model_validate(x) for x in data["reports"]]
        parts += [
            "## Recorded gate evidence",
            "",
            render_replay(replay_reports(reports)),
        ]
    if args.baseline:
        draws = [_load_arm(s) for s in args.baseline]
        parts += ["## Excess statistic on recorded comparison rows", ""]
        for spec in args.treatment or []:
            parts += [render_excess_check(f"treatment {spec} over baselines {args.baseline}",
                                          excess_check(draws, _load_arm(spec))), ""]  # fmt: skip
    text = "\n".join(parts)
    if args.out:
        Path(args.out).write_text(text)
    print(text)
    return 0


def _power(args: argparse.Namespace) -> int:
    from experience_engine.evaluation.power_report import render_power

    print(render_power(args.mu, args.icc))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="ee-policy")
    sub = parser.add_subparsers(dest="command", required=True)
    c = sub.add_parser("collect")
    c.add_argument("--tenant", required=True)
    c.add_argument("--out", required=True)
    c.set_defaults(func=_collect)
    o = sub.add_parser("oc")
    o.add_argument("--out-json", required=True)
    o.add_argument("--report", default=None)
    o.add_argument("--workers", type=int, default=4)
    o.add_argument("--n-sim", type=int, default=1000)
    o.add_argument("--resamples", type=int, default=1000)
    o.add_argument("--no-sensitivity", action="store_true")
    o.set_defaults(func=_oc)
    r = sub.add_parser("replay")
    r.add_argument("--reports", default=None)
    r.add_argument("--baseline", action="append", metavar="RESULTS.json:ARM")
    r.add_argument("--treatment", action="append", metavar="RESULTS.json:ARM")
    r.add_argument("--out", default=None)
    r.set_defaults(func=_replay)
    w = sub.add_parser("power")
    w.add_argument("--mu", type=float, default=0.6)
    w.add_argument("--icc", type=float, default=0.15)
    w.set_defaults(func=_power)
    n = sub.add_parser("noise")
    n.add_argument("--draw", action="append", required=True, metavar="RESULTS.json:ARM")
    n.add_argument("--out", default=None)
    n.set_defaults(func=_noise)
    k = sub.add_parser("confirm")
    k.add_argument(
        "--set", nargs=3, action="append", metavar=("NAME", "REPORTS", "RESULTS"), required=True
    )
    k.add_argument("--out", required=True)
    k.add_argument("--title", default="M5.9 fresh confirmation of the candidate promotion policy")
    k.set_defaults(func=_confirm)
    args = parser.parse_args(argv)
    try:
        EvaluatorAccess.from_env()
    except SplitAccessError as exc:
        print(str(exc), file=sys.stderr)
        return 3
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
