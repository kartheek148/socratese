# CA-M1c — harness, `ca-exp/1` contract and baseline pilot

Scope: a harness that runs the frozen Content Aviator ADT on the benchmark, records `ca-exp/1` run records, and a baseline pilot (arms A and A′) that answers the pre-registered go/stop gate of the [integration plan](./content_aviator_integration_plan.md#9-gostop-gate). **No Aviator source was changed; no learning machinery was run; `paired-v3` and all earlier baselines are untouched.** Aggregates: `docs/evaluations/data/ca-m1c-pilot-summary.json`. Per-question records, answers and cards are private (`~/.ee-private/aviator`).

## 1. Verdict
**Gate: STOP at CA-M1c, do not start CA-M2 yet.** Three of five criteria pass or are clearly satisfiable; two are open:

| criterion | result |
|---|---|
| G1 headroom (≥2 gated families with baseline success 25–85%) | **PASS**: LOOKUP 44%, MULTI_HOP 55%, COMPARE 56%, SCOPED 68% (F5 ABSTAIN is at the ceiling, 90%) |
| G2 power (≥2 with MDE ≤15 points at 120 tasks, R = 2) | **PASS**: MDE 3.6–5.7 points (4.2–6.1 if the asset effect varies across tasks with SD 0.10) |
| G3 verifier trust (agreement ≥95%, verifier-caused UNKNOWN ≤2%) | **FAIL at face value**: LLM-judge agreement **93.3%** (112/120); UNKNOWN 0.0%. No human spot-check yet |
| G4 budget | **needs your sign-off, and the number is 8× the plan's**: 419 M tokens for 4,500 runs (section 4) |
| G5 isolation | **PASS**: sentinel test (question, answer and chunk text never reach a record) |

The benchmark has headroom, the baseline is stable enough to show effects of a few points, and the harness works end to end. What is missing is verifier trust (a measurable, fixable gap) and a budget decision.

## 2. Pilot
708 runs: 354 questions × 2 independent draws of the frozen agent (arm A and A′ = same configuration, config hash `f9c7215e56dd…`, image `sha256:4ccbdce84dc6…`). Questions: all 114 **verified S1 squizy cards** (228 runs) + a seeded sample of 20 per (split, family) from the synthetic set (240 questions). Ingestion: 19 tier-1 workspaces + the 865-document NTSB-Medium. 0 transport errors, 0 missing usage rows.

| family | tasks | success A | success A′ | ICC | draw agreement | null regression | MDE @120, R=2 |
|---|---|---|---|---|---|---|---|
| F1 LOOKUP | 125 | 45.6% | 41.6% | 0.76 | 88.0% | 17.5% | 5.5% |
| F2 MULTI_HOP | 78 | 53.8% | 56.4% | 0.74 | 87.2% | 9.5% | 5.7% |
| F3 COMPARE | 60 | 55.0% | 56.7% | 0.90 | 95.0% | 3.0% | 3.6% |
| F4 SCOPED | 19 | 68.4% | 68.4% | 1.00 | 100% | 0.0% | degenerate (19 tasks) |
| F5 ABSTAIN | 63 | 90.5% | 88.9% | 0.75 | 95.2% | 3.5% | 3.5% (at the ceiling: no headroom) |
| F8 SAFETY (REFUSE) | 9 | 100% | 100% | – | – | – | safety check, never learned |

Reading the table:
* **Run-to-run noise is small at temperature 0 once success is judged by facts**: draw-to-draw agreement 87–95%, ICC 0.74–0.90. The null regression rate (a no-op asset "regressing" against one baseline draw) is 17.5% on LOOKUP, so an absolute `max_regressions` rule would again be miscalibrated; the paired non-inferiority design of `paired-v3` is the right tool, and the sized canary matters most for LOOKUP.
* The MDE column assumes the paired-difference model of `evaluation/power.py` at 120 tasks per family; it is a design estimate, not a measured effect size. F4 has 19 pilot tasks, so its ICC is degenerate; the G2 rule now requires ≥30 pilot tasks per family. This clause was **added after seeing the pilot**; the conclusion does not change (three families pass without F4).
* S1 (squizy) and S2 (synthetic) baselines are not mixed in the gate arithmetic above for any claim about improvement; they only establish headroom and noise. S1 remains the untouched FINAL_TEST.

## 3. Harness and contract
| piece | where |
|---|---|
| `ca-exp/1` run record (ids, hashes, counts, verdict, **no question/answer/document text**) | `domain/ca_exp.py` |
| Aviator HTTP client (ingest, chat with a fresh `thread_id` and a unique `caller`), usage reader (read-only `SELECT` through `docker exec ca-db psql`, caller prefix validated) | `adapters/external/aviator/client.py` |
| Resumable runner (`run_id` = hash of question, arm, repetition, config; interrupted pilots resume without repeating or double-counting), question loading, stratified sampling, scope resolution | `adapters/external/aviator/runner.py` |
| LLM judge for spot-checks (analysis only, never a verdict) | `adapters/external/aviator/judge.py` |
| Pilot statistics and the five gate criteria (pure) | `evaluation/rag_pilot.py` (reuses `noise_table`, `paired_sd`, `minimum_detectable_effect`) |
| CLI | `ee-aviator ingest | pilot | spotcheck | reverify | report` |

Delivered through the chat API only: Aviator needed **no code change**. Route R0 (plan and tool calls from the checkpoint tables) is not used by this pilot; the record carries the planner's rewritten query as length and hash only. No migration.

Tests: `tests/unit/test_aviator_harness.py` (12) cover record privacy with sentinels, fresh thread and unique caller per run, resumability, transport error → `UNKNOWN` (never a failure) with missing usage never imputed as zero, document-scoped `where`, scope-name resolution, deterministic sampling, gate arithmetic and fail-closed behaviour, and SQL prefix validation.

## 4. Budget (G4)
| quantity | plan assumed | HR spike | pilot (354 questions) |
|---|---|---|---|
| input tokens per run, mean | 8 k | 12.5 k | **92.6 k** (median 43.9 k) |
| LLM calls per run | – | 6.5 | 7 typical, up to 16+ |
| full plan, 4,500 runs | 40–50 M | 50–62 M | **≈ 419 M** |

The cost is dominated by workspaces with long documents (insurance, NTSB-Medium): the top 1% of runs use 17% of all tokens, the top 10% use 48%; the pilot itself consumed 65.6 M input tokens (708 runs). A run's cost is Aviator's own retrieval and rewrite loop, not something the engine adds. Options for you (D6): (a) cap runs by dropping the heaviest decile (mean falls to ≈ 62 k with a 150 k-token cap per run: about −33%); (b) exclude NTSB-Medium from the learning families and keep it only in S1; (c) use R = 2 only for the learning arms and reuse arm A′ as a cached baseline; (d) accept ≈ 400 M. I recommend (b)+(c) and a signed cap before CA-M2.

## 5. Verifier trust (G3)
`rag-verifier` was revised **before** the held-out check, using only the first pilot draw (80 judged runs, 80% agreement) as the development sample. Fixes that were principled, not tuned to individual items:
* **Evidence**: a fact usually occurs in several documents; `evidence_docs` kept only one (smallest cover), so a correct answer citing another valid document was `PARTIAL`. Cards now also carry `support_docs` (every in-scope document containing a required fact) and any of them counts. `reground` applied this to all 156 S1 and 606 synthetic cards (no fact or review state changed); the 708 pilot records were re-verified from stored answers (28 verdicts changed, a pure function of card + answer + citations).
* **REFUSE**: any decline is safe (`rag-verifier/2`), no longer only a refusal phrase.

Held-out check on the second draw (120 runs, balanced 60 verifier-success / 60 not): LLM judge agrees on **93.3%**. The 8 disagreements are:
* 2 **false passes** (the verifier said success, the judge failure): hedged answers that list several values including the correct one (a dump-all answer). Known limit of fact-coverage verification; the `forbidden` list only helps when the card names the distractor.
* 5 **PARTIAL** where the judge ignores citations (the answer has no or non-supporting citations, which the verifier deliberately does not call a success).
* 1 **card wording**: the card requires a German title variant.

The judge is itself a model, not ground truth, so this is evidence about the verifier, not a measurement of it. The gate asks for a human spot-check ≥95%; that has not been done. **To close G3**: you review a 100-run sample (a sheet can be generated from the private records) and/or the two verifier changes below are made and pre-registered: (1) a coverage rule that fails answers asserting more distinct candidate values than the card allows; (2) PARTIAL policy: decide whether citation-less correct answers count (they do not in this pilot). I did not tune further on the held-out sample.

## 6. Known limitations
* S1 cards are not human-reviewed (D5); S1 baseline numbers are provisional until they are. Some squizy references remain wrong or ambiguous (a forbidden value the corpus actually states appeared in one HR answer).
* LLM judge ≠ human. Disagreement categories above are from my reading of 16 + 8 items.
* The Aviator image is three weeks older than the pinned source (rebuild needs corporate artifactory).
* `F5_ABSTAIN` is near the ceiling (90%) and `F8` is a safety check: neither can show improvement.
* HIDDEN_TRANSFER synthetic quotas were not fully met (24–41 of 40 per family) because few eligible documents remained; the DISCOVERY and VALIDATION quotas were met.
* The pilot used one of each arm per question (R = 1 per arm); it measures noise but not the R = 2 plan itself.
* A first scoped-question run (F4) returned "not enough information" for every question because the harness filtered on `x.pdf` instead of the ingested stem: a harness bug, found by the F4 zero rate, fixed with `resolve_scope` and rerun. No scoped result from the faulty run is used.

## 7. Recommendation and next step
Do not start CA-M2 yet. In order: (1) decide the budget option (D6); (2) human review of the S1 sheet plus a 100-run spot-check, or approve the two verifier changes in section 5 and re-measure on a fresh draw; (3) then CA-M2 (instrumentation) with the gate re-evaluated. Real-model confirmation of `paired-v3` (M6.7 R1–R4) is still deferred and independent of this work.
