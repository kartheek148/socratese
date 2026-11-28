# Real environment, four new families, and an automated loop (M6.5 / M6.6) — comparison report

Design and **pre-registered protocol**: [experiments/real-environment-and-loop-design.md](../experiments/real-environment-and-loop-design.md) (committed as `14e004d`, before any evaluation or comparison data existed; deviations are appended to its section 9). Operator guide and API contract: [loop-and-api.md](../loop-and-api.md). ADRs: [0019](../decisions/0019-real-filesystem-environment-and-dataset-v4.md), [0020](../decisions/0020-automated-learning-loop-and-api.md).
Generated tables (every comparison number below is copied from them or from the two documented extra analyses in section 7.4): [real-environment-comparison-tables.md](./real-environment-comparison-tables.md); raw rows: [data/real-environment-comparison-gemini-2.5-flash.json](./data/real-environment-comparison-gemini-2.5-flash.json). Loop numbers come from the run database (queries in section 12).

## 1. Headline (read the limitations in section 11 first)

**The loop works without manual steps.** From 144 persisted real-model runs, `ee-loop run` (two workers, no operator command in between) ingested the experience, produced 5 capability and 15 memory candidates, and took all 20 through validation under the **unchanged `default-low` policy**: **8 reached ACTIVE** (1 capability, 7 memory), **1 was rolled back** at the canary gate, **11 were rejected**. 149 cycles, 0 failed actions, 0 assets needing human attention, 4 h 48 min of evaluator wall time, 5.95 M tokens.

**What the learned assets did on fresh private data (P2: 208 tasks, 1,296 real-model runs, real filesystem environment):**
* **Capability on `cache`: same success, 2.6x cheaper, 3.8x faster.** E 100% = A 100%; **2,143 vs 5,613 tokens per task** (paired difference -3,470 [-3,886, -2,873]) and **16 s vs 62 s** per run, on both seen layouts and the hidden `caffeine_size` layout. Success cannot differ here: `cache` is at the baseline ceiling.
* **Procedural memory on `timeout`: +25 points.** D 94% vs A 69% (**+25.0% [+9.4%, +43.8%]**, 9/1 discordant, McNemar p = 0.021) and vs the noise control F 50% (**+43.8% [+25.0%, +62.5%]**, p = 0.001); on the hidden `okhttp` layout D 94% vs A 62%. Pre-registered H1 holds for this asset.
* **Nothing helped on `health`, `ratelimit`, `pool`:** no asset was promoted for them (the gate rejected all 8 candidates for `health` and `ratelimit`, and `pool` produced no candidate). `retry` is at the ceiling (100%).
* **Capability vs memory:** where both apply (`cache`, `retry`) success is identical (ceiling) and the capability is far cheaper per task (E 2,143 vs B 6,918 / C 6,108 / D 7,960 tokens). On `timeout` the capability was **rolled back at a 5-observation canary** (3/5 < 70%) although it had passed validation (92% vs 25% held-out), so the primary run has no capability there; the experimental run (section 8) gives the capability 87.5% vs the promoted memory's 93.8% (not distinguishable) at 57% fewer tokens per success.
* **The pre-registered overall test went against the capability and must not be read as a capability effect.** E vs A over all 208 tasks: **-10% [-16%, -3%], Holm p = 0.044, "A better"**. E applied an asset on only 32 of 208 tasks and ran the same planning procedure as the noise control F everywhere else (E 64% vs F 63%). On the **112 tasks where no arm applied any asset**, the six arms span 13.4 points (A 60.7% ... E and F 47.3%): a spread of that size arises about 38% of the time between six arms of one procedure. That is the noise floor of this experiment (1 repetition, ~30 tasks per family); see section 7.4.
* **Gating prevents negative transfer, again.** On the never-learned `queue` family the ungated memory arms scored UB 12%, UC 12%, UD 6% vs A 31% (-19, -19, -25 points); gated arms applied nothing (0/16 applications, 0 false applications). Only UD's interval excludes 0 and McNemar is not significant after Holm.

**Negative and cautionary results, up front:** (1) the `health`, `ratelimit` and `retry` capabilities were rejected and the `timeout` capability rolled back, so only one capability was ever served. (2) A supplementary EXPERIMENTAL run on the same 208 tasks (section 8) shows three of those four were *not* bad: `health` 93.8% and `timeout` 87.5% against about 73% and 64% for two draws of the baseline (+20.3% [+4.7%, +35.9%], +23.4% [+7.8%, +39.1%]), `retry` equal at 36% of the tokens; only `ratelimit` (no gain, 53% fallbacks) deserved its rejection. **The unchanged gates produced about three likely false rejections out of four capabilities**: an absolute-count regression gate at a ceiling baseline and a five-observation canary against a 70% threshold (the same mechanism as M5.8). (3) The canary rollback of `timeout` is weak evidence in itself: shadow and canary used the *same five tasks of one variant* (a defect of the observation selection found during the run, fixed afterwards, section 11). (4) Single-run noise is large: the same arm A run twice differs by up to 19 points per family. Thresholds were not changed.

## 2. What was built and run
| Item | Fact |
|---|---|
| Environment | `fs-env/1`: a real temp directory per session, same tools/messages as the simulator, confinement and limits ([benchmark.md](../benchmark.md)); not a code-execution sandbox |
| Dataset | v4 (`gen/4`): `pool`, `timeout` + new `retry`, `ratelimit`, `cache`, `health`; hidden variants; `queue` never learned. Generators frozen at `cc300ce` after two disclosed calibration runs on private calibration seeds (one specification fix to `retry`; difficulty otherwise untouched) |
| Model | `gemini-2.5-flash` (Vertex), temperature 0, provider ignores seeds, 1 repetition per task in the comparison |
| Learning data | public `benchmarks/v4` DISCOVERY, 4 repetitions, persisted through the real path: `ee-bench run --persist --workers 10` -> outbox -> `ee-relay` -> RabbitMQ -> Celery worker -> `learning_jobs` |
| Loop | `ee-loop run --tenant bench` with `LoopPolicy(max_evaluations_per_cycle=40)` (hash `137cdd4984f5c58a`), all else default; `default` promotion policies unchanged; evaluator seeds `(0)`, staged stopping, no memory-control arm, no serving-evidence arm; baseline cache on |
| Gate data | private seed **P1** (`--scale 3`: 72 validation + 84 hidden-transfer tasks) |
| Comparison data | private seed **P2** (`--scale 4`: 96 + 112 = 208 tasks), different from P1 and from both calibration seeds; never used to tune, calibrate or gate; seeds are not recorded (dataset content hashes: validation `6366001a9071…`, hidden `48135904ba8a…`) |
| Comparison | `ee-exp run --mode gated`, arms A-F plus ungated UB/UC/UD on `queue` only, 1 repetition, 10 workers; ACTIVE assets only |
| Code state | discovery and the loop (started 06:41) ran the code of `a2d67cb`; the only later commit before the loop ended, `33aa2f7`, touches only `api/`. The observation-selection fix landed afterwards in `818ca7d`; the comparison ran at `818ca7d` (it does not use the changed code path). No reported number came from the fix |

## 3. Discovery (the learning data)
144 real-model baseline runs (36 tasks x 4 repetitions) on the public discovery split, all in `fs-env/1`: 106 verified (73.6%), 942,595 tokens.

| Family | runs | verified | rate | tokens/run | s/run |
|---|---|---|---|---|---|
| cache | 24 | 24 | 100% | 6,002 | 72 |
| health | 24 | 24 | 100% | 5,586 | 68 |
| retry | 24 | 24 | 100% | 7,101 | 66 |
| ratelimit | 24 | 21 | 87.5% | 7,557 | 68 |
| timeout | 24 | 11 | 45.8% | 8,047 | 69 |
| pool | 24 | 2 | 8.3% | 4,981 | 56 |

The learner can only learn from verified successes: **`pool` produced no capability or memory** ("2 verified successes < 3": cold start, the family the baseline cannot solve is the family there is nothing to learn from). Three families sit at a 100% baseline already in discovery.

## 4. The automated loop (H6)
Operator commands issued: the discovery driver (`ee-bench run`), the existing ingestion services (`ee-relay`, the Celery worker), `ee-loop run`, `ee-exp run`. **No** `compile`, `build-memory`, `evaluate`, `observe`, `promote` or `rollback` command was issued: **0 manual interventions** in the learning lifecycle.

| Quantity | Value |
|---|---|
| Cycles | 149 (146 learning, 3 evaluator); 145 scheduled learning cycles correctly did nothing ("not enough new experience") |
| First learning cycle (8 s) | 144 jobs ingested, 144 eligible cases; compile 487 ms -> 5 capability candidates; memory build 319 ms -> 15 memory candidates; 0 model tokens |
| Evaluator cycle (288 min) | 20 evaluated, 9 approved, 11 rejected, 9 shadow, 9 canary, **8 activated, 1 rolled back**, 90 observations, 0 failures, 0 needs-attention, 0 budget skips |
| Tokens (journaled) | validation 4,859,255 executed + 1,090,620 observations = **5,949,875**; the baseline cache reused 432 baseline runs (2,811,423 tokens as recorded, 37% of what the evaluations would otherwise have spent) |
| Journaled actions | VALIDATE 20 OK; SHADOW 18 OK; CANARY 18 OK, 1 BLOCKED; ACTIVATE 8; ROLLBACK 1 |
| Transitions | every one by actor `loop:evaluator`; no stage skipped (path `VALIDATING > APPROVED > SHADOW > CANARY > ACTIVE` for all eight promoted assets) |

The first evaluator cycle found no assets because it started at the same instant as the first learning cycle; the next scheduled cycle (two minutes later) took over. The loop's wall time is dominated by real-model validation (about 10-15 minutes per asset, sequential across assets).

## 5. What the gates decided (20 assets, P1 data, policy `default-low` unchanged)
Held-out / transfer cells are verified/n for the asset arm and the paired baseline.

| Asset | Final state | Held-out asset vs baseline | Transfer asset vs baseline | Regr. | Reason (first gates) |
|---|---|---|---|---|---|
| CAP `cache` | **ACTIVE** | 12/12 vs 12/12 | 12/12 vs 12/12 | 0 | all gates |
| CAP `health` | REJECTED | 10/12 vs 12/12 | 9/12 vs 2/12 | 4 | 4 regressions > 1 |
| CAP `ratelimit` | REJECTED | 9/12 vs 9/12 | 9/12 vs 10/12 | 7 | source replay 50% < 80%; 7 regressions > 1 |
| CAP `retry` | REJECTED | 12/12 vs 12/12 | 11/12 vs 12/12 | 2 | 2 regressions > 1 |
| CAP `timeout` | **ROLLED_BACK** (passed validation) | 11/12 vs 3/12 | 11/12 vs 8/12 | 1 | canary success 60% < 70% |
| MEM consolidated `cache` | **ACTIVE** | 12/12 vs 12/12 | 12/12 vs 12/12 | 0 | all gates |
| MEM consolidated `health` | REJECTED | 11/12 vs 12/12 | 6/12 vs 2/12 | 2 | transfer 50% < 75%; 2 regressions |
| MEM consolidated `ratelimit` | REJECTED | 11/12 vs 9/12 | 9/12 vs 10/12 | 4 | source replay 67% < 80%; 4 regressions |
| MEM consolidated `retry` | **ACTIVE** | 12/12 vs 12/12 | 12/12 vs 12/12 | 0 | all gates |
| MEM consolidated `timeout` | REJECTED | 4/12 vs 3/12 | - (early stop) | 1 | futility stop: 33%, upper bound 66% < 75% |
| MEM episodic `cache` | **ACTIVE** | 12/12 vs 12/12 | 12/12 vs 12/12 | 0 | all gates |
| MEM episodic `health` | REJECTED | 8/12 vs 12/12 | 4/12 vs 2/12 | 9 | source replay 50%; held-out 67%; ... |
| MEM episodic `ratelimit` | REJECTED | 11/12 vs 9/12 | 9/12 vs 10/12 | 4 | source replay 67%; 4 regressions |
| MEM episodic `retry` | **ACTIVE** | 12/12 vs 12/12 | 12/12 vs 12/12 | 0 | all gates |
| MEM episodic `timeout` | REJECTED | 10/12 vs 3/12 | 10/12 vs 8/12 | 2 | 2 regressions > 1 |
| MEM procedural `cache` | **ACTIVE** | 11/12 vs 12/12 | 12/12 vs 12/12 | 1 | all gates |
| MEM procedural `health` | REJECTED | 9/12 vs 12/12 | 9/12 vs 2/12 | 3 | 3 regressions > 1 |
| MEM procedural `ratelimit` | REJECTED | 7/12 vs 9/12 | 10/12 vs 10/12 | 6 | held-out 58% < 75%; 6 regressions |
| MEM procedural `retry` | **ACTIVE** | 12/12 vs 12/12 | 12/12 vs 12/12 | 0 | all gates |
| MEM procedural `timeout` | **ACTIVE** | 11/12 vs 3/12 | 12/12 vs 8/12 | 0 | all gates |

Observations (shadow/canary, 5 each): every promoted asset scored 5/5 in both stages (the procedural `timeout` memory against baselines of 2/5 and 2/5; the `cache` and `retry` assets against 5/5 baselines), except the `timeout` capability (shadow 4/5 vs baseline 2/5; canary 3/5 vs baseline 0/5).

What this shows about the *gate*, not just the assets:
* **Ceiling families are gate-hostile.** At a 100% baseline any single capability miss is a "regression"; `max_regressions <= 1` is an absolute count. The `retry` capability matched the baseline on held-out and lost one transfer task and was rejected; the `health` capability lost two held-out tasks that fell back to planning. M5.8 reported the same mechanism; it is unchanged here by design.
* **`timeout` is the clearest case.** Validation: capability 11/12 vs baseline 3/12 held-out, 11/12 vs 8/12 transfer; shadow passed; the canary (5 observations, the same tasks as shadow) scored 3/5 against a baseline 0/5 and was **rolled back for missing an absolute 70% threshold**. Under a binomial model with a true rate near 0.9 the chance of <= 3/5 is about 8%: the gate stopped a probably good asset on a sample that cannot support the decision. The procedural *memory* for the same family passed all gates and delivered the only success gain of the run.
* **Early stopping saved cost without changing a verdict I can find:** `mem_consolidated_timeout` stopped after 100,211 tokens at a futility bound.
* **The unchanged gates also rejected what should be rejected:** `ratelimit` assets fail source replay (they do not even solve their own training tasks) and `health` episodic memory fails 9 regressions.

## 6. Primary comparison (P2: 208 tasks, 1,296 runs, 0 UNKNOWN)
Success, mean of per-task rates (generated; section 2 of the tables file):

| Family (tasks) | A | B | C | D | E | F | assets applied |
|---|---|---|---|---|---|---|---|
| cache (32) | 100% | 100% | 100% | 97% | 100% | 100% | B, C, D, E on 32/32 |
| retry (32) | 100% | 97% | 100% | 100% | 100% | 97% | B, C, D on 32/32; E none |
| timeout (32) | 69% | 59% | 50% | **94%** | 53% | 50% | D on 32/32; others none |
| health (32) | 75% | 72% | 62% | 66% | 53% | 66% | none |
| ratelimit (32) | 84% | 81% | 78% | 72% | 69% | 72% | none |
| pool (32) | 38% | 25% | 25% | 31% | 31% | 25% | none (no candidate) |
| queue (16, never learned) | 31% | 19% | 19% | 6% | 25% | 6% | none (0 false applications) |
| **all (208)** | 74% | 68% | 65% | 71% | 64% | 63% | |

Where no asset applied, an arm *is* general planning, so those cells measure noise: e.g. `health` A 75% vs E 53% vs F 66% with identical procedures.

### 6.1 Pre-registered primary tests (generated, Holm within the table)
E vs A **-10% [-16%, -3%]** (14/34 discordant, McNemar p = 0.006, Holm 0.044, "A better"); E vs B -4% [-11%, +3%]; E vs C -1% [-8%, +6%]; E vs D -7% [-13%, +0%] (p = 0.076); E vs F +1% [-6%, +8%]. Attribution ladder: C vs A -9% (Holm 0.032), B vs A -6%, D vs C +6%, E vs D -7% (all n.s. except C vs A). **None of these is an asset effect**: B/C/D applied an asset on 64-96 of 208 tasks and E on 32, and the arms differ mostly on tasks where every arm ran planning (section 7.4).

### 6.2 Asset effect where the asset applied (H1, H5)
| Cell | asset arm | control | difference [95% bootstrap CI] | discordant | McNemar p |
|---|---|---|---|---|---|
| timeout, D | 93.8% | A 68.8% | **+25.0% [+9.4%, +43.8%]** | 9/1 | 0.021 (Holm over A, F: 0.0215) |
| timeout, D | 93.8% | F 50.0% | **+43.8% [+25.0%, +62.5%]** | 15/1 | 0.001 |
| cache, B/C/E | 100% | A, F 100% | 0.0% | 0/0 | 1.0 |
| cache, D | 96.9% | A, F 100% | -3.1% [-9.4%, +0.0%] | 0/1 | 1.0 |
| retry, B | 96.9% | A 100% / F 96.9% | -3.1% [-9.4%, 0.0%] / 0.0% | 0/1 ; 1/1 | 1.0 |
| retry, C, D | 100% | A 100% / F 96.9% | 0.0% / +3.1% | 0/0 ; 1/0 | 1.0 |

By timeout variant (D / A / F): `httpx_budget` (public) 88% / 88% / 50%, `requests_budget` (public) 100% / 62% / 50%, **`okhttp_budget` (hidden, unseen layout) 94% / 62% / 50%**. **H1 holds** (>= 15 points, CI excludes 0) for the procedural memory on `timeout`; **H5 holds**: no applied asset is below its control by more than 3 points, and all of those are one task. The two controls A and F differ by 19 points on `timeout` although they run the same procedure, which is why D's +44 over F and +25 over A are both reported.

### 6.3 Cost and latency (H2, H4)
| Cell | A | B | C | D | E | F |
|---|---|---|---|---|---|---|
| cache tokens per task | 5,613 | 6,918 | 6,108 | 7,960 | **2,143** | 5,586 |
| cache latency s/run | 62.5 | 61 | 62 | 64 | **16.4** | 61.9 |
| cache tokens/verified success | 5,613 | 6,918 | 6,108 | 8,217 | **2,143** | 5,586 |
| timeout tokens/verified success | 9,725 | 11,399 | 12,959 | 9,878 | 12,422 | 13,210 |

**H2 holds** on `cache` (E uses 38% of A's tokens). Paired per-task token differences on `cache` (bootstrap 10,000): E-A -3,470 [-3,886, -2,873], E-B -4,775, E-C -3,965, E-D -5,817 (all CIs exclude 0). On `timeout`, D's higher token use per run (9,260 vs 6,686) is repaid by its success: tokens per verified success are equal to A's (9,878 vs 9,725) at +25 points. Memory arms *cost more* than the stateless baseline on `cache` (retrieved context in every prompt) with no success gain at the ceiling: the generated economics show "never recovered" for B, C, D overall.

**H4 (capability vs memory).** Success: not distinguishable where both applied (identical at the ceiling); the overall E vs D (-7% [-13%, +0%], p = 0.076) is again dominated by tasks where neither applied anything. Cost: the capability wins clearly where both apply. On `timeout` only the memory was ACTIVE: D beats E (= planning) by 41 points (Holm 0.019), which is a statement about *having an asset*, not about representation. No winner is named on success, in line with the pre-registered rule.

### 6.4 Transfer and negative transfer (H3)
* **Within family, unseen layouts:** the ACTIVE assets hold up: E `cache` on the hidden `caffeine_size` layout 100% (16/16); D `timeout` on hidden `okhttp` 94% vs 94% pooled over the two public variants.
* **Cross-family (`queue`, never in discovery):** no asset applied (0/16, **0 false applications**, synthetic precondition violations admitted 0/4); every gated arm equals planning (A 31%, B 19%, C 19%, D 6%, E 25%, F 6%: noise).
* **Ungated reuse on `queue`:** UB 12%, UC 12%, UD 6% vs A 31%: A-UB +19% [-6%, +44%], A-UC +19% [+0%, +38%], A-UD +25% [+6%, +50%], McNemar 0.375 / 0.25 / 0.125 (n.s. after Holm). Harm is in the predicted direction and not established at 16 tasks; gating removes it by construction (consistent with M5.8).

### 6.5 Economics (as built, generated)
Learning ledger: discovery 942,595 tokens (144 runs, 677 tool calls); analysis, memory build and compilation 0 tokens (wall time 487 ms and 319 ms); validation 7,670,678 tokens as recorded (4,859,255 executed + 2,811,423 reused baseline), rejected assets included; observations 1,090,620. Break-even against A in verified successes: **E on `cache`: 108** (family-specific learning ledger 375,326 tokens; 3,470 fewer tokens per verified success); everything else "never" under the as-built accounting (B, C, D on `cache`/`retry` are costlier than A per success; E and D elsewhere applied nothing). Maintenance is not measured (assumed 0), which flatters every learning arm. **Validation is about 8x the cost of discovery** and is spent on rejected assets too (11 of 20).

## 7. Interpreting the numbers
### 7.1 What the evidence supports
* The automated loop is operationally sound at this scale: bounded, idempotent, auditable, and it kept every promotion gate.
* A compiled capability is a *cost and latency* tool on solved families (here 2.6x tokens, 3.8x latency at equal success), not a success tool, because the model already solves these families.
* A validated procedural memory can raise success on a family the model half-solves and transfers to an unseen layout (`timeout`/`okhttp`), at similar cost per success.
* Gates keep assets away from families they do not fit; no false application occurred in 1,712 runs (1,296 primary + 416 supplementary).
* Compiled capabilities learned from real-model experience can be substantially better than planning on a half-solved family (`health`, `timeout`: +20 and +23 points, 56-61% fewer tokens per success) and the gate stopped them; the gates are the weak link, not the compiler.

### 7.2 What it does not support
* No claim that capabilities beat memory on success: where both were available the success rates are indistinguishable (`cache`/`retry` at the ceiling; `timeout` 94% vs 88% across runs). The capability's advantage in this study is cost and latency (2.3x-3x fewer tokens per success, 2-4x faster).
* No claim about `health`, `ratelimit`, `pool`: nothing was promoted.
* No claim from the overall E-vs-A deficit in either direction.

### 7.3 Surprises
`retry` and `cache` are at a 100% baseline in the real model (calibration said so; discovery confirmed it), so on 2 of 6 learned families the benchmark offers no success headroom by construction. The `retry` calibration failure (0/4) was a *specification* ambiguity that reference-solver tests cannot see.

### 7.4 The noise floor, quantified
On the 112 tasks of `health`, `pool`, `ratelimit` and `queue` no arm applied any asset (B/C/D/E "fell back to planning" 100%), so A-F ran one procedure. Per-arm success: A 60.7%, B 53.6%, C 50.0%, D 49.1%, E 47.3%, F 47.3% (binomial SE 4.7 points per arm); A-F +13.4% [+4.5%, +23.2%] and A-E +13.4%, **E-F +0.0% [-10.7%, +10.7%]**. Under independence the chance that six arms of one procedure span at least the observed 13.4 points is about 0.38 (simulation, 20,000 draws). The pair A-F was picked post hoc among 15; its interval excluding 0 is not a finding. This is why section 6.2 restricts asset claims to the cells where the asset applied. Practical consequence: **a single repetition at ~30 tasks per family cannot resolve differences below ~15-20 points**; the M5.8 report reached the same conclusion. (Extra analyses: `evaluation/paired.py::compare` over the committed rows with `where=` filters on family and task sets; the supplementary run below provides an independent replicate of A.)

## 8. Supplementary EXPERIMENTAL run: what the non-promoted capabilities would have done
**EXPERIMENT ONLY, not promotion evidence.** Same P2 tasks, arms A and E only, `--experimental-states ROLLED_BACK REJECTED`: the catalog contained exactly the four capabilities the gate did not promote (the ACTIVE `cache` capability was *not* in it). Generated tables: [real-environment-experimental-capabilities-tables.md](./real-environment-experimental-capabilities-tables.md); rows: [data/real-environment-experimental-capabilities-gemini-2.5-flash.json](./data/real-environment-experimental-capabilities-gemini-2.5-flash.json). 416 runs, 0 UNKNOWN. It was declared in the design's deviation log before it ran. Additional paired statistics use `evaluation/paired.py::compare` over the committed rows of both runs; "A (2 draws)" averages the primary run's A and this run's A per task.

**Replicate noise first.** The same arm A run twice on the same 208 tasks: 74.0% vs 68.8% overall (+5.3% [-1.0%, +11.5%], 28/17 discordant); per family up to 18.8 points (`pool` 37.5% vs 18.8%, `timeout` 68.8% vs 59.4%, `ratelimit` 84.4% vs 75.0%). One run of one arm cannot resolve per-family differences smaller than about 20 points.

| Family | non-promoted capability (gate outcome) | E | A primary | A replicate | E vs A (2 draws), paired | tokens/verified success, E vs A | s/run, E vs A | fell back |
|---|---|---|---|---|---|---|---|---|
| health | REJECTED (4 regressions) | **93.8%** | 75.0% | 71.9% | **+20.3% [+4.7%, +35.9%]** | 3,906 vs 8,774 / 8,893 | 29 vs 69 / 65 | 22% |
| timeout | ROLLED_BACK (canary 3/5) | **87.5%** | 68.8% | 59.4% | **+23.4% [+7.8%, +39.1%]** | 4,271 vs 9,725 / 10,987 | 30 vs 67 / 65 | 19% |
| retry | REJECTED (2 regressions) | 100% | 100% | 100% | 0.0% | 2,553 vs 7,064 / 6,791 | 16 vs 65 / 64 | 0% |
| ratelimit | REJECTED (source replay 50%, 7 regressions) | 78.1% | 84.4% | 75.0% | -1.6% [-18.8%, +15.6%] | 7,697 vs 9,060 / 9,536 | 62 vs 69 / 66 | **53%** |

Against each single draw: `timeout` +18.8% [+6.2%, +34.4%] (6/0 discordant, p = 0.031) vs the primary A and +28.1% [+3.1%, +50.0%] (13/4, p = 0.049) vs the replicate; `health` +18.8% [+3.1%, +34.4%] (7/1, p = 0.070) and +21.9% [+3.1%, +40.6%] (9/2, p = 0.065). Pooled over the four capability families (128 tasks): E 89.8% vs A (2 draws) 79.3%, +10.5% [+3.1%, +18.0%] (the bootstrap and the McNemar on tasks solved in >= half of the draws disagree here: 11/12 discordant, p = 1.0). Hidden layouts hold up: E on unseen layouts health 14/16 (16/16 on seen), timeout 14/16 (14/16), retry 16/16 (16/16), ratelimit 12/16 (13/16). **Capability vs memory on `timeout`:** promoted procedural memory D (93.8%) vs the experimental capability (87.5%): +6.2% [-9.4%, +21.9%], 4/2, p = 0.69, not distinguishable on success; the capability needs 4,271 tokens per verified success against D's 9,878 (-57%) and 30 s against 64 s per run.

**Reading.** On fresh data at least three of the four capabilities that the unchanged gates stopped were not worse than the baseline and two of them were clearly better: `health` and `timeout` (intervals exclude 0), while `retry` matched the baseline's success at 36% of the tokens. Only the `ratelimit` rejection is supported (no gain, over half the runs fell back to planning, and it also failed source replay). **The gates made three likely false rejections out of four**, by the mechanisms of section 5: an absolute `max_regressions <= 1` at a ceiling baseline (`retry`, `health`) and a five-observation canary judged against a 70% threshold (`timeout`). Cautions: this is hindsight on P2 (the assets were selected by the gate outcome, not by P2 performance); 32 tasks per family; cross-run pairing; no multiplicity correction; one model. Nothing in the registry changed and **thresholds were not changed**; a paired non-inferiority test scaled to the sample size, and a canary size that matches its tolerance, are the obvious candidates for a pre-registered follow-up.

## 9. Hypotheses, as pre-registered
| | Hypothesis | Verdict |
|---|---|---|
| H1 | an ACTIVE asset improves success by >= 15 points over A on a family where A < 90% | **Supported** for procedural memory on `timeout` (+25.0% [+9.4%, +43.8%], p = 0.021); no other applicable ACTIVE asset had headroom. (Experimental, not ACTIVE: the `timeout` and `health` capabilities show +23.4% and +20.3%) |
| H2 | ACTIVE capability uses <= 50% of A's tokens per verified success | **Supported** on `cache` (38%) |
| H3 | no application outside the family; hidden-layout performance within 10 points | **Supported**: 0/16 applications, 0 false applications; E 100% on the hidden `cache` layout; D 94% on hidden `okhttp` vs 94% public |
| H4 | capability vs memory winner only if bootstrap and McNemar agree after Holm | **No winner on success** (identical at the ceiling on `cache`/`retry`; `timeout` memory 93.8% vs experimental capability 87.5%, +6.2% [-9.4%, +21.9%]); the capability is cheaper per verified success wherever both are available (`cache` 2,143 vs 6,108-8,217; `timeout` 4,271 vs 9,878) |
| H5 | no applied asset reduces success below A beyond noise | **Supported** (worst: -3.1 points, one task); the overall E-vs-A deficit is noise-floor, section 7.4 |
| H6 | the loop reaches a governed state with zero manual steps | **Supported**: 0 manual steps, 149 cycles, 0 failures, 0 needs-attention |

## 10. M6.6 engineering results (acceptance, not outcome)
Full suite **1,331 passed, 0 failed** (up from 1,030 at the end of M6.4; run concurrently with the experiment, 40 min); ruff, ruff-format and mypy (206 source files) clean; migration 0010 up/down/up and `alembic check` clean (also on the populated run database); architecture tests: `automation` pure, web framework confined to `api/`, `api/` cannot import adapters or cycle code; mutation checks on the loop core 40 of 41 killed (one equivalent mutant) after closing five gaps; loop end-to-end (PostgreSQL) with independent audit-table checks; journal contract run against the fake and PostgreSQL; API tests for scopes, tenant isolation, bounded input and queue-only cycles, plus a PostgreSQL end-to-end that closes the circle (request -> worker -> ACTIVE -> served task -> rollback -> fallback). Defects found while doing it: a failed compile was not retried when memory building succeeded (fixed, regression test); the observation selection weakness above (fixed, tests); the web-framework confinement rule was violated by `ee-api` and caught by the full suite (fixed).

## 11. Limitations and threats to validity
* **Small samples.** 1 repetition, 16-32 tasks per family; the noise floor is ~13 points (7.4). Per-family conclusions are weak except the large effects reported.
* **Ceilings.** `cache`, `retry` (and `health` in discovery) are solved by the baseline; success gains there are impossible by construction.
* **Observation design defect.** Shadow and canary used the same five tasks of one variant (picker sorted by id, per-mode offset). The `timeout` capability's rollback rests on that; the evidence for its failure is weaker than a clean canary. Fixed afterwards in commit `818ca7d` (a test proves the old behaviour fails); no reported number came from the fix.
* **Gates.** Absolute-count regression gate and fixed-size canary are noise-dominated; unchanged by design; section 8 indicates three likely false rejections (`retry`, `health`, `timeout` capabilities). That inference is post hoc (hindsight on P2, 32 tasks per family, cross-run pairing).
* **Single model, single environment family, single dataset generator.** `fs-env/1` is real I/O but not a code sandbox. Tasks inside a family are exchangeable draws of one generator.
* **Calibration.** Difficulty was inspected on private calibration seeds before the freeze and one specification was clarified (disclosed in the design); P1 and P2 were not used for that.
* **Not measured:** maintenance cost, ACTIVE-asset drift in the loop, production traffic (API runs are not learning evidence), multi-tenant evaluation (benchmark tenant `bench` only), multiple loop workers per plane.
* **Provider non-determinism.** Repetitions are repeated draws; runs are not reproducible bit for bit.

## 12. Reproduction and provenance
```
docker compose -f deploy/docker-compose.yml -p ee up -d --wait && uv run alembic upgrade head
uv run celery -A experience_engine.adapters.mq.worker:app worker -P solo -Q ee.learning &   # ingestion
uv run ee-relay &
EE_EVALUATOR_ROLE=evaluator EE_ENVIRONMENT=fs uv run ee-bench run --llm vertex --root benchmarks/v4 \
    --split discovery --persist --workers 10 --seed {0..3} --out disc-{seed}.jsonl
EE_PRIVATE_DATASET_SEED=<P1> uv run ee-bench generate --dataset v4 --private --root P1 --scale 3
EE_PRIVATE_DATASET_SEED=<P2> uv run ee-bench generate --dataset v4 --private --root P2 --scale 4
echo '{"max_evaluations_per_cycle": 40}' > loop-policy.json
EE_ENVIRONMENT=fs uv run ee-loop run --tenant bench --llm vertex --root benchmarks/v4 --private-root P1 \
    --workers 10 --baseline-cache cache/ --loop-policy loop-policy.json --no-serving-evidence --every 120
EE_EVALUATOR_ROLE=evaluator EE_ENVIRONMENT=fs uv run ee-exp run --mode gated --tenant bench --root benchmarks/v4 \
    --private-root P2 --llm vertex --reps 1 --workers 10 --ungated-families queue --out results.json --report tables.md
```
Loop tables come from `learning_cycles`, `learning_cycle_events`, `capability_evaluations`, `memory_evaluations`, `rollout_observations`, `memory_observations`, `*_transitions` and `cost_ledger` of the run database (`select ... group by stage, outcome`; per-asset metrics from the stored `metrics` JSON: suites `HELD_OUT`, `TRANSFER`, arms `A_BASELINE` vs the treatment arm). Private seeds and the private datasets live outside the repository and are not recorded; only content hashes are.
