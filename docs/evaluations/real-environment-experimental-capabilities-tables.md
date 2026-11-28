# EXPERIMENTAL: capabilities in any state (v4, fs-env/1, gemini-2.5-flash)

**Gated mode.** Arms B-E read only ACTIVE governed assets (memory and capabilities were validated and promoted by the same policy); a task without an applicable ACTIVE asset runs under general planning with a recorded reason. F is the noise control: the same path with an empty registry.

Research question: with equivalent historical experience, does a compiled, validated, executable capability (E) outperform memory-based reuse (B episodic, C consolidated, D instructions) and the stateless baseline (A)? The design is [capability-vs-memory-design.md](../experiments/capability-vs-memory-design.md); the experiment is built to be able to falsify the hypothesis.

## 1. Configuration (reproducibility)

- Model: `vertex-ai:global` / `google/gemini-2.5-flash` (temperature 0.0); repetitions per task: 1; workers: 10. Repetitions are repeated draws from a non-deterministic model (the provider ignores seeds), not independent samples.
- Arms: A stateless baseline, E ACTIVE compiled capability only.
- Datasets: HIDDEN_TRANSFER: `connection-debug-sim` v4.0.0-private-x4 `48135904ba8a…`; VALIDATION: `connection-debug-sim` v4.0.0-private-x4 `6366001a9071…`
- Discovery experience: 144 eligible trajectories (DISCOVERY split only), families ['cache', 'health', 'pool', 'ratelimit', 'retry', 'timeout']; the same set feeds B, C, D and the compiler.
- ACTIVE memory assets: mem_consolidated_health@1, mem_consolidated_ratelimit@1, mem_consolidated_timeout@1, mem_episodic_health@1, mem_episodic_ratelimit@1, mem_episodic_timeout@1, mem_procedural_health@1, mem_procedural_ratelimit@1.
- Capabilities available to E (and rendered for D in legacy mode): health.c48bc62908@1, ratelimit.cdcb5ac563@1, retry.3c00e1faf2@1, timeout.e2fb15fa79@1 (catalog states ['REJECTED', 'ROLLED_BACK']). **Experimental catalog: not every version is ACTIVE; this is a research run, not promotion evidence.**
- Memory preamble sha256 `c1196b1a6e4e92f9…`; up to 3 episodes; token estimator `chars/4`; verifier `sim-verifier/1`; runtime `baseline-runtime/0.1.0`; evaluator `evaluator/1`.
- Runs: 416 (0 UNKNOWN, excluded as missing data); distinct tasks: 208.
- Note: environment fs-env/1

## 2. Success by arm

Cells are the mean of per-task success rates (each task weighted equally); the number of distinct tasks is shown next to the group.

| Group | tasks | A | E |
|---|---|---|---|
| all tasks | 208 | 69% | 75% |

### By task family

| Family | tasks | A | E |
|---|---|---|---|
| cache | 32 | 100% | 100% |
| health | 32 | 72% | 94% |
| pool | 32 | 19% | 25% |
| queue | 16 | 44% | 12% |
| ratelimit | 32 | 75% | 78% |
| retry | 32 | 100% | 100% |
| timeout | 32 | 59% | 88% |

### By transfer level

`intra_variant`: seen libraries, new numbers. `cross_variant`: a learned family with an unseen library/layout. `cross_family`: a family never seen in discovery.

| Level | tasks | A | E |
|---|---|---|---|
| cross_family | 16 | 44% | 12% |
| cross_variant | 96 | 67% | 79% |
| intra_variant | 96 | 75% | 82% |

### By variant

| Variant | tasks | A | E |
|---|---|---|---|
| cache/caffeine_size | 16 | 100% | 100% |
| cache/lru_entries | 8 | 100% | 100% |
| cache/redis_keys | 8 | 100% | 100% |
| health/compose_health | 8 | 100% | 100% |
| health/k8s_probe | 8 | 100% | 100% |
| health/nomad_grace | 16 | 44% | 88% |
| pool/hikari_shared | 16 | 31% | 25% |
| pool/psycopg_shared | 8 | 12% | 38% |
| pool/sqlalchemy_shared | 8 | 0% | 12% |
| queue/amqp_channels | 16 | 44% | 12% |
| ratelimit/envoy_local | 16 | 69% | 75% |
| ratelimit/leaky_gateway | 8 | 62% | 100% |
| ratelimit/token_bucket | 8 | 100% | 62% |
| retry/backoff_interval | 8 | 100% | 100% |
| retry/resilience4j_retry | 16 | 100% | 100% |
| retry/tenacity_wait | 8 | 100% | 100% |
| timeout/httpx_budget | 8 | 62% | 100% |
| timeout/okhttp_budget | 16 | 56% | 88% |
| timeout/requests_budget | 8 | 62% | 75% |

## 3. Paired statistical comparisons

Unit = distinct task; repetitions are averaged inside a task. Paired bootstrap over tasks (10,000 resamples, fixed seed); exact McNemar on tasks "solved" in >= 50% of repetitions; Holm correction within each table. Wilson intervals are not used for inference here.

### 3.1 Primary: compiled capability (E) against every alternative

| Comparison | tasks | rate X | rate Y | mean paired diff [95% bootstrap CI] | discordant X-only/Y-only | McNemar p | Holm-adj p | reading |
|---|---|---|---|---|---|---|---|---|
| E vs A | 208 | 75% | 69% | +7% [+0%, +13%] | 35/21 | 0.081 | 0.081 | not distinguishable |

### 3.2 Attribution ladder (where does any improvement come from?)

A->B/C: value of *information*. C->D: value of a procedure stated as *instructions*. D->E: value of *executing* the procedure instead of asking the model to follow it.

| Comparison | tasks | rate X | rate Y | mean paired diff [95% bootstrap CI] | discordant X-only/Y-only | McNemar p | Holm-adj p | reading |
|---|---|---|---|---|---|---|---|---|

### 3.3 E vs alternatives, intra_variant tasks only

| Comparison | tasks | rate X | rate Y | mean paired diff [95% bootstrap CI] | discordant X-only/Y-only | McNemar p | Holm-adj p | reading |
|---|---|---|---|---|---|---|---|---|
| E vs A | 96 | 82% | 75% | +7% [-1%, +16%] | 12/5 | 0.143 | 0.143 | not distinguishable |

### 3.3 E vs alternatives, cross_variant tasks only

| Comparison | tasks | rate X | rate Y | mean paired diff [95% bootstrap CI] | discordant X-only/Y-only | McNemar p | Holm-adj p | reading |
|---|---|---|---|---|---|---|---|---|
| E vs A | 96 | 79% | 67% | +12% [+1%, +24%] | 23/11 | 0.058 | 0.058 | E ahead by bootstrap only (McNemar n.s.) |

### 3.3 E vs alternatives, cross_family tasks only

| Comparison | tasks | rate X | rate Y | mean paired diff [95% bootstrap CI] | discordant X-only/Y-only | McNemar p | Holm-adj p | reading |
|---|---|---|---|---|---|---|---|---|
| E vs A | 16 | 12% | 44% | -31% [-56%, -12%] | 0/5 | 0.062 | 0.062 | A ahead by bootstrap only (McNemar n.s.) |

### 3.4 E vs alternatives, family `cache` only

| Comparison | tasks | rate X | rate Y | mean paired diff [95% bootstrap CI] | discordant X-only/Y-only | McNemar p | Holm-adj p | reading |
|---|---|---|---|---|---|---|---|---|
| E vs A | 32 | 100% | 100% | +0% [+0%, +0%] | 0/0 | 1.000 | 1.000 | not distinguishable |

### 3.4 E vs alternatives, family `health` only

| Comparison | tasks | rate X | rate Y | mean paired diff [95% bootstrap CI] | discordant X-only/Y-only | McNemar p | Holm-adj p | reading |
|---|---|---|---|---|---|---|---|---|
| E vs A | 32 | 94% | 72% | +22% [+3%, +41%] | 9/2 | 0.065 | 0.065 | E ahead by bootstrap only (McNemar n.s.) |

### 3.4 E vs alternatives, family `pool` only

| Comparison | tasks | rate X | rate Y | mean paired diff [95% bootstrap CI] | discordant X-only/Y-only | McNemar p | Holm-adj p | reading |
|---|---|---|---|---|---|---|---|---|
| E vs A | 32 | 25% | 19% | +6% [-12%, +25%] | 6/4 | 0.754 | 0.754 | not distinguishable |

### 3.4 E vs alternatives, family `queue` only

| Comparison | tasks | rate X | rate Y | mean paired diff [95% bootstrap CI] | discordant X-only/Y-only | McNemar p | Holm-adj p | reading |
|---|---|---|---|---|---|---|---|---|
| E vs A | 16 | 12% | 44% | -31% [-56%, -12%] | 0/5 | 0.062 | 0.062 | A ahead by bootstrap only (McNemar n.s.) |

### 3.4 E vs alternatives, family `ratelimit` only

| Comparison | tasks | rate X | rate Y | mean paired diff [95% bootstrap CI] | discordant X-only/Y-only | McNemar p | Holm-adj p | reading |
|---|---|---|---|---|---|---|---|---|
| E vs A | 32 | 78% | 75% | +3% [-19%, +25%] | 7/6 | 1.000 | 1.000 | not distinguishable |

### 3.4 E vs alternatives, family `retry` only

| Comparison | tasks | rate X | rate Y | mean paired diff [95% bootstrap CI] | discordant X-only/Y-only | McNemar p | Holm-adj p | reading |
|---|---|---|---|---|---|---|---|---|
| E vs A | 32 | 100% | 100% | +0% [+0%, +0%] | 0/0 | 1.000 | 1.000 | not distinguishable |

### 3.4 E vs alternatives, family `timeout` only

| Comparison | tasks | rate X | rate Y | mean paired diff [95% bootstrap CI] | discordant X-only/Y-only | McNemar p | Holm-adj p | reading |
|---|---|---|---|---|---|---|---|---|
| E vs A | 32 | 88% | 59% | +28% [+3%, +50%] | 13/4 | 0.049 | 0.049 | E better (bootstrap and McNemar) |

## 4. Execution efficiency and equal-budget success

Tokens include the retrieved memory, which sits inside every prompt of the run.

| Arm | context tokens (est., first call) | retrieved tokens | tokens/run | tokens/verified success |
|---|---|---|---|---|
| A stateless baseline | 307 | 0 | 6,386 | 9,289 |
| E ACTIVE compiled capability only | n/a (runtime arm) | 0 | 4,702 | 6,229 |

Success rate when a run only counts if it verified within a token cap (equal resource budget):

| Arm | <= 3,000 | <= 6,000 | <= 12,000 | <= 24,000 | <= 60,000 |
|---|---|---|---|---|---|
| A stateless baseline | 0% | 26% | 68% | 69% | 69% |
| E ACTIVE compiled capability only | 35% | 63% | 75% | 75% | 75% |

## 5. Lifecycle cost and break-even

`lifecycle_cost(N) = L + N * e + M`; break-even is the number of future *verified successes* after which the learning cost is recovered relative to the stateless baseline (`N* = L / (c_A - c_X)`, `c` = tokens per verified success, failures' cost included). Maintenance M = 0 tokens (**not measured**, which flatters every learning arm).

Learning ledger: discovery 942,595 tokens over 144 runs (677 tool calls); analysis 0; consolidation 0 (0 ms); compilation 0 (487 ms); validation 7,670,678.
- analysis, memory construction and compilation are deterministic (0 model tokens); only wall time is charged
- discovery cost is the model tokens of the discovery runs that every learning arm reuses
- validation tokens are summed over every stored evaluation of the arm's asset type, rejected assets included; the shared baseline was run once per session but each asset is charged the control tokens its own evaluation consumed

### 5.1 As built (each arm pays the recorded validation of its own asset type, rejected assets included)

| Arm | runs | success | tokens/run | tokens/success | tool calls/run | latency s/run | retrieved tok/run | retrieval ms | learning tokens L | break-even (verified successes) |
|---|---|---|---|---|---|---|---|---|---|---|
| A stateless baseline | 208 | 69% | 6,386 | 9,289 | 4.7 | 64 | 0 | 0.0 | 0 | reference |
| E ACTIVE compiled capability only | 208 | 75% | 4,702 | 6,229 | 5.4 | 45 | 0 | 0.0 | 2,281,516 | 746 |

### 5.2 Equal governance: every learning arm pays the same mean validation cost

| Arm | runs | success | tokens/run | tokens/success | tool calls/run | latency s/run | retrieved tok/run | retrieval ms | learning tokens L | break-even (verified successes) |
|---|---|---|---|---|---|---|---|---|---|---|
| A stateless baseline | 208 | 69% | 6,386 | 9,289 | 4.7 | 64 | 0 | 0.0 | 0 | reference |
| E ACTIVE compiled capability only | 208 | 75% | 4,702 | 6,229 | 5.4 | 45 | 0 | 0.0 | 2,860,265 | 935 |

### 5.3 Family `cache` (family-specific learning ledger)

| Arm | runs | success | tokens/run | tokens/success | tool calls/run | latency s/run | retrieved tok/run | retrieval ms | learning tokens L | break-even (verified successes) |
|---|---|---|---|---|---|---|---|---|---|---|
| A stateless baseline | 32 | 100% | 5,721 | 5,721 | 5.0 | 63 | 0 | 0.0 | 0 | reference |
| E ACTIVE compiled capability only | 32 | 100% | 5,591 | 5,591 | 5.0 | 63 | 0 | 0.0 | 375,326 | 2,907 |

### 5.3 Family `health` (family-specific learning ledger)

| Arm | runs | success | tokens/run | tokens/success | tool calls/run | latency s/run | retrieved tok/run | retrieval ms | learning tokens L | break-even (verified successes) |
|---|---|---|---|---|---|---|---|---|---|---|
| A stateless baseline | 32 | 72% | 6,392 | 8,893 | 5.1 | 65 | 0 | 0.0 | 0 | reference |
| E ACTIVE compiled capability only | 32 | 94% | 3,662 | 3,906 | 6.1 | 29 | 0 | 0.0 | 382,013 | 77 |

### 5.3 Family `pool` (family-specific learning ledger)

| Arm | runs | success | tokens/run | tokens/success | tool calls/run | latency s/run | retrieved tok/run | retrieval ms | learning tokens L | break-even (verified successes) |
|---|---|---|---|---|---|---|---|---|---|---|
| A stateless baseline | 32 | 19% | 5,355 | 28,562 | 4.2 | 58 | 0 | 0.0 | 0 | reference |
| E ACTIVE compiled capability only | 32 | 25% | 5,101 | 20,406 | 4.2 | 56 | 0 | 0.0 | 119,553 | 15 |

### 5.3 Family `ratelimit` (family-specific learning ledger)

| Arm | runs | success | tokens/run | tokens/success | tool calls/run | latency s/run | retrieved tok/run | retrieval ms | learning tokens L | break-even (verified successes) |
|---|---|---|---|---|---|---|---|---|---|---|
| A stateless baseline | 32 | 75% | 7,152 | 9,536 | 4.8 | 66 | 0 | 0.0 | 0 | reference |
| E ACTIVE compiled capability only | 32 | 78% | 6,013 | 7,697 | 6.9 | 62 | 0 | 0.0 | 484,922 | 264 |

### 5.3 Family `retry` (family-specific learning ledger)

| Arm | runs | success | tokens/run | tokens/success | tool calls/run | latency s/run | retrieved tok/run | retrieval ms | learning tokens L | break-even (verified successes) |
|---|---|---|---|---|---|---|---|---|---|---|
| A stateless baseline | 32 | 100% | 6,791 | 6,791 | 4.9 | 64 | 0 | 0.0 | 0 | reference |
| E ACTIVE compiled capability only | 32 | 100% | 2,553 | 2,553 | 5.0 | 16 | 0 | 0.0 | 452,376 | 107 |

### 5.3 Family `timeout` (family-specific learning ledger)

| Arm | runs | success | tokens/run | tokens/success | tool calls/run | latency s/run | retrieved tok/run | retrieval ms | learning tokens L | break-even (verified successes) |
|---|---|---|---|---|---|---|---|---|---|---|
| A stateless baseline | 32 | 59% | 6,523 | 10,987 | 4.4 | 65 | 0 | 0.0 | 0 | reference |
| E ACTIVE compiled capability only | 32 | 88% | 3,737 | 4,271 | 5.6 | 30 | 0 | 0.0 | 467,326 | 70 |

### 5.4 Sensitivity to maintenance (assumed re-validations) and to reuse volume

Maintenance is **not measured**. Each row assumes the arm's own validation is repeated R times over the asset's life (e.g. after drift). Break-even is in verified successes vs the stateless baseline; `tokens per verified success` is the all-in lifecycle cost (learning + maintenance + execution) per success after N future tasks.

| Arm | break-even, R=0 | R=1 | R=3 | all-in tokens/success at N=100 | N=1,000 | N=10,000 |
|---|---|---|---|---|---|---|
| E | 746 | 1,183 | 2,058 | 54,194 | 11,025 | 6,709 |

(The N columns assume R=1 and the measured success rate and tokens per task; the stateless baseline's all-in cost per success is its execution cost per success.)

## 6. Compiled capability: applicability, fallback and boundaries

| Family | tasks | eligible capability found | used | fell back to planning |
|---|---|---|---|---|
| cache | 32 | 0% | 0% | 0% |
| health | 32 | 100% | 100% | 22% |
| pool | 32 | 0% | 0% | 0% |
| queue | 16 | 0% | 0% | 0% |
| ratelimit | 32 | 100% | 100% | 53% |
| retry | 32 | 100% | 100% | 0% |
| timeout | 32 | 100% | 100% | 19% |

Applicability gate (deterministic, no model): tasks admitted per family and synthetic precondition violations admitted (must be 0).

| Capability | learned family | admitted/total by family | synthetic violations admitted |
|---|---|---|---|
| health.c48bc62908@1 | health | cache: 0/32, health: 32/32, pool: 0/32, queue: 0/16, ratelimit: 0/32, retry: 0/32, timeout: 0/32 | 0/4 |
| ratelimit.cdcb5ac563@1 | ratelimit | cache: 0/32, health: 0/32, pool: 0/32, queue: 0/16, ratelimit: 32/32, retry: 0/32, timeout: 0/32 | 0/4 |
| retry.3c00e1faf2@1 | retry | cache: 0/32, health: 0/32, pool: 0/32, queue: 0/16, ratelimit: 0/32, retry: 32/32, timeout: 0/32 | 0/4 |
| timeout.e2fb15fa79@1 | timeout | cache: 0/32, health: 0/32, pool: 0/32, queue: 0/16, ratelimit: 0/32, retry: 0/32, timeout: 32/32 | 0/4 |

## 6b. Asset usage, fallback and false application (gated mode)

Every run records the exact asset version used (`asset_ref`) or the reason general planning ran instead. *False application* = an asset applied to a task outside the family it declares.

| Arm | family | tasks | asset applied | fell back to planning | false application | top fallback reasons |
|---|---|---|---|---|---|---|
| E ACTIVE compiled capability only | cache | 32 | 0/32 | 32/32 | 0/32 | no eligible ACTIVE capability (catalog size 4) (x32) |
| E ACTIVE compiled capability only | health | 32 | 32/32 | 0/32 | 0/32 | - |
| E ACTIVE compiled capability only | pool | 32 | 0/32 | 32/32 | 0/32 | no eligible ACTIVE capability (catalog size 4) (x32) |
| E ACTIVE compiled capability only | queue | 16 | 0/16 | 16/16 | 0/16 | no eligible ACTIVE capability (catalog size 4) (x16) |
| E ACTIVE compiled capability only | ratelimit | 32 | 32/32 | 0/32 | 0/32 | - |
| E ACTIVE compiled capability only | retry | 32 | 32/32 | 0/32 | 0/32 | - |
| E ACTIVE compiled capability only | timeout | 32 | 32/32 | 0/32 | 0/32 | - |

Exact asset versions used (arm, version): E:health.c48bc62908@1 x32, E:ratelimit.cdcb5ac563@1 x32, E:retry.3c00e1faf2@1 x32, E:timeout.e2fb15fa79@1 x32

## 7. Failure and regression analysis

Non-verified runs by termination:

| Arm | non-verified runs | termination counts |
|---|---|---|
| A stateless baseline | 65 | {'FINAL': 53, 'ESCALATED': 12} |
| E ACTIVE compiled capability only | 51 | {'FINAL': 45, 'ESCALATED': 3, 'INVALID_ACTION': 3} |

Regressions against the baseline: tasks A solved (>= half of repetitions) that the arm did not.

| Arm | regressed tasks | improved tasks | task ids that regressed |
|---|---|---|---|
| E ACTIVE compiled capability only | 21 | 35 | hid-health-nomad_grace-03, hid-health-nomad_grace-12, hid-pool-hikari_shared-02, hid-pool-hikari_shared-08, hid-pool-hikari_shared-13, hid-pool-hikari_shared-15, hid-queue-amqp_channels-01, hid-queue-amqp_channels-07 |

## 8. Mechanical verdicts (restating the paired statistics, not interpreting them)

- Does E outperform the stateless baseline? Paired difference +7% [+0%, +13%] over 208 tasks; McNemar p=0.081; reading: **not distinguishable**.

## 9. Statistical assumptions and limitations

- Tasks inside a family come from one generator and are treated as exchangeable draws; results do not generalise beyond these families, this simulated environment and the model(s) tested.
- Repetitions are collapsed inside each task, so they sharpen the per-task rate but add no tasks; with a few dozen tasks the intervals are wide.
- McNemar binarises each task and discards the size of the difference; the bootstrap keeps it. They can disagree at small n.
- Holm adjusts within each table only; across the whole report many comparisons are made and isolated small p-values should not be read as findings.
- Token counts include retrieval in the prompt but no price list is applied; maintenance cost is an input, not a measurement.
- Memory and instruction texts were fixed before any evaluation and never tuned on evaluation data; a better-engineered memory could do better.
