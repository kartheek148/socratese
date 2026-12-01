# Gate calibration and statistical power (M6.7): report

**Status: simulation-backed and exploratory only. There is no real-model confirmation of `paired-v3`.** It is opt-in; `default-low` (hash `7b6f0944819b...`) and `default-low-v2` are unchanged and pinned by tests. Documents: audit [research/m6_7_gate_audit.md](../research/m6_7_gate_audit.md); frozen design, parameters, pre-registered specification and deviation log [experiments/gate-calibration-design.md](../experiments/gate-calibration-design.md) (committed at `49f46ca`, before the policy code existed); full simulation tables [gate-calibration-oc.md](./gate-calibration-oc.md); data `data/gate-oc-results.json`, `data/gate-oc-10k-check.json`, `data/m65-gate-reports.json`.

## 1. Summary
* **The M6.5 gates were mis-specified, not just noisy.** A "regression" is measured against a baseline draw that was selected for having solved the task, so an asset *identical to the baseline* regresses on 17-36% of those tasks outside ceiling families (two independent replicate pairs agree; ceiling families 0-3%). Both the `max_regressions <= 1` rule and v2's G1 (Clopper-Pearson bound <= 20%) therefore could not promote a no-op there, whatever the evidence size; the five-observation canary promoted a 60% asset one time in three. (Audit F1-F4.)
* **`paired-v3` fixes the specification.** It bounds harm *beyond the baseline's own re-draw*, requires an evidence size at which non-inferiority can be shown (and says "underpowered" otherwise), and sizes shadow/canary to a stated tolerance by exact binomial design. In the pre-registered simulation (62,000 simulated evaluations, 72 cells) a clearly good asset (+10 points) is promoted 90-100% of the time at every baseline level (the count rule: 0-6% outside ceilings; v2: 0% at 30-60%), and assets 10-20 points worse are promoted at most 0.6% (the count rule and v2 promote none of them either; the difference is what they do to good assets).
* **Two of 50 pre-registered requirement lines were not met** (section 3). The one that survives the production-size check: an asset *exactly 5 points worse* on a *ceiling* baseline passes 8-11% of the time instead of <= 7%. The cause is the percentile bootstrap of the paired non-inferiority gate G2, inherited unchanged from v2. Not fixed here.
* **What `paired-v3` cannot do:** prove that a *neutral* asset is not worse by 5 points on a noisy family (it needs about 505 tasks at two repetitions): it returns INCONCLUSIVE and promotes it 27-30% of the time at 30-60% baselines, 53% at 90% and 95% at 98%, and almost never condemns it (FAIL <= 0.4%). It leaves the **absolute success floors** (held-out >= 75%, transfer >= 75%, Wilson bound >= 50%) untouched; they exclude from the simulation and still reject assets whose success stays under them.
* **Cost goes up:** gate evidence of 80 paired tasks x 2 repetitions is 6.7x the held-out and transfer runs per arm of M6.5 (160 vs 24) and sized rollout needs 30 observations instead of 10 (low class). Token cost was **not measured** (no real run).
* **Not done:** the fresh real-model confirmation and independent power-sized comparison (design section 7); see section 6.

## 2. Operating characteristics (simulation, primary evidence)
Generative model: task latent success `q_t ~ Beta(mean, ICC 0.15)`, draws independent, asset shifts `q_t` by its effect (clipped to [0, 1]); 80 paired tasks x 2 repetitions; the gates are the production functions on simulated `TaskResult` rows; absolute floors excluded. 1,000 simulations per cell (2,000 at zero effect), master seed 20260607, 1,000 bootstrap resamples (production: 10,000; checked in section 3). "Realised" effects at 90% and 98% are smaller than nominal (clipping at the ceiling: +10 points becomes +5.6 and +1.4).

| baseline success | asset | `default-low` count rule: PASS / FAIL | `default-low-v2`: PASS / FAIL | `paired-v3`: PASS / INCONCLUSIVE / FAIL |
|---|---|---|---|---|
| 30% | good (+10 pts) | 0.0% / 100.0% | 0.0% / 99.7% | **90.5%** / 9.5% / 0.0% |
| 30% | neutral (0) | 0.0% / 100.0% | 0.0% / 100.0% | **29.5%** / 70.2% / 0.3% |
| 30% | at the margin (-5 pts) | 0.0% / 100.0% | 0.0% / 100.0% | **5.9%** / 88.4% / 5.7% |
| 30% | harmful (-15 pts) | 0.0% / 100.0% | 0.0% / 100.0% | **0.0%** / 37.6% / 62.4% |
| 60% | good (+10 pts) | 0.0% / 100.0% | 0.0% / 28.1% | **92.9%** / 7.1% / 0.0% |
| 60% | neutral (0) | 0.0% / 100.0% | 0.0% / 91.0% | **26.7%** / 73.0% / 0.4% |
| 60% | at the margin (-5 pts) | 0.0% / 100.0% | 0.0% / 98.4% | **5.5%** / 90.0% / 4.5% |
| 60% | harmful (-15 pts) | 0.0% / 100.0% | 0.0% / 100.0% | **0.0%** / 38.1% / 61.9% |
| 90% | good (+10 pts, realised +5.6) | 6.0% / 94.0% | 99.5% / 0.0% | **99.5%** / 0.5% / 0.0% |
| 90% | neutral (0) | 0.0% / 100.0% | 50.2% / 0.1% | **53.4%** / 46.6% / 0.1% |
| 90% | at the margin (-5 pts) | 0.0% / 100.0% | 5.3% / 3.2% | **6.6%** / 90.2% / 3.2% |
| 90% | harmful (-15 pts) | 0.0% / 100.0% | 0.0% / 82.2% | **0.1%** / 17.4% / 82.5% |
| 98% | good (+10 pts, realised +1.4) | 82.4% / 17.6% | 100.0% / 0.0% | **100.0%** / 0.0% / 0.0% |
| 98% | neutral (0) | 28.6% / 71.4% | 94.7% / 0.0% | **94.7%** / 5.3% / 0.0% |
| 98% | at the margin (-5 pts) | 0.0% / 100.0% | 10.9% / 3.1% | **10.9%** / 86.0% / 3.1% |
| 98% | harmful (-15 pts) | 0.0% / 100.0% | 0.0% / 94.3% | **0.0%** / 5.7% / 94.3% |

How to read it:
* The count rule **rejects a good asset at every baseline below the ceiling** (100% FAIL at 30-60%, 94% at 90%): this is the M6.5 outcome. v2's G1 additionally FAILs a +10-point asset 28% of the time at 60% and never promotes below 90%.
* At 90% and 98% baselines `paired-v3` and v2 behave alike (same G2); the gain is at the noisy, non-ceiling baselines where the regression gate dominated.
* A neutral asset is promoted a minority of the time on noisy families and is almost never condemned: the honest consequence of F5 (non-inferiority at 5 points for a neutral asset needs 505 tasks at two repetitions; 80 can resolve about +12.6 points of superiority).
* **Below the floor, nothing is promoted.** At the M6.5 size (24 tasks, one seed) `paired-v3` PASSes 0 of 12,000 simulated evaluations and condemns a neutral asset at most 2.4%, while the count rule "promotes" a harmful 5-point-worse asset 1.4-52.6% of the time (rising with the baseline) because there is almost nothing to count (full table in the OC report).
* Sensitivity (descriptive; OC report): `rho = 0.40`, a 15-point heterogeneity of the effect across tasks, and 120 tasks do not change the picture (harmful assets <= 0.0% PASS; +10 points 83-100%); at 40 tasks nothing PASSes (floor), as designed.

### Sized rollout gates (S6, exact)
| class | shadow rule (accept iff >=) | realised false accept / false reject | canary rule | realised false accept / false reject |
|---|---|---|---|---|
| low | 7 of 9 | 0.090 / 0.141 | 16 of 21 | 0.096 / 0.083 |
| medium | 12 of 15 | 0.091 / 0.056 | 24 of 28 | 0.047 / 0.069 |
| high | 17 of 19 | 0.046 / 0.067 | 32 of 34 | 0.023 / 0.081 |

The old canary (4 of 5) promotes a 60% asset 33.7% of the time and rejects an 85% asset 16.5% of the time; the low sized canary is at 9.6% / 8.3%. Every `(n, k)` of the three classes is run through the registry's own comparisons in the tests.

## 3. Pre-registered requirements: outcome (design section 5)
48 of 50 lines met (S1 8/8, S1b 3/4, S2 3/3, S3 1/1, S4 4/4, S5 19/20, S6 6/6, S7 4/4). Cell-by-cell table: [gate-calibration-oc.md](./gate-calibration-oc.md).

| line | requirement | observed (1,000 resamples) | at production size (10,000 resamples, 400 sims) | status |
|---|---|---|---|---|
| S1b, `mu = 0.98` | P(PASS) <= 7% at -5 points | **10.9%** [9.0, 13.0] | **8.3%** [5.7, 11.4] (33/400) | **NOT MET**: bootstrap size inflation at a ceiling baseline |
| S5, `mu = 0.60, T = 24` | P(FAIL) <= 5% at -5 points | **6.2%** [4.8, 7.9] | 3.8% [2.1, 6.1] (15/400) | not met at 1,000 resamples; met at production size |
| S1b, `mu = 0.60`, T=80 | <= 7% | 5.5% | 5.5% (22/400) | met |
| S2, `mu = 0.60` | P(PASS) >= 80% at +10 points | 92.9% | 92.0% | met |
| S3, `mu = 0.98` | P(PASS) >= 80% at 0 | 94.7% | 95.0% | met |

S7 (the excess statistic is unbiased): the four mean excesses at zero effect are within +-0.01 (2,000 simulations each; all four met); a Monte Carlo check on real rows is in section 4. **Design revision 2 was not applied** (deviation 2): the S1b miss is confined to an asset exactly at the tolerance on a ceiling baseline (P(PASS) at -10 points is 0.1%), sits in a gate shared with v2, and a fix needs a full re-run. Candidate remedy for the next milestone: a studentised or bias-corrected bootstrap, or an exact test for the paired mean.

## 4. Exploratory replay on the M6.5 data (EXPLORATORY: `paired-v3` was designed after these data existed)
* **Gate evidence cannot PASS under `paired-v3`.** All 20 stored M6.5 gate evaluations (one seed, 24 paired tasks, 12 where an early stop cut the run) are INCONCLUSIVE, FAIL (absolute floors) or early-stopped; none PASSes, because G1' has no replicate baseline and G2' is below the 59-task floor. That *is* the finding for gap 2: the M6.5 evidence could not support the claim the gate made, in either direction. The capability for `timeout` (+45.8% [+25.0%, +66.7%] over 24 tasks) stays INCONCLUSIVE solely because of the floor; whether to relax the floor when the lower bound clears the margin by a wide distance is a candidate revision, untested here (it would change a frozen rule after seeing these data).
* **The excess statistic on real, non-simulated draws.** Baselines = arm A and the empty-registry control F of the primary comparison (208 tasks, two draws each); the *neutral* asset = a second, independent run of arm A (P2 replicate): overall excess **-2.9% [-7.2%, +1.4%]** (covers 0; the raw regression rate of the same no-op is 18.2%, audit F1). Per family it ranges from -18.8% to +12.5%: `pool` (12 selected tasks) +12.5% [0.0%, +25.0%] and `queue` (5 selected tasks) -18.8% [-37.5%, -6.2%], the latter excluding 0 for a no-op; with 5-12 selected tasks per-family intervals are unreliable (one exclusion in eight 95% intervals is within chance). The three capabilities the gates stopped (arm E of the experimental run): overall **-8.7% [-13.0%, -4.8%]**, `health` -15.6% [-28.1%, -3.1%], `timeout` -31.2% [-43.8%, -18.8%], `ratelimit` -12.5% [-21.9%, -3.1%] (they broke fewer tasks than a second draw of the baseline). This is hindsight on the data that motivated the change; it supports the *estimator*, not a promotion claim.

## 5. Power and the next comparison (gap 2)
`ee-policy power` (tables in `evaluation/power.py`; baseline 60%, ICC 0.15, one-sided alpha 0.05, 80% power):

| tasks per family | resolves (superiority), 1 rep | 2 reps | 3 reps |
|---|---|---|---|
| 24 | 32.4 pts | 22.9 | 18.7 |
| 32 (the M6.5 comparison) | 28.1 | 19.9 | 16.2 |
| 60 | 20.5 | **14.5** | 11.8 |
| 120 | 14.5 | 10.3 | 8.4 |

* For homogeneous effects `R` repetitions are as efficient as `R` times more tasks (runs per arm are what is bought); with heterogeneous effects tasks are better. `paired-v3` therefore fixes **R = 2** (the minimum that gives a replicate baseline) and takes power from tasks.
* **Recommended size for the next comparison:** 60 tasks x 2 repetitions per family (about 14.5 points resolvable at 60% baseline), 120 x 2 where a 10-point effect must be resolved; non-inferiority of a +10-point asset at a 5-point margin needs 57 tasks at two repetitions, a neutral one 505. For gate evidence: 80 paired tasks x 2 repetitions (above the 59-task floor).
* Run counts: gate evidence per asset 160 paired task-runs per arm (6.7x M6.5's 24); rollout 9 + 21 observations for the low class (3x M6.5's 10).

## 6. Not done, and why
* **Real-model confirmation (design section 7: fresh private seeds, the 20 candidates re-evaluated under `paired-v3` with counterfactual verdicts, then a power-sized independent comparison).** Deferred, not impossible: Docker was down while the simulation ran, and although the engine was restarted later, a run costs hours of wall time and a large number of paid model tokens, was not requested explicitly, and the repository workflow reviews a milestone before the next expensive step (design section 10, deviation 3). Hypotheses R1-R4 remain **untested**. Command once approved: `ee-loop run --tenant T ... --policy-set paired-v3 --seeds 0 1 --counterfactual-policy-set default --counterfactual-policy-set risk-v2` (documented in [loop-and-api.md](../loop-and-api.md)); plan and cost in design section 7.
* The absolute success floors, the source-replay and false-applicability gates, and the G2 bootstrap shortfall (section 3) are untouched.
* Medium and high classes are specified but not validated empirically (their floors need 149 and 183 paired tasks).
* One model, one environment: the null (what a no-op breaks) is measured for gemini-2.5-flash on `fs-env/1`; re-measure with `ee-policy noise` for another model.

## 7. Validation (exact)
* **Full suite with Postgres and RabbitMQ:** `EE_TEST_DATABASE_URL=postgresql+psycopg://ee:...@127.0.0.1:55437/postgres EE_TEST_AMQP_URL=amqp://ee:...@127.0.0.1:57001// uv run pytest -p no:cacheprovider -o addopts= -q` -> **1,399 passed, 0 failed, 0 skipped** (21 min 33 s). Before M6.7: 1,331. The 68 new tests: `test_power.py` 17, `test_policy_v3.py` 36, `test_policy_oc.py` 10, `test_policy_replay.py` 4, `test_loop_cli.py` +1.
* `uv run ruff check .`, `uv run ruff format --check .`, `uv run mypy src` (212 source files): clean.
* **No migration** (reports are artifacts; no table changed); the migration tests passed unchanged.
* **The architecture tests caught one defect of mine** during the first full run: `__import__("json")` in `policy_oc_report.py` violates the no-dynamic-code rule. Replaced by a normal import.
* **Pinned and unchanged:** the six v1/v2 policy hashes (`default-low` `7b6f0944819b...`), v1/v2 reports and risk evidence serialise as before (a test asserts `excess` is absent unless a v3 policy is in play), and the M5.8/M5.9 decisions are reproduced exactly (existing tests).
* **Mutation checks** (scratch harness, not committed, same practice as M6.4): 65 single-line mutants of the new logic (excess evidence builder, the four v3 gates and their boundaries, `relative_gates` dispatch, the frozen policy values, `sized_acceptance` and its registry encoding, the power formulas, the OC generator and verdict combiner, the counterfactual resolver) were applied one at a time to a copy of the repository and run against the six related unit-test files. First pass: 47 killed, 17 survived, 1 pattern mismatch. The 14 survivors that indicated real gaps (variant sign, empty-evidence default, the exact floor boundary of the non-inferiority gate, equality at the tolerance and variant boundaries, mean-versus-bound for variants, the plain gate used in v3, `min_baseline_draws` validation, `tau` entering as variance, the generator's sign) were closed with tests; **61 of 65 are now killed and the other 4 are equivalent**: the baseline and treatment arm names are mutually exclusive (`if` vs `elif`); pydantic's smart-union validation ignores the order of `PairedPolicy | RiskBasedPolicy`; strict versus non-strict comparison in `sized_acceptance` differs only when a binomial tail equals its bound exactly, which none of the six frozen specifications does.
* Deterministic replay: the OC study is reproducible (fixed seeds, derived per cell; a test checks a cell twice and that the salt changes the draws); the 10,000-resample check used a separate salt.

## 8. Reproduce
```
uv run ee-policy noise --draw docs/evaluations/data/real-environment-comparison-gemini-2.5-flash.json:A \
                       --draw docs/evaluations/data/real-environment-experimental-capabilities-gemini-2.5-flash.json:A
uv run ee-policy power --mu 0.6 --icc 0.15
uv run ee-policy oc --out-json oc.json --report oc.md --workers 7 --n-sim 1000     # about 1 h of CPU on 8 threads
uv run ee-policy replay --reports docs/evaluations/data/m65-gate-reports.json \
    --baseline docs/evaluations/data/real-environment-comparison-gemini-2.5-flash.json:A \
    --baseline docs/evaluations/data/real-environment-comparison-gemini-2.5-flash.json:F \
    --treatment docs/evaluations/data/real-environment-experimental-capabilities-gemini-2.5-flash.json:A \
    --treatment docs/evaluations/data/real-environment-experimental-capabilities-gemini-2.5-flash.json:E
```
(`ee-policy` commands need `EE_EVALUATOR_ROLE=evaluator` in the environment because the CLI shares an import with the evaluator tools.)
