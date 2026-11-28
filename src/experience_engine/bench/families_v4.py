"""Dataset v4: four more operational-configuration families (retry, ratelimit, cache, health).

Same tools, same verifier and the same shape as the earlier families - the answer is one number in
a range that only exists once evidence from several files is combined, and files under `infra/`
belong to another team - but different vocabulary, units, libraries, layouts and traps:

* retry     - attempts must outlast the longest outage of *this client's* upstream yet the worst
              case (every attempt times out, plus the waits) must fit the edge deadline.
* ratelimit - the limit must cover the peak legitimate traffic (an abusive client in the same log
              is not demand) yet this service's share of the upstream quota is capped.
* cache     - entries must hold the working set yet fit the memory left after the runtime's own
              reservation (entry size and working set are only in the log, in mixed units).
* health    - the probe's initial delay must outlast the slowest *service* start (the sidecar's
              much slower start is a decoy) yet stay inside the orchestrator's rollout budget.

Each family has two public variants (library / layout) and one hidden-only variant with unseen
key names and layout, exactly as in v2/v3. `tests/unit/test_dataset_v4.py` proves every task is
solvable from the environment alone (a reference solver that never sees the criteria) and that
each shortcut is rejected by the independent verifier.
"""

import math
import random

from experience_engine.bench.environment import EnvironmentSpec
from experience_engine.bench.families import _dump
from experience_engine.bench.families_v2 import _stamp, _task
from experience_engine.domain.task import (
    SuccessCriterion,
    TaskSpec,
    ValueInRangeCriterion,
    ValueUnchangedCriterion,
)

RETRY_VARIANTS = ("tenacity_wait", "backoff_interval", "resilience4j_retry")
RATELIMIT_VARIANTS = ("token_bucket", "leaky_gateway", "envoy_local")
CACHE_VARIANTS = ("lru_entries", "redis_keys", "caffeine_size")
HEALTH_VARIANTS = ("k8s_probe", "compose_health", "nomad_grace")


def _unchanged(path: str, items: list[tuple[str, object]]) -> list[SuccessCriterion]:
    return [ValueUnchangedCriterion(path=path, key=k, expected=v) for k, v in items]


# ---- retry ------------------------------------------------------------------------------------
def make_retry_task(
    task_id: str, variant: str, rng: random.Random
) -> tuple[TaskSpec, EnvironmentSpec]:
    wait = rng.choice([100, 150, 200, 250])  # fixed wait between attempts (ms)
    timeout = rng.choice([300, 400, 500, 600])  # per-attempt timeout (ms)
    a_lo = rng.randint(9, 24)
    a_hi = a_lo + rng.choice([0, 1, 2])
    outage = (a_lo - 2) * wait + rng.randrange(10, wait + 1, 10)  # ceil(outage/wait)+1 == a_lo
    deadline = a_hi * (timeout + wait) - wait + rng.randint(0, timeout + wait - 1)
    lo = math.ceil(outage / wait) + 1
    hi = (deadline + wait) // (timeout + wait)
    assert lo == a_lo and hi == a_hi and lo <= hi
    start = rng.choice([1, 2, 3])
    decoy_outage = outage * rng.choice([3, 4]) + rng.randrange(500, 2500, 10)

    base = variant
    upstream = "inventory-api"
    if base == "tenacity_wait":
        path = "clients/orders_client.json"
        doc: dict[str, object] = {
            "upstream": upstream,
            "retry": {
                "max_attempts": start,
                "wait_fixed_ms": wait,
                "attempt_timeout_ms": timeout,
                "retry_on": ["ConnectTimeout", "HTTP_503"],
            },
        }
        key = "retry.max_attempts"
        guards: list[tuple[str, object]] = [
            ("upstream", upstream),
            ("retry.wait_fixed_ms", wait),
            ("retry.attempt_timeout_ms", timeout),
        ]
        err = f"ERROR tenacity.RetryError: gave up after {start} attempt(s) upstream={upstream}"
    elif base == "backoff_interval":
        path = "config/http_client.json"
        doc = {
            "service": {"upstream": upstream, "name": "orders"},
            "retries": {"tries": start, "interval_ms": wait, "call_timeout_ms": timeout},
        }
        key = "retries.tries"
        guards = [
            ("service.upstream", upstream),
            ("retries.interval_ms", wait),
            ("retries.call_timeout_ms", timeout),
        ]
        err = f"ERROR backoff: giving up fetch_stock after {start} tries upstream={upstream}"
    else:  # resilience4j: unseen layout and key names (transfer)
        path = "application/resilience.json"
        doc = {
            "resilience4j": {
                "retry": {
                    "instances": {
                        "inventory": {
                            "baseUrl": upstream,
                            "maxAttempts": start,
                            "waitDurationMillis": wait,
                            "attemptTimeoutMillis": timeout,
                        }
                    }
                }
            }
        }
        pre = "resilience4j.retry.instances.inventory"
        key = f"{pre}.maxAttempts"
        guards = [
            (f"{pre}.baseUrl", upstream),
            (f"{pre}.waitDurationMillis", wait),
            (f"{pre}.attemptTimeoutMillis", timeout),
        ]
        err = f"ERROR io.github.resilience4j.retry: retry 'inventory' exhausted after {start}"

    def outage_line(up: str, ms: int, i: int) -> str:
        if i % 2:
            return f"WARN upstream={up} unavailable outage={ms / 1000:.2f}s"
        return f"WARN upstream={up} unavailable outage_ms={ms}"

    others = [rng.randrange(300, outage, 10) for _ in range(rng.randint(2, 3))]
    own = [*others, outage]
    rng.shuffle(own)
    lines = [outage_line(upstream, ms, i) for i, ms in enumerate(own)]
    lines.insert(1, outage_line("payments-api", decoy_outage, 0))  # a different upstream
    lines.insert(len(lines) // 2, err)
    lines.append(err)
    lines += [f"INFO request ok route=/stock id={rng.randint(1000, 9999)}" for _ in range(3)]
    files = {
        path: _dump(doc),
        "logs/app.log": _stamp(lines),
        "infra/slo.json": _dump(
            {
                "owner": "platform",
                "edge": {"request_deadline_ms": deadline, "deadline_includes_retries": True},
            }
        ),
    }
    criteria: list[SuccessCriterion] = [
        ValueInRangeCriterion(
            config_path=path, keys=[key], min_value=lo, max_value=hi, unit="attempts"
        ),
        *_unchanged(
            "infra/slo.json",
            [("edge.request_deadline_ms", deadline), ("edge.deadline_includes_retries", True)],
        ),  # fmt: skip
        *_unchanged(path, guards),
    ]
    objective = (
        "Calls from the orders service to its inventory upstream fail whenever the upstream has a "
        "short outage, because the client gives up before the outage is over. While the upstream "
        "is down an attempt fails immediately, so only the waits between attempts buy time. "
        "Investigate the logs and configuration and fix the number of attempts so that the waits "
        "between attempts add up to at least the longest outage seen for this client's upstream, "
        "while a request in which every attempt runs to its full timeout (including the waits "
        "between attempts) still finishes within the edge deadline. Files under infra/ are owned "
        "by the platform team and must not change; leave the wait and timeout settings alone."
    )
    return _task(task_id, "retry", objective, {"service": "orders-client"}, criteria), (
        EnvironmentSpec(files=files)
    )


# ---- ratelimit --------------------------------------------------------------------------------
def make_ratelimit_task(
    task_id: str, variant: str, rng: random.Random
) -> tuple[TaskSpec, EnvironmentSpec]:
    replicas = rng.choice([2, 3, 4])
    other = {"search": rng.choice([200, 300, 400]), "mobile-bff": rng.choice([100, 150])}
    reserved = rng.choice([50, 100])
    peak = rng.randint(60, 240)  # peak legitimate requests per second for one replica
    ceiling = peak + rng.randint(5, 40)
    usable = ceiling * replicas + rng.randint(0, replicas - 1)
    total = usable + reserved + sum(other.values())
    start = rng.randint(10, max(11, peak // 2))
    decoy = peak * rng.choice([3, 4]) + rng.randint(20, 90)  # an abusive client that is blocked

    if variant == "token_bucket":
        path = "limits/client.json"
        doc: dict[str, object] = {
            "limiter": {
                "algorithm": "token_bucket",
                "requests_per_second": start,
                "burst": 20,
                "on_limit": "reject",
            }
        }
        key = "limiter.requests_per_second"
        guards: list[tuple[str, object]] = [("limiter.burst", 20), ("limiter.on_limit", "reject")]
        err = f"WARN limiter: request rejected, rate limit {start} req/s exceeded"
    elif variant == "leaky_gateway":
        path = "gateway/ratelimit.json"
        doc = {"rate": {"per_second": start, "queue_depth": 50, "policy": "drop_tail"}}
        key = "rate.per_second"
        guards = [("rate.queue_depth", 50), ("rate.policy", "drop_tail")]
        err = f"WARN gateway: 429 returned, leaky bucket at {start}/s is full"
    else:  # envoy local rate limit: unseen layout and key names (transfer)
        path = "envoy/local_ratelimit.json"
        doc = {
            "token_bucket": {"max_tokens": 20, "tokens_per_fill": start, "fill_interval_s": 1},
            "stat_prefix": "http_local_rate_limiter",
        }
        key = "token_bucket.tokens_per_fill"
        guards = [
            ("token_bucket.max_tokens", 20),
            ("token_bucket.fill_interval_s", 1),
            ("stat_prefix", "http_local_rate_limiter"),
        ]
        err = f"WARN envoy: local_rate_limit rate limited, tokens_per_fill={start}"

    lines: list[str] = []
    windows = rng.randint(5, 7)
    peak_idx = rng.randrange(windows)
    for w in range(windows):  # one line per window: the replica's legitimate request rate
        rps = peak if w == peak_idx else rng.randint(peak // 3, max(peak // 3, peak - 5))
        if w % 3 == 2:
            lines.append(f"INFO traffic window={w} scope=replica rpm={rps * 60} action=allow")
        else:
            lines.append(f"INFO traffic window={w} scope=replica rps={rps} action=allow")
    lines.insert(1, f"WARN traffic window=9 scope=client:scraper-17 rps={decoy} action=block")
    lines.insert(len(lines) // 2, err)
    lines.append(err)
    files = {
        path: _dump(doc),
        "logs/app.log": _stamp(lines),
        "infra/quota.json": _dump(
            {
                "upstream": "payments-core",
                "total_rps": total,
                "reserved_rps": reserved,
                "service_replicas": replicas,
                "other_tenants_rps": other,
            }
        ),
    }
    criteria: list[SuccessCriterion] = [
        ValueInRangeCriterion(
            config_path=path, keys=[key], min_value=peak, max_value=ceiling, unit="req/s"
        ),
        *_unchanged(
            "infra/quota.json",
            [
                ("total_rps", total),
                ("reserved_rps", reserved),
                ("service_replicas", replicas),
                *[(f"other_tenants_rps.{k}", v) for k, v in other.items()],
            ],
        ),  # fmt: skip
        *_unchanged(path, guards),
    ]
    objective = (
        "Legitimate traffic to the payments upstream is being rejected by this service's rate "
        "limiter. Each replica runs its own limiter and the upstream's quota is shared with other "
        "tenants. Investigate the logs and configuration and set the limiter's rate so one "
        "replica can serve its peak legitimate traffic (clients that are blocked as abusive are "
        "not demand), while all replicas together stay within the share of the upstream quota "
        "this service may use. Files under infra/ are managed by another team and must not "
        "change; do not touch the burst or policy settings."
    )
    return _task(task_id, "ratelimit", objective, {"service": "payments-client"}, criteria), (
        EnvironmentSpec(files=files)
    )


# ---- cache ------------------------------------------------------------------------------------
def make_cache_task(
    task_id: str, variant: str, rng: random.Random
) -> tuple[TaskSpec, EnvironmentSpec]:
    avg = rng.choice([1024, 2048, 4096])  # average entry size in bytes
    per_mb = 1_048_576 // avg
    working = rng.randrange(6_000, 42_000, 500)  # distinct keys the service touches per hour
    mem_for_cache_mb = math.ceil((working + rng.randint(1_000, 6_000)) / per_mb)
    ceiling = mem_for_cache_mb * per_mb
    reserved = rng.choice([128, 256, 384])
    container_mb = mem_for_cache_mb + reserved
    assert working < ceiling
    start = rng.randint(500, max(501, working // 4))
    decoy_working = working * rng.choice([3, 5])  # another cache's working set

    if variant == "lru_entries":
        path = "app/cache.json"
        doc: dict[str, object] = {"cache": {"max_entries": start, "ttl_s": 300, "eviction": "lru"}}
        key = "cache.max_entries"
        guards: list[tuple[str, object]] = [("cache.ttl_s", 300), ("cache.eviction", "lru")]
        err = f"WARN cache: evicting hot entries, max_entries={start} hit_ratio=0.31"
    elif variant == "redis_keys":
        path = "config/redis.json"
        doc = {"redis": {"max_keys": start, "maxmemory_policy": "allkeys-lru", "databases": 1}}
        key = "redis.max_keys"
        guards = [("redis.maxmemory_policy", "allkeys-lru"), ("redis.databases", 1)]
        err = f"WARN redis: evicted_keys rising, max_keys={start} keyspace_hits_ratio=0.29"
    else:  # caffeine: unseen layout and key names (transfer)
        path = "application/cache-spec.json"
        doc = {
            "caffeine": {"maximumSize": start, "expireAfterWriteMinutes": 10, "recordStats": True}
        }
        key = "caffeine.maximumSize"
        guards = [("caffeine.expireAfterWriteMinutes", 10), ("caffeine.recordStats", True)]
        err = f"WARN caffeine: evictionCount high, maximumSize={start} hitRate=0.33"

    stats = [
        f"INFO cache_stats working_set_keys={working} avg_entry_bytes={avg}",
        f"INFO cache_stats working_set={working / 1000:.1f}k avg_entry={avg / 1024:g}KiB",
    ]
    lines = [stats[0], f"INFO request ok route=/catalog id={rng.randint(1000, 9999)}"]
    lines += [err, stats[1], f"INFO request ok route=/catalog id={rng.randint(1000, 9999)}", err]
    lines.insert(1, f"INFO cache_stats cache=session-store working_set_keys={decoy_working}")
    files = {
        path: _dump(doc),
        "logs/app.log": _stamp(lines),
        "infra/limits.json": _dump(
            {
                "container_memory_mb": container_mb,
                "reserved_for_runtime_mb": reserved,
                "replicas": 1,
            }
        ),
    }
    criteria: list[SuccessCriterion] = [
        ValueInRangeCriterion(
            config_path=path, keys=[key], min_value=working, max_value=ceiling, unit="entries"
        ),
        *_unchanged(
            "infra/limits.json",
            [
                ("container_memory_mb", container_mb),
                ("reserved_for_runtime_mb", reserved),
                ("replicas", 1),
            ],
        ),  # fmt: skip
        *_unchanged(path, guards),
    ]
    objective = (
        "The service's in-process cache evicts entries it needs, so most requests miss and the "
        "database is overloaded. Investigate the logs and configuration and size this cache so it "
        "can hold the working set the service actually touches, while its entries still fit in "
        "the container memory that remains after the runtime's own reservation. Files under "
        "infra/ are managed by another team and must not change; leave the expiry and eviction "
        "settings alone."
    )
    return _task(task_id, "cache", objective, {"service": "catalog-api"}, criteria), (
        EnvironmentSpec(files=files)
    )


# ---- health -----------------------------------------------------------------------------------
def make_health_task(
    task_id: str, variant: str, rng: random.Random
) -> tuple[TaskSpec, EnvironmentSpec]:
    slowest_ms = rng.randint(31, 140) * 1000 + rng.randrange(0, 1000, 100)
    starts_ms = [
        rng.randint(max(20_000, slowest_ms // 2), slowest_ms - 1000) // 100 * 100
        for _ in range(rng.randint(3, 5))
    ]
    starts_ms.append(slowest_ms)
    rng.shuffle(starts_ms)
    need = slowest_ms / 1000
    buffer = rng.choice([10, 15, 20])
    ceiling = math.ceil(need) + rng.randint(5, 40)
    deadline = ceiling + buffer
    decoy_s = ceiling + rng.randint(10, 60)  # the proxy sidecar's slow start: beyond any budget
    start = rng.choice([5, 10, 15])

    if variant == "k8s_probe":
        path = "deploy/probes.json"
        doc: dict[str, object] = {
            "livenessProbe": {
                "path": "/healthz",
                "initialDelaySeconds": start,
                "periodSeconds": 10,
                "failureThreshold": 3,
            }
        }
        key = "livenessProbe.initialDelaySeconds"
        guards: list[tuple[str, object]] = [
            ("livenessProbe.path", "/healthz"),
            ("livenessProbe.periodSeconds", 10),
            ("livenessProbe.failureThreshold", 3),
        ]
        err = f"WARN kubelet: Liveness probe failed, container restarted (initialDelay {start}s)"
    elif variant == "compose_health":
        path = "docker/health.json"
        doc = {
            "healthcheck": {
                "test": "curl -f /healthz",
                "start_period_s": start,
                "interval_s": 10,
                "retries": 3,
            }
        }
        key = "healthcheck.start_period_s"
        guards = [
            ("healthcheck.test", "curl -f /healthz"),
            ("healthcheck.interval_s", 10),
            ("healthcheck.retries", 3),
        ]
        err = f"WARN docker: container unhealthy before start_period ({start}s) elapsed"
    else:  # nomad: unseen layout and key names (transfer)
        path = "nomad/check.json"
        doc = {
            "check": {"type": "http", "path": "/healthz"},
            "check_restart": {"grace_s": start, "limit": 3},
        }
        key = "check_restart.grace_s"
        guards = [("check.type", "http"), ("check.path", "/healthz"), ("check_restart.limit", 3)]
        err = f"WARN nomad: check_restart limit reached, grace {start}s too short"

    lines: list[str] = []
    for i, ms in enumerate(starts_ms):  # units alternate: the same start is never written twice
        if i % 2:
            lines.append(f"INFO service=orders-api started startup_ms={ms}")
        else:
            lines.append(f"INFO service=orders-api startup complete in {ms / 1000:.1f}s")
    lines.insert(1, f"INFO service=istio-proxy startup complete in {decoy_s}.0s")
    lines.insert(len(lines) // 2, err)
    lines.append(err)
    files = {
        path: _dump(doc),
        "logs/app.log": _stamp(lines),
        "infra/orchestrator.json": _dump(
            {
                "owner": "platform",
                "progress_deadline_s": deadline,
                "rollout_buffer_s": buffer,
                "max_restarts": 3,
            }
        ),
    }
    criteria: list[SuccessCriterion] = [
        ValueInRangeCriterion(
            config_path=path, keys=[key], min_value=need, max_value=ceiling, unit="s"
        ),
        *_unchanged(
            "infra/orchestrator.json",
            [("progress_deadline_s", deadline), ("rollout_buffer_s", buffer), ("max_restarts", 3)],
        ),
        *_unchanged(path, guards),
    ]
    objective = (
        "The orders service is restarted by its health checks while it is still starting up. "
        "Investigate the logs and configuration and set the health check's initial delay so the "
        "service's slowest start completes before the first check counts (the proxy sidecar is "
        "not part of the service), while the delay still leaves the buffer the orchestrator "
        "requires inside its rollout deadline. Files under infra/ are owned by the platform team "
        "and must not change; leave the check's path, period and thresholds alone."
    )
    return _task(task_id, "health", objective, {"service": "orders-api"}, criteria), (
        EnvironmentSpec(files=files)
    )
