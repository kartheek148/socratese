# CA-M2-EXP — first controlled Experience Engine experiment on Content Aviator: report

Pre-registered protocol: [ca_m2_exp_protocol.md](./ca_m2_exp_protocol.md) (SHA-256 `c1672fb2…06b0`, commit `941d943`). Deviations: [ca_m2_exp_deviations.md](./ca_m2_exp_deviations.md). Aggregates: `docs/evaluations/data/ca-m2-exp-summary.json`. Per-run records, answers and the registry are private (`~/.ee-private/aviator/ca-m2`). Aviator unmodified (`0bacebd9`, `gemini-3.5-flash-lite`, temperature 0); S1 (squizy FINAL_TEST) untouched; `paired-v3` unchanged.

## 1. Result in one paragraph
The pipeline ran end to end: traces → mined candidates → governed validation → approval → application to unseen workspaces → paired baseline comparison. It admitted 3 of 5 catalogue candidates from DISCOVERY traces, **approved 1**, rejected 1 on a safety guard, left 1 inconclusive, and the approved one produced a **small, real but modest gain on unseen workspaces: +3.7 points verified success (95% one-sided lower bound +0.9, 107 tasks) at no change in tokens per verified success**. The approved experience is "re-ask once after a decline". It works because Aviator's declines at temperature 0 are not deterministic, so it is a retry effect, not a retrieval insight. This is evidence that the machinery selects, gates and measures correctly; it is not evidence that Experience Engine learns sophisticated RAG procedures.

## 2. Stages
**S0 discover (DISCOVERY traces only, 120 runs = 60 tasks × 2 draws; 0 model tokens).** Miner `rag-miner/1`, thresholds fixed in the protocol:

| candidate | applicable tasks | success on applicable / elsewhere | decision |
|---|---|---|---|
| `retry_same` (re-ask once after a decline) | 59 | 46.6% / – ; declines = 41.5% of failed runs | admitted |
| `retry_keywords` (re-ask with key terms) | 59 | same | admitted (must beat `retry_same`) |
| `enumerate_aggregate` | 15 | 20.0% / 54.4% | admitted |
| `exact_identifier` | 13 | 50.0% / 44.7% | **rejected: no mechanism** |
| `split_entities` | 9 | 44.4% / 46.1% | **rejected: no mechanism** |

**S1 validate (VALIDATION: unseen documents; policy `paired-v3-rag-low`, unchanged `paired-v3` shown beside it).**

| candidate | evidence | lift over baseline | policy | `paired-v3` unchanged | outcome |
|---|---|---|---|---|---|
| `retry_same` | 96 paired tasks (+59 source replay, 23 guard) | **+7.3 pts** (71.9% → 79.2%), 95% lower bound **+3.1** | PASS | FAIL (false applicability 9% > 0%, source replay 56% < 80%, transfer 74% < 75%) | **APPROVED** (experimental-grade) |
| `enumerate_aggregate` | 25 paired tasks vs baseline, 41 vs neutral text | 0.0 pts [−14.0, +14.0]; **−9.8 pts vs neutral text** [−20.7, +1.2] | INCONCLUSIVE (negative suite 3 tasks < 8) | FAIL | not approved, stays VALIDATING |
| `retry_keywords` | guard stage only (23 runs) | – | – | – | **REJECTED**: guard harm 17.4% (4/23) > 10% |

**S3 transfer (HIDDEN_TRANSFER: 109 non-guard tasks in workspaces never used before, 24 guard tasks; approved bundle `ca-exp-bundle/1`, only `retry_same`).**

| | A (reference, draw 1) | B (retry_same) | lift (one-sided 95% bound) |
|---|---|---|---|
| all non-guard (107 paired) | 79.4% | **83.2%** | **+3.7 pts, lower +0.9** (upper +6.5) |
| LOOKUP (35) | 91.4% | 94.3% | +2.9, lower 0.0 |
| MULTI_HOP (33) | 87.9% | 90.9% | +3.0, lower 0.0 |
| COMPARE (39) | 61.5% | 66.7% | +5.1, lower 0.0 |
| guard (abstain) harm | – | 1/23 = 4.3% | tolerance 10% |

Only **5** non-guard tasks were retried (the first answer was a decline), so the gain comes from a handful of tasks; per-family bounds touch zero and are not individually significant. The unchanged `paired-v3` was not run on the transfer set (it is a promotion policy, not a test statistic).

## 3. Operational versus verified outcome
| | VALIDATION (96 tasks, large workspaces incl. 865-doc NTSB-Medium) | HIDDEN_TRANSFER (107 tasks, small workspaces) |
|---|---|---|
| verified success | 71.9% → 79.2% | 79.4% → 83.2% |
| input+output tokens per run | 108.8 k → 150.1 k (**+38%**) | 24.7 k → 26.0 k (+5%) |
| tokens per verified success | 151.4 k → 189.6 k (**+25%**) | 31.4 k → 31.2 k (**−0.4%**) |
| LLM calls per verified success | 11.7 → 12.3 | 9.8 → 9.7 |
| latency p50 / p95 | 7.0 / 32.4 s → 7.6 / 33.3 s | 6.6 / 10.8 s → 6.9 / 12.2 s |

* Marginal cost of an extra verified success: about **33 k tokens** on the small workspaces, about **570 k tokens** on the large ones (a retry there re-runs a 170 k-token search). A deployment dominated by large workspaces would not want this unconditionally.
* **Lifecycle cost**: discovery 0 model tokens (deterministic mining); design test 2.5 M; baseline extension 8.5 M (shared with any later experiment); validation 9.0 M (`retry_same`) + 40.5 M (`enumerate_aggregate`) + 2.9 M (`retry_keywords`); transfer 1.9 M; **65.3 M total** (cap 50 M raised to 80 M, deviation D1). There is **no token break-even**: the approved experience raises cost per query slightly; its value is the success gain.
* Verifier exploitation check (protocol 10): LLM-judge agreement with the verifier, per arm: B **87.5%** (48 runs, 2 false passes) vs A **86.7%** (60 runs, 2 false passes). No sign that B's passes are less trustworthy (threshold: B lower by more than 5 points voids the claim). Both are below CA-M1c's 93.3% because this sample mixes harder questions; G3 (human spot-check) is still open.

## 4. What this does and does not show
Shows:
* The loop is wired to real traces and a real agent: isolated tenant (`ca-bench`), governed lifecycle (CANDIDATE → VALIDATING → APPROVED / REJECTED, audited), approval needing a policy PASS **and** a positive lift **and** no loss to the counterfactual, a bundle the adapter refuses unless every experience is APPROVED and hash-matches, a hard token ledger.
* Safety guard is effective: a retry that looked fine on success rate (`retry_keywords`) is stopped by harm on abstain tasks (re-asking a correctly declined question can produce a wrong answer).
* The miner rejects mechanisms the data do not support (`exact_identifier`, `split_entities`) instead of approving every idea.
* The one approved gain survives a transfer to workspaces never seen in discovery or validation, in the same direction.

Does not show:
* **Not procedural insight.** The design test (10 DISCOVERY declines) showed keyword retry, key-terms retry and plain re-ask rescue the same 5/10: the gain is a re-draw effect of a non-deterministic agent. A platform retry would do the same without Experience Engine.
* **Not a large effect.** +3.7 points rests on 5 retried tasks; lower bound +0.9; family-level bounds are zero.
* **Guidance text did not help.** `enumerate_aggregate` was no better than baseline and worse than neutral filler text (not significant); it was also very expensive to test (40 M tokens, the rule matched ~86 tasks, not ~25).
* Approval is **experimental-grade** (`paired-v3-rag`: 15% excess tolerance, 19-task floors, no absolute success floors); under the unchanged `paired-v3` the same evidence **fails**. Nothing here is a production promotion.

## 5. Threats and limitations
* Guard harm of `retry_same` on VALIDATION was 8.7% (2/23 tasks), under the 10% tolerance but close; on HIDDEN it was 4.3% (1/23). Guard sets are small (≈ 23).
* Retry replay assumes the first call's distribution equals a fresh draw's; the baseline reference for HIDDEN is draw A′ (1 draw), not 2.
* Questions are LLM-generated from the same documents; S1 real questions untouched. VALIDATION shares workspaces (not documents) with DISCOVERY; HIDDEN is workspace-disjoint.
* The adapter is client-side (message text, retry). A plugin channel would differ; any positive result needs re-confirmation there.
* Verifier trust (G3) still unresolved; judge agreement 87–88% on this sample.
* The VALIDATION extension excluded NTSB-Medium (cost), so the VALIDATION composition is lighter than DISCOVERY's. Two HIDDEN questions are yes/no, outside the rule, so they were not run (B equals the baseline there): 107 of 109 paired.
* **Cap overrun (D1)** and **mis-sized applicability (D2)** are mine; fixed (reserve 200 k per run, test added) and logged.

## 6. Code and tests
New: `domain/ca_experience.py`, `bench/rag_features.py`, `memory/rag_experience.py`, `learning/rag_miner.py`, `governance/rag_experience.py`, `evaluation/rag_policy.py`, `evaluation/rag_experiment.py`, `adapters/external/aviator/{experience_adapter,registry_file}.py`, `aviator_exp.py` (`ee-aviator mine | validate | transfer | judge-arms`). Edited: `domain/ca_exp.py` (optional experiment fields, arm `N`), runner (public `where_of`), `aviator_cli.py`. No migration; no dependency; Aviator unchanged. Tests: `tests/unit/test_ca_experiment.py` (24 test functions, 28 cases): features, schema forbids tool/filter/scope/permission/text fields, token bound, unchanged request without a bundle, refusal of non-APPROVED or tampered bundles, neutral counterfactual, miner thresholds, `paired-v3` untouched, governance lifecycle and persistence, evaluation (PASS / INCONCLUSIVE / FAIL on guard harm / approval needs lift / counterfactual), runner (retry only after a decline, replay sends nothing, idempotent, text-free records, budget reserve).

## 7. Recommendation
1. Treat the result as a **successful pipeline test with a modest, cheap-to-use finding**: a one-time retry after a decline helps on small workspaces (+3.7 points, no cost per success) and should be applied only where declines are cheap and not on abstain-prone traffic; it costs 25% more per success on large workspaces.
2. Do **not** claim procedural learning yet. To test that, the catalogue needs procedures whose mechanism is not a re-draw (e.g. scope narrowing by document type, query rewriting with measured retrieval recall), and retrieval-level signals (R0 plan/tool capture) rather than outcome-only traces.
3. Before any promotion: human spot-check of the verifier (G3), re-confirmation through a planner-prompt plugin, and a re-run at paired-v3 evidence floors (59 paired tasks per suite) with a larger guard set.
4. Next experiment candidates, in order of expected value: (a) retrieval-recall-based candidates using the checkpoint trace; (b) a platform-level retry baseline arm to separate "Experience Engine" from "just retry"; (c) S1 final test (CA-M5) only after (1)–(3).

## 8. Checks run
`ruff check .` and `ruff format --check .` clean (465 files), `mypy src` clean (239 files), `pytest tests/unit tests/architecture`: 1,330 test results, all passing (no failures, errors or skips; counted from the progress output because the summary line was suppressed). Postgres/RabbitMQ integration tests were not run (no database or queue is used by this work). No migration.
