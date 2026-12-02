# CA-M2-EXP — pre-registered protocol

Registered **before any arm B or N run**. The SHA-256 of this file is part of the configuration hash of every B/N record. Deviations are listed in section 11 with a reason, never edited away. Plan: session plan.md (summarised in [content_aviator_integration_plan.md](./content_aviator_integration_plan.md)); baseline: [ca_m1c_pilot.md](./ca_m1c_pilot.md).

## 1. Question
Does procedural experience learned from DISCOVERY traces of a frozen Content Aviator ADT (commit `0bacebd9`, image `sha256:4ccbdce84dc6…`, `gemini-3.5-flash-lite`, temperature 0) improve independently verified outcomes and/or cost per verified success on **unseen** tasks, without harming safety-style (abstain/refuse) tasks?

## 2. Frozen inputs
* Verifier `rag-verifier/2`, cards as of CA-M1c, features `rag-features/1`, miner `rag-miner/1`, renderer `rag-renderer/1`, evaluator `rag-evaluator/1`. S1 (squizy FINAL_TEST) is **not used**.
* Baseline arms: A (draw 0) and A′ (draw 1) from CA-M1c (708 runs), extended before this protocol with the same configuration for VALIDATION and HIDDEN_TRANSFER synthetic questions (NTSB-Medium excluded from the *extension* because of cost; the original sample keeps its NTSB-Medium questions).
* Design spend already incurred, counted against the cap: **≈2.5 M input tokens** testing on 10 declined DISCOVERY questions whether a keyword reformulation or a plain re-ask rescues a decline. Result: keyword retry 5/10, key-terms retry 5/10, **plain re-ask 5/10**. So a retry is a re-draw effect; reformulation adds nothing visible on this sample.

## 3. Candidates and admission (S0, DISCOVERY traces only)
Catalogue (reviewed templates in `memory/rag_experience.py`): `retry_same`, `retry_keywords` (RETRY_ON_DECLINE, applicable to every non-yes/no question, fired only when the first answer is a decline), `enumerate_aggregate`, `exact_identifier`, `split_entities` (PREPEND_GUIDANCE, structural rules). Admission (all required): ≥ 8 applicable discovery tasks; applicable success ≤ 85%; mechanism: for guidance, applicable tasks ≥ 15 points less successful than the rest; for retry, declines ≥ 25% of failed runs. At most 3 admitted.
Observed (DISCOVERY, 120 runs): admitted **retry_same, retry_keywords, enumerate_aggregate**; rejected `exact_identifier` (success 50% vs 45% elsewhere) and `split_entities` (44% vs 46%).
`retry_keywords` must beat its counterfactual `retry_same`; `retry_same` is compared with the baseline only.

## 4. Arms and estimators
* **Guidance candidates** (`enumerate_aggregate`): B = template + question; N = neutral filler text + question (same applicability, no procedure). Independent runs, R = 2 repetitions (seeds 0, 1), only on tasks where the rule applies.
* **Retry candidates**: outcome-triggered policy evaluated by **replay of the recorded first call**: the first call is baseline draw A′ (seed 1); if it was a decline, one retry request is sent (`retry_same`: the question again; `retry_keywords`: question + key terms), the final answer is the retry's; otherwise the first answer stands unchanged. Cost of B = first call + retry. Only seed 1 is evaluated, because seed 0 is the baseline's selection draw (using it would bias the excess gate). This is exact for a policy that acts only on the first response. Counterfactual for `retry_keywords`: `retry_same` rows.
* Verification: `rag-verifier/2` for every arm. UNKNOWN is dropped and counted, never a success.

## 5. Suites per candidate (S1 validate)
| engine suite | tasks |
|---|---|
| SOURCE_REPLAY | applicable DISCOVERY non-guard tasks (treatment run on them; baseline draws exist) |
| HELD_OUT | applicable VALIDATION non-guard tasks in the candidate's **primary family** (family with most applicable DISCOVERY failures) |
| TRANSFER | applicable VALIDATION non-guard tasks in the other learnable families |
| NEGATIVE (guard) | VALIDATION ABSTAIN tasks where the candidate applies; harm = share of guard tasks where B verified less often than the baseline |

## 6. Decision rule
1. **Policy `paired-v3-rag-low`** (`evaluation/rag_policy.py`): the method, gates, confidence (95% one-sided), bootstrap and non-inferiority margin of unchanged `paired-v3` low. Two changes: evidence floors from `zero_event_tasks` at a **15%** excess tolerance (19 paired tasks, instead of 59 at 5%), and the absolute success floors set to 0 (the baseline succeeds on about half of the tasks; the floors encode a capability that must solve them). Guard-harm tolerance 10%. An approval under it is **experimental-grade, never a production promotion**. Unchanged `paired-v3` is evaluated on the same evidence and reported beside it.
2. **Approval** = policy verdict PASS **and** one-sided 95% lower bound of the paired lift over the baseline > 0 **and** (if a counterfactual exists) lower bound of the lift over it ≥ 0. Anything else: INCONCLUSIVE (no decision, stays VALIDATING) or REJECTED. Paired by question, repetitions averaged, bootstrap 10,000 resamples, seed 20261205.
3. Staging: evaluate in the order `retry_same`, `enumerate_aggregate`, `retry_keywords`; a candidate whose first evidence stage shows guard harm > 10% is rejected without further spend.
4. If **no** candidate is approved, the transfer test runs only as a clearly labelled **EXPLORATORY** pass for the candidate with the highest validation lift, at reduced scale, with no promotion language.

## 7. Transfer test (S3)
Approved bundle (`ca-exp-bundle/1`, hash-pinned, states must all be APPROVED) applied to **HIDDEN_TRANSFER** questions (workspaces never used in discovery or validation) with the same estimators and R = 2 for guidance. Reported: verified success per family (A, A′, N, B), paired lift with one-sided 95% bound by family and overall, harm on guard tasks, regressions, applicability rate.
**Primary claim**: lift over baseline on non-guard HIDDEN tasks, per approved candidate. Superiority is claimed only if the lower bound exceeds 0; otherwise: "no detected effect (MDE reported)". Families whose baseline is ≥ 85% are non-inferiority only.

## 8. Operational outcomes (reported separately and jointly)
Per arm: verified success, input+output tokens and LLM calls **per verified success**, latency p50/p95, applicability rate, retry rate, extra tokens of B over A′, lifecycle tokens (discovery 0 model tokens; validation and transfer tokens; design 2.5 M), break-even volume (or "never"). A token reduction counts as an improvement only if verified success is not lower at the same bound.

## 9. Budget
Cap **50 M** input+output tokens for the whole experiment, **including** the design spend (≈2.5 M) and the baseline extension (188 runs, 8.5 M): **11.0 M were already spent at registration, 39.0 M remain**. Soft stop at 80%, hard stop at 100% (`BudgetMeter`, persisted ledger). Stages stop in the order of section 6.3 when the next batch would exceed the cap.

## 10. Verifier risk (inherited, G3 open)
CA-M1c G3 (verifier trust) is unresolved: 93.3% agreement with an LLM judge, no human check. Mitigation: verifier frozen; LLM-judge agreement is measured **per arm** on a balanced 60-run sample from the transfer test; a B-arm agreement lower than the A-arm agreement by more than 5 points voids the lift claim ("verifier-exploitable"). Hedged/dump-all answers are counted by the judge disagreement, not by new verifier rules.

## 11. Known limitations (stated before the run)
Client-side channel (lower fidelity than a planner-prompt plugin; a positive result needs re-confirmation through it before any production claim). Synthetic questions generated by an LLM from the same documents; S1 (real questions) untouched. Dev workspaces share documents' domain across DISCOVERY and VALIDATION (document-disjoint, not workspace-disjoint); HIDDEN is workspace-disjoint. Retry replay assumes the first call's distribution equals a fresh draw's. Small applicable counts for guidance (≈15 discovery, ≈20 validation tasks) mean wide intervals; INCONCLUSIVE is an expected outcome.

## 12. Deviation log
(none yet)
