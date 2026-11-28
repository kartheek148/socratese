# ADR 0019 — Real filesystem environment and dataset v4 (M6.5)

Status: Accepted. Results: [evaluations/real-environment-comparison-report.md](../evaluations/real-environment-comparison-report.md). Design and pre-registration: [experiments/real-environment-and-loop-design.md](../experiments/real-environment-and-loop-design.md).

## Context
Every earlier result came from the in-memory simulator and from two task families (`pool`, `timeout`) plus the never-learned `queue`. Two questions were open: does anything change when tool calls hit a real filesystem, and do the conclusions hold on more families? The repository rules forbid executing arbitrary model-generated code, so "real" had to mean real I/O and real confinement, not a code sandbox.

## Decisions
1. **Same tool contract, real I/O.** `FsEnvironment` (`fs-env/1`) implements the simulator's tools and messages on a per-session temp directory. A randomised lock-step test (300 calls) and a verifier-parity test keep the two environments from drifting. Selection is `EE_ENVIRONMENT=sim|fs` through one factory (`bench/session.py`); **sim stays the default**, so every stored baseline, pinned M6.x hash and test is unchanged.
2. **The environment version is evidence.** It is recorded on every run and is part of config hashes and baseline-cache keys: results from different environments can never be pooled or served from each other's cache.
3. **Confinement is the security model.** No absolute paths, `..`, backslashes, NUL or symlinks; atomic fsync writes; size/count limits; setup refuses unsafe task files. Documented limit: not a code-execution sandbox and not namespace isolation.
4. **One new criterion, not a new verifier.** `value_in_range` (sum of keys within `[min, max]`); `sim-verifier/1` and every existing kind are unchanged. The verifier still sees only the final snapshot.
5. **Four families built to the same shape as v2/v3** (retry, ratelimit, cache, health): one number in an evidence-derived range, `infra/` guards owned by another team, a decoy, unit-mixing traps, two public variants and one hidden-only variant. Generators are proven solvable by a reference solver that never sees the criteria.
6. **Calibrate, disclose, freeze.** Two real-model baseline runs on private calibration seeds preceded the freeze. The first found `retry` at 0/4 and showed the objective admitted a second reading; the wording was fixed (specification fix only) and verified on a fresh seed (4/4). Difficulty was otherwise **not** tuned. The calibration seeds are excluded from every gate and comparison.

## Consequences
* `cache` and `health` sit at a baseline ceiling in the real model; success gains cannot be shown there, only cost and non-inferiority. This was stated before the comparison.
* The first calibration is a small example of a general risk: a family can look "hard" because the *specification* is ambiguous. Reference-solver solvability proves a solution exists, not that the prose has one reading; calibration with a real model caught what unit tests could not.
* Real I/O did not change a verdict in any parity test, so the environment is a robustness and realism step, not a source of new difficulty by itself.
* `ee-bench run --workers N` (default 1) was added so real-model discovery can be persisted in minutes; records keep task order.

## Findings (details and caveats in the [report](../evaluations/real-environment-comparison-report.md))
* **Real I/O did not change the picture; more families did.** On 208 fresh tasks (1,296 runs) the baseline is at a ceiling on `cache` and `retry` (100%), so a success gain is impossible there; the headroom is `timeout`, `health`, `ratelimit`, `pool`.
* **Learned assets help where the model is half-solving a family and cost less where it already solves it.** Procedural memory on `timeout`: +25.0% [+9.4%, +43.8%] over the stateless baseline, on an unseen layout too. Capability on `cache`: identical success at 38% of the tokens and 26% of the latency. Nothing was promoted for `health`, `ratelimit` and `pool` (`pool` had too few verified discovery successes to learn from: the family the baseline cannot solve is the family there is nothing to learn from).
* **A single run of one arm cannot resolve differences below about 20 points per family**: the same arm run twice differed by up to 19 points; on the 112 tasks where no arm applied an asset the six arms spread by 13 points. Several nominally "significant" overall contrasts are noise-floor effects and are labelled so.
* **Calibration earned its cost once:** it found a specification ambiguity (`retry` 0/4 -> 4/4 after a wording fix) that reference-solver tests could not.
