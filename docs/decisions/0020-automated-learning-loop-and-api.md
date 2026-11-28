# ADR 0020 — Automated learning loop and HTTP API (M6.6)

Status: Accepted. Operator guide and API contract: [loop-and-api.md](../loop-and-api.md). Design: [experiments/real-environment-and-loop-design.md](../experiments/real-environment-and-loop-design.md).

## Context
The lifecycle (process jobs, compile, build memory, validate, shadow, canary, activate) was a sequence of manual commands. The request was to run it without manual steps and expose a thin API. The architecture rules constrain how: execution must not wait for learning, the learning plane must hold no evaluator access, generated assets are untrusted candidates that only the evaluation/promotion workflow may expose, and no new infrastructure without need.

## Decisions
1. **Two workers, never merged; PostgreSQL is the only coordination.** `ee-loop learn` (no evaluator access; refuses `EE_EVALUATOR_ROLE`) and `ee-loop evaluate` (evaluator role, private data, credentials). Asset states are the queue between them. `ee-loop run` supervises both and gives only the evaluator the privileged environment. No broker, scheduler service or graph database was added.
2. **The loop decides *when to ask*, never *whether to promote*.** Every transition goes through the unchanged registries; gates, thresholds and statistics are untouched. A gate that is waiting for observations waits; a gate that fails with all its evidence in rolls the asset back; no stage is skipped.
3. **Bounded by construction.** Frozen, hashed `LoopPolicy` (per-cycle evaluations, tokens, seconds; attempts per stage; observation batch). A failing action is journaled and retried a bounded number of times, then the asset is marked "needs attention" and left for a human. Activation can be switched back to manual (`auto_activate`).
4. **A journal in the database, with concurrency enforced there.** `learning_cycles` (queue + run record) with partial unique indexes: one RUNNING and one waiting REQUESTED cycle per (tenant, plane). A dead worker is reclaimed after a lease; a heartbeat keeps a long evaluation alive. `learning_cycle_events` is append-only and carries every action's cost, so the loop's own cost is part of lifecycle cost. Migration 0010; downgrade refuses with rows.
5. **Pure core, thin wiring.** `automation/` imports only `domain`, `ports` and `governance` (architecture-tested); the learning plane cannot import the evaluator side. `evaluation/runner.py` wraps the existing evaluation engine and arms; the legacy `ee-eval`/`ee-gov` commands were **not** refactored (a duplicated wiring is accepted debt, documented).
6. **The API only queues, never decides.** FastAPI over injected ports; keys map to one tenant and scopes; tenant never comes from a request; the API can roll an asset back (a kill switch) but cannot promote; cycle requests are queued and idempotent. The web framework is confined to `api/`, which cannot import adapters or the cycle code (architecture tests).
7. **API traffic is not learning evidence.** Runs carry `source=api`; the existing "known dataset split" rule makes them ineligible. Learning from production traffic is a separate decision.
8. **Dependencies:** `fastapi`, `uvicorn` (runtime), `httpx` (dev, TestClient). The existing stack had no HTTP server; nothing existing changed in the lockfile.

## Consequences
* Mutation checks on the loop core (40 of 41 mutants killed; the survivor is an equivalent mutant) found five test gaps that were closed, and the same review found one real defect before release: the compile baseline advanced when only some steps succeeded, so a failed compile was not retried (fixed with a regression test).
* A failing evaluation does not consume the per-cycle evaluation budget (it spends no tokens), so every asset is attempted each cycle until it hits the retry limit; with a down data store that is cheap but noisy.
* The benchmark loop runs for tenant `bench`: evaluation tasks belong to that tenant and a capability correctly refuses other tenants' tasks. A different tenant needs its own evaluation data.
* No monitoring of ACTIVE assets inside the loop; rollback comes from gates during promotion, the operator, or the admin API.
* Starlette's `TestClient` now warns that `httpx` is deprecated in favour of `httpx2`; kept on `httpx` (dev only) rather than adding an unverified package.
