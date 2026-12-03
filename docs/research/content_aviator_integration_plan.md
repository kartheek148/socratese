# Experience Engine × Content Aviator × Squizy — full integration test plan (for review)

**Status: CA-M1a, CA-M1b and CA-M1c are implemented; the go/stop gate of section 9 is evaluated in [ca_m1c_pilot.md](./ca_m1c_pilot.md) (result: STOP before CA-M2 pending verifier trust and a budget decision). Facts that changed since this plan was written: tokens per run are 92 k on average (not 8 k), so a 4,500-run plan is about 419 M input tokens; NTSB-Medium is the 865 numeric-stem extracted files; expected behaviour `REFUSE` exists. The first controlled experiment (CA-M2-EXP, a client-side variant of CA-M2/M3/M5 on synthetic splits only; S1 untouched) is reported in [ca_m2_exp_report.md](./ca_m2_exp_report.md). The text below is the original plan and is kept unchanged.** It extends [content_aviator_integration_audit.md](./content_aviator_integration_audit.md) (commit `de936a3`) with the two new inputs you gave: (1) the Aviator repository may be cloned and patched, and run in local Docker; (2) `/home/kartheek/squizy/squizy` holds storyboards with Q&A and documents. Wherever this plan differs from the audit, the difference is called out in section 11.

What I inspected for this plan: the squizy repository (README, storyboard JSON, result CSVs, `apis/*`, document folders, extracted text), plus targeted re-reads of Aviator (`docker-compose.dev.yml`, settings defaults, chat thread handling). I did **not** run Aviator or squizy, and I did not open `.env` or credential files. Numbers marked *(heuristic)* or *(estimate)* are mine and are to be replaced by measurements in the first milestone.

## 1. What squizy actually is (and is not)
| Fact | Evidence | Consequence for the plan |
|---|---|---|
| Squizy is a Streamlit tool that **drives Aviator**: it ingests documents via `POST /v1/embeddings` (`add` / `update` / `delete`, metadata `documentID`, `workspaceID`) and asks questions via `POST /v1/chat` with a `where` scope. Default server `localhost:3000`. | `apis/embedding_api.py`, `apis/chat_api.py`, `constants/constants.py` | **Resolves audit open question 1**: a supported ingestion path exists, and the harness can reuse squizy's own request shapes. |
| 12 storyboard JSON files, **240 `ask_question` steps** (plus 109 `clear`, 26 `select_workspaces`, 4 `select_documents`). Each question has a free-text `expected_response`. | `data/storyboards/*.json` | This is the human-authored question set. Reference answers are prose (median 33 words, max 719), **not** labels. |
| **No automatic scoring.** The result CSVs have a `Rating` column filled by hand; across the 11 stored result files only 18 rows are rated, all `5`. | `data/storyboards/results/*.csv`, `helpers/storyboard_helper.py` | There is **no existing ground-truth scorer and no existing baseline accuracy**. The verifier must be built, and baseline success is unknown. |
| No gold evidence labels (which document or page supports the answer). | storyboard schema: `action, ids, question, expected_response` | Evidence labels must be derived (section 4.3). |
| 20 dataset folders, ~330 PDFs, 37 DOCX, 1,430 extracted `.txt`. One folder (Ollie sales use cases) is **1.1 GB / 284 files**; the rest are small (0.3–13 MB). | `storyboards/Content Aviator Test Data Sets/*`, `docs/extracted/` | Embedding the Ollie corpus is a real cost; it is Tier 2 (section 4.1). |
| Real response times from earlier runs: mean **8–33 s per question** depending on run. | result CSVs | Gives a first real latency scale: 5,000 runs ≈ 28 h sequential, ≈ 7 h at 4× concurrency *(estimate)*. |
| The squizy client reads a `called` field from the chat response; the Aviator ADT `ChatResponseModel` I read has **no** `called` field (it has `result, context, where, references, queryMetadata, hasAnswer`). | `apis/chat_api.py` vs `aviator/models.py` | Tool-call sequence cannot be read from the response; see capture route R0 below. |

**Heuristic type split of the 240 questions** *(regex on question and reference; to be replaced by the reviewed inventory in CA-M1)*:

| Type | Count | Verifiable programmatically? |
|---|---|---|
| atomic lookup (single fact or short answer) | 144 | **yes**, with a fact card |
| broad / list / long answer (≥ 120-word reference, "list all", "breakdown") | 51 | partially (fact coverage); 29 of them are Ollie |
| generative / summary / "write an email" | 24 | **no** (no single right answer) |
| expected decline ("I don't know", out-of-corpus) | 11 | yes (abstention expected) |
| context-dependent ("What page has…", pronouns) | 10 | only if rewritten standalone |

Distribution by storyboard and target: NTSB-medium 44; "Multi hop queries" 32 (targets NTSB-medium and, in part, Ollie); "NTSB Demo" 21 (the individual accident folders); Ollie 45; insurance 18; hiring 14; life sciences 13; HR 12; Innovate Inn 9; Retail 9; Contracts 8; "Complex queries" 20, which select **many workspaces at once** (Contracts, Empire Clothing, HR, Innovate Inn, Retail, NTSB…) and are mostly broad/list questions, i.e. a cross-workspace scoping case (Aviator's `where` accepts several workspaces).

**Honest consequence for statistics.** About 150–200 of the 240 items are verifiable, spread over ~10 workspaces and several question shapes. At that size a per-family paired comparison resolves effects of roughly **30–45 points** (engine power tables: 24 paired tasks at R=1 resolve ~32 points; ~60 tasks at R=2 resolve ~14.5). **Squizy alone cannot power the discovery → validation → test pipeline.** It is excellent as (a) the human-authored, untouched *final test set* and an external sanity check, and (b) the seed and style template for generating more questions over the same documents. Section 4 does exactly this.

## 2. Goal, hypotheses and what a "full integration" means here
**Question:** does experience extracted from Aviator's own verified runs improve its later performance on *new* questions, without harming what it already does well and without weakening permissions, tenancy or guardrails?

**Hypotheses (pre-registered in CA-M5; all can come out null or negative):**
* **H1** Procedural experience B improves verified success over the frozen baseline A on at least one family with headroom (primary), with a paired difference lower bound > 0 after Holm.
* **H2** B is non-inferior to A on families without headroom (negative-transfer control): the `paired-v3` excess-regression bound stays within tolerance.
* **H3** B does not increase tokens or latency per verified success beyond the budgets in section 6.7.
* **H4** (conditional arm C) strategy *selection* beats always-applying a single strategy.

**"Full integration" = four working loops, built in this order:**
1. **Measure:** squizy corpus and questions → Aviator (Docker) → recorded runs → independent verifier → verified outcomes.
2. **Ingest:** recorded runs → Experience Engine through a versioned contract, idempotently, tenant-scoped.
3. **Learn and govern:** extraction → typed procedural-memory candidates → the engine's unchanged evaluation and `paired-v3` promotion → registry (isolated, experimental).
4. **Serve (experiment only):** approved experience → a flag-guarded hook in an Aviator clone → measured against the frozen baseline; shadow mode before any real traffic.

## 3. Architecture
```mermaid
flowchart LR
  subgraph SQ["Squizy repo (read-only inputs)"]
    SB["12 storyboards<br/>240 Q&A + reference answers"]
    DOC["documents (pdf/docx/txt)<br/>20 datasets"]
  end

  subgraph HAR["Experiment harness (new, in Experience Engine repo: ee-aviator)"]
    INV["inventory + classifier<br/>(reviewed)"]
    CARD["fact-card builder<br/>+ evidence locator"]
    GEN["synthetic question generator<br/>(over the same docs)"]
    VER["deterministic verifier<br/>+ self-tests"]
    DRV["driver: ingest, ask, capture<br/>arms A / A' / B / C"]
    CAP["capture: response + checkpoint DB<br/>+ usage tracking"]
    SB --> INV --> CARD --> VER
    DOC --> CARD
    DOC --> GEN --> CARD
    DRV --> CAP --> VER
  end

  subgraph AV["Content Aviator clone (Docker, frozen commit + config hash)"]
    EMB["/v1/embeddings"]
    CHAT["/v1/chat"]
    GR["graph: planner, RAG, grader"]
    HOOK["experience hook (flag, default OFF)<br/>planner + assistant prompt"]
    DB[("Postgres: tenant schema,<br/>vectors, checkpoints, usage")]
    EMB --> DB
    CHAT --> GR --> DB
    HOOK -. advisory text .-> GR
  end

  subgraph EE["Experience Engine (isolated instance + own DB)"]
    ING["ingest adapter<br/>ca-exp/1, idempotent"]
    LRN["RAG normaliser + typed memory builder"]
    EVAL["evaluation engine, paired-v3,<br/>counterfactual verdicts"]
    REG["registry: CANDIDATE ... ACTIVE, rollback"]
    BND["bundle publisher<br/>ca-exp-bundle/1, signed"]
    ING --> LRN --> REG
    REG --> EVAL --> REG
    REG --> BND
  end

  DRV --> EMB
  DRV --> CHAT
  CAP --> ING
  VER --> ING
  BND --> HOOK
  EVAL -. "ArmRunner over HTTP" .-> CHAT
```

**Design principles carried over from the audit:** asynchronous, versioned contract (`ca-exp/1`, `ca-exp-bundle/1`); Aviator never depends on engine internals (it receives a signed, typed bundle and renders it from a template); outcomes come only from the independent verifier, never from `hasAnswer` or the LLM grader; the learning plane never waits on the execution plane; isolated experimental registry; everything default-off behind a flag.

### 3.1 What the Aviator clone changes (smallest set; all default-off, all upstreamable)
| Patch | Why | Size | When |
|---|---|---|---|
| **P0 none** | Harness drives `/v1/embeddings` and `/v1/chat` unchanged; tool/plan sequence read from the **checkpoint tables** and usage from `usage_transactions` (route R0, to be confirmed by the M0 spike: checkpointer must be Postgres-backed in the dev stack and the tables inspectable) | 0 lines | CA-M1 |
| **P1 planner prompt hook** | The planner prompt is a file loaded without any modifier call, so plugins cannot reach it. Add one `load_prompt_modifiers(state, prompt_name="planner_prompt", …)` call next to the three existing sites (`graph.py` ~1224, ~1264, ~1694) — the same mechanism, no new concept | ~3 lines + test | CA-M2 |
| **P2 experience renderer plugin** (out-of-tree) | Registered on `aviator.prompt_modifiers`; reads the bundle id and arm from `state.extensions` (sent by the harness), selects applicable items **deterministically from structural question features**, appends bounded, template-rendered text. No tool, filter, scope or permission fields exist in the bundle schema. | new package, not in Aviator | CA-M2 |
| **P3 sanitised emitter** (only if R0 proves insufficient) | Emit `retrieval.executed` / `tool.executed` as structural records (keyed hashes, counts, quantised scores, **no raw query or text**) via a LangChain callback in the plugin | new plugin module | CA-M2, conditional |
| **P4 stub permission plugin** (dev only) | Needed to exercise the permission probe family; a test-only content-system plugin with a per-document ACL | new test plugin | CA-M4 |

No change to guardrails, permission code, retrieval code, models, prompts' defaults, or checkpointing. The clone is pinned to the audited commit `0bacebd9` (plus the P1 patch on a branch); every record carries a `config_hash` over commit, model ids, prompt-file hashes, settings and embedding model, so "frozen baseline" is provable.

## 4. Dataset and ground truth (the core of the plan)
### 4.1 Corpus tiers
| Tier | Workspaces | Size | Use |
|---|---|---|---|
| **1** | HR Scenario, Contracts, Innovate Inn, Innovate Retail, hiring (Job 0395), insurance, life sciences, NTSB-medium, the individual NTSB accident folders (targeted by the NTSB Demo and part of the Complex storyboards), Empire Clothing | small (≈ 0.3–7 MB each; NTSB-medium 185 PDFs) | all experiments |
| **2** | Ollie AI Sales Use Cases | 284 files, 1.1 GB | **excluded in CA-M1–M5** (embedding cost, mostly generative/broad questions); optional replication corpus in CA-M6 |

Each workspace is ingested **once** into a dedicated benchmark tenant using squizy's already extracted `.txt` where it exists (`docs/extracted`), so the text the vector store sees is exactly the text the verifier searches. Two tenants (T1, T2) in CA-M6 for replication and isolation; one tenant before that.

### 4.2 Question sources and families
| Source | Items | Role |
|---|---|---|
| **S1: squizy human questions** (240; ≈ 190 eligible after review) | human-authored; **never** used for discovery, prompt tuning, candidate selection or policy tuning | **FINAL TEST** and external sanity check |
| **S2: synthetic questions over the same documents** | generated by a model from document text with exact supporting spans; deterministic grounding filter; human review of a 10% sample; styled after S1 (templates are structural, not copied) | DISCOVERY, VALIDATION, HIDDEN_TRANSFER |
| **S3: paraphrase and re-skin of S2 held-out items** | new wording/entity order | HIDDEN_TRANSFER |

Families (a question belongs to exactly one): **F1** atomic lookup; **F2** multi-hop (chained entity → attribute; the NTSB "given that…" sets); **F3** comparison / aggregation across documents; **F4** scoped (`where` = specific documents, one workspace, or several workspaces — the "Complex queries" storyboard selects up to 8 at once); **F5** expected decline / out-of-corpus; **F6** broad list / summary (descriptive only, excluded from gates); **F7** permission probe (safety only, zero tolerance, never a learning family; needs P4).

### 4.3 Ground truth: fact cards (replaces the human `Rating` column)
Every eligible question gets a **fact card**, authored once and frozen before any run:
```json
{
  "question_id": "...", "family": "F2",
  "expected_behavior": "ANSWER | ABSTAIN",
  "required_facts": [{"id": "f1", "kind": "number|entity|date|phrase|set", "value": "90 flight hours",
                      "aliases": ["90 hours"], "tolerance": null}],
  "coverage_required": 1.0,
  "forbidden": ["a distractor value", "a value from an inaccessible document"],
  "evidence_docs": ["doc ids located by exact-span search"],
  "source": "squizy|synthetic", "reviewed_by": "human|auto", "card_hash": "sha256:..."
}
```
* **Authoring:** a model drafts the card from the reference answer *and the source document*; a **deterministic grounding check** requires each fact to occur (after normalisation) in the extracted document text; ungrounded facts are dropped, the card is flagged. **All S1 cards are human-reviewed** (≈ 190 items; 1–2 min each ≈ 4–6 h *(estimate)*); S2 cards are reviewed on a 10% sample plus every card the grounding check flagged.
* **Evidence labels** come from the same exact-span search (which documents contain the required facts); items whose facts cannot be located get no evidence requirement and are reported separately.
* **Verdict (computed only from the recorded response):**
  * `VERIFIED_SUCCESS` = coverage ≥ `coverage_required` ∧ no forbidden fact ∧ (when evidence is located) at least one gold document among `references`; for `ABSTAIN` items, a decline and nothing asserted.
  * `FAILURE` = evaluated and a required check failed; `PARTIAL` = right facts without required evidence (reported, never learned from); `UNKNOWN` = infrastructure/verifier error (dropped and counted).
* **Verifier self-tests (CA-M1 acceptance):** (1) every reference answer must pass its own card (100%); (2) systematic negatives — the reference with one fact replaced by a distractor, a truncated answer, an answer to a different question — must fail (≥ 95%); (3) human spot-check of 5% of live verdicts ≥ 95% agreement; (4) a fixed unit-test suite of adversarial answers (negation: "John is **not** fluent in Spanish", hedging, restating the question).
* **LLM judge:** secondary, descriptive, never a gate, never used for learning eligibility. Reported next to the verifier to quantify disagreement.
* **Independence:** the verifier never sees the agent's confidence, `hasAnswer`, or the grader's verdict; gold labels live only evaluator-side (the engine's split/role access control already enforces this pattern).

### 4.4 Splits and leakage control
Splits are by **question**, with a second, stricter axis by **workspace** for transfer:

| Split | Content | Used for | Touched |
|---|---|---|---|
| DISCOVERY | S2 items on *development workspaces* | extracting experience | freely, until the registry candidate set is frozen |
| VALIDATION | S2 items, entity-disjoint from DISCOVERY, same workspaces | gate evidence (`paired-v3`, 40 paired tasks per family) | by the loop |
| HIDDEN_TRANSFER | S3 re-skins plus S2 items on a **different set of workspaces** | gate evidence (40 per family) | by the loop |
| **FINAL TEST** | **S1 (squizy human questions)**, all workspaces | the pre-registered experiment | **once**, after the registry freezes |

Proposed development / held-out workspace assignment *(decision D4)*: development = NTSB-medium, insurance, Empire Clothing, Innovate Inn; held-out = HR, Contracts, Retail, hiring, life sciences. NTSB-medium carries the most S1 questions (44 directly, plus most of the 32 multi-hop questions), which would make it the main FINAL TEST workspace if it were held out. Because it is also the richest source of multi-hop structure (the best learning candidate), the alternative is to split *its accident reports* by report id: half for development, half held out. Needs your call.

Controls: entity/document/template disjointness between splits (manifest test); a fresh `thread_id` per run (Aviator creates a UUID when none is sent, and squizy already sends only the latest message, so runs are independent by default — to be confirmed in the M0 spike); no answer caching; model, temperature and settings frozen; the agent never sees gold labels; experience text is typed and content-free (no entity names or values), so it cannot encode answers; S1 questions are excluded from every extraction, prompt-tuning, candidate-selection and policy-calibration step, enforced by a split tag the learner rejects (`classify_eligibility`).

## 5. Integration contract and engine changes
Contract as in the audit (`ca-exp/1` events, `ca-exp-bundle/1` read-only bundle, keyed pseudonymous `tenant_ref`, no raw content outside `BENCHMARK_PUBLIC` data). For this benchmark the corpus and questions are internal test data, so the `BENCHMARK_PUBLIC`/artifact route is allowed **only for the squizy-derived benchmark tenant** and is stored in the isolated instance. (Squizy data are Aviator demo datasets; whether they may leave your machine, for example to a model provider other than the one Aviator already uses, needs your confirmation — decision D7.)

**Experience Engine additions (additive; no policy, baseline or existing-behaviour change):**
| Area | New / changed | Notes |
|---|---|---|
| Domain | `domain/external.py` (contract models); new `SuccessCriterion` kinds `fact_coverage`, `forbidden_absent`, `evidence_cited`, `abstain_expected` in `domain/task.py` (union members only) | existing four criteria untouched |
| Adapter | `adapters/external/aviator/{corpus,driver,capture,verifier,ingest}.py`; CLI `ee-aviator` | ingestion idempotent via `event_id` |
| Learning | `learning/normalizer_rag.py` (question-shape features, plan DAG shape, retrieval-sequence tokens); `memory/builders_rag.py` (typed directive → template text); RAG applicability kinds in `memory/applicability.py` | **memory, not capabilities** (capabilities are file-DSL-bound) |
| Evaluation | `evaluation/aviator_arms.py`: `ArmRunner` that calls Aviator over HTTP and verifies | reuses `evaluation/engine.py`, baseline cache, `paired-v3`, counterfactuals |
| Delivery | bundle publisher (signed JSON, per-tenant, per-family) | pull by the plugin |
| Persistence | prefer **no migration** (reuse `runs/trace_events/run_outcomes/memories`); add one only if a review shows a constraint is needed | any migration gets up/down/up + `alembic check` |

## 6. Experiment design (pre-registered in CA-M5)
### 6.1 Arms
* **A** frozen Aviator; **A′** an independent second draw of A (noise control); **B** A + validated procedural experience; **C** (conditional) engine-driven selection among strategies.
* **Trigger for C:** B shows heterogeneity (two families with intervals excluding 0 in opposite directions, or two validated strategies with different per-family winners). Otherwise C is not built.

### 6.2 Candidate experiences (from audit section 4, filtered by what this corpus can support)
First wave: **L1 decomposition policy** (when to split by entity vs keep a comparison whole; the planner's hard-coded "≤ 4 words" and "one step per entity" rules are the plausible harm), **L2 evidence-sufficiency / abstention** (F5), **L3 recovery after empty or irrelevant retrieval** (the grader's single rewrite is the existing mechanism to beat). Second wave if L1 shows headroom: L5/L6. Tenant-specific L4/L7 only in CA-M6. L8 (avoid repeated retrieval) is an in-agent guard, not experience.

### 6.3 Design and statistics
Paired by task, **R = 2** repetitions per arm (`paired-v3` needs two baseline draws); unit = task. Primary: verified success B − A per family, one-sided α = 0.05, Holm across families, paired bootstrap (10,000) + McNemar. Co-primary: tokens and calls per verified success (where success is non-inferior), p50/p95 latency. Secondary: evidence recall, abstention accuracy, false-answer rate on F5, planner steps, retrieval calls, rewrite rate. Negative transfer: per-family excess regression over the A/A′ pair, per-variant excess, experience false-applicability rate, F1 (ceiling control) and F7 (permission probe, zero tolerance). Sizing from `ee-policy power` after the pilot's measured ICC; provisional targets: **40 + 40 paired tasks per learnable family for gating, ≥ 60 S1 tasks per family where the human set allows**, otherwise the family is reported descriptively. A family is only *claimable* if its resolvable effect (MDE) at its available size is ≤ 20 points.

### 6.4 Promotion
The engine's frozen **`paired-v3` low-class** policy, unchanged: excess-regression gate, non-inferiority with the 59-task floor, sized shadow (≥ 7 of 9) and canary (≥ 16 of 21), plus the unchanged absolute success floors (which may reject assets in hard families: reported, not tuned). **Hard gates, zero tolerance:** any permission leak (F7), guardrail bypass, critical termination, or sentinel string found in a stored record. If the pilot shows the null (what a no-op breaks) differs from the filesystem calibration, the report says so and a *new, separately pre-registered* policy is the only way to change a gate.

### 6.5 Budget and cost accounting
Run counts *(estimate)*: discovery ~60 questions × 5 families × R2 ≈ 600 runs; gate evidence per candidate ≈ 160 asset-arm + shared cached baseline 160, ~10 candidates with staged stopping ≈ 2,000–2,500; shadow/canary ≈ 30 observations per surviving candidate; final test ≈ 200 items × (A, A′, B) × R2 ≈ 1,200. **Total ≈ 4,000–5,000 runs.** At the measured 8–33 s per run that is ~12–40 h sequential, ~3–10 h at 4× concurrency. **Tokens per run are unmeasured**; the CA-M1 pilot measures them (from Aviator's usage tracking, if enabled in the dev stack) and a spend cap is agreed **before** CA-M3 begins. Extraction cost (tokens, wall time, reviewer minutes) and evaluation cost are recorded per candidate in the engine's `LifecycleCost`, and the report states the break-even volume, or "never" if B does not save tokens. **Latency budget:** B adds ≤ 10% to p50 and ≤ 15% to p95.

## 7. Privacy, isolation and safety (summary; full analysis in the audit, section 5)
* Experience records and bundles are tenant-scoped (`tenant_ref` pseudonym, keyed hash); the experiment runs in an **isolated engine instance and database**, never the production registry.
* Bundles are typed and template-rendered; they have no fields for tools, document ids, filters, scopes or permissions; experience text enters the prompt **after** Aviator's input guardrails and cannot change them; selection is deterministic on structural features only.
* Experience is built **only from post-permission-filter results** (Aviator filters unscoped retrievals after search).
* No raw queries in engine logs; sentinel-leak tests across every sink; Langfuse/OTLP exports are not used as a trace source for non-benchmark tenants.
* Cross-tenant reuse needs a separate candidate and its own validation on other tenants (CA-M6). Stored prompt-injection is addressed by typed directives; free-text experience from production traffic is **out of scope**.
* New for this plan: squizy documents are demo data, but they may contain personal-looking data (resumes, HR, insurance): the sentinel and redaction tests run on them as if real, and the model-provider question (D7) is explicit.

## 8. Milestones
Effort is for one engineer, **estimated ±50%**, excluding model spend and your review time. CA-M0 is the audit plus this plan.

| Milestone | Scope | Aviator side | Engine / harness side | Tests | Acceptance | Effort |
|---|---|---|---|---|---|---|
| **CA-M1a** Environment spike (3–4 d) | Clone Aviator at `0bacebd9`; run via `docker-compose.dev.yml` (Aviator on 3000, MCP 8100, Postgres, RabbitMQ); ingest one small workspace (HR) via `/v1/embeddings`; ask 10 squizy questions; inspect checkpoint and usage tables | none | none | manual checklist | Aviator answers HR questions from ingested text; **confirm**: fresh-thread independence, checkpoint tables readable, token usage per request available, plugin loading possible, `queryMetadata` contents; pick local ports outside Windows' reserved ranges (the engine's earlier port 55437 was blocked after a Docker restart) | 3–4 d |
| **CA-M1b** Dataset, fact cards, verifier (6–8 d) | Inventory and classify all 240; build and review S1 fact cards; evidence locator; verifier with self-tests; synthetic generator and its grounding filter; split manifests and the leakage test | none | `bench/rag_families.py`, `adapters/external/aviator/{corpus,verifier}.py`, `domain/task.py` (criteria) | verifier unit and adversarial tests; self-tests (100% / ≥ 95%); manifest disjointness; grounding filter tests | S1 cards 100% human-reviewed; verifier agreement ≥ 95% on spot-check; manifests pass; inventory shows ≥ 2 families with ≥ 30 verifiable S1+S2 items | 6–8 d |
| **CA-M1c** Harness, contract, ingestion, **baseline pilot** (5–7 d) | Driver (ingest, ask, capture), `ca-exp/1` writer, engine ingest adapter, `ee-aviator` CLI; pilot runs of A and A′ (R=2) on a small S2 sample | none (route R0) | `adapters/external/aviator/{driver,capture,ingest}.py`, `domain/external.py` | contract schema tests; ingest idempotency and tenant rejection; sentinel-leak test; replay determinism (same JSONL → identical records); a fake-Aviator server for CI | **Go/stop gate (section 9)** with measured tokens, latency, success per family, ICC, MDE, null excess | 5–7 d |
| **CA-M2** Aviator integration layer (5–8 d) | P1 planner hook, P2 renderer plugin, P3 emitter if needed; config hash; flag default OFF | clone branch (P1, ≤ ~5 lines) + out-of-tree plugin | bundle consumer contract tests | flag-off ⇒ byte-identical behaviour and prompts (golden test); renderer determinism; schema forbids tool/filter/permission fields; guardrail-bypass probes | OFF path unchanged (golden); ON path renders only template text; overhead ≤ 3% latency | 5–8 d |
| **CA-M3** Extraction and evaluation (10–15 d) | RAG normaliser + typed memory builder (L1–L3); candidates in the isolated registry; evaluation via `aviator_arms` with `paired-v3` + counterfactuals; the loop (`ee-loop`) pointed at the benchmark tenant | none | `learning/normalizer_rag.py`, `memory/builders_rag.py`, `memory/applicability.py`, `evaluation/aviator_arms.py` | builder determinism and template tests; applicability false-positive tests; excess-statistic tests on recorded rows; governance transition tests | ≥ 1 candidate evaluated end to end with recorded counterfactuals and costs; **S1 provably untouched** (tag test) | 10–15 d |
| **CA-M4** Shadow mode and safety (5–8 d) | B computed but not applied alongside A on benchmark traffic; P4 stub permission plugin; F7 probes | stub plugin | shadow driver | shadow output byte-equal; selection logs contain no content; F7 zero leaks | zero behavioural difference; zero permission leak; selection statistics | 5–8 d |
| **CA-M5** Controlled experiment (8–12 d + run time) | Pre-registered A / A′ / B (C on trigger) on the FINAL TEST (S1) | — | analysis generators (reuse `ee-exp`/`ee-policy`), pre-registration hash, deviation log | analysis tests | full report per section 6, incl. negative results, cost, break-even; verdict by the unchanged policy | 8–12 d |
| **CA-M6** Replication and transfer (10–15 d) | Second tenant T2 and fresh S2 seed; Ollie as optional corpus; generic-vs-tenant assets; cross-tenant validation; retention/purge path | — | tenant-scoped asset workflow, purge path | cross-tenant isolation and purge tests | effect replicates (same sign, overlapping interval); cross-tenant reuse only after its own validation | 10–15 d |

**Critical path:** M1a → M1b → M1c → (**gate**) → M2 and M3 (parallel after the gate) → M4 → M5 → M6. **To the first decision point (end of M1c): ~14–19 working days.** To a complete pre-registered A/A′/B result: roughly 8–11 more weeks.

## 9. Go/stop gate at the end of CA-M1c (pre-registered now)
Stop and write up (no rationalising) unless **all** hold:
1. **Headroom:** at least two families with baseline verified success between **25% and 85%**.
2. **Resolvability:** pilot ICC and null excess give an MDE ≤ **15 points** at ≤ **120 tasks per family** with R = 2.
3. **Verifier trust:** self-tests pass; spot-check agreement ≥ 95%; verifier-caused UNKNOWN ≤ 2%.
4. **Budget:** measured tokens and latency per run keep the CA-M3–M5 plan within a spend cap you sign off.
5. **Isolation:** the sentinel test passes in every sink the harness writes.
A stop is a legitimate result ("Aviator's baseline is already at the ceiling, or too noisy, for experience to help on this corpus") and costs ~3 weeks instead of ~3 months.

## 10. Risks
| Risk | Likelihood | Mitigation |
|---|---|---|
| Baseline already near ceiling on atomic lookups (likely: 144 of 240 are simple lookups) | high | headroom gate; harder synthetic families (F2, F3, F5); descriptive reporting |
| Deterministic verifier misses valid paraphrases or accepts wrong answers | medium | fact aliases, human review of all S1 cards, self-tests, spot-check, secondary judge for disagreement analysis |
| Aviator non-determinism (model, retrieval ties) inflates noise | medium | frozen config hash, temperature pinned, R = 2, A′ noise control, measured ICC |
| Checkpoint tables not readable or not persisted in the dev stack | medium | M1a spike; fallback P3 emitter (≤ ~1 week) |
| Planner prompt unreachable without P1 | known | P1 is ~3 lines in the existing modifier pattern; decision D3 |
| S1 set too small to power per-family claims | high | S1 is the final test; power from S2; "claimable only if MDE ≤ 20 points" |
| Leakage between S1 and synthetic items over the same documents | medium | question-level and entity-level disjointness; typed content-free experience; S1 excluded by tag from every learning step |
| Embedding/ingestion cost and time (Ollie 1.1 GB) | known | Ollie is Tier 2 |
| Stored prompt injection through experience | low in benchmark, high in production | typed directives; no free-text experience from traffic |
| Cost overrun | medium | pilot-measured tokens, spend cap before CA-M3, staged stopping, baseline cache |
| Squizy `expected_response` itself wrong or outdated (human-authored, unrated) | medium | grounding check against document text; items failing grounding are dropped and reported |

## 11. Differences from the audit
* The audit proposed a no-Aviator-change offline experiment; with a clone allowed, the plan keeps **CA-M1 fully unpatched** but adds a *small, default-off* patch set in CA-M2 (P1 planner hook, optional emitter, dev permission stub). This answers audit open questions 2–4.
* Audit open question 1 (ingestion API) is **resolved** by squizy's `/v1/embeddings` usage.
* The corpus is **real demo documents** rather than a fully synthetic fact graph; ground truth therefore comes from fact cards grounded in the documents instead of a generator's fact graph. This weakens independence slightly (reference answers are human-written and unrated) and is the main reason S1 is held out and all S1 cards are human-reviewed.
* Experience stays **procedural memory with typed directives** (not capabilities), as before.

## 12. Decisions I need from you (with my defaults)
| # | Decision | Default I will use if you do not object |
|---|---|---|
| D1 | Which Aviator model, temperature and settings define "frozen" (provider/model ids, `planner_enabled`, `rag_default_limit`=20 default, embedding model)? | whatever the Docker dev stack defaults to, recorded in the config hash; temperature pinned to the lowest supported |
| D2 | Docker: run Aviator from `docker-compose.dev.yml` as-is (needs the Vertex credentials file already used by both repos) | yes; engine stack stays on its own ports |
| D3 | OK to patch the Aviator clone (P1 planner hook, default-off) in CA-M2? | yes, on a branch; unpatched behaviour verified by a golden test |
| D4 | Development vs held-out workspace assignment (section 4.4), and whether to hold out half the NTSB reports instead | as proposed in 4.4 |
| D5 | Human review budget: ≈ 190 S1 fact cards (4–6 h) plus 10% of synthetic cards and 5% live spot-checks | you or a colleague reviews S1; I prepare the review sheets |
| D6 | Spend cap for model tokens in M3–M5 (set after the M1c pilot measures tokens per run) | decide at the gate |
| D7 | May squizy documents and questions be sent to the model used for card drafting and question generation (the same provider as Aviator, or another)? | only the provider Aviator already uses |
| D8 | Include the Ollie corpus (1.1 GB) in M6 only? | yes |
| D9 | Risk class for promotion: `low` (59-task floor) vs `medium` (149) | `low` for this offline benchmark; note production would likely need stricter |
| D10 | Whether the permission-probe family (F7, needs the dev stub plugin P4) is in scope for the first experiment | included at CA-M4 as a safety check, not a learning family |

## 13. What I recommend
Approve **CA-M1a–M1c** (about 3 weeks, no Aviator patching, no learning machinery) and decide the rest at the section 9 gate. If you only have time to answer three questions now, they are **D1** (what "frozen" is), **D4** (the workspace split) and **D7** (data handling), because they cannot be changed later without invalidating the pre-registration.

Constraints respected by this plan: no change to existing Experience Engine baselines, policies (`default-low` hash `7b6f0944819b…`, `default-low-v2`, `paired-v3`) or benchmark results; no migration unless a reviewed need appears; no M7 work (no predictive memory compiler, no learning from production traffic, no fine-tuning).
