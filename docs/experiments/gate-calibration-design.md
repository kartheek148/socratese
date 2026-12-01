# Design: gate calibration and statistical power (M6.7, policy `paired-v3`)

Written **before** the `paired-v3` code exists and before any new real-model run. Sections 1-8 are frozen
when this file is committed; the commit hash is quoted in the report. Anything that changes afterwards is
appended to section 10 (deviation log), never edited above it. The motivating audit is
[research/m6_7_gate_audit.md](../research/m6_7_gate_audit.md); every number there was computed from data
that exists today, so this design is *post hoc with respect to the M6.5 run* and says so wherever it
matters.

## 1. Request and scope
Two gaps from the MVP status review, taken together:

1. **Promotion gates look miscalibrated.** An absolute `max_regressions <= 1` rule at ceiling baselines
   and a five-observation canary stopped about three of four capabilities that looked fine afterwards.
   Remedy: a paired non-inferiority test, a canary sized to its tolerance, pre-registered first.
2. **Statistical power.** One run of one arm cannot resolve differences below about 20 points per family;
   the next comparison needs more tasks or repetitions.

In scope: a new opt-in policy set `paired-v3`; exact sizing of shadow/canary rules; a power module and
tables; a simulation study of the operating characteristics (OC) of the old and the new gates against a
pre-registered specification; an **exploratory** replay on the stored M6.5 data; one fresh, sized,
real-model confirmation. Out of scope (and unchanged): the absolute success floors, source-replay gate,
false-applicability gate, token-ratio gate, risk classification, the controller, `default-low`
(hash `7b6f0944819b...`) and `default-low-v2` (both pinned by tests), production learning.

## 2. What the audit established (inputs to this design)
* F1: the regression rate of an asset identical to the baseline is 0-3% at ceiling families and 17-36%
  elsewhere (two independent replicate pairs agree). F2: therefore the count rule and v2's G1
  (CP upper bound <= 20%) cannot promote a no-op outside ceiling families however much evidence exists.
  F4: a 4-of-5 canary promotes a 60% asset 34% of the time. F5: a zero-difference result bounds the harm
  below a 5-point margin only with >= 59 tasks; 24 tasks resolve about +27 points.
* Consequence: the gates must (a) measure harm *net of the baseline's own run-to-run noise*, (b) require
  an evidence size at which their claim is supportable and say "underpowered" otherwise, (c) size
  shadow/canary to a stated tolerance.

## 3. Design decisions and why
**D1. Replicate-calibrated gross-harm gate replaces the raw regression gate (G1').**
Raw regression compares the asset with a baseline draw *that was selected because it solved the task*:
the comparison is biased against the asset by exactly the baseline's own failure rate on a fresh draw.
For each paired task t (held-out and transfer suites), with `b_1..b_R` the baseline draws in increasing
seed order and `a_1..a_R'` the asset draws (UNKNOWN draws dropped):

* selected: `s_t = 1[b_1 verified]`
* excess: `e_t = s_t * ( mean_j fail(a_j) - mean_{j>=2} fail(b_j) )`

`b_1` is used **only** for selection; the comparator draws are independent of the selection draw given
the task, so `E[e_t] = 0` for an asset identical to the baseline (no regression to the mean).
The gate bounds `mean_t e_t` over **all** paired tasks (unselected tasks contribute 0): "beyond the
baseline's own noise, the asset broke at most `delta` of the task population". Alternatives considered
and rejected on a small Monte Carlo check of the same generative model (section 5), run before this
design was frozen and not part of the OC study (600-2,000 simulations; normal-approximation upper bound):

* excess *among baseline-solved tasks* (divide by the selected count): the same bias-free contrast, but
  its denominator collapses on hard families (about 24 of 80 tasks at a 30% baseline). For a +10-point
  asset at `mu = 0.30` it accepts 65% of the time at `delta = 0.15`, against 98% for the population
  share at `delta = 0.10` (`mu = 0.60`: 93% vs 96%); it would again promote little where capabilities
  matter most.
* using every baseline draw as a selection draw and averaging: biased in favour of the asset. For a no-op
  at `mu = 0.60, rho = 0.15, R = 2` the mean excess per selected task was -0.146 (the selection event
  depends on the comparator draw); first-draw selection gave +0.0007 over 400,000 tasks.

The gate is three-valued like v2: one-sided percentile-bootstrap bounds on the mean of `e_t` (task is the
resampling unit; same resamples and seed as v2): FAIL if the lower bound exceeds `delta`; PASS if the
upper bound is <= `delta` and the evidence-size floor (D2) is met; otherwise OPEN.

**D2. Evidence-size floor and an explicit "underpowered" verdict.** `min_paired_tasks = ceil(ln(1-conf) /
ln(1 - m))` with `m = max(margin, 0.02)`: the number of tasks at which *zero observed harm* still bounds
the true harm below the margin (exact; `power.zero_event_tasks`). Below it, G2' and G1' cannot PASS:
G2' FAILs only if its bootstrap upper bound is already below `-margin`, G1' only if its lower bound is
already above `delta` (clear harm needs no floor); otherwise both are OPEN with the text
"underpowered: N paired tasks, policy requires M". The bootstrap alone
would PASS an asset at n = 2 when all differences coincide (zero variance); the floor closes that.

**D3. Net-harm gate G2' = v2's paired non-inferiority gate** (bootstrap on the task-level mean
difference over held-out + transfer), unchanged except for D2.

**D4. Variant gate G7'.** v2 failed a variant when its raw regression rate (points) exceeded a
threshold: noisy at small counts. `paired-v3`: for each task variant with >= `min_variant_tasks` paired
tasks, FAIL only if the one-sided lower bound of the variant's mean `e_t` (over all the variant's paired
tasks) exceeds `max_variant_excess`; it never returns OPEN (a variant with too little evidence cannot
block, it is reported).

**D5. Sized rollout gates.** Shadow and canary acceptance rules come from exact binomial design
(`power.sized_acceptance`): accept iff `>= k` of `n` observations verified, with `P(accept | p_bad) <= alpha`
and `P(reject | p_good) <= beta`. They are encoded in the existing policy fields without a registry change
(`min_*_observations = n`; canary success rate `= k/n`; shadow failure ceiling `= (n-k)/n + 1e-9`); a test
runs every `(n, k)` through the registry's own comparisons. `p_bad`, `p_good`, `alpha`, `beta` are policy
values (section 4), not fitted.

**D6. Inputs.** The gate needs at least two baseline draws per task. `EvalSettings.seeds` must contain
>= 2 seeds under `paired-v3`; with fewer, G1' is OPEN ("needs >= 2 baseline repetitions"), never PASS.
Repetitions versus tasks: for the paired comparison and homogeneous effects `R` repetitions are as
efficient as `R` times more tasks; with heterogeneous effects tasks are better (audit section 6). The
design therefore fixes **R = 2** (the minimum that supports D1) and obtains power from tasks.

## 4. Frozen parameters (`paired-v3`, per risk class)
Inherited unchanged from `default-*-v2`: `confidence` 0.95 / 0.95 / 0.975, `noninferiority_margin`
0.05 / 0.02 / 0.0, `bootstrap_resamples` 10,000, `bootstrap_seed` 20260101, critical terminations, all
absolute success floors, source-replay, false-applicability and token-ratio settings, risk-class evidence
minima (`min_heldout_n`, ...), `canary_fraction`.

| field (new) | low | medium | high | rationale |
|---|---|---|---|---|
| `method` | `paired-noninferiority-excess/1` | same | same | |
| `max_excess_regression` (delta) | 0.10 | 0.05 | 0.02 | gross harm tolerated as a share of the task population: 2x / 2.5x / 1x the net-harm margin (policy value) |
| `min_paired_tasks` | 59 | 149 | 183 | `zero_event_tasks(margin, confidence)` (D2) |
| `min_baseline_draws` | 2 | 2 | 2 | D1 |
| `max_variant_excess` | 0.20 | 0.10 | 0.05 | policy value |
| `min_variant_tasks` | 8 | 8 | 8 | |
| shadow: `p_bad / p_good / alpha / beta` | 0.50 / 0.85 / 0.10 / 0.15 | 0.60 / 0.90 / 0.10 / 0.10 | 0.70 / 0.95 / 0.05 / 0.10 | |
| => `min_shadow_observations`, accept iff | 9, >= 7 | 15, >= 12 | 19, >= 17 | alpha / beta realised 0.090 / 0.141, 0.091 / 0.056, 0.046 / 0.067 |
| canary: `p_bad / p_good / alpha / beta` | 0.60 / 0.85 / 0.10 / 0.10 | 0.70 / 0.92 / 0.05 / 0.10 | 0.80 / 0.97 / 0.025 / 0.10 | |
| => `min_canary_observations`, accept iff | 21, >= 16 | 28, >= 24 | 34, >= 32 | alpha / beta realised 0.096 / 0.083, 0.047 / 0.069, 0.023 / 0.081 |

The inherited, unread fields (`max_regression_rate_ucb`, `min_regression_tasks`,
`max_variant_regression_rate`, `min_variant_pairs`, `max_regressions`) keep their v2 values and are not
read by the `paired-v3` verdict (as `max_regressions` already is for v2). Only the **low** class is
validated empirically; medium and high are specified so the policy set is complete, and at the bundled
benchmark sizes they stay INCONCLUSIVE by design (their floors need 149 and 183 paired tasks).
The `paired-v3` evidence size for the low class is **n = 80 paired tasks x 2 repetitions** (40 held-out +
40 transfer; private dataset `--scale 10`), above the 59-task floor.

## 5. Pre-registered operating-characteristic specification
Generative model (all draws independent given the latent): task latent `q_t ~ Beta` with mean `mu` and
intraclass correlation `rho` (`a = mu(1-rho)/rho`, `b = (1-mu)(1-rho)/rho`); baseline draws
`b_tj ~ Bernoulli(q_t)`, `j = 1..R`; the asset's latent is `q'_t = clip(q_t + delta + tau z_t, 0, 1)` with
`z_t ~ N(0, 1)`, draws `a_tj ~ Bernoulli(q'_t)`. Default `rho = 0.15` (audit: median within-family ICC),
`tau = 0`, `T = 80` tasks, `R = 2`. Regimes `mu in {0.30, 0.60, 0.90, 0.98}`. Gate evaluation uses the
production functions on `TaskResult` rows. **Absolute floors are excluded** (they are unchanged and
asset-level); the OC verdict is the conjunction of the *relative* gates (G2' and G1'; for the old rules:
`default-low`'s "regressions <= 1" and v2's G1 and G2). Bootstrap resamples 1,000 in the study (production
10,000), checked against 10,000 on three spec cells. `n_sim = 1,000` per cell (2,000 for S7), master seed
`20260607`, cell seeds derived from the cell label.

| id | requirement for `paired-v3` | cells |
|---|---|---|
| S1 | `P(PASS) <= 0.05` for a harmful asset | `delta in {-0.15, -0.20}`, every mu |
| S1b | size at the margin: `P(PASS) <= 0.07` | `delta = -0.05`, every mu |
| S2 | `P(PASS) >= 0.80` for a clearly good asset | `delta = +0.10`, `mu in {0.30, 0.60, 0.90}` |
| S3 | `P(PASS) >= 0.80` for a neutral asset at the ceiling | `delta = 0`, `mu = 0.98` |
| S4 | `P(FAIL) <= 0.05` for a neutral asset (INCONCLUSIVE allowed) | `delta = 0`, every mu |
| S5 | `P(PASS) = 0` and verdict never FAIL for `delta >= -0.05` below the floor | `T = 24, R = 1` (the M6.5 size) |
| S6 | sized shadow/canary rules: exact realised error rates equal the table in section 4 | exact binomial; Monte Carlo agrees within 0.02 |
| S7 | the excess statistic is unbiased: `|mean over sims of mean_t e_t| <= 0.01` | `delta = 0`, every mu, 2,000 sims |

A requirement is **met** only if the point estimate satisfies it (strict; Clopper-Pearson 95% interval
reported). Comparators (descriptive, no criterion): `default-low`'s count rule and v2's G1 + G2 on every
cell. Sensitivity (descriptive): `rho = 0.40`, `tau = 0.15`, `T = 40, R = 2`, `T = 120, R = 2`.

**Contingency, fixed now.** If any of S1-S7 is not met, the report says so with the numbers. I may revise
the *form* of one gate once (`paired-v3` -> design revision 2, appended to section 10 with the original
results kept); margins, `delta`, floors, `p_*`, `alpha`, `beta` and the specification above are **not**
changed to fit simulation outcomes. If revision 2 also fails, the negative result is the deliverable and
nothing is run against real data.

## 6. Exploratory replay of the M6.5 data
The stored M6.5 gate evaluations used one seed and 24 paired tasks, so under `paired-v3` they are
INCONCLUSIVE by construction (underpowered, no replicate baseline); the replay reports G2's mean and bound
descriptively and the size that would have been needed (this is the finding). The P2 comparison data
(arm A drawn twice, arm F, arm E/D) are used offline to check the excess estimator: with A as baseline
draws 1-2 and the second run of A as a *neutral* asset, the mean excess must be near 0; with the E arm of
the non-promoted capabilities it is reported. Labelled **EXPLORATORY** throughout (the design was fixed
after seeing these data); nothing in section 7 depends on it.

## 7. Confirmatory protocol (fresh data, fixed before it is generated)
**Gate run (P3).** Fresh private seed P3 (never recorded; only dataset content hashes), `--scale 10`
(per family 40 validation-suite and 40 hidden-suite tasks). The same 20 candidate assets as M6.5 are
recompiled from the stored discovery experience (no new discovery), evaluated by the unchanged loop under
`paired-v3` with `seeds = (0, 1)`, staged stopping on, observation picker unchanged, counterfactual
verdicts for `default-low` and `default-low-v2` recorded on the **same evidence** (never acted on). If the
budget forces cuts, in this order: (1) skip the memory-control arm (already off), (2) evaluate only the
12 non-ceiling-family candidates plus the 8 ceiling candidates at `--scale 6` (still above the 59-task
floor only if held-out + transfer >= 59; otherwise ceiling assets are reported as underpowered), each cut
logged in section 10.

**Independent comparison (P4).** Fresh private seed P4, sized by `ee-policy power` (audit F5): for the
families that have a served asset after the gate run, `60` tasks per family x `2` repetitions per arm
(superiority MDE about 14.5 points at 80% power on a noisy family, `mu = 0.6`, `rho = 0.15`), arms A
(baseline), F (empty-registry control, a second baseline draw), and the served ACTIVE arm; analysis
exactly as M6.5 (paired task-level bootstrap, McNemar, Holm). The comparison is independent of the gate
run in data and seed.

**Descriptive hypotheses** (20 assets cannot estimate error rates; the OC study is the primary evidence):
* R1: on the gate-run evidence, `paired-v3` activates more non-ceiling-family assets than the
  counterfactual `default-low` would have.
* R2: no asset activated by `paired-v3` is, in P4, worse than the baseline by more than the policy margin
  (lower bound of the paired difference >= -0.05).
* R3: `paired-v3` keeps the ceiling-family promotions that `default-low` made (`cache`, `retry`).
* R4 (cost, reported either way): evaluation tokens and wall time per asset versus M6.5 (more evidence
  costs more; the lifecycle cost is part of the verdict on this change).
R1-R3 are reported as hit/miss with the data; none is required for the milestone to be complete.

## 8. Acceptance tests (implementation)
* `PairedPolicy` validates only v3 JSON; v1 and v2 JSON and stored reports still load; `default-low` hash
  `7b6f0944819b...` and the `default-low-v2` hash unchanged (pinned).
* Excess statistic: unbiased on a no-op (property test over seeds), exact on hand-built row sets
  (selection by the first baseline draw, comparator draws, UNKNOWN handling, unreplicated tasks -> OPEN).
* Verdict: below-floor INCONCLUSIVE with the "underpowered" text; clear harm FAILs below the floor; the
  zero-variance bootstrap cannot PASS below the floor; variant gate fails only on a lower bound.
* Sized rules: every `(n, k)` through the registry's own arithmetic; policy literals equal their derivation.
* Dispatcher: `paired-v3` routes to the new verdict; `POLICY_SETS` and CLIs accept it; counterfactuals of
  several policy sets recorded on one evidence.
* OC study reproducible: fixed seeds, same table twice.

## 9. Risks
* The OC study shows properties of the *model*; real tasks are not Beta-Bernoulli. Mitigated by the
  sensitivity cells and the fresh real run, not eliminated.
* The cost of the larger evidence (about 7x tokens per asset) may exceed what the lifecycle saves for small
  assets; reported as R4.
* The absolute floors still reject assets in hard families whose success stays below 75%; unchanged here
  and called out in the report as the next gate to calibrate.
* Calibrating against one model's noise (gemini-2.5-flash): `delta` is a policy value, but the *null* it
  corrects for is measured per model and must be re-measured for another (`ee-policy noise`).

## 10. Deviation log
Entries are appended; nothing above is edited.

1. **S5 wording (before any OC run; no simulation result existed).** Section 5 says S5 requires
   "`P(PASS) = 0` and verdict never FAIL" below the evidence floor. That contradicts D2, under which G2'
   keeps its nominal size below the floor (it FAILs when its upper bound is already below `-margin`).
   Corrected to: S5 = `P(PASS) = 0` **and** `P(FAIL) <= 0.05` for `delta >= -0.05` at `T = 24`, `R = 1`
   (the same bound as S4). The intent (an underpowered evidence set can never promote, and rarely
   condemns a harmless asset) is unchanged.

2. **OC outcome and the contingency (after the pre-registered run, commit `58a6639`).** 48 of the 50
   requirement lines were met (S1 8, S1b 4, S2 3, S3 1, S4 4, S5 20, S6 6, S7 4); two were not:
   S1b at `mu = 0.98` (P(PASS) 10.9% > 7%) and S5 at `mu = 0.60, T = 24, R = 1, delta = -0.05`
   (P(FAIL) 6.2% > 5%). The pre-registered 10,000-resample check (400 simulations per cell, run on five
   cells instead of the three named in section 5: the two misses plus three requirement cells) gave
   8.3% for S1b at `mu = 0.98` (still above 7%) and 3.8% for the S5 cell (met), so the S5 miss was an
   artefact of the 1,000-resample study and the S1b miss is a property of the percentile bootstrap of G2'
   (inherited unchanged from v2) at the exact margin on a ceiling baseline. **Design revision 2 was not
   applied**: it would change the gate shared with v2, needs a full re-run of the grid, and the shortfall is
   confined to an asset sitting exactly at the tolerance (P(PASS) at -10 points is 0.1%). The miss is
   reported as a known limitation with a candidate remedy (a studentised or bias-corrected bootstrap, or
   an exact test for the paired mean) for a later milestone. Nothing else in sections 1-8 was changed.
3. **The confirmatory real-model run (section 7) was not executed.** When the OC study finished Docker
   Desktop's engine was not running on the host (`docker` was not reachable from the WSL distribution and
   the Windows engine pipe was absent), so the report was written with the run deferred. The engine was
   started later in the same session, to run the database-backed tests, and the run was **still deferred**:
   it costs several hours of wall time and a large number of paid model tokens, was not requested
   explicitly, and the repository workflow reviews each milestone before the next expensive step. Section 7
   states that none of R1-R4 is required for the milestone to be complete. The protocol is unchanged and
   ready to run (code at the commit that follows `590272b`). Consequently **no real-model confirmation of
   `paired-v3` exists**: its evidence is the simulation (primary) and the exploratory replay (section 6,
   committed data only).
4. **Evidence for section 6.** The M6.5 gate reports were read from the content-addressed artifact store
   (the database was unavailable together with Docker) and committed as
   `docs/evaluations/data/m65-gate-reports.json` (20 reports, newest evaluation per asset version, the
   same selection `ee-policy collect` makes).
