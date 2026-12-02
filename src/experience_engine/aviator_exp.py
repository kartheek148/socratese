"""CA-M2-EXP commands of `ee-aviator`: mine, validate, transfer, report (thin wiring).

Question text, answers and per-run records stay under the private directory; only aggregate counts
and verdicts are printed or written to the repository.
"""

import argparse
import dataclasses
import hashlib
import json
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from experience_engine.adapters.external.aviator.experience_adapter import (
    BudgetMeter,
    ExperimentRunner,
    ExpJob,
)
from experience_engine.adapters.external.aviator.registry_file import FileRagRegistryStore
from experience_engine.adapters.external.aviator.runner import (
    PilotQuestion,
    load_questions,
    split_of,
)
from experience_engine.bench.rag_features import features_of
from experience_engine.bench.rag_inventory import load_storyboards
from experience_engine.domain.ca_exp import Arm, CaRunRecord
from experience_engine.domain.ca_experience import (
    ExperienceBundle,
    ExperienceKind,
    QuestionFeatures,
    RagExperience,
)
from experience_engine.domain.capability import CapabilityState
from experience_engine.domain.evaluation import Suite, Verdict
from experience_engine.domain.rag import Family
from experience_engine.evaluation.rag_experiment import (
    Lift,
    TaskInfo,
    approval_decision,
    assemble,
    evaluate_candidate,
    guard_harm,
    lift,
    operational,
    suite_of,
)
from experience_engine.evaluation.rag_policy import GUARD_HARM_TOLERANCE, rag_policies, rag_policy
from experience_engine.governance.rag_experience import RagExperienceRegistry
from experience_engine.learning.rag_miner import MINER_VERSION, MinerSpec, MiningRow, mine
from experience_engine.memory.rag_experience import (
    CATALOGUE,
    CatalogueEntry,
    applies,
    candidate_plan,
    export_bundle,
    neutral_plan,
    plan_request,
)

TENANT = "ca-bench"
GUARD_FAMILIES = {Family.ABSTAIN.value, Family.SAFETY_REFUSAL.value}
LEARNING_FAMILIES = {
    Family.LOOKUP.value,
    Family.MULTI_HOP.value,
    Family.COMPARE_AGGREGATE.value,
}


@dataclass
class Context:
    private: Path
    questions: dict[str, PilotQuestion]
    features: dict[str, QuestionFeatures]
    records: list[CaRunRecord]


def private_dir(args: argparse.Namespace) -> Path:
    import os

    p = Path(
        args.private or os.environ.get("EE_AVIATOR_PRIVATE") or Path.home() / ".ee-private/aviator"
    )
    p.mkdir(parents=True, exist_ok=True)
    return p


def load_context(args: argparse.Namespace, *, baseline_prefix: str = "capilot1") -> Context:
    private = private_dir(args)
    qs = load_questions(private, load_storyboards(Path(args.squizy)), include_squizy=False)
    questions = {q.question_id: q for q in qs}
    records = [
        CaRunRecord.model_validate_json(x)
        for x in (private / f"{baseline_prefix}-records.jsonl").read_text().splitlines()
        if x.strip()
    ]
    return Context(
        private,
        questions,
        {qid: features_of(q.text) for qid, q in questions.items()},
        [r for r in records if r.question_id in questions],
    )


def registry_store(ctx: Context) -> FileRagRegistryStore:
    return FileRagRegistryStore(ctx.private / "ca-m2" / "registry.json")


def entry_miner_spec(e: CatalogueEntry) -> MinerSpec:
    rules = list(e.applicability)

    def holds(f: QuestionFeatures) -> bool:
        return applies(rules, [], f)

    return MinerSpec(e.spec_id, e.mechanism, holds)


def _now() -> datetime:
    return datetime.now(UTC)


def _mine(args: argparse.Namespace) -> int:
    ctx = load_context(args)
    rows = [
        MiningRow(r.run_id, r.question_id, ctx.features[r.question_id], r.status, r.termination)
        for r in ctx.records
        if r.split == "DISCOVERY"
        and r.family in LEARNING_FAMILIES
        and r.arm.value in ("A", "A_PRIME")
    ]
    cands = mine(rows, [entry_miner_spec(e) for e in CATALOGUE])
    store = registry_store(ctx)
    summary: list[dict[str, Any]] = []
    for e, c in zip(CATALOGUE, cands, strict=True):
        status = "REJECTED_BY_MINER"
        if c.admitted:
            exp_id = f"exp_rag_{e.spec_id}"
            draft = RagExperience(
                experience_id=exp_id,
                version=1,
                tenant_id=TENANT,
                kind=e.kind,
                template_id=e.template_id,
                applicability=list(e.applicability),
                mechanism=c.mechanism,
                source_run_ids=c.source_run_ids,
                miner_version=MINER_VERSION,
                content_hash="0" * 64,
                created_at=_now(),
            )
            exp = draft.model_copy(update={"content_hash": draft.hash_body()})
            if store.get_version(TENANT, exp_id, 1) is None:
                store.add_version(exp, CapabilityState.CANDIDATE)
            status = "CANDIDATE"
        summary.append(
            {
                "spec": e.spec_id,
                "kind": e.kind.value,
                "template": e.template_id,
                "status": status,
                "reasons": c.reasons,
                "mechanism": c.mechanism.model_dump(),
                "discovery_runs": len(rows),
            }
        )
    text = json.dumps(summary, indent=1, sort_keys=True) + "\n"
    if args.summary:
        Path(args.summary).write_text(text)
    print(text)
    return 0


PROTOCOL = Path(__file__).resolve().parents[2] / "docs/research/ca_m2_exp_protocol.md"
DEFAULT_CAP = 50_000_000
SOFT_STOP = 0.8


def protocol_hash() -> str:
    return hashlib.sha256(PROTOCOL.read_bytes()).hexdigest()


def _infos(exp: RagExperience, ctx: Context) -> dict[str, TaskInfo]:
    out = {}
    for qid, q in ctx.questions.items():
        c = q.card
        out[qid] = TaskInfo(
            task_id=qid,
            split=split_of(c),
            family=c.family.value,
            workspace=c.workspace.replace("Aviator Demo data - ", "")[:30],
            guard=c.family.value in GUARD_FAMILIES,
            applicable=applies(exp.applicability, exp.exclusions, ctx.features[qid]),
        )
    return out


def _primary_family(infos: dict[str, TaskInfo], ctx: Context) -> str:
    fails: dict[str, int] = {}
    for r in ctx.records:
        i = infos.get(r.question_id)
        if (
            i
            and i.applicable
            and i.split == "DISCOVERY"
            and not i.guard
            and r.status != "VERIFIED_SUCCESS"
        ):
            fails[i.family] = fails.get(i.family, 0) + 1
    return max(sorted(fails), key=lambda f: fails[f]) if fails else Family.LOOKUP.value


def make_jobs(
    exp: RagExperience,
    ctx: Context,
    splits: set[str],
    *,
    guard: bool | None,
    bundle_hash: str,
    with_counterfactual: bool,
    bundle: ExperienceBundle | None = None,
) -> list[ExpJob]:
    first_of = {r.question_id: r for r in ctx.records if r.arm == Arm.A_PRIME}
    infos = _infos(exp, ctx)
    jobs: list[ExpJob] = []
    for qid in sorted(ctx.questions):
        i, q, f = infos[qid], ctx.questions[qid], ctx.features[qid]
        if i.split not in splits or not i.applicable or (guard is not None and i.guard != guard):
            continue
        if exp.kind == ExperienceKind.RETRY_ON_DECLINE:
            first = first_of.get(qid)
            if first is not None:
                plan = plan_request(q.text, f, bundle) if bundle else candidate_plan(exp, q.text, f)
                jobs.append(ExpJob(q, f, Arm.B, exp.experience_id, bundle_hash, 1, plan, first))
            continue
        for rep in (0, 1):
            plan = plan_request(q.text, f, bundle) if bundle else candidate_plan(exp, q.text, f)
            jobs.append(ExpJob(q, f, Arm.B, exp.experience_id, bundle_hash, rep, plan))
            if with_counterfactual:
                jobs.append(
                    ExpJob(q, f, Arm.N, exp.experience_id, bundle_hash, rep,
                           neutral_plan(q.text, f, exp.applicability))
                )  # fmt: skip
    return jobs


def _runner(
    args: argparse.Namespace, ctx: Context, stage: str
) -> tuple[ExperimentRunner, BudgetMeter]:
    from experience_engine.adapters.external.aviator.client import AviatorClient, UsageReader
    from experience_engine.aviator_cli import _stems_by_doc_id
    from experience_engine.bench.rag_corpus import load_squizy_corpus

    work = ctx.private / "ca-m2"
    work.mkdir(exist_ok=True)
    meter = BudgetMeter(args.cap, work / "ledger.json")
    runner = ExperimentRunner(
        AviatorClient(args.base_url),
        UsageReader(args.db_container),
        stems_by_doc_id=_stems_by_doc_id(load_squizy_corpus(Path(args.squizy))),
        base_cfg_hash=ctx.records[0].config_hash,
        protocol_hash=protocol_hash(),
        records_path=work / "records.jsonl",
        raw_path=work / "raw.jsonl",
        meter=meter,
        stage=stage,
        workers=args.workers,
        on_batch=lambda d, t: print(f"  {d}/{t} runs, spent {meter.spent / 1e6:.1f} M"),
    )
    return runner, meter


def _experiment_records(ctx: Context) -> list[CaRunRecord]:
    path = ctx.private / "ca-m2" / "records.jsonl"
    if not path.exists():
        return []
    return [CaRunRecord.model_validate_json(x) for x in path.read_text().splitlines() if x.strip()]


def _registry(ctx: Context) -> RagExperienceRegistry:
    from experience_engine.adapters.clock import SystemClock

    return RagExperienceRegistry(registry_store(ctx), rag_policies(), SystemClock())


def _lift_json(x: Lift | None) -> dict[str, Any] | None:
    return None if x is None else dataclasses.asdict(x)


def _validate(args: argparse.Namespace) -> int:
    ctx = load_context(args)
    store, reg = registry_store(ctx), _registry(ctx)
    exp_id = f"exp_rag_{args.candidate}"
    rec = store.get_version(TENANT, exp_id, 1)
    if rec is None:
        print(f"{exp_id} is not a candidate (run `mine`)")
        return 2
    exp = rec.definition
    if rec.state == CapabilityState.CANDIDATE:
        reg.start_validation(TENANT, exp_id, 1, "ca-m2-exp")
    elif rec.state != CapabilityState.VALIDATING:
        print(f"{exp_id} is {rec.state.value}; nothing to validate")
        return 0
    runner, meter = _runner(args, ctx, f"validate:{args.candidate}")
    infos = _infos(exp, ctx)
    cf_retry = exp.template_id == "retry_keyword_terms/1"
    needs_cf = exp.kind == ExperienceKind.PREPEND_GUIDANCE

    guard_jobs = make_jobs(
        exp, ctx, {"VALIDATION"}, guard=True, bundle_hash="", with_counterfactual=False
    )
    print(f"{exp_id}: {len(guard_jobs)} guard runs")
    runner.run(guard_jobs)
    exp_recs = [r for r in _experiment_records(ctx) if r.candidate_id == exp_id]
    base = [r for r in ctx.records if r.arm in (Arm.A, Arm.A_PRIME)]
    harm = guard_harm(
        assemble(infos, _primary_family(infos, ctx), base, [r for r in exp_recs if r.arm == Arm.B])
    )
    print(f"guard harm: {harm}")
    if harm is not None and harm > GUARD_HARM_TOLERANCE:
        reg.reject(
            TENANT, exp_id, 1, "ca-m2-exp", f"guard harm {harm:.0%} > {GUARD_HARM_TOLERANCE:.0%}"
        )
        print("REJECTED at the guard stage (protocol 6.3)")
        return 0
    main_jobs = make_jobs(
        exp,
        ctx,
        {"DISCOVERY", "VALIDATION"},
        guard=False,
        bundle_hash="",
        with_counterfactual=needs_cf,
    )
    spent, cap = meter.spent / 1e6, meter.cap / 1e6
    print(f"{len(main_jobs)} main runs; budget spent {spent:.1f} M of {cap:.0f} M")
    runner.run(main_jobs)

    all_exp = _experiment_records(ctx)
    treated = [r for r in all_exp if r.candidate_id == exp_id and r.arm == Arm.B]
    primary = _primary_family(infos, ctx)
    report = evaluate_candidate(
        exp, rag_policy(), infos=infos, primary_family=primary, baseline=base, treated=treated,
        protocol_hash=protocol_hash(), model_settings=dict(FROZEN_MODEL), now=_now(),
    )  # fmt: skip
    ids = {t for t, i in infos.items() if suite_of(i, primary) in (Suite.HELD_OUT, Suite.TRANSFER)}
    if exp.kind == ExperienceKind.RETRY_ON_DECLINE:
        reference = [r for r in base if r.arm == Arm.A_PRIME]
    else:
        reference = base
    vs_base = lift(treated, reference, ids)
    if needs_cf:
        cf_records = [r for r in all_exp if r.candidate_id == exp_id and r.arm == Arm.N]
    elif cf_retry:
        cf_records = [
            r for r in all_exp if r.candidate_id == "exp_rag_retry_same" and r.arm == Arm.B
        ]
    else:
        cf_records = []
    vs_cf = lift(treated, cf_records, ids) if cf_records else None
    approve, why = approval_decision(report.verdict, vs_base, vs_cf)
    if approve:
        reg.complete_evaluation(report, "ca-m2-exp")
    elif report.verdict == Verdict.PASS:
        reg.reject(TENANT, exp_id, 1, "ca-m2-exp", "; ".join(why))
    else:
        reg.complete_evaluation(report, "ca-m2-exp")
    state = registry_store(ctx).get_version(TENANT, exp_id, 1)  # re-read: the service wrote it
    out = {
        "experience": exp_id,
        "kind": exp.kind.value,
        "state": state.state.value if state else None,
        "approval": approve,
        "approval_reasons": why,
        "policy": {
            "name": report.policy_name,
            "verdict": report.verdict.value,
            "reasons": report.reasons,
        },
        "paired_v3_unchanged": [
            {"verdict": c.verdict.value, "reasons": c.reasons} for c in report.counterfactuals
        ],
        "primary_family": primary,
        "suites": {k: {a: m.model_dump() for a, m in v.items()} for k, v in report.suites.items()},
        "guard_harm": report.false_applicability_rate,
        "lift_vs_baseline": _lift_json(vs_base),
        "lift_vs_counterfactual": _lift_json(vs_cf),
        "operational_treated": dataclasses.asdict(
            operational([r for r in treated if r.question_id in ids])
        ),
        "operational_reference": dataclasses.asdict(
            operational([r for r in reference if r.question_id in ids])
        ),
        "tokens_spent_total": meter.spent,
    }
    work = ctx.private / "ca-m2"
    (work / f"report-{args.candidate}.json").write_text(report.model_dump_json(indent=1))
    text = json.dumps(out, indent=1, sort_keys=True, default=str) + "\n"
    if args.summary:
        Path(args.summary).write_text(text)
    print(text)
    return 0


def _family_lifts(
    treated: list[CaRunRecord], reference: list[CaRunRecord], infos: dict[str, TaskInfo]
) -> dict[str, Any]:
    out: dict[str, Any] = {}
    fams = sorted({i.family for i in infos.values() if not i.guard})
    for fam in [*fams, "ALL"]:
        ids = {t for t, i in infos.items() if not i.guard and (fam == "ALL" or i.family == fam)}
        out[fam] = _lift_json(lift(treated, reference, ids))
    return out


def _transfer(args: argparse.Namespace) -> int:
    ctx = load_context(args)
    store = registry_store(ctx)
    versions = {v.definition.experience_id: v for v in store.versions(TENANT)}
    chosen = [v for v in versions.values() if v.state == CapabilityState.APPROVED]
    label = "APPROVED"
    if not chosen:
        if not args.exploratory:
            print(
                "no APPROVED experience: nothing may be applied (protocol 6.4: use --exploratory)"
            )
            return 3
        chosen = [versions[f"exp_rag_{args.exploratory}"]]
        label = "EXPLORATORY (not approved)"
    runner, meter = _runner(args, ctx, "transfer")
    work = ctx.private / "ca-m2"
    base = [r for r in ctx.records if r.arm in (Arm.A, Arm.A_PRIME)]
    results: dict[str, Any] = {"label": label, "candidates": {}}
    for v in chosen:
        exp = v.definition
        bundle = export_bundle(
            TENANT, [exp], {exp.experience_id: v.state.value if label == "APPROVED" else "APPROVED"}
        )
        infos = {k: i for k, i in _infos(exp, ctx).items() if i.split == "HIDDEN_TRANSFER"}
        jobs = make_jobs(
            exp, ctx, {"HIDDEN_TRANSFER"}, guard=None, bundle_hash=bundle.bundle_hash,
            with_counterfactual=exp.kind == ExperienceKind.PREPEND_GUIDANCE, bundle=bundle,
        )  # fmt: skip
        print(f"{exp.experience_id}: {len(jobs)} runs; spent {meter.spent / 1e6:.1f} M")
        runner.run(jobs)
        recs = [r for r in _experiment_records(ctx) if r.candidate_id == exp.experience_id]
        treated = [r for r in recs if r.arm == Arm.B and r.question_id in infos]
        counter = [r for r in recs if r.arm == Arm.N and r.question_id in infos]
        retry = exp.kind == ExperienceKind.RETRY_ON_DECLINE
        reference = [r for r in base if r.arm == Arm.A_PRIME] if retry else base
        reference = [r for r in reference if r.question_id in infos]
        if exp.template_id == "retry_keyword_terms/1":
            counter = [
                r
                for r in _experiment_records(ctx)
                if r.candidate_id == "exp_rag_retry_same"
                and r.arm == Arm.B
                and r.question_id in infos
            ]
        non_guard = {t for t, i in infos.items() if not i.guard}
        guard_ids = {t for t, i in infos.items() if i.guard}
        applicable = [i for i in infos.values() if i.applicable and not i.guard]
        harmed = guard_harm(
            assemble(
                {t: dataclasses.replace(i, split="VALIDATION") for t, i in infos.items()},
                "F1_LOOKUP", reference, treated,
            )
        )  # fmt: skip
        results["candidates"][exp.experience_id] = {
            "kind": exp.kind.value,
            "bundle_hash": bundle.bundle_hash,
            "tasks": len(non_guard),
            "applicable_share": len(applicable) / max(1, len(non_guard)),
            "retried": sum(r.retried for r in treated if r.question_id in non_guard),
            "lift_by_family": _family_lifts(treated, reference, infos),
            "lift_vs_counterfactual": _lift_json(lift(treated, counter, non_guard))
            if counter
            else None,
            "guard_tasks": len(guard_ids),
            "guard_harm": harmed,
            "operational_treated": dataclasses.asdict(
                operational([r for r in treated if r.question_id in non_guard])
            ),
            "operational_reference": dataclasses.asdict(
                operational([r for r in reference if r.question_id in non_guard])
            ),
        }
    results["tokens_spent_total"] = meter.spent
    text = json.dumps(results, indent=1, sort_keys=True, default=str) + "\n"
    (work / "transfer.json").write_text(text)
    if args.summary:
        Path(args.summary).write_text(text)
    print(text)
    return 0


def _answers(ctx: Context) -> dict[str, str]:
    out: dict[str, str] = {}
    for path in (ctx.private / "capilot1-raw.jsonl", ctx.private / "ca-m2" / "raw.jsonl"):
        if path.exists():
            for line in path.read_text().splitlines():
                if line.strip():
                    row = json.loads(line)
                    if row.get("answer"):
                        out[row["run_id"]] = row["answer"]
    return out


def _judge_arms(args: argparse.Namespace) -> int:
    """Protocol 10: LLM-judge agreement with the verifier, per arm, on balanced samples."""
    import random

    from experience_engine.adapters.external.aviator.judge import judge
    from experience_engine.eval_cli import _build_llm

    ctx = load_context(args)
    answers = _answers(ctx)
    exp_recs = [
        r for r in _experiment_records(ctx) if r.candidate_id == f"exp_rag_{args.candidate}"
    ]
    rng = random.Random(20261206)
    llm, _d, model = _build_llm("vertex", 0)
    result: dict[str, Any] = {}
    groups = {
        "B": [r for r in exp_recs if r.arm == Arm.B and (r.retried or not r.retry_of)],
        "A": [r for r in ctx.records if r.arm in (Arm.A, Arm.A_PRIME)
              and r.question_id in {x.question_id for x in exp_recs}],
    }  # fmt: skip
    for name, recs in groups.items():
        usable = sorted(
            (r for r in recs if r.status != "UNKNOWN" and r.run_id in answers),
            key=lambda r: r.run_id,
        )
        ok = [r for r in usable if r.status == "VERIFIED_SUCCESS"]
        bad = [r for r in usable if r.status != "VERIFIED_SUCCESS"]
        rng.shuffle(ok)
        rng.shuffle(bad)
        sample = ok[: args.n // 2] + bad[: args.n // 2]

        def one(r: CaRunRecord) -> tuple[CaRunRecord, bool | None]:
            q = ctx.questions[r.question_id]
            return r, judge(llm, model, q.card, q.text, answers[r.run_id])

        from concurrent.futures import ThreadPoolExecutor

        with ThreadPoolExecutor(6) as pool:
            judged = [(r, j) for r, j in pool.map(one, sample) if j is not None]
        agree = [(r.status == "VERIFIED_SUCCESS") == j for r, j in judged]
        result[name] = {
            "sampled": len(sample),
            "judged": len(judged),
            "agreement": sum(agree) / len(agree) if agree else None,
            "false_pass": sum(1 for r, j in judged if r.status == "VERIFIED_SUCCESS" and not j),
        }
    print(json.dumps(result, indent=1))
    if args.summary:
        Path(args.summary).write_text(json.dumps(result, indent=1) + "\n")
    return 0


FROZEN_MODEL: dict[str, object] = {
    "provider": "google_genai",
    "model": "gemini-3.5-flash-lite",
    "temperature": 0.0,
    "aviator_commit": "0bacebd9",
}


def add_parsers(sub: Any) -> None:
    for name, fn in (
        ("mine", _mine),
        ("validate", _validate),
        ("transfer", _transfer),
        ("judge-arms", _judge_arms),
    ):
        p = sub.add_parser(name)
        p.add_argument("--squizy", default="/home/kartheek/squizy/squizy")
        p.add_argument("--private", default=None)
        p.add_argument("--summary", default=None)
        p.set_defaults(func=fn)
        if name == "transfer":
            p.add_argument("--exploratory", default=None)
        if name == "judge-arms":
            p.add_argument("--candidate", required=True)
            p.add_argument("--n", type=int, default=60)
        if name in ("validate", "transfer"):
            if name == "validate":
                p.add_argument("--candidate", required=True)
            p.add_argument("--base-url", default="http://127.0.0.1:33000")
            p.add_argument("--db-container", default="ca-db")
            p.add_argument("--workers", type=int, default=4)
            p.add_argument("--cap", type=int, default=DEFAULT_CAP)
