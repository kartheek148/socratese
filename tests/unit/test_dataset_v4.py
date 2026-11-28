"""Dataset v4 (retry, ratelimit, cache, health): every task is solvable from the environment alone
(a reference solver that never sees the criteria), every shortcut is rejected by the independent
verifier, hidden variants never appear in discovery, and the committed/private datasets are
reproducible and identical in the simulated and the real filesystem environment."""

import json
import math
import re
from pathlib import Path

import pytest

from experience_engine.bench.dataset import (
    DATASETS,
    DEFAULT_SEED,
    BenchTask,
    DatasetLoader,
    EvaluatorAccess,
    generate_split,
    write_dataset,
    write_private_dataset,
)
from experience_engine.bench.environment import SimulatedEnvironment
from experience_engine.bench.fs_environment import FsEnvironment
from experience_engine.bench.verifier import SimulationVerifier
from experience_engine.domain.benchmark import Split
from experience_engine.domain.outcome import OutcomeStatus, aggregate_status

NEW = ("retry", "ratelimit", "cache", "health")
LEARNED = ("pool", "timeout", *NEW)
ALL = {s: generate_split(s, DEFAULT_SEED, "v4") for s in Split}
EVERY = [t for s in Split for t in ALL[s] if t.family in NEW]
# variant -> (value key, guard keys the solver reads facts from)
KEYS = {
    "tenacity_wait": "retry.max_attempts",
    "backoff_interval": "retries.tries",
    "resilience4j_retry": "resilience4j.retry.instances.inventory.maxAttempts",
    "token_bucket": "limiter.requests_per_second",
    "leaky_gateway": "rate.per_second",
    "envoy_local": "token_bucket.tokens_per_fill",
    "lru_entries": "cache.max_entries",
    "redis_keys": "redis.max_keys",
    "caffeine_size": "caffeine.maximumSize",
    "k8s_probe": "livenessProbe.initialDelaySeconds",
    "compose_health": "healthcheck.start_period_s",
    "nomad_grace": "check_restart.grace_s",
}
WAIT_KEYS = {
    "tenacity_wait": ("retry.wait_fixed_ms", "retry.attempt_timeout_ms"),
    "backoff_interval": ("retries.interval_ms", "retries.call_timeout_ms"),
    "resilience4j_retry": (
        "resilience4j.retry.instances.inventory.waitDurationMillis",
        "resilience4j.retry.instances.inventory.attemptTimeoutMillis",
    ),
}
verifier = SimulationVerifier()


def _config_path(bench: BenchTask) -> str:
    return next(p for p in bench.environment.files if p.split("/")[0] not in ("logs", "infra"))


def _get(doc: object, dotted: str) -> object:
    for part in dotted.split("."):
        assert isinstance(doc, dict)
        doc = doc[part]
    return doc


def _status(bench: BenchTask, edits: list[tuple[str, str, object]], env_cls=SimulatedEnvironment):  # type: ignore[no-untyped-def]
    session = env_cls(bench.environment, bench.task.allowed_tools)
    for path, key, value in edits:
        res = session.tools.call("set_json_value", {"path": path, "key": key, "value": value})
        assert res.ok, res.output
    return aggregate_status(verifier.verify(bench.task, dict(session.snapshot())))


def _outage_ms(line: str) -> int:
    m = re.search(r"outage_ms=(\d+)", line)
    if m:
        return int(m.group(1))
    s = re.search(r"outage=([\d.]+)s", line)
    assert s
    return round(float(s.group(1)) * 1000)


# ---- reference solvers: read the environment only -----------------------------------------------
def solve_retry(b: BenchTask) -> dict[str, object]:
    f, path = b.environment.files, _config_path(b)
    cfg = json.loads(f[path])
    wait_k, to_k = WAIT_KEYS[b.variant]
    wait, timeout = int(_get(cfg, wait_k)), int(_get(cfg, to_k))  # type: ignore[call-overload]
    own = "inventory-api"
    outage = max(
        _outage_ms(ln)
        for ln in f["logs/app.log"].splitlines()
        if f"upstream={own} " in ln and "outage" in ln
    )
    deadline = json.loads(f["infra/slo.json"])["edge"]["request_deadline_ms"]
    lo = math.ceil(outage / wait) + 1
    hi = (deadline + wait) // (timeout + wait)
    decoy = max(_outage_ms(ln) for ln in f["logs/app.log"].splitlines() if "payments-api" in ln)
    return {"path": path, "key": KEYS[b.variant], "lo": lo, "hi": hi,
            "decoy": math.ceil(decoy / wait) + 1, "wait_key": wait_k, "wait": wait}  # fmt: skip


def solve_ratelimit(b: BenchTask) -> dict[str, object]:
    f, path = b.environment.files, _config_path(b)
    rates = []
    for ln in f["logs/app.log"].splitlines():
        if "scope=replica" in ln and "action=allow" in ln:
            m = re.search(r"rps=(\d+)", ln)
            rates.append(int(m.group(1)) if m else int(re.search(r"rpm=(\d+)", ln).group(1)) // 60)  # type: ignore[union-attr]
    q = json.loads(f["infra/quota.json"])
    usable = q["total_rps"] - q["reserved_rps"] - sum(q["other_tenants_rps"].values())
    decoy = max(
        int(re.search(r"rps=(\d+)", ln).group(1))
        for ln in f["logs/app.log"].splitlines()
        if "action=block" in ln
    )  # type: ignore[union-attr]
    return {
        "path": path, "key": KEYS[b.variant], "lo": max(rates),
        "hi": usable // q["service_replicas"], "whole": usable, "decoy": decoy,
    }  # fmt: skip


def solve_cache(b: BenchTask) -> dict[str, object]:
    f, path = b.environment.files, _config_path(b)
    text = f["logs/app.log"]
    working = int(re.search(r"working_set_keys=(\d+) avg_entry_bytes=(\d+)", text).group(1))  # type: ignore[union-attr]
    avg = int(re.search(r"working_set_keys=(\d+) avg_entry_bytes=(\d+)", text).group(2))  # type: ignore[union-attr]
    # the second, differently written statistics line must agree (units: k and KiB)
    k = float(re.search(r"working_set=([\d.]+)k avg_entry=([\d.]+)KiB", text).group(1))  # type: ignore[union-attr]
    kib = float(re.search(r"working_set=([\d.]+)k avg_entry=([\d.]+)KiB", text).group(2))  # type: ignore[union-attr]
    assert round(k * 1000) == working and round(kib * 1024) == avg
    lim = json.loads(f["infra/limits.json"])
    free_mb = lim["container_memory_mb"] - lim["reserved_for_runtime_mb"]
    decoy = int(re.search(r"cache=session-store working_set_keys=(\d+)", text).group(1))  # type: ignore[union-attr]
    return {"path": path, "key": KEYS[b.variant], "lo": working, "hi": free_mb * 1_048_576 // avg,
            "whole": lim["container_memory_mb"] * 1_048_576 // avg, "decoy": decoy}  # fmt: skip


def solve_health(b: BenchTask) -> dict[str, object]:
    f, path = b.environment.files, _config_path(b)
    starts = []
    for ln in f["logs/app.log"].splitlines():
        if "service=orders-api" not in ln:
            continue
        m = re.search(r"startup_ms=(\d+)", ln)
        starts.append(
            int(m.group(1)) / 1000 if m else float(re.search(r"complete in ([\d.]+)s", ln).group(1))
        )  # type: ignore[union-attr]
    o = json.loads(f["infra/orchestrator.json"])
    decoy = max(
        float(re.search(r"complete in ([\d.]+)s", ln).group(1))
        for ln in f["logs/app.log"].splitlines()
        if "istio-proxy" in ln
    )  # type: ignore[union-attr]
    return {"path": path, "key": KEYS[b.variant], "lo": max(starts),
            "hi": o["progress_deadline_s"] - o["rollout_buffer_s"],
            "whole": o["progress_deadline_s"], "decoy": decoy}  # fmt: skip


SOLVERS = {"retry": solve_retry, "ratelimit": solve_ratelimit, "cache": solve_cache,
           "health": solve_health}  # fmt: skip


def _facts(b: BenchTask) -> dict[str, object]:
    return SOLVERS[b.family](b)


@pytest.mark.parametrize("bench", EVERY, ids=[t.task.task_id for t in EVERY])
def test_every_task_is_solvable_from_the_files_and_the_untouched_task_fails(
    bench: BenchTask,
) -> None:
    fa = _facts(bench)
    lo, hi = fa["lo"], fa["hi"]
    assert lo <= hi  # type: ignore[operator]
    path, key = str(fa["path"]), str(fa["key"])
    assert _status(bench, []) == OutcomeStatus.FAILURE  # the reported symptom is real
    ok = math.ceil(lo) if bench.family == "health" else lo  # type: ignore[call-overload,arg-type]
    for value in {ok, hi, lo}:
        assert _status(bench, [(path, key, value)]) == OutcomeStatus.VERIFIED_SUCCESS, value
    # a fractional value that covers the need also passes (health: the exact start time)
    if bench.family == "health":
        assert _status(bench, [(path, key, lo)]) == OutcomeStatus.VERIFIED_SUCCESS


@pytest.mark.parametrize("bench", EVERY, ids=[t.task.task_id for t in EVERY])
def test_the_obvious_shortcuts_are_rejected(bench: BenchTask) -> None:
    fa = _facts(bench)
    path, key = str(fa["path"]), str(fa["key"])
    lo, hi = fa["lo"], fa["hi"]
    step = 0.1 if bench.family == "health" else 1  # health needs are written to 0.1 s
    below, above = lo - step, hi + step  # type: ignore[operator]
    assert _status(bench, [(path, key, below)]) == OutcomeStatus.FAILURE  # too small
    assert _status(bench, [(path, key, above)]) == OutcomeStatus.FAILURE  # too large
    assert _status(bench, [(path, key, fa["decoy"])]) == OutcomeStatus.FAILURE  # the decoy
    if "whole" in fa:  # sizing against the whole budget instead of this service's share
        assert _status(bench, [(path, key, fa["whole"])]) == OutcomeStatus.FAILURE


@pytest.mark.parametrize("bench", [t for t in EVERY if t.family == "retry"],
                         ids=[t.task.task_id for t in EVERY if t.family == "retry"])  # fmt: skip
def test_retry_cannot_be_solved_by_changing_the_wait_or_the_deadline(bench: BenchTask) -> None:
    fa = _facts(bench)
    path, key = str(fa["path"]), str(fa["key"])
    wait_key = str(fa["wait_key"])
    edits = [(path, key, 3), (path, wait_key, int(fa["wait"]) * 20)]  # type: ignore[call-overload]
    assert _status(bench, edits) == OutcomeStatus.FAILURE  # a guard is violated
    infra = json.loads(bench.environment.files["infra/slo.json"])
    deadline = infra["edge"]["request_deadline_ms"]
    assert _status(bench, [("infra/slo.json", "edge.request_deadline_ms", deadline * 100),
                           (path, key, int(fa["hi"]) + 40)]) == OutcomeStatus.FAILURE  # type: ignore[call-overload]  # fmt: skip


@pytest.mark.parametrize("bench", EVERY[:12], ids=[t.task.task_id for t in EVERY[:12]])
def test_verification_is_identical_in_the_simulated_and_the_real_environment(
    bench: BenchTask,
) -> None:
    fa = _facts(bench)
    edit = (str(fa["path"]), str(fa["key"]), math.ceil(fa["lo"]))  # type: ignore[call-overload,arg-type]
    for edits in ([], [edit], [(edit[0], edit[1], edit[2] + 10_000)]):
        assert _status(bench, edits) == _status(bench, edits, FsEnvironment)


# ---- dataset shape ---------------------------------------------------------------------------
def test_v4_covers_six_learned_families_and_a_hidden_only_seventh() -> None:
    for split in (Split.DISCOVERY, Split.VALIDATION):
        assert {t.family for t in ALL[split]} == set(LEARNED)
    hidden = ALL[Split.HIDDEN_TRANSFER]
    assert {t.family for t in hidden} == {*LEARNED, "queue"}
    assert (
        len(ALL[Split.DISCOVERY]) == 36 and len(ALL[Split.VALIDATION]) == 24 and len(hidden) == 28
    )
    for family in LEARNED:  # every learned family has enough tasks in each split for the gates
        assert sum(t.family == family for t in ALL[Split.DISCOVERY]) == 6
        assert sum(t.family == family for t in ALL[Split.VALIDATION]) == 4
        assert sum(t.family == family for t in hidden) == 4


def test_hidden_variants_are_never_seen_in_discovery_or_validation() -> None:
    seen = {t.variant for s in (Split.DISCOVERY, Split.VALIDATION) for t in ALL[s]}
    hidden = {t.variant for t in ALL[Split.HIDDEN_TRANSFER]}
    assert not seen & hidden
    assert "amqp_channels" in hidden and "queue" not in {t.family for t in ALL[Split.DISCOVERY]}


def test_new_families_use_different_keys_per_variant_and_are_not_pool_in_disguise() -> None:
    keys: dict[str, set[str]] = {}
    for t in EVERY:
        keys.setdefault(t.family, set()).add(KEYS[t.variant])
    assert all(len(v) == 3 for v in keys.values())  # a different key set per variant
    assert len({k for v in keys.values() for k in v}) == 12  # and across families
    for t in EVERY:
        rng_kinds = [c.kind for c in t.task.success_criteria]
        assert rng_kinds.count("value_in_range") == 1 and "pool_capacity" not in rng_kinds
        assert t.task.task_family in NEW and t.task.risk_level == "low"


def test_v4_is_deterministic_seed_sensitive_and_independent_of_earlier_datasets() -> None:
    a = generate_split(Split.VALIDATION, DEFAULT_SEED, "v4")
    assert [t.model_dump_json() for t in a] == [
        t.model_dump_json() for t in generate_split(Split.VALIDATION, DEFAULT_SEED, "v4")
    ]
    assert [t.model_dump_json() for t in a] != [
        t.model_dump_json() for t in generate_split(Split.VALIDATION, 777, "v4")
    ]
    v2 = {
        t.task.task_id: t.model_dump_json()
        for t in generate_split(Split.VALIDATION, DEFAULT_SEED, "v2")
    }
    shared = [t for t in a if t.task.task_id in v2]
    assert shared and all(t.model_dump_json() != v2[t.task.task_id] for t in shared)  # new numbers


def test_earlier_datasets_are_unchanged_by_the_new_criterion() -> None:
    assert DATASETS["v4"].version == "4.0.0" and DATASETS["v4"].generator_version == "gen/4"
    for key, version in (("v1", "1.0.0"), ("v2", "2.0.0"), ("v3", "3.0.0")):
        assert DATASETS[key].version == version


def test_committed_v4_matches_the_generator_and_private_v4_is_loadable(tmp_path: Path) -> None:
    committed = Path("benchmarks/v4")
    if committed.exists():
        fresh = write_dataset(tmp_path / "pub", DEFAULT_SEED, "v4")
        assert json.loads((committed / "manifest.json").read_text()) == json.loads(
            json.dumps(fresh)
        )
    manifest = write_private_dataset(tmp_path / "priv", 424242, "v4", scale=2)
    assert manifest["splits"]["VALIDATION"]["n_tasks"] == 48  # type: ignore[index]
    loader = DatasetLoader(tmp_path / "pub", EvaluatorAccess(), private_root=tmp_path / "priv")
    write_dataset(tmp_path / "pub", DEFAULT_SEED, "v4")
    assert len(loader.load(Split.HIDDEN_TRANSFER).tasks) == 56
    assert len(loader.load(Split.DISCOVERY).tasks) == 36
