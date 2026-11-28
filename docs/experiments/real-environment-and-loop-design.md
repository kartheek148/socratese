# Design: real environment, dataset v4, automated loop, API (M6.5 / M6.6)

Written **before** the evaluation and comparison seeds were generated or any evaluation/comparison run
was started. Sections 1-6 describe what was built; section 7 is the pre-registered protocol. Anything
that changes after the first evaluation run is appended to section 9 (deviation log), never edited
above it.

## 1. Request and scope
The request had two parts: (1) a *real task environment* with 3-5 more task families, then a re-run of
the baseline vs. memory vs. capability comparison; (2) make the learning loop run without manual steps
and put a thin FastAPI layer on top. Delivered as two milestone-sized units:

* **M6.5** real filesystem environment, dataset v4 (four new families), real-model comparison.
* **M6.6** automated learning loop (journal, two plane workers, evaluator runner, `ee-loop`) and the
  API (`ee-api`). The comparison is run *through* the loop.

Not in scope (documented in the report): learning from production (API) traffic, ACTIVE-asset
monitoring/drift handling inside the loop, a code-execution sandbox, multi-node scheduling, rate
limiting in the API, delegating the legacy `ee-eval`/`ee-gov` commands to the new runner.

**Assumption to flag:** "real environment" is interpreted as a *real filesystem sandbox* (real file
I/O, real path confinement, a real directory per session) with the **identical tool contract** as the
simulator. It is not a code-execution sandbox: the repository rules forbid executing arbitrary
model-generated code, and none of the families need it.

## 2. What was reused and what is new
| Area | Existing | Decision |
|---|---|---|
| Tools / sessions | `ports/tools.py`, `SimulatedEnvironment`, `new_session` call sites | keep the contract; add `FsEnvironment`; route every session through `bench/session.py` (`EE_ENVIRONMENT=sim|fs`, sim stays default so all earlier baselines are unchanged); environment version enters config hashes and baseline-cache keys |
| Verifier | declarative criteria, `sim-verifier/1` | add one criterion kind (`value_in_range`); existing kinds unchanged |
| Datasets | v1-v3 generators, `SPLIT_PLAN`, private seeds | add v4 (`gen/4`), same split mechanics; dataset name unchanged |
| Learning | `LearningJobProcessor`, `CandidateCompilerService`, memory builder | wrapped, not changed |
| Evaluation | `evaluate(plan)`, `evaluate_memory`, `default-low`, shadow/canary gates | wrapped by `evaluation/runner.py`; **no gate, threshold or statistic changed** |
| Registries | `GovernedRegistry` | two read helpers added (`observation_count`, `required_observations`); every transition and gate is still enforced there |
| Execution | orchestrator, `RuleCapabilityPolicy`, capability runtime | used as is by the API |
| New | - | `domain/automation.py`, `ports/automation.py`, `automation/` (pure), `adapters/db/loop_store.py`, migration 0010, `loop_wiring.py`, `loop_cli.py`, `api/` (+ `ports/api.py`, `api_wiring.py`, `api_cli.py`) |

## 3. Environment (`fs-env/1`)
A new temporary directory per session (mode 0700), populated from the task's files, removed on close
and on garbage collection. Same tools, same messages as `sim-env/1` (a randomised lock-step test of 300
calls proves parity, and the verifier gives identical verdicts on both). Confinement: no absolute
paths, `..`, backslashes, NUL, or symlinks; replace-writes are atomic and fsync'ed; 1 MiB per file and
512 files per session. Setup refuses unsafe task files (`EnvironmentSetupError`). The root can be moved
with `EE_ENV_ROOT`. Real I/O is the only difference from the simulator.

## 4. Dataset v4 (`gen/4`, version 4.0.0)
Four families, each reducing to *one number in a range that only exists once evidence from several
files is combined*, with files under `infra/` owned by another team (guard criteria), a decoy line, and
unit-mixing traps. Two public variants per family plus one hidden-only variant with unseen key names:

| Family | Rule (verified independently) | Decoy / trap |
|---|---|---|
| retry | waits between attempts must cover the longest outage of *this client's upstream*; worst case (every attempt times out) must fit the edge deadline | another upstream's longer outage; `ms` vs `s` units |
| ratelimit | limit covers peak *legitimate* traffic yet this service's share of the upstream quota caps it | an abusive client's traffic in the same log |
| cache | entries hold the working set yet fit the memory left after the runtime reservation | entry size and working set only in the log, mixed units |
| health | initial delay outlasts the slowest *service* start yet fits the rollout budget | the sidecar's much slower start |

Splits: DISCOVERY 36 tasks (6 learned families x 2 public variants x 3), VALIDATION 24, HIDDEN_TRANSFER 28
(hidden variant x 4 per family plus the never-learned `queue` family x 4); private splits scale with
`--scale`. `pool` and `timeout` are re-used from v2/v3 so the new families are compared against known
ones. `tests/unit/test_dataset_v4.py` proves solvability from the environment alone (a reference solver
that never sees the criteria), rejection of every shortcut, sim/fs verification parity and determinism.

**Calibration (disclosed).** Two real-model baseline runs on *private calibration seeds* (not used for
any gate or comparison) were made before freezing. First seed: cache 4/4, health 4/4, ratelimit 4/4,
retry 0/4, pool 1/4, timeout 1/4. Inspection showed the retry objective admitted a second reading
(counting each failed attempt as costing the call timeout), so the objective was changed to state that
only the waits between attempts buy time during an outage (a specification fix; the answer range and
all traps are unchanged). Second, fresh seed after the fix: cache 4/4, health 4/4, retry 4/4,
ratelimit 2/4, timeout 2/4, pool 1/4. The generators were then frozen (commit `cc300ce`) and difficulty
was **not** tuned further. Consequence stated up front: **cache, health and (probably) retry sit at or
near a baseline ceiling**, so on them a success gain cannot be demonstrated; only cost and
non-inferiority can be assessed.

## 5. Automated loop (M6.6)
Two planes, never merged (rule: execution never waits for learning; learning never touches evaluator
data; generated assets are untrusted candidates that only the evaluation/promotion workflow may expose):

* **Learning plane** (`LearningPlaneCycle`, pure, no evaluator access, refuses `EE_EVALUATOR_ROLE`):
  drain learning jobs in bounded batches; compile capability candidates and build memory candidates
  when at least `min_new_cases_to_compile` new eligible cases arrived since the last successful
  compile (or when forced). It only creates CANDIDATE assets.
* **Evaluator plane** (`EvaluatorPlaneCycle`, pure; the wiring holds evaluator access): for each asset
  in a working state, advance it one legal step at a time with **no stage skipped**: validate with the
  unchanged evaluation engine and promotion policy (APPROVED / REJECTED / still VALIDATING), start
  shadow, record shadow observations, advance to canary when the registry's gate passes, record canary
  observations, activate when the canary gate passes. A gate that fails with all its evidence in rolls
  the asset back; a gate that is merely waiting for observations waits. The loop never decides a
  promotion: it calls the registry and reports what the registry said.
* **Bounds:** per cycle `max_evaluations_per_cycle`, optional token and wall-clock budgets (they stop
  *starting* work), `max_attempts_per_stage` failed attempts per (asset, stage) before an asset is
  marked "needs attention" and left for a human, `observation_batch` observations per asset and cycle.
  `auto_shadow` and `auto_activate` can switch the last steps back to manual. All values are in a frozen,
  hashed `LoopPolicy` recorded on every cycle.
* **Journal** (migration 0010): `learning_cycles` is both the work queue and the run record; partial
  unique indexes allow one RUNNING and one waiting REQUESTED cycle per (tenant, plane) so concurrency
  is enforced by PostgreSQL; a worker that dies is reclaimed after a lease, and a heartbeat keeps a
  long silent evaluation alive. `learning_cycle_events` is append-only (every action with stage,
  outcome, subject, tokens, wall time, correlation id). Downgrade refuses while cycles exist.
* **Workers:** `ee-loop learn` and `ee-loop evaluate` coordinate only through the journal and asset
  states; `ee-loop run` supervises both and gives only the evaluator the evaluator role, the private
  dataset location and the model credentials. `request`, `plan`, `status` are operator tools.
* **Cost of the loop is part of lifecycle cost:** every evaluation's executed tokens are journaled.

Known gap kept visible: promotion decisions are not undone by the loop after activation (no ACTIVE
monitoring); the M6.x drift/revalidation machinery covers controller policies, not assets.

## 6. API (M6.6)
Thin FastAPI app over injected ports (`ports/api.py` plus the loop ports); `api/` may not import
adapters, infrastructure, or the cycle code (architecture tests). Bearer keys map to one tenant and a
scope set; only SHA-256 digests are configured; the tenant never comes from a request. Handlers are
synchronous, request bodies are size-limited and forbid unknown fields, docs are off by default.

| Route | Scope | Purpose |
|---|---|---|
| `GET /healthz`, `GET /readyz` | none | liveness; readiness = database reachable |
| `POST /v1/tasks` | run | run a task (caller-supplied files and declarative success criteria) through the production path in a fresh real sandbox, independently verified |
| `GET /v1/runs/{id}` | read | stored outcome; another tenant's run is a 404 |
| `GET /v1/assets` | read | governed assets and states |
| `POST /v1/assets/{kind}/{id}/{version}/rollback` | admin | the only state change the API can make (a kill switch); 404/409 for unknown/illegal |
| `POST /v1/learning/cycles` | learn | **queue** a cycle (idempotent while one is pending); workers run it |
| `GET /v1/learning/cycles[/{id}[/events]]` | read | cycle history and audit trail |

API-submitted runs are persisted with `source=api` and are **not learning evidence** (the existing rule
that learning needs a known dataset split makes them ineligible); a production-learning policy is a
separate decision.

## 7. Pre-registered comparison protocol
**Question.** With a real environment and four new families, does a *validated, ACTIVE* capability or
memory asset (learned and promoted by the automated loop under the unchanged `default-low` policy)
improve verified success, cost per verified success, or latency over the stateless baseline, and does a
capability differ from a validated memory?

**Hypotheses** (each is stated so that the data can refute it):
* **H1 success:** on a family where the baseline succeeds < 90% on the comparison data and an asset
  became ACTIVE, the asset improves verified success by >= 15 points over A (paired bootstrap 95% CI
  excludes 0). H1-null: no improvement.
* **H2 cost:** on a family with an ACTIVE capability, tokens per verified success of E are <= 50% of A.
* **H3 transfer:** no asset applies outside its family (queue: 0 applications, 0 false applications);
  cross-variant (unseen hidden variant) performance of an ACTIVE asset is within 10 points of its
  public-variant performance.
* **H4 capability vs memory:** a winner between E and an ACTIVE memory arm is named only when the
  paired bootstrap and exact McNemar agree after Holm correction; otherwise "not distinguishable".
* **H5 non-inferiority / retention:** on every family, an ACTIVE asset does not reduce success below A
  by more than the noise floor (reported with intervals; families at baseline ceiling are assessed on
  this and on cost only).
* **H6 automation:** the loop takes the discovery experience to a governed state with **zero manual
  steps**; the number of manual interventions, cycles, failures and "needs attention" assets is
  reported.

**Data and seeds.** Learning data: public `benchmarks/v4` DISCOVERY, run with the real model (4
repetitions, persisted, through the real relay -> RabbitMQ -> Celery path). Gate/validation data:
private seed **P1** (`--scale 3`). Comparison data: private seed **P2** (`--scale 4`), different from P1
and from both calibration seeds, never used to tune, calibrate or gate anything. Seeds are never
recorded; only content hashes. Model: `gemini-2.5-flash` via Vertex, temperature 0 (the provider
ignores seeds, so repetitions are repeated draws), `EE_ENVIRONMENT=fs`.

**Loop settings (frozen).** `LoopPolicy` defaults except `max_evaluations_per_cycle=40`; promotion
policy set `default` (`default-low`, hash recorded) unchanged; evaluation seeds `(0)`, staged stopping
on, no memory-control arm, no serving-evidence arm; `auto_shadow` and `auto_activate` on.

**Arms** (`ee-exp --mode gated`, one repetition per task): A stateless; B/C/D ACTIVE episodic /
consolidated / procedural memory only; E ACTIVE capability only (production path, fallback to planning
with a recorded reason); F noise control (same path as B with an empty registry).

**Analysis.** Task-level paired bootstrap (10,000), exact McNemar, Holm correction across the primary
comparisons (E vs A, E vs D, E vs B, E vs C, E vs F); per-family and per-variant tables; tokens per
verified success *including failures' cost*; latency; lifecycle economics with validation cost of every
asset (rejected ones included) and the loop's own journaled cost; UNKNOWN outcomes excluded from
success statistics and counted separately. The report generator's existing flag for arms that applied
no asset is kept: such spreads are noise, not effects.

**What will be reported regardless of outcome:** assets the gate rejected and why, any family where
nothing was promoted, every ceiling family, every failed loop action, every deviation. Promotion
thresholds are **not** changed after seeing results.

**Acceptance for the milestone (engineering, not outcome):** migration up/down/up and `alembic check`;
all earlier tests and pinned M6.x hashes unchanged; sim baselines unchanged; architecture tests; loop
end-to-end (PostgreSQL) with independent audit-table checks; API tenant-isolation and scope tests;
exact commands and counts reported.

## 8. Risks
* Validation is the dominant lifecycle cost (~37x discovery in M5.8) and the loop automates it: the
  per-cycle budgets exist to bound it, and the report charges it to every asset.
* Several v4 families are near baseline ceiling: success claims are impossible there; cost claims need
  the capability to actually be promoted.
* Few discovery successes on hard families (pool, timeout) may leave nothing to learn from; that is a
  finding, not something to engineer around.
* The 6-evaluation default per cycle is raised for the run only to avoid a multi-day wall clock; the
  loop's behaviour is the same, it just finishes in fewer cycles.
* `fs-env/1` isolates by directory confinement and permissions, not by namespaces; it is adequate for
  declarative file-edit tasks and unsuitable for executing untrusted code.

## 9. Deviation log
Entries are appended with the date; nothing above this section is edited after the first run.

* **2026-11-28 (during the evaluation phase, no change made to the running system).** The `timeout`
  capability passed validation and shadow, then was rolled back by the loop on a canary of 3/5 (< 70%).
  Inspecting its observation rows showed that **shadow and canary observations used the same five
  validation tasks, all from one variant**: `EvalKit.observation_tasks` sorts the family's validation
  tasks by id and starts each mode at index 0 (the number of observations already recorded *in that
  mode*). This was not pre-registered and is a weakness of the observation design (the older
  `ee-eval observe` also took the first tasks). The experiment was **left running unchanged** so that
  the reported results correspond to the code at commit `33aa2f7`; the selection logic is changed in a
  separate commit after the run (observations drawn from tasks not yet observed in any mode,
  interleaving variants). The reported shadow/canary evidence is therefore weaker than intended and
  the canary outcome for `timeout` should be read with that in mind (n = 5, identical tasks to shadow).
* **2026-11-28 (evaluation phase finished; observation-selection fix).** After the loop reached a
  terminal state for all 20 assets, `EvalKit.observation_tasks` was changed (commit following this
  entry): picks alternate between variants and `already` counts observations in *every* mode, so canary
  continues where shadow stopped. Tests prove the old behaviour (identical task lists) fails and the new
  one passes. **No reported evaluation or comparison result was produced by the new code.**
* **2026-11-28 (before the comparison run).** The comparison adds the legacy ungated memory arms
  UB/UC/UD on the never-learned `queue` family only (`--ungated-families queue`), as M5.8 did, to measure
  negative transfer that gating prevents (H3). They are reported separately and never enter the primary
  comparisons. Comparison settings: `--mode gated --reps 1 --workers 10`, arms A-F, P2 (`--scale 4`).
* **2026-11-28 (after the primary comparison, before the supplementary run).** The primary comparison
  (arms A-F + UB/UC/UD on queue, P2) finished and is reported as is. Two analyses were run on its rows that
  the generated tables do not contain: the pre-registered H1 test (D vs A and D vs F on `timeout`) and a
  noise-floor analysis of the 112 tasks on which no arm applied any asset (post hoc; it was motivated by
  the unexpected overall E-vs-A deficit). A **supplementary EXPERIMENTAL run** is added: arms A and E
  only, on the same P2 tasks, with `--experimental-states ROLLED_BACK REJECTED` so E can use the
  capabilities the gate did not promote (health, ratelimit, retry, timeout). Purpose: (a) what the
  rejected/rolled-back capabilities would have done (gate calibration, as in M5.8's scoped run), (b) an
  independent replicate of arm A. It is labelled experimental, is not promotion evidence, and does not
  enter any primary comparison.
* **2026-11-28 (erratum to the first entry above).** It says the reported results correspond to the code at
  commit `33aa2f7`. The loop was started at 06:41 and therefore ran the code of `a2d67cb`; `33aa2f7`
  (committed 07:01, while the loop was running) only moved the uvicorn import inside `api/` and is not
  part of the loop. The statement about the observation-selection logic is unaffected.
