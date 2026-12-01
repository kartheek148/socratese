# M6.7 Phase 0 — audit of the promotion gates and of statistical power

Scope: why the gates promoted almost nothing outside ceiling families in the M6.5 run, and how large the evidence must be to resolve what the gates claim. **No decision behaviour was changed to produce this document.** Data used is descriptive only (the replicate runs of M6.5); every number can be regenerated with `ee-policy noise` (section 2) and `evaluation/power.py` (sections 3-5).

## 1. What exists
| Gate | Rule | Where |
|---|---|---|
| Regression (`default-low`) | at most **1** (task, repetition) pair where the baseline verified and the asset failed | `evaluation/policy.py::decide_verdict` |
| Regression (`default-low-v2`, G1) | one-sided 95% Clopper-Pearson **upper bound** of the regression rate over baseline-solved tasks must be <= 20%, with >= 8 such tasks | `evaluation/risk_policy.py::regression_gate` |
| Net benefit (`-v2`, G2) | one-sided 95% **paired bootstrap** lower bound of the task-level success difference >= -5 points; FAIL if the upper bound < -5 points | `noninferiority_gate` |
| Shadow / canary (all policies) | shadow: failure rate <= 20% over >= 5 observations; canary: success >= 70% over >= 5 observations; (v1 only) <= 1 shadow regression | `governance/registry.py::advance_to_canary / activate` |
| Evidence size | 12 held-out + 12 transfer tasks per family in the M6.5 gate run (private `--scale 3`), one repetition | `docs/evaluations/real-environment-comparison-report.md` §2 |

M5.9 already replaced the count rule by G1 + G2 and reported that G1 "stalled" (promoted fewer assets than `default-low`), attributing it to the number of baseline-solved tasks. It listed three untested candidate remedies and did not retune. This audit asks the prior question: *is G1's null correct?*

## 2. Finding F1 — the regression rate of an asset that changes nothing is far above the gates' tolerances
A "regression" is measured against **one** draw of a stochastic baseline. A second draw of the *same* procedure fails on tasks the first draw solved. Measured on the 208 fresh tasks of the M6.5 comparison (private seed P2), two independent replicate pairs of the identical procedure:

| family | tasks | baseline-solved (draw 1) | null regressions (A vs A') | null rate | null rate (A vs F, same run) | ICC (A vs A') |
|---|---|---|---|---|---|---|
| cache | 32 | 32 | 0 | **0.0%** | 0.0% | 0.00 |
| retry | 32 | 32 | 0 | **0.0%** | 3.1% | 0.00 |
| health | 32 | 24 | 4 | **16.7%** | 25.0% | 0.45 |
| ratelimit | 32 | 27 | 6 | **22.2%** | 29.6% | 0.15 |
| timeout | 32 | 22 | 8 | **36.4%** | 45.5% | 0.13 |
| pool | 32 | 12 | 9 | 75.0% | 41.7% | 0.09 |
| queue | 16 | 5 | 1 | 20.0% | 80.0% | 0.49 |
| **all** | 208 | 154 | 28 | **18.2%** | 22.1% | 0.47 (pooled; inflated by between-family differences) |

Reproduce: `ee-policy noise --draw <primary>.json:A --draw <supplementary>.json:A` (and `:A` / `:F` of the primary file). Within a family the draw-to-draw agreement is 56-100%; the pooled ICC (0.47) mixes families with different means and overstates the within-family value (A vs A' within-family ICC: median 0.13, range 0.00-0.49; 0.00-0.57 including the A vs F pair; 16-32 tasks, wide error).

## 3. Finding F2 — both regression gates are structurally unable to promote a no-op outside ceiling families
Exact probabilities that an asset **identical to the baseline** passes (binomial with the null regression rate; `n` = baseline-solved tasks, one repetition):

`default-low` ("regressions <= 1"):
| null rate | n=10 | n=20 | n=30 | n=60 |
|---|---|---|---|---|
| 0% | 100% | 100% | 100% | 100% |
| 5% | 91% | 74% | 55% | 19% |
| 10% | 74% | 39% | 18% | 1.4% |
| 18% | 44% | 10% | **2.0%** | 0.0% |

`default-low-v2` G1 (95% CP upper bound of the rate <= 20%):
| null rate | n=24 | n=40 | n=60 | n=100 |
|---|---|---|---|---|
| 0% | 100% | 100% | 100% | 100% |
| 5% | 66% | 86% | 97% | 100% |
| 10% | 29% | 42% | 61% | 88% |
| 18% | **5%** | 5% | 7% | **12%** |
| 36% | 0% | 0% | 0% | 0% |

Consequences: (a) the count rule's false-rejection probability **grows with the evidence**; (b) G1 cannot be met at the null rates of `health`, `ratelimit` and `timeout`, however much evidence is collected, because its tolerance (20%) is at or below the null rate. M5.9's explanation ("too few baseline-solved tasks") was incomplete: more tasks do not help when the tolerance lies below the null.

## 4. Finding F3 — the M6.5 outcomes are what F2 predicts
Outside ceiling families the gates promoted 1 of 12 assets (the procedural `timeout` memory, 0 regressions) and rolled one back at the canary; inside ceiling families (`cache`, `retry`, null rate 0-3%) they promoted 7 of 8 (the `retry` capability lost one transfer task: "2 regressions > 1"). A post hoc supplementary run showed the stopped `health` and `timeout` capabilities were clearly better than the baseline (+20.3% [+4.7%, +35.9%], +23.4% [+7.8%, +39.1%] against two draws of A). This audit does not rely on that run for the finding: F2 follows from F1 by arithmetic.

## 5. Finding F4 — the shadow and canary gates are too small for the tolerance they imply
Probability that the canary (`>= 4` successes of 5, i.e. rate >= 0.7) promotes an asset of true success `p`:

| true success p | 0.50 | 0.60 | 0.70 | 0.80 | 0.85 | 0.90 | 0.95 |
|---|---|---|---|---|---|---|---|
| P(promote), n=5 | 18.8% | **33.7%** | 52.8% | 73.7% | 83.5% | 91.9% | 97.7% |

It promotes a 60% asset one time in three and rolls back an 80% asset one time in four. Whatever the intended tolerance (here: "not worse than ~60%, should accept ~85%"), 5 observations cannot enforce it at error rates anyone would state (<= 10%). The `timeout` capability's M6.5 rollback (3 of 5) is within what a good asset produces by chance (a 0.85 asset has a 16.5% chance of <= 3 of 5). Separately, shadow and canary drew the same five tasks (fixed after the run, `818ca7d`).

## 6. Finding F5 — non-inferiority needs far more tasks than the gate evidence had
* With **zero** observed difference, bounding the true harm below a margin `m` at 95% needs `ln(0.05)/ln(1-m)` tasks: **29** (m = 0.10), **59** (0.05), **149** (0.02, and for a zero margin). The M6.5 gate evidence had 24 held-out + transfer tasks per family, so a 5-point non-inferiority claim was **not supportable for any asset** whatever it did. The bootstrap lower bound hides this: with identical outcomes on every task it returns the mean (zero variance) and "passes" at n = 2.
* With noise: the paired SD of a task-level difference is `sqrt(2 mu (1-mu)(1-icc)/reps + tau^2)`; the shared task difficulty cancels. For a half-solved family (mu = 0.6, icc = 0.15) and one repetition SD = 0.64: proving non-inferiority at margin 0.05 for a **truly +10-point** asset with 80% power needs **113 tasks**; for a **truly neutral** asset **1,009 tasks** (margin 0.10: 253). The M6.5 gate evidence (24 tasks) could only have resolved a true effect of about **+27 points** at margin 0.05 (`minimum_detectable_effect(24, 0.64, margin=0.05)` = 0.274); 32 tasks per family in the comparison resolve +28 points at margin 0 (superiority). All values: `evaluation/power.py`. Consequence for the policy: a neutral asset on a noisy family cannot be *proven* non-inferior at a 5-point margin at any affordable size, so the gate must say "underpowered" instead of failing it, and benefit has to be demonstrated, not merely harm excluded.
* Repetitions versus tasks: for the *paired* comparison and homogeneous effects, `reps` repetitions divide the variance by `reps`, exactly like `reps` times as many tasks (runs per arm are constant). With heterogeneous effects (`tau > 0`) tasks are better. For *unpaired* single-arm rates (the absolute success floors) repetitions help less (design effect `1 + (reps-1) icc`).

## 7. What is not wrong
* The paired non-inferiority gate (G2) is the right criterion for net harm; its defect is the missing evidence-size requirement.
* Absolute success floors (>= 75% held-out/transfer, Wilson bound, source replay) are a policy statement that an asset must work by itself; they also reject assets in hard families where even a beneficial asset stays below the floor. They are **not changed** here and their effect is reported.
* Exact Clopper-Pearson bounds and the task-level unit are sound.

## 8. Proposed M6.7 design (specified in [experiments/gate-calibration-design.md](../experiments/gate-calibration-design.md))
1. A **replicate-calibrated regression gate**: bound the *excess* regression rate over the baseline's own second draw, `r_asset - r_null`, instead of the raw rate. Needs two baseline draws per task.
2. **Evidence-size rules** in the non-inferiority gate (zero-event minimum) and an explicit *underpowered* INCONCLUSIVE that says how many tasks are missing.
3. **Shadow and canary sized to a stated tolerance** by exact binomial design (no registry change: `rate = k/n`).
4. A **power module** and tables for sizing the next comparison; a simulation study of the operating characteristics of the old and new gates against a frozen specification.

## 9. Assumptions and unresolved questions
* The null rates come from one model, one environment and 16-32 tasks per family; per-family values have wide intervals (the ordering ceiling << health < ratelimit < timeout is consistent across two replicate pairs).
* The replicate draws share a model that ignores seeds: "independent draws" means independent API calls.
* "Acceptable asset" for the canary (`p_good`, `p_bad`) and the margins are **policy values**, not discoveries: they are taken from M5.9 where they exist and otherwise stated in the design with their rationale.
* Open: whether a high-risk class can ever be validated at affordable evidence sizes (the zero-event minimum for margin 0 is 183 tasks).
