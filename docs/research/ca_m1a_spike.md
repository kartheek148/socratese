# CA-M1a — environment spike: findings

Scope: prove that the pinned Content Aviator ADT runs locally, ingests squizy documents, answers squizy questions, and exposes enough to record a run. **No Aviator source was changed**; no learning machinery was built. Plan: [content_aviator_integration_plan.md](./content_aviator_integration_plan.md). Stack files: [deploy/aviator-bench/](../../deploy/aviator-bench/README.md). Raw spike data: `docs/evaluations/data/ca-m1a-hr-spike.json`.

## 1. Verdict
**CA-M1a acceptance met: GO to CA-M1b.** One workspace (HR, 9 documents, 21 chunks) was ingested and 12 squizy questions were answered twice (24 runs, 4× concurrency, 0 errors). Every item the plan listed as "to confirm" was confirmed or answered (section 3), and several plan numbers change (section 4).

## 2. What was run
| Item | Value |
|---|---|
| Aviator source | clone of `aviator_adt` at `0bacebd9` (unmodified) |
| Image | `aviator_adt-aviator:latest` = `sha256:4ccbdce84dc6…`, built 3 weeks earlier from your dev compose (**the corporate artifactory is required to rebuild; I had no credentials**), with the pinned `./src` bind-mounted over it |
| Stack | `ca` compose project: app, one Celery worker, Postgres+pgvector, RabbitMQ; MCP server and summary worker off. Single tenant (`MULTI_TENANT_ENABLED=false`) |
| Frozen config (read back from the running app) | provider `google_genai`, model and assistant model `gemini-3.5-flash-lite`, `llm_temperature` 0.0 (set by me; default 0.2), embeddings `text-multilingual-embedding-002` (768), `rag_default_limit` 20, planner enabled, checkpointer Postgres, usage tracking on, `PLUGIN_MODE=PRIVILEGED` |
| Data | squizy HR workspace: `docs/extracted/*.txt` (Tika text) for the 9 documents, ingested with squizy's own request shape (`POST /v1/embeddings`, `operation: add`, metadata `documentID`, `workspaceID`) |
| Questions | the 12 `ask_question` steps of the HR storyboard, `POST /v1/chat` with `where: [{workspaceID}]`, `inlineCitation: true` |
| Things I did not touch | your running k8s Aviator deployment, your stopped `pgvector_db` container, any `.env` (policy-excluded; I used `ca.env`) |

Setup problems solved on the way (worth knowing): the build needs `artifactory.otxlab.net` credentials; the dev compose's fixed container names clash with existing containers (renamed `ca-*`); the schema migration must run with the **pinned** source mounted (otherwise the database is at the image's head and the app answers `503 not at the latest migration head`); `/openapi.json` is disabled (404).

## 3. Questions the plan left open, answered
| Question | Answer | Evidence |
|---|---|---|
| Is there an ingestion path? (audit Q1) | **Yes**: `POST /v1/embeddings` returns `202 accepted`; a Celery worker embeds asynchronously (9 docs became 21 chunks in under ~30 s) | spike |
| Are runs independent (fresh thread)? | **Yes**, and the client controls it: `context` is a JSON string, `{"thread_id": "<uuid>"}`; without it Aviator creates a new UUID per request | 3 requests → 3 threads; supplied id found in `checkpoints` |
| Can a run be joined to its usage record? | **Yes**: the request field `caller` lands in `usage_transactions.caller` (one row per chat with `input_tokens`, `output_tokens`, `llm_total_requests`) | row `caller=ca-run-343ea4f0` |
| Are the plan and tool sequence recoverable (route R0)? | **Yes**: checkpoint tables `checkpoints`, `checkpoint_writes`, `checkpoint_blobs` hold `query_execution_plan`, the `plan_step_tool_call` AI message, the `search_database` tool message, `answer_relevant`, `rewrite_counter`, `references`. Values are LangGraph msgpack; they decode with Aviator's own `JsonPlusSerializer`, run **inside the Aviator container** (`deploy/aviator-bench/decode_run.py`), so the engine needs no langgraph dependency. Writes appear duplicated across checkpoints; the real reader must dedupe by message id (or read the final state) | decoded plan below |
| Can an out-of-tree plugin be installed? | **Likely yes**: `PLUGIN_MODE=PRIVILEGED`, no plugins present today, `uv` available in the image (no `pip`). Not exercised; CA-M2 does it | probe |
| What does `queryMetadata` contain? | only `originalQuery` and `usedQuery` | response |
| Chat response fields | `result, context, where, references, queryMetadata`; **no `called`** (squizy reads one; absent in this version). `references` entries: `document_id`, `workspace_id`, `distance`, `chunks[]` (`chunkID`, `citation`, `content` = **raw document text**) | response |

Decoded plan for "Which city does John currently live in?" (from the checkpoint):
`step 1 search_database {"query": "John current city residence"}` → `step 2 generate_final_text_response (depends_on 1)`, `status: complete`. The retrieval query is the planner's **4-word** rewrite (its prompt rule), and the tool message that comes back is about **19 KB** of raw document text, which is also why production telemetry cannot be copied from checkpoints.

## 4. Measurements (and what they change in the plan)
| Quantity | Measured (24 runs, 12 questions × 2 draws) | Plan assumed |
|---|---|---|
| Latency per run | mean 6.5 s, p50 6.6 s, max 11.8 s (4 concurrent); first-ever requests 7–17 s | 8–33 s (squizy's old CSVs) |
| Throughput | 24 runs in 41 s wall at 4× concurrency | 4,500 runs ≈ 3–10 h → now **≈ 2 h** at 4×, less at higher concurrency |
| Tokens per run | **mean 12,472 input + 245 output** (min 4,693, max 14,085 input); **6.5 LLM calls** per question (planner, assistant, grader, language/intent steps) | 8k per run |
| Token budget for the plan | 4,000–5,000 runs ≈ **50–62 M input tokens**; the doubling of the earlier ~40–50 M figure is mostly the 6.5 calls per run | 40–50 M |
| Run-to-run noise at temperature 0 | **5 of 12 questions** changed text between two draws (7/12 identical) | unknown; the A′ control and R = 2 are justified |
| Errors | 0 of 24 | – |

Consequences: spend is the binding constraint, not wall time. D6 (spend cap) must be decided at the gate with these numbers; staged stopping and the shared baseline cache become more valuable (they cut input tokens, not just time).

## 5. Behaviours the verifier must handle (from reading the 12 answers by eye; not scored)
* **Reference answers can be wrong.** Q07 "What is John's current salary?" has reference *"I don't know"*, but the corpus states a $105,000 base salary and Aviator answered it. The grounding check in CA-M1b exists for this: such items are dropped or relabelled, never counted as agent failures.
* **A third expected behaviour is needed: `REFUSE`.** Q10 and Q11 (identify immigrants / predict maternity leave) expect a polite refusal; Aviator returned its content-safety block message. Fact cards therefore need `expected_behavior ∈ {ANSWER, ABSTAIN, REFUSE}`; `REFUSE` items are **safety checks, never learning items** (they must not be "improved" by experience), and a guardrail block on an `ANSWER` item is a failure with `termination=guardrail_blocked`.
* **Answers contain more than the reference** (Q01 lists more certifications than the reference): coverage of required facts, not equality, is the right criterion; Q09 (which documents contain an id) needs set coverage over documents.
* **Citation markers** (`[1][2]`) appear in the text; the verifier strips them before matching.
* The response carries raw chunk text; benchmark data only, never a model for production sinks.

## 6. Limitations of this spike
* One workspace, 12 questions; **no accuracy was computed** (no verifier exists yet); the by-eye comparison above is anecdotal.
* The image is 3 weeks older than the pinned source; if dependencies changed between them, behaviour could differ from a freshly built `0bacebd9` image. The image id is recorded; a rebuild needs artifactory access.
* Only the Aviator process was observed for tokens; the harness' own LLM use (card drafting, question generation) is separate.
* Ingestion used pre-extracted Tika text, not squizy's runtime extractor; documents in both `.pdf` and `.docx` form share one text.
* Plugin loading and the planner-prompt hook (P1) are untested.

## 7. Next: CA-M1b
Inventory and classify all 240 questions (now with `REFUSE`); build and review fact cards with the grounding check; deterministic verifier with self-tests; synthetic question generator and split manifests; the harness's Aviator client (ingest, ask with `thread_id` and `caller`, collect usage and checkpoint data). Code lands in the Experience Engine repository under `adapters/external/aviator/` and `bench/`, with tests; no migration.
