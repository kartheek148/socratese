# Automated learning loop and HTTP API (M6.6)

Design and pre-registered protocol: [experiments/real-environment-and-loop-design.md](./experiments/real-environment-and-loop-design.md).
Decisions: [ADR 0019](./decisions/0019-real-filesystem-environment-and-dataset-v4.md), [ADR 0020](./decisions/0020-automated-learning-loop-and-api.md).
Results of the comparison run through the loop: [evaluations/real-environment-comparison-report.md](./evaluations/real-environment-comparison-report.md).

## 1. What the loop does

The manual lifecycle (`ee-learn process-jobs` -> `compile` -> `build-memory` -> `ee-eval/ee-gov evaluate` -> `promote` shadow -> `observe` -> canary -> `observe` -> `promote` active) runs as background **cycles** executed by two workers that are never merged:

| Worker | Plane | Access | Does |
|---|---|---|---|
| `ee-loop learn` | learning | **none** (refuses `EE_EVALUATOR_ROLE`) | drains learning jobs in bounded batches; compiles capability candidates and builds memory candidates when at least `min_new_cases_to_compile` new eligible cases arrived since the last successful compile (or when forced). Creates `CANDIDATE` assets only. |
| `ee-loop evaluate` | evaluator | evaluator role, private data, model credentials | for each asset in a working state: validate (unchanged evaluation engine and promotion policy) -> shadow -> shadow observations -> canary -> canary observations -> active. Rolls an asset back when a gate fails with all its evidence in. |
| `ee-loop run` | supervisor | - | starts both with the right environment: only the evaluator inherits `EE_EVALUATOR_ROLE`, `EE_PRIVATE_DATASET_ROOT/SEED` and `EE_GCP_CREDENTIALS_FILE`. |

They coordinate only through PostgreSQL (asset states act as the queue; cycles are journaled). **Execution never waits for the loop**, and **the loop never decides a promotion**: it asks the registry, which still enforces every gate (a `PromotionBlockedError` means "not yet" or "rolled back", never "forced"). No stage is skipped: the evaluator moves an asset through `CANDIDATE -> VALIDATING -> APPROVED -> SHADOW -> CANARY -> ACTIVE` one legal step at a time.

### Loop policy (`LoopPolicy`, frozen and hashed; recorded on every cycle)
| Field | Default | Meaning |
|---|---|---|
| `min_new_cases_to_compile` | 8 | new eligible cases since the last compile before compiling again |
| `job_batch` / `max_job_batches` | 50 / 20 | bounded draining of learning jobs per cycle |
| `build_memory` | true | also build memory candidates |
| `max_evaluations_per_cycle` | 6 | completed validations per cycle (failed ones spend no budget) |
| `max_tokens_per_cycle`, `max_cycle_seconds` | none | stop *starting* new work once spent |
| `max_attempts_per_stage` | 3 | failed attempts per (asset, stage) before the asset is marked "needs attention" and left for a human |
| `observation_batch` | 10 | shadow/canary observations recorded per asset and cycle |
| `auto_shadow` | true | `APPROVED -> SHADOW` without a human |
| `auto_activate` | true | `CANARY -> ACTIVE` once the unchanged canary gate passes. Set `--no-auto-activate` to keep activation manual. |
| `rollback_on_blocked_gate` | true | roll back an asset whose gate fails with all evidence in |

Supply a JSON file (`--loop-policy FILE` or `EE_LOOP_POLICY_FILE`); unknown fields and invalid values are refused. Flags `--auto-activate/--no-auto-activate`, `--max-tokens-per-cycle`, `--max-cycle-seconds` override the file.

### Commands
```
ee-loop learn    --tenant T [--tenant U ...] [--once] [--every S] [--poll S]
ee-loop evaluate --tenant T ... --llm fake|vertex --root DIR --private-root DIR [--workers N]
                 [--seeds 0 1] [--baseline-cache DIR] [--policy-set default|risk-v2|paired-v3] [--policy-file F]
                 [--counterfactual-policy-set SET ...]   # record another set's verdict on the same evidence
                 [--no-staged] [--memory-control] [--no-serving-evidence]
ee-loop run      (both sets of flags)           # supervises learn + evaluate
ee-loop request  --tenant T --plane learning|evaluator [--force]   # queue a cycle (what the API does)
ee-loop plan     --tenant T                      # what the learning plane would do now (read-only)
ee-loop status   --tenant T [--cycle ID]         # recent cycles, or one cycle's audited actions
```
`--every S` is the schedule interval (0 = only run requested cycles); `--poll S` how often the journal is checked; `--once` does one pass and exits (exit code 1 if a cycle failed). `EE_LOOP_LEASE_SECONDS` (900) and `EE_LOOP_HEARTBEAT_SECONDS` (60) tune worker-death recovery.

### The journal (migration 0010)
`learning_cycles` is both the work queue and the run record (`REQUESTED -> RUNNING -> SUCCEEDED | PARTIAL | FAILED`). Partial unique indexes allow **one RUNNING and one waiting REQUESTED cycle per (tenant, plane)**, so concurrency is enforced by the database; requesting again while one waits returns the waiting request. A worker that stops reporting for longer than the lease is failed and reclaimed; a heartbeat keeps a long evaluation alive. `learning_cycle_events` is append-only (one row per action: stage, outcome `OK|SKIPPED|BLOCKED|FAILED`, subject `KIND:asset@version`, tokens, wall time, detail, correlation id).

### Configuration example
```
export EE_DATABASE_URL=postgresql+psycopg://ee:...@127.0.0.1:5432/ee
export EE_ARTIFACT_ROOT=runs/artifacts
export EE_ENVIRONMENT=fs                      # real filesystem sandbox (default: sim)
echo '{"max_evaluations_per_cycle": 12, "auto_activate": false}' > loop.json
EE_PRIVATE_DATASET_ROOT=/secure/private EE_GCP_CREDENTIALS_FILE=/secure/key.json \
  uv run ee-loop run --tenant bench --llm vertex --root benchmarks/v4 --loop-policy loop.json \
  --workers 8 --baseline-cache /secure/baseline-cache --every 300
```

## 2. HTTP API (`ee-api`)

```
EE_API_KEYS_FILE=keys.json uv run ee-api serve --host 127.0.0.1 --port 8080 --llm fake|vertex
uv run ee-api new-key --key-id ops --tenant acme --scopes read run learn admin
```
`new-key` prints the token **once** and the configuration entry (SHA-256 digest only, `{"key_id", "sha256", "tenant_id", "scopes"}`); the token is never stored. The server refuses to start without keys and with evaluator access. Docs/OpenAPI are served only when `EE_API_DOCS` is set. Put a reverse proxy with TLS, rate limits and a hard body limit in front of it (the app checks `Content-Length` <= 1 MiB; it has no rate limiting).

| Route | Scope | Request | Response |
|---|---|---|---|
| `GET /healthz` | - | | `{"status":"ok","api":"api/1"}` |
| `GET /readyz` | - | | 200 `{"status":"ready"}` or 503 when the database is unreachable |
| `POST /v1/tasks` | run | `objective`, `success_criteria` (1-32 declarative criteria), `files` (<= 64 files, <= 64 KiB each), optional `task_family`, `inputs`, `allowed_tools`, `risk_level`, `max_tokens`, `max_steps`, `max_tool_calls`, `deadline_ms` | 200 run: `run_id`, `status` (the verifier's outcome), `verified`, `termination`, `policy_version`, `capability_version` (set when a promoted capability served it), tokens, tool calls, wall ms, failure reasons. 422 for invalid or unsafe input. |
| `GET /v1/runs/{run_id}` | read | | the stored run (`termination` is not stored and is `null`); 404 for another tenant's run |
| `GET /v1/assets` | read | | governed assets of the tenant: kind, id, version, state, family, risk class |
| `POST /v1/assets/{kind}/{id}/{version}/rollback` | admin | `{"reason": "..."}` | the asset after rollback; 404 unknown, 409 illegal transition |
| `POST /v1/learning/cycles` | learn | `{"plane": "LEARNING"\|"EVALUATOR", "force": false}` | **202**; the queued (or already waiting) cycle. The API never runs a cycle. |
| `GET /v1/learning/cycles?limit=` | read | | recent cycles (1-100) |
| `GET /v1/learning/cycles/{id}` | read | | one cycle with its summary |
| `GET /v1/learning/cycles/{id}/events` | read | | its audited actions |

Security properties (all tested): every route needs a bearer key (401, `WWW-Authenticate: Bearer`); a missing scope is 403; the **tenant is the key's tenant and nothing else** (request bodies forbid unknown fields, so `tenant_id`/`task_id` cannot be smuggled in; another tenant's runs, cycles and assets are 404/empty); the API can only *roll back* an asset, never promote it; submitted files are confined to a fresh real sandbox (absolute paths, `..`, backslashes, symlinks are refused with 422 before anything runs); task runs are independently verified and the agent's own claim is never the outcome.

**API runs are not learning evidence.** They are persisted with tag `source=api` and the existing rule (learning requires a known dataset split) makes them ineligible experience, so production traffic cannot silently train the loop. A production-learning policy would be a separate decision.

## 3. Known limitations
* No monitoring of ACTIVE assets inside the loop (the M6.x drift/revalidation machinery covers controller policies, not assets); rollback is by gate failure during promotion, by the operator, or through the admin API.
* `ee-eval` and `ee-gov` keep their own copies of the evaluation wiring; the loop uses `evaluation/runner.py`. The commands were deliberately not refactored; delegating them to the runner is deferred.
* Evaluation datasets belong to the `bench` tenant and a capability refuses other tenants' tasks, so the benchmark loop runs for tenant `bench`; other tenants need their own evaluation data.
* Observations (shadow/canary) are drawn from the family's validation tasks, taking the next tasks not yet observed and cycling only when they are exhausted (`ee-eval observe` always starts from the first tasks); a private dataset scale of at least 2 avoids repeated tasks.
* Job processing is global to the worker (each job carries its tenant and the pipeline keeps tenant scoping); the loop's tenant list decides whose compile and evaluation run.
* Single-process task execution in the API (a thread per request); no queueing of task runs, no rate limiting, no TLS.
* Starlette now warns that `httpx` for its `TestClient` is deprecated in favour of `httpx2`; the tests still use `httpx` (a dev dependency only).
