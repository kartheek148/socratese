# real-environment comparison (v4, fs-env/1, gemini-2.5-flash)

**Gated mode.** Arms B-E read only ACTIVE governed assets (memory and capabilities were validated and promoted by the same policy); a task without an applicable ACTIVE asset runs under general planning with a recorded reason. F is the noise control: the same path with an empty registry.

Research question: with equivalent historical experience, does a compiled, validated, executable capability (E) outperform memory-based reuse (B episodic, C consolidated, D instructions) and the stateless baseline (A)? The design is [capability-vs-memory-design.md](../experiments/capability-vs-memory-design.md); the experiment is built to be able to falsify the hypothesis.

## 1. Configuration (reproducibility)

- Model: `vertex-ai:global` / `google/gemini-2.5-flash` (temperature 0.0); repetitions per task: 1; workers: 10. Repetitions are repeated draws from a non-deterministic model (the provider ignores seeds), not independent samples.
- Arms: A stateless baseline, B ACTIVE episodic memory only, C ACTIVE consolidated memory only, D ACTIVE procedural memory only, E ACTIVE compiled capability only, F noise control (empty registry), UB ungated episodic memory, UC ungated consolidated memory, UD ungated instruction reuse.
- Datasets: HIDDEN_TRANSFER: `connection-debug-sim` v4.0.0-private-x4 `48135904ba8a…`; VALIDATION: `connection-debug-sim` v4.0.0-private-x4 `6366001a9071…`
- Discovery experience: 144 eligible trajectories (DISCOVERY split only), families ['cache', 'health', 'pool', 'ratelimit', 'retry', 'timeout']; the same set feeds B, C, D and the compiler.
- ACTIVE memory assets: mem_consolidated_cache@1, mem_consolidated_retry@1, mem_episodic_cache@1, mem_episodic_retry@1, mem_procedural_cache@1, mem_procedural_retry@1, mem_procedural_timeout@1.
- Capabilities available to E (and rendered for D in legacy mode): cache.6812096e73@1 (catalog states ['ACTIVE']). 
- Memory preamble sha256 `c1196b1a6e4e92f9…`; up to 3 episodes; token estimator `chars/4`; verifier `sim-verifier/1`; runtime `baseline-runtime/0.1.0`; evaluator `evaluator/1`.
- Runs: 1296 (0 UNKNOWN, excluded as missing data); distinct tasks: 208.
- Note: environment fs-env/1

## 2. Success by arm

Cells are the mean of per-task success rates (each task weighted equally); the number of distinct tasks is shown next to the group.

| Group | tasks | A | B | C | D | E | F | UB | UC | UD |
|---|---|---|---|---|---|---|---|---|---|---|
| all tasks | 208 | 74% | 68% | 65% | 71% | 64% | 63% | 12% | 12% | 6% |

### By task family

| Family | tasks | A | B | C | D | E | F | UB | UC | UD |
|---|---|---|---|---|---|---|---|---|---|---|
| cache | 32 | 100% | 100% | 100% | 97% | 100% | 100% | n/a | n/a | n/a |
| health | 32 | 75% | 72% | 62% | 66% | 53% | 66% | n/a | n/a | n/a |
| pool | 32 | 38% | 25% | 25% | 31% | 31% | 25% | n/a | n/a | n/a |
| queue | 16 | 31% | 19% | 19% | 6% | 25% | 6% | 12% | 12% | 6% |
| ratelimit | 32 | 84% | 81% | 78% | 72% | 69% | 72% | n/a | n/a | n/a |
| retry | 32 | 100% | 97% | 100% | 100% | 100% | 97% | n/a | n/a | n/a |
| timeout | 32 | 69% | 59% | 50% | 94% | 53% | 50% | n/a | n/a | n/a |

### By transfer level

`intra_variant`: seen libraries, new numbers. `cross_variant`: a learned family with an unseen library/layout. `cross_family`: a family never seen in discovery.

| Level | tasks | A | B | C | D | E | F | UB | UC | UD |
|---|---|---|---|---|---|---|---|---|---|---|
| cross_family | 16 | 31% | 19% | 19% | 6% | 25% | 6% | 12% | 12% | 6% |
| cross_variant | 96 | 74% | 69% | 65% | 73% | 64% | 60% | n/a | n/a | n/a |
| intra_variant | 96 | 81% | 76% | 74% | 80% | 72% | 76% | n/a | n/a | n/a |

### By variant

| Variant | tasks | A | B | C | D | E | F | UB | UC | UD |
|---|---|---|---|---|---|---|---|---|---|---|
| cache/caffeine_size | 16 | 100% | 100% | 100% | 100% | 100% | 100% | n/a | n/a | n/a |
| cache/lru_entries | 8 | 100% | 100% | 100% | 100% | 100% | 100% | n/a | n/a | n/a |
| cache/redis_keys | 8 | 100% | 100% | 100% | 88% | 100% | 100% | n/a | n/a | n/a |
| health/compose_health | 8 | 100% | 100% | 88% | 88% | 100% | 88% | n/a | n/a | n/a |
| health/k8s_probe | 8 | 100% | 88% | 100% | 100% | 88% | 100% | n/a | n/a | n/a |
| health/nomad_grace | 16 | 50% | 50% | 31% | 38% | 12% | 38% | n/a | n/a | n/a |
| pool/hikari_shared | 16 | 38% | 31% | 25% | 44% | 31% | 19% | n/a | n/a | n/a |
| pool/psycopg_shared | 8 | 25% | 12% | 38% | 12% | 25% | 25% | n/a | n/a | n/a |
| pool/sqlalchemy_shared | 8 | 50% | 25% | 12% | 25% | 38% | 38% | n/a | n/a | n/a |
| queue/amqp_channels | 16 | 31% | 19% | 19% | 6% | 25% | 6% | 12% | 12% | 6% |
| ratelimit/envoy_local | 16 | 94% | 75% | 81% | 62% | 88% | 62% | n/a | n/a | n/a |
| ratelimit/leaky_gateway | 8 | 75% | 88% | 62% | 75% | 38% | 88% | n/a | n/a | n/a |
| ratelimit/token_bucket | 8 | 75% | 88% | 88% | 88% | 62% | 75% | n/a | n/a | n/a |
| retry/backoff_interval | 8 | 100% | 100% | 100% | 100% | 100% | 100% | n/a | n/a | n/a |
| retry/resilience4j_retry | 16 | 100% | 94% | 100% | 100% | 100% | 94% | n/a | n/a | n/a |
| retry/tenacity_wait | 8 | 100% | 100% | 100% | 100% | 100% | 100% | n/a | n/a | n/a |
| timeout/httpx_budget | 8 | 88% | 50% | 50% | 88% | 75% | 50% | n/a | n/a | n/a |
| timeout/okhttp_budget | 16 | 62% | 62% | 50% | 94% | 50% | 50% | n/a | n/a | n/a |
| timeout/requests_budget | 8 | 62% | 62% | 50% | 100% | 38% | 50% | n/a | n/a | n/a |

## 3. Paired statistical comparisons

Unit = distinct task; repetitions are averaged inside a task. Paired bootstrap over tasks (10,000 resamples, fixed seed); exact McNemar on tasks "solved" in >= 50% of repetitions; Holm correction within each table. Wilson intervals are not used for inference here.

### 3.1 Primary: compiled capability (E) against every alternative

| Comparison | tasks | rate X | rate Y | mean paired diff [95% bootstrap CI] | discordant X-only/Y-only | McNemar p | Holm-adj p | reading |
|---|---|---|---|---|---|---|---|---|
| E vs A | 208 | 64% | 74% | -10% [-16%, -3%] | 14/34 | 0.006 | 0.044 | A better (bootstrap and McNemar) |
| E vs B | 208 | 64% | 68% | -4% [-11%, +3%] | 22/30 | 0.332 | 1.000 | not distinguishable |
| E vs C | 208 | 64% | 65% | -1% [-8%, +6%] | 23/25 | 0.885 | 1.000 | not distinguishable |
| E vs D | 208 | 64% | 71% | -7% [-13%, +0%] | 20/34 | 0.076 | 0.531 | not distinguishable |
| E vs F | 208 | 64% | 63% | +1% [-6%, +8%] | 26/24 | 0.888 | 1.000 | not distinguishable |
| E vs UB | 16 | 25% | 12% | +12% [-12%, +38%] | 3/1 | 0.625 | 1.000 | not distinguishable |
| E vs UC | 16 | 25% | 12% | +12% [+0%, +31%] | 2/0 | 0.500 | 1.000 | not distinguishable |
| E vs UD | 16 | 25% | 6% | +19% [+0%, +38%] | 3/0 | 0.250 | 1.000 | not distinguishable |

E vs the best memory arm (**D**, chosen *post hoc* by overall rate, so this comparison favours memory):

| Comparison | tasks | rate X | rate Y | mean paired diff [95% bootstrap CI] | discordant X-only/Y-only | McNemar p | Holm-adj p | reading |
|---|---|---|---|---|---|---|---|---|
| E vs D | 208 | 64% | 71% | -7% [-13%, +0%] | 20/34 | 0.076 | 0.076 | not distinguishable |

### 3.2 Attribution ladder (where does any improvement come from?)

A->B/C: value of *information*. C->D: value of a procedure stated as *instructions*. D->E: value of *executing* the procedure instead of asking the model to follow it.

| Comparison | tasks | rate X | rate Y | mean paired diff [95% bootstrap CI] | discordant X-only/Y-only | McNemar p | Holm-adj p | reading |
|---|---|---|---|---|---|---|---|---|
| B vs A | 208 | 68% | 74% | -6% [-12%, +0%] | 13/25 | 0.073 | 0.292 | not distinguishable |
| C vs A | 208 | 65% | 74% | -9% [-14%, -3%] | 11/29 | 0.006 | 0.032 | A better (bootstrap and McNemar) |
| C vs B | 208 | 65% | 68% | -3% [-9%, +3%] | 19/25 | 0.451 | 0.451 | not distinguishable |
| D vs C | 208 | 71% | 65% | +6% [-0%, +12%] | 29/17 | 0.104 | 0.292 | not distinguishable |
| E vs D | 208 | 64% | 71% | -7% [-13%, +0%] | 20/34 | 0.076 | 0.292 | not distinguishable |

### 3.3 E vs alternatives, intra_variant tasks only

| Comparison | tasks | rate X | rate Y | mean paired diff [95% bootstrap CI] | discordant X-only/Y-only | McNemar p | Holm-adj p | reading |
|---|---|---|---|---|---|---|---|---|
| E vs A | 96 | 72% | 81% | -9% [-19%, +0%] | 7/16 | 0.093 | 0.745 | not distinguishable |
| E vs B | 96 | 72% | 76% | -4% [-15%, +6%] | 11/15 | 0.557 | 1.000 | not distinguishable |
| E vs C | 96 | 72% | 74% | -2% [-12%, +8%] | 12/14 | 0.845 | 1.000 | not distinguishable |
| E vs D | 96 | 72% | 80% | -8% [-19%, +1%] | 8/16 | 0.152 | 1.000 | not distinguishable |
| E vs F | 96 | 72% | 76% | -4% [-14%, +5%] | 8/12 | 0.503 | 1.000 | not distinguishable |
| E vs UB | 0 | 0% | 0% | +0% [+0%, +0%] | 0/0 | 1.000 | 1.000 | no data |
| E vs UC | 0 | 0% | 0% | +0% [+0%, +0%] | 0/0 | 1.000 | 1.000 | no data |
| E vs UD | 0 | 0% | 0% | +0% [+0%, +0%] | 0/0 | 1.000 | 1.000 | no data |

### 3.3 E vs alternatives, cross_variant tasks only

| Comparison | tasks | rate X | rate Y | mean paired diff [95% bootstrap CI] | discordant X-only/Y-only | McNemar p | Holm-adj p | reading |
|---|---|---|---|---|---|---|---|---|
| E vs A | 96 | 64% | 74% | -10% [-20%, -1%] | 7/17 | 0.064 | 0.511 | A ahead by bootstrap only (McNemar n.s.) |
| E vs B | 96 | 64% | 69% | -5% [-15%, +4%] | 9/14 | 0.405 | 1.000 | not distinguishable |
| E vs C | 96 | 64% | 65% | -1% [-10%, +8%] | 9/10 | 1.000 | 1.000 | not distinguishable |
| E vs D | 96 | 64% | 73% | -9% [-20%, +1%] | 9/18 | 0.122 | 0.855 | not distinguishable |
| E vs F | 96 | 64% | 60% | +3% [-7%, +14%] | 15/12 | 0.701 | 1.000 | not distinguishable |
| E vs UB | 0 | 0% | 0% | +0% [+0%, +0%] | 0/0 | 1.000 | 1.000 | no data |
| E vs UC | 0 | 0% | 0% | +0% [+0%, +0%] | 0/0 | 1.000 | 1.000 | no data |
| E vs UD | 0 | 0% | 0% | +0% [+0%, +0%] | 0/0 | 1.000 | 1.000 | no data |

### 3.3 E vs alternatives, cross_family tasks only

| Comparison | tasks | rate X | rate Y | mean paired diff [95% bootstrap CI] | discordant X-only/Y-only | McNemar p | Holm-adj p | reading |
|---|---|---|---|---|---|---|---|---|
| E vs A | 16 | 25% | 31% | -6% [-19%, +0%] | 0/1 | 1.000 | 1.000 | not distinguishable |
| E vs B | 16 | 25% | 19% | +6% [-12%, +25%] | 2/1 | 1.000 | 1.000 | not distinguishable |
| E vs C | 16 | 25% | 19% | +6% [-12%, +25%] | 2/1 | 1.000 | 1.000 | not distinguishable |
| E vs D | 16 | 25% | 6% | +19% [+0%, +38%] | 3/0 | 0.250 | 1.000 | not distinguishable |
| E vs F | 16 | 25% | 6% | +19% [+0%, +38%] | 3/0 | 0.250 | 1.000 | not distinguishable |
| E vs UB | 16 | 25% | 12% | +12% [-12%, +38%] | 3/1 | 0.625 | 1.000 | not distinguishable |
| E vs UC | 16 | 25% | 12% | +12% [+0%, +31%] | 2/0 | 0.500 | 1.000 | not distinguishable |
| E vs UD | 16 | 25% | 6% | +19% [+0%, +38%] | 3/0 | 0.250 | 1.000 | not distinguishable |

### 3.4 E vs alternatives, family `cache` only

| Comparison | tasks | rate X | rate Y | mean paired diff [95% bootstrap CI] | discordant X-only/Y-only | McNemar p | Holm-adj p | reading |
|---|---|---|---|---|---|---|---|---|
| E vs A | 32 | 100% | 100% | +0% [+0%, +0%] | 0/0 | 1.000 | 1.000 | not distinguishable |
| E vs B | 32 | 100% | 100% | +0% [+0%, +0%] | 0/0 | 1.000 | 1.000 | not distinguishable |
| E vs C | 32 | 100% | 100% | +0% [+0%, +0%] | 0/0 | 1.000 | 1.000 | not distinguishable |
| E vs D | 32 | 100% | 97% | +3% [+0%, +9%] | 1/0 | 1.000 | 1.000 | not distinguishable |
| E vs F | 32 | 100% | 100% | +0% [+0%, +0%] | 0/0 | 1.000 | 1.000 | not distinguishable |
| E vs UB | 0 | 0% | 0% | +0% [+0%, +0%] | 0/0 | 1.000 | 1.000 | no data |
| E vs UC | 0 | 0% | 0% | +0% [+0%, +0%] | 0/0 | 1.000 | 1.000 | no data |
| E vs UD | 0 | 0% | 0% | +0% [+0%, +0%] | 0/0 | 1.000 | 1.000 | no data |

### 3.4 E vs alternatives, family `health` only

| Comparison | tasks | rate X | rate Y | mean paired diff [95% bootstrap CI] | discordant X-only/Y-only | McNemar p | Holm-adj p | reading |
|---|---|---|---|---|---|---|---|---|
| E vs A | 32 | 53% | 75% | -22% [-38%, -6%] | 1/8 | 0.039 | 0.312 | A ahead by bootstrap only (McNemar n.s.) |
| E vs B | 32 | 53% | 72% | -19% [-34%, -3%] | 1/7 | 0.070 | 0.492 | B ahead by bootstrap only (McNemar n.s.) |
| E vs C | 32 | 53% | 62% | -9% [-25%, +6%] | 2/5 | 0.453 | 1.000 | not distinguishable |
| E vs D | 32 | 53% | 66% | -12% [-28%, +3%] | 2/6 | 0.289 | 1.000 | not distinguishable |
| E vs F | 32 | 53% | 66% | -12% [-28%, +3%] | 2/6 | 0.289 | 1.000 | not distinguishable |
| E vs UB | 0 | 0% | 0% | +0% [+0%, +0%] | 0/0 | 1.000 | 1.000 | no data |
| E vs UC | 0 | 0% | 0% | +0% [+0%, +0%] | 0/0 | 1.000 | 1.000 | no data |
| E vs UD | 0 | 0% | 0% | +0% [+0%, +0%] | 0/0 | 1.000 | 1.000 | no data |

### 3.4 E vs alternatives, family `pool` only

| Comparison | tasks | rate X | rate Y | mean paired diff [95% bootstrap CI] | discordant X-only/Y-only | McNemar p | Holm-adj p | reading |
|---|---|---|---|---|---|---|---|---|
| E vs A | 32 | 31% | 38% | -6% [-28%, +16%] | 6/8 | 0.791 | 1.000 | not distinguishable |
| E vs B | 32 | 31% | 25% | +6% [-19%, +31%] | 9/7 | 0.804 | 1.000 | not distinguishable |
| E vs C | 32 | 31% | 25% | +6% [-16%, +28%] | 8/6 | 0.791 | 1.000 | not distinguishable |
| E vs D | 32 | 31% | 31% | +0% [-22%, +22%] | 7/7 | 1.000 | 1.000 | not distinguishable |
| E vs F | 32 | 31% | 25% | +6% [-16%, +28%] | 8/6 | 0.791 | 1.000 | not distinguishable |
| E vs UB | 0 | 0% | 0% | +0% [+0%, +0%] | 0/0 | 1.000 | 1.000 | no data |
| E vs UC | 0 | 0% | 0% | +0% [+0%, +0%] | 0/0 | 1.000 | 1.000 | no data |
| E vs UD | 0 | 0% | 0% | +0% [+0%, +0%] | 0/0 | 1.000 | 1.000 | no data |

### 3.4 E vs alternatives, family `queue` only

| Comparison | tasks | rate X | rate Y | mean paired diff [95% bootstrap CI] | discordant X-only/Y-only | McNemar p | Holm-adj p | reading |
|---|---|---|---|---|---|---|---|---|
| E vs A | 16 | 25% | 31% | -6% [-19%, +0%] | 0/1 | 1.000 | 1.000 | not distinguishable |
| E vs B | 16 | 25% | 19% | +6% [-12%, +25%] | 2/1 | 1.000 | 1.000 | not distinguishable |
| E vs C | 16 | 25% | 19% | +6% [-12%, +25%] | 2/1 | 1.000 | 1.000 | not distinguishable |
| E vs D | 16 | 25% | 6% | +19% [+0%, +38%] | 3/0 | 0.250 | 1.000 | not distinguishable |
| E vs F | 16 | 25% | 6% | +19% [+0%, +38%] | 3/0 | 0.250 | 1.000 | not distinguishable |
| E vs UB | 16 | 25% | 12% | +12% [-12%, +38%] | 3/1 | 0.625 | 1.000 | not distinguishable |
| E vs UC | 16 | 25% | 12% | +12% [+0%, +31%] | 2/0 | 0.500 | 1.000 | not distinguishable |
| E vs UD | 16 | 25% | 6% | +19% [+0%, +38%] | 3/0 | 0.250 | 1.000 | not distinguishable |

### 3.4 E vs alternatives, family `ratelimit` only

| Comparison | tasks | rate X | rate Y | mean paired diff [95% bootstrap CI] | discordant X-only/Y-only | McNemar p | Holm-adj p | reading |
|---|---|---|---|---|---|---|---|---|
| E vs A | 32 | 69% | 84% | -16% [-38%, +6%] | 4/9 | 0.267 | 1.000 | not distinguishable |
| E vs B | 32 | 69% | 81% | -12% [-34%, +9%] | 4/8 | 0.388 | 1.000 | not distinguishable |
| E vs C | 32 | 69% | 78% | -9% [-28%, +9%] | 4/7 | 0.549 | 1.000 | not distinguishable |
| E vs D | 32 | 69% | 72% | -3% [-22%, +19%] | 5/6 | 1.000 | 1.000 | not distinguishable |
| E vs F | 32 | 69% | 72% | -3% [-22%, +19%] | 5/6 | 1.000 | 1.000 | not distinguishable |
| E vs UB | 0 | 0% | 0% | +0% [+0%, +0%] | 0/0 | 1.000 | 1.000 | no data |
| E vs UC | 0 | 0% | 0% | +0% [+0%, +0%] | 0/0 | 1.000 | 1.000 | no data |
| E vs UD | 0 | 0% | 0% | +0% [+0%, +0%] | 0/0 | 1.000 | 1.000 | no data |

### 3.4 E vs alternatives, family `retry` only

| Comparison | tasks | rate X | rate Y | mean paired diff [95% bootstrap CI] | discordant X-only/Y-only | McNemar p | Holm-adj p | reading |
|---|---|---|---|---|---|---|---|---|
| E vs A | 32 | 100% | 100% | +0% [+0%, +0%] | 0/0 | 1.000 | 1.000 | not distinguishable |
| E vs B | 32 | 100% | 97% | +3% [+0%, +9%] | 1/0 | 1.000 | 1.000 | not distinguishable |
| E vs C | 32 | 100% | 100% | +0% [+0%, +0%] | 0/0 | 1.000 | 1.000 | not distinguishable |
| E vs D | 32 | 100% | 100% | +0% [+0%, +0%] | 0/0 | 1.000 | 1.000 | not distinguishable |
| E vs F | 32 | 100% | 97% | +3% [+0%, +9%] | 1/0 | 1.000 | 1.000 | not distinguishable |
| E vs UB | 0 | 0% | 0% | +0% [+0%, +0%] | 0/0 | 1.000 | 1.000 | no data |
| E vs UC | 0 | 0% | 0% | +0% [+0%, +0%] | 0/0 | 1.000 | 1.000 | no data |
| E vs UD | 0 | 0% | 0% | +0% [+0%, +0%] | 0/0 | 1.000 | 1.000 | no data |

### 3.4 E vs alternatives, family `timeout` only

| Comparison | tasks | rate X | rate Y | mean paired diff [95% bootstrap CI] | discordant X-only/Y-only | McNemar p | Holm-adj p | reading |
|---|---|---|---|---|---|---|---|---|
| E vs A | 32 | 53% | 69% | -16% [-34%, +3%] | 3/8 | 0.227 | 1.000 | not distinguishable |
| E vs B | 32 | 53% | 59% | -6% [-28%, +16%] | 5/7 | 0.774 | 1.000 | not distinguishable |
| E vs C | 32 | 53% | 50% | +3% [-19%, +25%] | 7/6 | 1.000 | 1.000 | not distinguishable |
| E vs D | 32 | 53% | 94% | -41% [-62%, -19%] | 2/15 | 0.002 | 0.019 | D better (bootstrap and McNemar) |
| E vs F | 32 | 53% | 50% | +3% [-19%, +25%] | 7/6 | 1.000 | 1.000 | not distinguishable |
| E vs UB | 0 | 0% | 0% | +0% [+0%, +0%] | 0/0 | 1.000 | 1.000 | no data |
| E vs UC | 0 | 0% | 0% | +0% [+0%, +0%] | 0/0 | 1.000 | 1.000 | no data |
| E vs UD | 0 | 0% | 0% | +0% [+0%, +0%] | 0/0 | 1.000 | 1.000 | no data |

## 4. Execution efficiency and equal-budget success

Tokens include the retrieved memory, which sits inside every prompt of the run. Ungated arms (U*) ran only on families ['queue']; their rows are not comparable with all-family averages (see section 7b).

| Arm | context tokens (est., first call) | retrieved tokens | tokens/run | tokens/verified success |
|---|---|---|---|---|
| A stateless baseline | 307 | 0 | 6,545 | 8,840 |
| B ACTIVE episodic memory only | 366 | 60 | 6,901 | 10,108 |
| C ACTIVE consolidated memory only | 347 | 41 | 6,551 | 10,019 |
| D ACTIVE procedural memory only | 444 | 137 | 7,261 | 10,204 |
| E ACTIVE compiled capability only | n/a (runtime arm) | 0 | 5,741 | 8,911 |
| F noise control (empty registry) | 307 | 0 | 6,329 | 9,972 |
| UB ungated episodic memory | 522 | 198 | 9,173 | 73,387 |
| UC ungated consolidated memory | 1,142 | 818 | 14,249 | 113,994 |
| UD ungated instruction reuse | 1,689 | 1,365 | 15,064 | 241,019 |

Success rate when a run only counts if it verified within a token cap (equal resource budget):

| Arm | <= 3,000 | <= 6,000 | <= 12,000 | <= 24,000 | <= 60,000 |
|---|---|---|---|---|---|
| A stateless baseline | 0% | 30% | 71% | 74% | 74% |
| B ACTIVE episodic memory only | 0% | 15% | 67% | 68% | 68% |
| C ACTIVE consolidated memory only | 0% | 21% | 64% | 65% | 65% |
| D ACTIVE procedural memory only | 0% | 11% | 71% | 71% | 71% |
| E ACTIVE compiled capability only | 14% | 29% | 64% | 64% | 64% |
| F noise control (empty registry) | 0% | 30% | 62% | 63% | 63% |
| UB ungated episodic memory | 0% | 0% | 6% | 12% | 12% |
| UC ungated consolidated memory | 0% | 0% | 0% | 12% | 12% |
| UD ungated instruction reuse | 0% | 0% | 0% | 6% | 6% |

## 5. Lifecycle cost and break-even

`lifecycle_cost(N) = L + N * e + M`; break-even is the number of future *verified successes* after which the learning cost is recovered relative to the stateless baseline (`N* = L / (c_A - c_X)`, `c` = tokens per verified success, failures' cost included). Maintenance M = 0 tokens (**not measured**, which flatters every learning arm).

Learning ledger: discovery 942,595 tokens over 144 runs (677 tool calls); analysis 0; consolidation 0 (0 ms); compilation 0 (487 ms); validation 7,670,678.
- analysis, memory construction and compilation are deterministic (0 model tokens); only wall time is charged
- discovery cost is the model tokens of the discovery runs that every learning arm reuses
- validation tokens are summed over every stored evaluation of the arm's asset type, rejected assets included; the shared baseline was run once per session but each asset is charged the control tokens its own evaluation consumed

### 5.1 As built (each arm pays the recorded validation of its own asset type, rejected assets included)

| Arm | runs | success | tokens/run | tokens/success | tool calls/run | latency s/run | retrieved tok/run | retrieval ms | learning tokens L | break-even (verified successes) |
|---|---|---|---|---|---|---|---|---|---|---|
| A stateless baseline | 208 | 74% | 6,545 | 8,840 | 4.7 | 65 | 0 | 0.0 | 0 | reference |
| B ACTIVE episodic memory only | 208 | 68% | 6,901 | 10,108 | 4.7 | 65 | 60 | 11.6 | 3,180,812 | never (execution is not cheaper per success: never recovered) |
| C ACTIVE consolidated memory only | 208 | 65% | 6,551 | 10,019 | 4.7 | 65 | 41 | 12.0 | 2,823,310 | never (execution is not cheaper per success: never recovered) |
| D ACTIVE procedural memory only | 208 | 71% | 7,261 | 10,204 | 4.8 | 64 | 137 | 11.6 | 3,155,420 | never (execution is not cheaper per success: never recovered) |
| E ACTIVE compiled capability only | 208 | 64% | 5,741 | 8,911 | 4.7 | 57 | 0 | 0.0 | 2,281,516 | never (execution is not cheaper per success: never recovered) |
| F noise control (empty registry) | 208 | 63% | 6,329 | 9,972 | 4.7 | 65 | 0 | 0.0 | 0 | never (reference) |
| UB ungated episodic memory | 16 | 12% | 9,173 | 73,387 | 4.4 | 70 | 198 | 9.9 | 942,595 | never (execution is not cheaper per success: never recovered) |
| UC ungated consolidated memory | 16 | 12% | 14,249 | 113,994 | 5.0 | 76 | 818 | 0.0 | 942,595 | never (execution is not cheaper per success: never recovered) |
| UD ungated instruction reuse | 16 | 6% | 15,064 | 241,019 | 5.0 | 67 | 1,365 | 0.0 | 942,595 | never (execution is not cheaper per success: never recovered) |

### 5.2 Equal governance: every learning arm pays the same mean validation cost

| Arm | runs | success | tokens/run | tokens/success | tool calls/run | latency s/run | retrieved tok/run | retrieval ms | learning tokens L | break-even (verified successes) |
|---|---|---|---|---|---|---|---|---|---|---|
| A stateless baseline | 208 | 74% | 6,545 | 8,840 | 4.7 | 65 | 0 | 0.0 | 0 | reference |
| B ACTIVE episodic memory only | 208 | 68% | 6,901 | 10,108 | 4.7 | 65 | 60 | 11.6 | 2,860,265 | never (execution is not cheaper per success: never recovered) |
| C ACTIVE consolidated memory only | 208 | 65% | 6,551 | 10,019 | 4.7 | 65 | 41 | 12.0 | 2,860,265 | never (execution is not cheaper per success: never recovered) |
| D ACTIVE procedural memory only | 208 | 71% | 7,261 | 10,204 | 4.8 | 64 | 137 | 11.6 | 2,860,265 | never (execution is not cheaper per success: never recovered) |
| E ACTIVE compiled capability only | 208 | 64% | 5,741 | 8,911 | 4.7 | 57 | 0 | 0.0 | 2,860,265 | never (execution is not cheaper per success: never recovered) |
| F noise control (empty registry) | 208 | 63% | 6,329 | 9,972 | 4.7 | 65 | 0 | 0.0 | 0 | never (reference) |

### 5.3 Family `cache` (family-specific learning ledger)

| Arm | runs | success | tokens/run | tokens/success | tool calls/run | latency s/run | retrieved tok/run | retrieval ms | learning tokens L | break-even (verified successes) |
|---|---|---|---|---|---|---|---|---|---|---|
| A stateless baseline | 32 | 100% | 5,613 | 5,613 | 5.0 | 62 | 0 | 0.0 | 0 | reference |
| B ACTIVE episodic memory only | 32 | 100% | 6,918 | 6,918 | 5.0 | 61 | 194 | 15.1 | 521,900 | never (execution is not cheaper per success: never recovered) |
| C ACTIVE consolidated memory only | 32 | 100% | 6,108 | 6,108 | 5.0 | 62 | 132 | 20.6 | 504,721 | never (execution is not cheaper per success: never recovered) |
| D ACTIVE procedural memory only | 32 | 97% | 7,960 | 8,217 | 5.0 | 64 | 284 | 16.2 | 596,151 | never (execution is not cheaper per success: never recovered) |
| E ACTIVE compiled capability only | 32 | 100% | 2,143 | 2,143 | 5.2 | 16 | 0 | 0.0 | 375,326 | 108 |
| F noise control (empty registry) | 32 | 100% | 5,586 | 5,586 | 5.0 | 62 | 0 | 0.0 | 0 | never (reference) |

### 5.3 Family `health` (family-specific learning ledger)

| Arm | runs | success | tokens/run | tokens/success | tool calls/run | latency s/run | retrieved tok/run | retrieval ms | learning tokens L | break-even (verified successes) |
|---|---|---|---|---|---|---|---|---|---|---|
| A stateless baseline | 32 | 75% | 6,581 | 8,774 | 5.1 | 69 | 0 | 0.0 | 0 | reference |
| B ACTIVE episodic memory only | 32 | 72% | 6,039 | 8,402 | 5.0 | 67 | 0 | 14.5 | 537,317 | 1,443 |
| C ACTIVE consolidated memory only | 32 | 62% | 6,198 | 9,917 | 5.0 | 66 | 0 | 10.3 | 509,291 | never (execution is not cheaper per success: never recovered) |
| D ACTIVE procedural memory only | 32 | 66% | 6,042 | 9,208 | 5.0 | 65 | 0 | 12.9 | 520,378 | never (execution is not cheaper per success: never recovered) |
| E ACTIVE compiled capability only | 32 | 53% | 6,223 | 11,714 | 5.0 | 67 | 0 | 0.0 | 382,013 | never (execution is not cheaper per success: never recovered) |
| F noise control (empty registry) | 32 | 66% | 5,854 | 8,920 | 4.9 | 67 | 0 | 0.2 | 0 | never (reference) |

### 5.3 Family `pool` (family-specific learning ledger)

| Arm | runs | success | tokens/run | tokens/success | tool calls/run | latency s/run | retrieved tok/run | retrieval ms | learning tokens L | break-even (verified successes) |
|---|---|---|---|---|---|---|---|---|---|---|
| A stateless baseline | 32 | 38% | 5,313 | 14,168 | 4.4 | 58 | 0 | 0.0 | 0 | reference |
| B ACTIVE episodic memory only | 32 | 25% | 5,264 | 21,058 | 4.2 | 58 | 0 | 10.1 | 119,553 | never (execution is not cheaper per success: never recovered) |
| C ACTIVE consolidated memory only | 32 | 25% | 5,257 | 21,029 | 4.3 | 58 | 0 | 8.0 | 119,553 | never (execution is not cheaper per success: never recovered) |
| D ACTIVE procedural memory only | 32 | 31% | 5,169 | 16,541 | 4.3 | 58 | 0 | 8.2 | 119,553 | never (execution is not cheaper per success: never recovered) |
| E ACTIVE compiled capability only | 32 | 31% | 5,494 | 17,580 | 4.3 | 59 | 0 | 0.0 | 119,553 | never (execution is not cheaper per success: never recovered) |
| F noise control (empty registry) | 32 | 25% | 5,263 | 21,051 | 4.2 | 59 | 0 | 0.0 | 0 | never (reference) |

### 5.3 Family `ratelimit` (family-specific learning ledger)

| Arm | runs | success | tokens/run | tokens/success | tool calls/run | latency s/run | retrieved tok/run | retrieval ms | learning tokens L | break-even (verified successes) |
|---|---|---|---|---|---|---|---|---|---|---|
| A stateless baseline | 32 | 84% | 7,645 | 9,060 | 4.8 | 69 | 0 | 0.0 | 0 | reference |
| B ACTIVE episodic memory only | 32 | 81% | 7,626 | 9,386 | 4.9 | 68 | 0 | 10.5 | 721,260 | never (execution is not cheaper per success: never recovered) |
| C ACTIVE consolidated memory only | 32 | 78% | 8,128 | 10,403 | 4.9 | 73 | 0 | 11.3 | 738,789 | never (execution is not cheaper per success: never recovered) |
| D ACTIVE procedural memory only | 32 | 72% | 7,528 | 10,474 | 4.8 | 70 | 0 | 11.4 | 704,020 | never (execution is not cheaper per success: never recovered) |
| E ACTIVE compiled capability only | 32 | 69% | 7,079 | 10,297 | 4.8 | 66 | 0 | 0.0 | 484,922 | never (execution is not cheaper per success: never recovered) |
| F noise control (empty registry) | 32 | 72% | 7,805 | 10,859 | 4.8 | 70 | 0 | 0.0 | 0 | never (reference) |

### 5.3 Family `retry` (family-specific learning ledger)

| Arm | runs | success | tokens/run | tokens/success | tool calls/run | latency s/run | retrieved tok/run | retrieval ms | learning tokens L | break-even (verified successes) |
|---|---|---|---|---|---|---|---|---|---|---|
| A stateless baseline | 32 | 100% | 7,064 | 7,064 | 5.0 | 65 | 0 | 0.0 | 0 | reference |
| B ACTIVE episodic memory only | 32 | 97% | 8,273 | 8,540 | 5.0 | 65 | 194 | 10.2 | 622,334 | never (execution is not cheaper per success: never recovered) |
| C ACTIVE consolidated memory only | 32 | 100% | 6,723 | 6,723 | 5.0 | 63 | 132 | 9.6 | 577,187 | 1,697 |
| D ACTIVE procedural memory only | 32 | 100% | 7,343 | 7,343 | 5.0 | 61 | 284 | 9.6 | 609,638 | never (execution is not cheaper per success: never recovered) |
| E ACTIVE compiled capability only | 32 | 100% | 6,640 | 6,640 | 4.9 | 65 | 0 | 0.0 | 452,376 | 1,067 |
| F noise control (empty registry) | 32 | 97% | 6,397 | 6,603 | 4.9 | 63 | 0 | 0.0 | 0 | never (reference) |

### 5.3 Family `timeout` (family-specific learning ledger)

| Arm | runs | success | tokens/run | tokens/success | tool calls/run | latency s/run | retrieved tok/run | retrieval ms | learning tokens L | break-even (verified successes) |
|---|---|---|---|---|---|---|---|---|---|---|
| A stateless baseline | 32 | 69% | 6,686 | 9,725 | 4.3 | 67 | 0 | 0.0 | 0 | reference |
| B ACTIVE episodic memory only | 32 | 59% | 6,768 | 11,399 | 4.3 | 67 | 0 | 9.8 | 658,448 | never (execution is not cheaper per success: never recovered) |
| C ACTIVE consolidated memory only | 32 | 50% | 6,479 | 12,959 | 4.2 | 65 | 0 | 11.6 | 373,769 | never (execution is not cheaper per success: never recovered) |
| D ACTIVE procedural memory only | 32 | 94% | 9,260 | 9,878 | 5.0 | 64 | 322 | 11.4 | 605,680 | never (execution is not cheaper per success: never recovered) |
| E ACTIVE compiled capability only | 32 | 53% | 6,599 | 12,422 | 4.2 | 67 | 0 | 0.0 | 467,326 | never (execution is not cheaper per success: never recovered) |
| F noise control (empty registry) | 32 | 50% | 6,605 | 13,210 | 4.3 | 66 | 0 | 0.0 | 0 | never (reference) |

### 5.4 Sensitivity to maintenance (assumed re-validations) and to reuse volume

Maintenance is **not measured**. Each row assumes the arm's own validation is repeated R times over the asset's life (e.g. after drift). Break-even is in verified successes vs the stateless baseline; `tokens per verified success` is the all-in lifecycle cost (learning + maintenance + execution) per success after N future tasks.

| Arm | break-even, R=0 | R=1 | R=3 | all-in tokens/success at N=100 | N=1,000 | N=10,000 |
|---|---|---|---|---|---|---|
| B | never | never | never | 89,485 | 18,046 | 10,902 |
| C | never | never | never | 81,963 | 17,214 | 10,739 |
| D | never | never | never | 85,650 | 17,749 | 10,959 |
| E | never | never | never | 65,109 | 14,531 | 9,473 |

(The N columns assume R=1 and the measured success rate and tokens per task; the stateless baseline's all-in cost per success is its execution cost per success.)

## 6. Compiled capability: applicability, fallback and boundaries

| Family | tasks | eligible capability found | used | fell back to planning |
|---|---|---|---|---|
| cache | 32 | 100% | 100% | 3% |
| health | 32 | 0% | 0% | 0% |
| pool | 32 | 0% | 0% | 0% |
| queue | 16 | 0% | 0% | 0% |
| ratelimit | 32 | 0% | 0% | 0% |
| retry | 32 | 0% | 0% | 0% |
| timeout | 32 | 0% | 0% | 0% |

Applicability gate (deterministic, no model): tasks admitted per family and synthetic precondition violations admitted (must be 0).

| Capability | learned family | admitted/total by family | synthetic violations admitted |
|---|---|---|---|
| cache.6812096e73@1 | cache | cache: 32/32, health: 0/32, pool: 0/32, queue: 0/16, ratelimit: 0/32, retry: 0/32, timeout: 0/32 | 0/4 |

## 6b. Asset usage, fallback and false application (gated mode)

Every run records the exact asset version used (`asset_ref`) or the reason general planning ran instead. *False application* = an asset applied to a task outside the family it declares.

| Arm | family | tasks | asset applied | fell back to planning | false application | top fallback reasons |
|---|---|---|---|---|---|---|
| B ACTIVE episodic memory only | cache | 32 | 32/32 | 0/32 | 0/32 | - |
| B ACTIVE episodic memory only | health | 32 | 0/32 | 32/32 | 0/32 | no applicable ACTIVE EPISODIC memory: mem_episodic_cache@1: task_famil (x32) |
| B ACTIVE episodic memory only | pool | 32 | 0/32 | 32/32 | 0/32 | no applicable ACTIVE EPISODIC memory: mem_episodic_cache@1: task_famil (x32) |
| B ACTIVE episodic memory only | queue | 16 | 0/16 | 16/16 | 0/16 | no applicable ACTIVE EPISODIC memory: mem_episodic_cache@1: task_famil (x16) |
| B ACTIVE episodic memory only | ratelimit | 32 | 0/32 | 32/32 | 0/32 | no applicable ACTIVE EPISODIC memory: mem_episodic_cache@1: task_famil (x32) |
| B ACTIVE episodic memory only | retry | 32 | 32/32 | 0/32 | 0/32 | - |
| B ACTIVE episodic memory only | timeout | 32 | 0/32 | 32/32 | 0/32 | no applicable ACTIVE EPISODIC memory: mem_episodic_cache@1: task_famil (x32) |
| C ACTIVE consolidated memory only | cache | 32 | 32/32 | 0/32 | 0/32 | - |
| C ACTIVE consolidated memory only | health | 32 | 0/32 | 32/32 | 0/32 | no applicable ACTIVE CONSOLIDATED memory: mem_consolidated_cache@1: ta (x32) |
| C ACTIVE consolidated memory only | pool | 32 | 0/32 | 32/32 | 0/32 | no applicable ACTIVE CONSOLIDATED memory: mem_consolidated_cache@1: ta (x32) |
| C ACTIVE consolidated memory only | queue | 16 | 0/16 | 16/16 | 0/16 | no applicable ACTIVE CONSOLIDATED memory: mem_consolidated_cache@1: ta (x16) |
| C ACTIVE consolidated memory only | ratelimit | 32 | 0/32 | 32/32 | 0/32 | no applicable ACTIVE CONSOLIDATED memory: mem_consolidated_cache@1: ta (x32) |
| C ACTIVE consolidated memory only | retry | 32 | 32/32 | 0/32 | 0/32 | - |
| C ACTIVE consolidated memory only | timeout | 32 | 0/32 | 32/32 | 0/32 | no applicable ACTIVE CONSOLIDATED memory: mem_consolidated_cache@1: ta (x32) |
| D ACTIVE procedural memory only | cache | 32 | 32/32 | 0/32 | 0/32 | - |
| D ACTIVE procedural memory only | health | 32 | 0/32 | 32/32 | 0/32 | no applicable ACTIVE PROCEDURAL memory: mem_procedural_cache@1: task_f (x32) |
| D ACTIVE procedural memory only | pool | 32 | 0/32 | 32/32 | 0/32 | no applicable ACTIVE PROCEDURAL memory: mem_procedural_cache@1: task_f (x32) |
| D ACTIVE procedural memory only | queue | 16 | 0/16 | 16/16 | 0/16 | no applicable ACTIVE PROCEDURAL memory: mem_procedural_cache@1: task_f (x16) |
| D ACTIVE procedural memory only | ratelimit | 32 | 0/32 | 32/32 | 0/32 | no applicable ACTIVE PROCEDURAL memory: mem_procedural_cache@1: task_f (x32) |
| D ACTIVE procedural memory only | retry | 32 | 32/32 | 0/32 | 0/32 | - |
| D ACTIVE procedural memory only | timeout | 32 | 32/32 | 0/32 | 0/32 | - |
| E ACTIVE compiled capability only | cache | 32 | 32/32 | 0/32 | 0/32 | - |
| E ACTIVE compiled capability only | health | 32 | 0/32 | 32/32 | 0/32 | no eligible ACTIVE capability (catalog size 1) (x32) |
| E ACTIVE compiled capability only | pool | 32 | 0/32 | 32/32 | 0/32 | no eligible ACTIVE capability (catalog size 1) (x32) |
| E ACTIVE compiled capability only | queue | 16 | 0/16 | 16/16 | 0/16 | no eligible ACTIVE capability (catalog size 1) (x16) |
| E ACTIVE compiled capability only | ratelimit | 32 | 0/32 | 32/32 | 0/32 | no eligible ACTIVE capability (catalog size 1) (x32) |
| E ACTIVE compiled capability only | retry | 32 | 0/32 | 32/32 | 0/32 | no eligible ACTIVE capability (catalog size 1) (x32) |
| E ACTIVE compiled capability only | timeout | 32 | 0/32 | 32/32 | 0/32 | no eligible ACTIVE capability (catalog size 1) (x32) |
| F noise control (empty registry) | cache | 32 | 0/32 | 32/32 | 0/32 | no ACTIVE EPISODIC memory for this tenant (x32) |
| F noise control (empty registry) | health | 32 | 0/32 | 32/32 | 0/32 | no ACTIVE EPISODIC memory for this tenant (x32) |
| F noise control (empty registry) | pool | 32 | 0/32 | 32/32 | 0/32 | no ACTIVE EPISODIC memory for this tenant (x32) |
| F noise control (empty registry) | queue | 16 | 0/16 | 16/16 | 0/16 | no ACTIVE EPISODIC memory for this tenant (x16) |
| F noise control (empty registry) | ratelimit | 32 | 0/32 | 32/32 | 0/32 | no ACTIVE EPISODIC memory for this tenant (x32) |
| F noise control (empty registry) | retry | 32 | 0/32 | 32/32 | 0/32 | no ACTIVE EPISODIC memory for this tenant (x32) |
| F noise control (empty registry) | timeout | 32 | 0/32 | 32/32 | 0/32 | no ACTIVE EPISODIC memory for this tenant (x32) |

Exact asset versions used (arm, version): B:mem_episodic_cache@1 x32, B:mem_episodic_retry@1 x32, C:mem_consolidated_cache@1 x32, C:mem_consolidated_retry@1 x32, D:mem_procedural_cache@1 x32, D:mem_procedural_retry@1 x32, D:mem_procedural_timeout@1 x32, E:cache.6812096e73@1 x32

## 7b. Negative transfer: what gating prevents

On families `['queue']` (never seen in discovery) the ungated memory arms (UB/UC/UD: always inject, nearest experience when the family is unknown) were run beside the gated ones. Paired on identical tasks:

Family `queue`:

| Comparison | tasks | rate X | rate Y | mean paired diff [95% bootstrap CI] | discordant X-only/Y-only | McNemar p | Holm-adj p | reading |
|---|---|---|---|---|---|---|---|---|
| A vs UB | 16 | 31% | 12% | +19% [-6%, +44%] | 4/1 | 0.375 | 1.000 | not distinguishable |
| A vs UC | 16 | 31% | 12% | +19% [+0%, +38%] | 3/0 | 0.250 | 1.000 | not distinguishable |
| A vs UD | 16 | 31% | 6% | +25% [+6%, +50%] | 4/0 | 0.125 | 0.750 | A ahead by bootstrap only (McNemar n.s.) |
| B vs UB | 16 | 19% | 12% | +6% [-19%, +31%] | 3/2 | 1.000 | 1.000 | not distinguishable |
| C vs UC | 16 | 19% | 12% | +6% [-12%, +25%] | 2/1 | 1.000 | 1.000 | not distinguishable |
| D vs UD | 16 | 6% | 6% | +0% [+0%, +0%] | 0/0 | 1.000 | 1.000 | not distinguishable |

- UB: -19% vs the stateless baseline (12% vs 31%); gating removes this effect by construction (no asset applies, so the run equals planning).
- UC: -19% vs the stateless baseline (12% vs 31%); gating removes this effect by construction (no asset applies, so the run equals planning).
- UD: -25% vs the stateless baseline (6% vs 31%); gating removes this effect by construction (no asset applies, so the run equals planning).

## 7. Failure and regression analysis

Non-verified runs by termination:

| Arm | non-verified runs | termination counts |
|---|---|---|
| A stateless baseline | 54 | {'FINAL': 45, 'ESCALATED': 9} |
| B ACTIVE episodic memory only | 66 | {'FINAL': 58, 'ESCALATED': 8} |
| C ACTIVE consolidated memory only | 72 | {'FINAL': 56, 'ESCALATED': 13, 'INVALID_ACTION': 3} |
| D ACTIVE procedural memory only | 60 | {'FINAL': 44, 'ESCALATED': 14, 'INVALID_ACTION': 1, 'MAX_TOKENS': 1} |
| E ACTIVE compiled capability only | 74 | {'FINAL': 59, 'ESCALATED': 13, 'INVALID_ACTION': 2} |
| F noise control (empty registry) | 76 | {'FINAL': 65, 'ESCALATED': 10, 'INVALID_ACTION': 1} |
| UB ungated episodic memory | 14 | {'FINAL': 14} |
| UC ungated consolidated memory | 14 | {'FINAL': 14} |
| UD ungated instruction reuse | 15 | {'FINAL': 15} |

Regressions against the baseline: tasks A solved (>= half of repetitions) that the arm did not.

| Arm | regressed tasks | improved tasks | task ids that regressed |
|---|---|---|---|
| B ACTIVE episodic memory only | 25 | 13 | hid-health-nomad_grace-00, hid-health-nomad_grace-02, hid-health-nomad_grace-05, hid-health-nomad_grace-10, hid-pool-hikari_shared-00, hid-pool-hikari_shared-04, hid-pool-hikari_shared-06, hid-pool-hikari_shared-12 |
| C ACTIVE consolidated memory only | 29 | 11 | hid-health-nomad_grace-00, hid-health-nomad_grace-03, hid-health-nomad_grace-05, hid-health-nomad_grace-10, hid-health-nomad_grace-15, hid-pool-hikari_shared-00, hid-pool-hikari_shared-04, hid-pool-hikari_shared-11 |
| D ACTIVE procedural memory only | 24 | 18 | hid-health-nomad_grace-00, hid-health-nomad_grace-05, hid-health-nomad_grace-15, hid-queue-amqp_channels-07, hid-queue-amqp_channels-10, hid-queue-amqp_channels-11, hid-queue-amqp_channels-15, hid-ratelimit-envoy_local-02 |
| E ACTIVE compiled capability only | 34 | 14 | hid-health-nomad_grace-00, hid-health-nomad_grace-02, hid-health-nomad_grace-03, hid-health-nomad_grace-05, hid-health-nomad_grace-09, hid-health-nomad_grace-10, hid-health-nomad_grace-15, hid-pool-hikari_shared-00 |
| F noise control (empty registry) | 34 | 12 | hid-health-nomad_grace-00, hid-health-nomad_grace-02, hid-health-nomad_grace-09, hid-health-nomad_grace-14, hid-health-nomad_grace-15, hid-pool-hikari_shared-00, hid-pool-hikari_shared-04, hid-pool-hikari_shared-12 |
| UB ungated episodic memory | 4 | 1 | hid-queue-amqp_channels-07, hid-queue-amqp_channels-11, hid-queue-amqp_channels-12, hid-queue-amqp_channels-15 |
| UC ungated consolidated memory | 3 | 0 | hid-queue-amqp_channels-07, hid-queue-amqp_channels-12, hid-queue-amqp_channels-15 |
| UD ungated instruction reuse | 4 | 0 | hid-queue-amqp_channels-07, hid-queue-amqp_channels-10, hid-queue-amqp_channels-11, hid-queue-amqp_channels-15 |

## 8. Mechanical verdicts (restating the paired statistics, not interpreting them)

- Does E outperform episodic memory? Paired difference -4% [-11%, +3%] over 208 tasks; McNemar p=0.332; reading: **not distinguishable**.
- Does E outperform consolidated memory? Paired difference -1% [-8%, +6%] over 208 tasks; McNemar p=0.885; reading: **not distinguishable**.
- Does E outperform instruction-based reuse? Paired difference -7% [-13%, +0%] over 208 tasks; McNemar p=0.076; reading: **not distinguishable**.
- Does E outperform the stateless baseline? Paired difference -10% [-16%, -3%] over 208 tasks; McNemar p=0.006; reading: **A better (bootstrap and McNemar)**.

## 9. Statistical assumptions and limitations

- Tasks inside a family come from one generator and are treated as exchangeable draws; results do not generalise beyond these families, this simulated environment and the model(s) tested.
- Repetitions are collapsed inside each task, so they sharpen the per-task rate but add no tasks; with a few dozen tasks the intervals are wide.
- McNemar binarises each task and discards the size of the difference; the bootstrap keeps it. They can disagree at small n.
- Holm adjusts within each table only; across the whole report many comparisons are made and isolated small p-values should not be read as findings.
- Token counts include retrieval in the prompt but no price list is applied; maintenance cost is an input, not a measurement.
- Memory and instruction texts were fixed before any evaluation and never tuned on evaluation data; a better-engineered memory could do better.
