"""ee-loop: the automated learning loop (M6.6). Two workers, never merged:

  ee-loop learn    --tenant T [--tenant U ...] [--once] [--every S] [--poll S]     learning plane
  ee-loop evaluate --tenant T ... --llm fake|vertex --root DIR --private-root DIR  evaluator plane
  ee-loop run      --tenant T ... --llm ...    supervise both workers (each with its own access)
  ee-loop request  --tenant T --plane learning|evaluator [--force]   queue a cycle (as the API)
  ee-loop plan     --tenant T                  what the next cycles would do (read-only)
  ee-loop status   --tenant T [--cycle ID]     recent cycles, or one cycle's audited actions

The learning worker refuses to start with evaluator access (EE_EVALUATOR_ROLE); the evaluator worker
refuses to start without it. Coordination is through the cycle journal in PostgreSQL only.
"""

import argparse
import json
import logging
import os
import signal
import subprocess
import sys
import threading
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from experience_engine.adapters.artifacts.local_fs import LocalFsArtifactStore
from experience_engine.adapters.clock import SystemClock
from experience_engine.adapters.db.engine import InfraSettings, make_engine
from experience_engine.adapters.db.loop_store import SqlCycleJournal
from experience_engine.automation.worker import PlaneWorker, WorkerConfig
from experience_engine.bench.dataset import DatasetLoader, EvaluatorAccess, SplitAccessError
from experience_engine.bench.verifier import SimulationVerifier
from experience_engine.domain.automation import CycleRecord, LoopPolicy, Plane, Trigger
from experience_engine.eval_cli import _build_llm
from experience_engine.evaluation.baseline_cache import make_baseline_store
from experience_engine.evaluation.policy import POLICY_SETS, load_policies
from experience_engine.evaluation.runner import EvalKit, EvalSettings
from experience_engine.learn_cli import EvaluatorAccessError, assert_no_evaluator_access
from experience_engine.loop_wiring import (
    build_evaluator_cycle,
    build_learning_cycle,
    sql_episodic_hint,
    sql_learning_cost,
)

log = logging.getLogger("experience_engine.loop")


def _policy(args: argparse.Namespace) -> LoopPolicy:
    path = args.loop_policy
    base = LoopPolicy.model_validate_json(Path(path).read_text()) if path else LoopPolicy()
    overrides = {
        k: v
        for k, v in {
            "auto_activate": args.auto_activate,
            "max_tokens_per_cycle": args.max_tokens_per_cycle,
            "max_cycle_seconds": args.max_cycle_seconds,
        }.items()
        if v is not None
    }
    return base.model_copy(update=overrides) if overrides else base


def _emit(rec: CycleRecord) -> None:
    print(
        json.dumps(
            {
                "cycle_id": rec.cycle_id,
                "tenant_id": rec.tenant_id,
                "plane": rec.plane.value,
                "status": rec.status.value,
                "trigger": rec.trigger.value,
                "summary": rec.summary,
                "error": rec.error,
            },
            sort_keys=True,
        ),
        flush=True,
    )


def _serve(worker: PlaneWorker, tenants: Iterable[str], once: bool, poll: float) -> int:
    stop = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.set())
    tenants = list(tenants)
    failed = False
    while not stop.is_set():
        for rec in worker.tick_all(tenants):
            _emit(rec)
            failed = failed or rec.status.value == "FAILED"
        if once:
            break
        stop.wait(poll)
    return 1 if failed else 0


def _infra() -> tuple[Any, LocalFsArtifactStore, SqlCycleJournal]:
    infra = InfraSettings.from_env()
    engine = make_engine(infra.database_url)
    lease = int(os.environ.get("EE_LOOP_LEASE_SECONDS", "900"))
    return engine, LocalFsArtifactStore(infra.artifact_root), SqlCycleJournal(engine, lease)


def _worker_config(args: argparse.Namespace) -> WorkerConfig:
    return WorkerConfig(
        interval_seconds=args.every if args.every > 0 else None,
        heartbeat_seconds=float(os.environ.get("EE_LOOP_HEARTBEAT_SECONDS", "60")),
    )


def _cmd_learn(args: argparse.Namespace) -> int:
    try:
        assert_no_evaluator_access()
    except EvaluatorAccessError as exc:
        print(str(exc), file=sys.stderr)
        return 3
    engine, artifacts, journal = _infra()
    policy, clock = _policy(args), SystemClock()
    cycle = build_learning_cycle(
        engine=engine,
        artifacts=artifacts,
        clock=clock,
        policy=policy,
        journal=journal,
        min_support=args.min_support,
    )
    worker = PlaneWorker(
        plane=Plane.LEARNING,
        journal=journal,
        clock=clock,
        policy=policy,
        run=cycle.run,
        config=_worker_config(args),
    )
    return _serve(worker, args.tenant, args.once, args.poll)


def _cmd_evaluate(args: argparse.Namespace) -> int:
    try:
        access = EvaluatorAccess.from_env()
    except SplitAccessError as exc:
        print(str(exc), file=sys.stderr)
        return 3
    private = args.private_root or os.environ.get("EE_PRIVATE_DATASET_ROOT")
    if not private:
        print("set --private-root or EE_PRIVATE_DATASET_ROOT", file=sys.stderr)
        return 3
    engine, artifacts, journal = _infra()
    policy, clock = _policy(args), SystemClock()
    llm, decisions, model = _build_llm(args.llm, args.seed)
    verifier = SimulationVerifier()
    kit = EvalKit(
        llm=llm,
        decisions=decisions,
        model=model,
        verifier=verifier,
        clock=clock,
        loader=DatasetLoader(Path(args.root), access, private_root=Path(private)),
        settings=EvalSettings(
            seeds=tuple(args.seeds or [args.seed]),
            workers=args.workers,
            staged=not args.no_staged,
            memory_control=args.memory_control,
            serving_evidence=not args.no_serving_evidence,
            counterfactual_sets=tuple(args.counterfactual_policy_set or ()),
        ),
        baseline_store=(
            make_baseline_store(
                Path(args.baseline_cache),
                model_settings=model.model_dump(mode="json"),
                verifier_version=verifier.version,
            )
            if args.baseline_cache
            else None
        ),
        episodic_hint=sql_episodic_hint(engine, artifacts),
        learning_cost=sql_learning_cost(engine),
    )
    policies = load_policies(Path(args.policy_file) if args.policy_file else None, args.policy_set)
    cycle = build_evaluator_cycle(
        engine=engine,
        artifacts=artifacts,
        clock=clock,
        policy=policy,
        journal=journal,
        kit=kit,
        promotion_policies=policies,
    )
    worker = PlaneWorker(
        plane=Plane.EVALUATOR,
        journal=journal,
        clock=clock,
        policy=policy,
        run=cycle.run,
        config=_worker_config(args),
    )
    return _serve(worker, args.tenant, args.once, args.poll)


def _cmd_request(args: argparse.Namespace) -> int:
    _, _, journal = _infra()
    rec = journal.request(
        args.tenant,
        Plane(args.plane.upper()),
        Trigger.MANUAL,
        "cli:ee-loop",
        {"force": True} if args.force else {},
        SystemClock().now(),
    )
    _emit(rec)
    return 0


def _cmd_plan(args: argparse.Namespace) -> int:
    engine, artifacts, journal = _infra()
    policy, clock = _policy(args), SystemClock()
    learning = build_learning_cycle(
        engine=engine, artifacts=artifacts, clock=clock, policy=policy, journal=journal
    )
    print(json.dumps({"learning": learning.plan(args.tenant)}, sort_keys=True))
    return 0


def _cmd_status(args: argparse.Namespace) -> int:
    _, _, journal = _infra()
    if args.cycle:
        for ev in journal.events(args.tenant, args.cycle):
            print(
                json.dumps(
                    {
                        "seq": ev.seq,
                        "stage": ev.stage.value,
                        "outcome": ev.outcome.value,
                        "subject": ev.subject,
                        "tokens": ev.tokens,
                        "wall_ms": ev.wall_ms,
                        "detail": ev.detail,
                    },
                    sort_keys=True,
                )
            )
        return 0
    for rec in journal.recent(args.tenant, args.limit):
        _emit(rec)
    return 0


def _loop_flags(args: argparse.Namespace) -> list[str]:
    out = [x for t in args.tenant for x in ("--tenant", t)]
    out += ["--every", str(args.every), "--poll", str(args.poll)]
    if args.loop_policy:
        out += ["--loop-policy", args.loop_policy]
    if args.auto_activate is not None:
        out.append("--auto-activate" if args.auto_activate else "--no-auto-activate")
    if args.max_tokens_per_cycle is not None:
        out += ["--max-tokens-per-cycle", str(args.max_tokens_per_cycle)]
    if args.max_cycle_seconds is not None:
        out += ["--max-cycle-seconds", str(args.max_cycle_seconds)]
    return out


def _evaluator_flags(args: argparse.Namespace) -> list[str]:
    out = ["--llm", args.llm, "--root", args.root, "--seed", str(args.seed)]
    out += ["--workers", str(args.workers), "--policy-set", args.policy_set]
    for flag, value in (
        ("--private-root", args.private_root),
        ("--baseline-cache", args.baseline_cache),
        ("--policy-file", args.policy_file),
    ):
        if value:
            out += [flag, str(value)]
    if args.seeds:
        out += ["--seeds", *map(str, args.seeds)]
    for name in args.counterfactual_policy_set or ():
        out += ["--counterfactual-policy-set", name]
    for flag, on in (
        ("--no-staged", args.no_staged),
        ("--memory-control", args.memory_control),
        ("--no-serving-evidence", args.no_serving_evidence),
    ):
        if on:
            out.append(flag)
    return out


# what only the evaluator may hold: access to validation/hidden data and the model credentials
EVALUATOR_ONLY_ENV = frozenset(
    {
        "EE_EVALUATOR_ROLE",
        "EE_PRIVATE_DATASET_ROOT",
        "EE_PRIVATE_DATASET_SEED",
        "EE_GCP_CREDENTIALS_FILE",
    }
)


def _cmd_run(args: argparse.Namespace) -> int:
    """Supervise the two workers; only the evaluator inherits evaluator access."""
    learning_env = {k: v for k, v in os.environ.items() if k not in EVALUATOR_ONLY_ENV}
    evaluator_env = dict(os.environ)
    evaluator_env["EE_EVALUATOR_ROLE"] = "evaluator"
    base = [sys.executable, "-m", "experience_engine.loop_cli"]
    learn = [*base, "learn", *_loop_flags(args), "--min-support", str(args.min_support)]
    evaluate = [*base, "evaluate", *_loop_flags(args), *_evaluator_flags(args)]
    procs = [
        subprocess.Popen(learn, env=learning_env),  # noqa: S603
        subprocess.Popen(evaluate, env=evaluator_env),  # noqa: S603
    ]
    stop = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.set())
    while not stop.is_set() and all(p.poll() is None for p in procs):
        stop.wait(1.0)
    for p in procs:
        if p.poll() is None:
            p.terminate()
    return max(abs(p.wait(timeout=60)) for p in procs)


def _common(p: argparse.ArgumentParser) -> None:
    p.add_argument("--tenant", action="append", required=True)
    p.add_argument("--loop-policy", default=os.environ.get("EE_LOOP_POLICY_FILE"))
    p.add_argument("--auto-activate", dest="auto_activate", action="store_true", default=None)
    p.add_argument("--no-auto-activate", dest="auto_activate", action="store_false")
    p.add_argument("--max-tokens-per-cycle", type=int, default=None)
    p.add_argument("--max-cycle-seconds", type=float, default=None)
    p.add_argument("--every", type=float, default=300.0, help="schedule seconds; 0 = requests only")
    p.add_argument("--poll", type=float, default=5.0, help="seconds between journal checks")
    p.add_argument("--once", action="store_true", help="one pass over the tenants, then exit")


def _evaluator_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("--llm", choices=["fake", "vertex"], default="fake")
    p.add_argument("--root", default="benchmarks/v1")
    p.add_argument("--private-root", default=None)
    p.add_argument("--seed", type=int, default=0)
    p.add_argument("--seeds", type=int, nargs="+")
    p.add_argument("--workers", type=int, default=4)
    p.add_argument("--baseline-cache", default=None)
    p.add_argument("--policy-file", default=os.environ.get("EE_PROMOTION_POLICY_FILE"))
    p.add_argument("--policy-set", choices=POLICY_SETS, default="default")
    p.add_argument(
        "--counterfactual-policy-set",
        action="append",
        choices=POLICY_SETS,
        help="record this set's verdict on the same evidence (never acted on); repeatable",
    )
    p.add_argument("--no-staged", action="store_true")
    p.add_argument("--memory-control", action="store_true")
    p.add_argument("--no-serving-evidence", action="store_true")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="ee-loop")
    sub = parser.add_subparsers(dest="command", required=True)
    learn = sub.add_parser("learn")
    _common(learn)
    learn.add_argument("--min-support", type=int, default=3)
    ev = sub.add_parser("evaluate")
    _common(ev)
    _evaluator_args(ev)
    run = sub.add_parser("run")
    _common(run)
    _evaluator_args(run)
    run.add_argument("--min-support", type=int, default=3)
    rq = sub.add_parser("request")
    rq.add_argument("--tenant", required=True)
    rq.add_argument("--plane", choices=["learning", "evaluator"], required=True)
    rq.add_argument("--force", action="store_true")
    pl = sub.add_parser("plan")
    pl.add_argument("--tenant", required=True)
    pl.add_argument("--loop-policy", default=os.environ.get("EE_LOOP_POLICY_FILE"))
    pl.add_argument("--auto-activate", dest="auto_activate", action="store_true", default=None)
    pl.add_argument("--max-tokens-per-cycle", type=int, default=None)
    pl.add_argument("--max-cycle-seconds", type=float, default=None)
    st = sub.add_parser("status")
    st.add_argument("--tenant", required=True)
    st.add_argument("--cycle", default=None)
    st.add_argument("--limit", type=int, default=10)
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO)
    try:
        if args.command == "run":
            return _cmd_run(args)
        commands = {
            "learn": _cmd_learn,
            "evaluate": _cmd_evaluate,
            "request": _cmd_request,
            "plan": _cmd_plan,
            "status": _cmd_status,
        }
        return commands[args.command](args)
    except (SplitAccessError, RuntimeError, LookupError, ValueError) as exc:
        print(f"{type(exc).__name__}: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
