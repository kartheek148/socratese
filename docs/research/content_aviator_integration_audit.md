# Experience Engine × Content Aviator ADT — Phase 0 integration audit

**Status: audit and design only.** No application code, migration, dependency, baseline or promotion policy was changed in either repository; the only file written is this document. Milestones below are named **CA-M0…CA-M6** so they do not collide with the Experience Engine's own M-numbering (its last milestone is M6.7, [evaluations/gate-calibration-report.md](../evaluations/gate-calibration-report.md)).

## 0. Method, evidence quality and what was not done
* **Repositories read:** Content Aviator ADT at `/home/kartheek/adt/aviator_adt` (git `0bacebd9`, "Enhance assistant execution flow with tool catalog support"), referred to below as `aviator_adt/…`; this repository at the current `main`.
* **How facts were gathered.** Three read-only explorers surveyed the Aviator code (lifecycle and streaming; retrieval, tenancy and permissions; tools, guardrails, observability and tests); I read the Experience Engine side myself. I re-read the Aviator sources behind every claim that a design decision depends on and marked them **[verified]**: planner schema and prompt, plugin hooks, grader node, prompt loader, chat request/response models. Remaining Aviator line references come from the explorers and are marked **[reported]**; treat them as pointers to confirm in CA-M1, not as established fact.
* **Not done:** Aviator was **not run** (no service, database, vector store or model was started), `.env` and credential files in that repository were deliberately not opened, `Aviator-Logging-Layout.docx` was not read, and the remote `adt_eval` project referenced by `.gitlab-ci-adt-eval.yml` is not in the repository, so its datasets and judges are unknown. Anything about ingesting a benchmark corpus into Aviator is an **assumption** until CA-M1 confirms the public embedding/ingestion API.
* **All token, run-count and effort numbers in sections 5 and 7 are planning estimates**, derived from the Experience Engine's measured costs, not Aviator measurements. CA-M1 replaces them with measured values.

## 1. Executive summary and recommendation
Content Aviator is a good *real* environment for the question "does accumulated experience improve later agent performance?": it has a tool-using planner/ReAct graph with a multi-stage retrieval tool, tenant-scoped storage, a permission plugin on the retrieval path and a public chat API that returns the final answer with references. It is also a harder environment than the filesystem sandbox the Experience Engine has been validated on, in three ways that shape the plan:

1. **Outcomes are not environment state.** The Experience Engine verifies from environment evidence (a file snapshot). A RAG answer has no such state; verification has to come from a *synthetic corpus with programmatic ground truth* (gold answer, gold evidence set, expected abstention), never from the agent's `hasAnswer` flag or its LLM grader.
2. **Aviator already encodes procedural knowledge** (planner decomposition rules, two-stage retrieval, one rewrite retry). Learnable experience must beat a tuned baseline, so headroom is uncertain and must be measured before committing.
3. **Experience-derived text is a new prompt-injection and privacy surface** inside an enterprise multi-tenant system.

**Smallest viable path:** an *offline* experiment needs **no Aviator code change**: a harness drives the public `/v1/chat` API with fresh threads against a synthetic benchmark tenant; the Experience Engine ingests the records through an adapter, extracts procedural-memory candidates, and evaluates them with the unchanged `paired-v3` machinery. The assisted arm can be delivered by an out-of-tree plugin using Aviator's existing `aviator.prompt_modifiers` entry point and the per-request `extensions` field (section 6). Observability of the intermediate steps (plan, retrieval, tools) is the one real gap and is deferred to CA-M2 behind an explicit decision.

**Recommendation: conditional GO for CA-M1 (offline trace ingestion, benchmark adapter and headroom/noise pilot); NO-GO for shadow mode, production wiring or any experience reaching real tenant traffic** until CA-M3/CA-M5 produce evidence. Pre-registered continue/stop criteria for CA-M1 are in section 9.

## 2. Phase 1 — repository and architecture audit

### 2.1 Content Aviator ADT (`aviator_adt/`)
| # | Topic | Findings | Evidence |
|---|---|---|---|
| 1 | Agent lifecycle and graph entry | `langgraph.json` exposes `aviator.graph:create_state_graph` as graph `agent`. A `StateGraph(StateModel)` has nodes `INIT`, `MANAGE_MESSAGE_HISTORY`, `QUERY_SCREENING` (parallel, then join), `ASSISTANT`, `TOOL_NODE`, `REWRITE_QUESTION`, `GRADE_ANSWER`, `POST_PROCESSING`, `EXTRACT_REFERENCES`, `END_TOOL_RESPONSE`. State carries messages, user, `where` filters, query, references, answer flags, plugin `extensions`, planner state. Checkpointer is in-memory or tenant-aware Postgres. | `langgraph.json`; `src/aviator/graph.py` 543-603, `models.py` `StateModel`, `services/checkpointer.py` [reported]; topology diagram **[verified]** in `docs/dev/assistant-node-orchestrator-planner-overview.md` |
| 2 | Task execution lifecycle | One chat turn = one task. `POST /v1/chat` (auth → thread resolution → filter/mention resolution → `graph.ainvoke` → response mapping → usage tracking). Thread id is client-provided or a new UUID; internal key `thread_id:userid`. There is no client-selected "assistant id" in this flow; model and prompts come from settings and prompt files. | `src/aviator/api/v1.py` 437-452, 472-680, 507-510, 601-615 [reported] |
| 3 | Retrieval entry points | RAG tool (`tools/rag.py`) is shared by the graph tool and a direct context API. Two stages: stage 1 selects candidate documents, stage 2 searches chunks restricted to those documents; chunks are deduplicated, sorted by distance, budgeted by context size, grouped by document. PGVector cosine search via `asimilarity_search_with_relevance_scores`; `k` from `rag_default_limit`. No reranker and no lexical scoring. Query rewriting with workspace background exists; no decomposition inside the retriever. | `tools/rag.py` 344-368, 606-699, 977-1070; `vector_store/adapters/pgvector.py` 170-249 [reported] |
| 3b | Planner (decomposition lives here) | An optional planner (`chat_settings.planner_enabled`) emits an `ExecutionPlan` of `PlannedStep`s (`tool_name`, `tool_args`, `depends_on`, `reason`) with `status` complete/partial and `include_tool_catalog`. Its prompt hard-codes: one retrieval step per entity/attribute, dependent steps with `depends_on`, **queries of at most 4 words**, **at most 7 steps**. The dispatcher executes steps one at a time, parallelising a leading run of independent steps. | **[verified]** `src/aviator/planner_models.py`, `src/aviator/prompts/planner.md`, `docs/dev/assistant-node-orchestrator-planner-overview.md`, `src/aviator/settings_modules/chat_settings.py:48`; the explorer's "no decomposition found" referred to `rag.py` only |
| 4 | Retrieval metadata and filtering | Native vector columns `workspace_id`, `document_id`, `text_hash`; everything else in JSONB `langchain_metadata`. Filters are Mongo-style (`$eq/$in/$ne/$contains/$and/$or`). **Request/state scope is authoritative; LLM-proposed clauses are a fallback and can only add limited conditions** when a scope exists. Search filters are built service-side from state and tool clauses plus plugin search-filter extensions. | `utils/search_filter.py` 32-110, 194-268; `tools/rag.py` 285-321, 450-468 [reported] |
| 5 | Tool invocation and results | Tools assembled **per request** (built-ins, tenant MCP tools, plugin tool modifiers, request skills). `ToolNode` with `RetryPolicy(max_attempts=3)`; one LLM-assisted argument repair on validation error. No general tool-result size limit evident; `tool_wrapper` logs tool arguments. MCP server (`mcp/server`) and A2A (`a2a/`) exist. | `graph.py` 406-453, 1450-1573 [reported] |
| 6 | Where outcomes can be captured | (a) `/v1/chat` response: `result`, `references` (grouped by document/workspace), `where`, `queryMetadata`, `hasAnswer` (optional, `includeAnswerFlag`). (b) Usage tracking: token and document/chunk counts per transaction. (c) Langfuse trace per request (raw input and output). (d) OTLP spans. **The response does not expose the plan, retrieval stages or tool sequence.** | **[verified]** `models.py` `ChatRequestModel`/`ChatResponseModel`; usage and Langfuse [reported] `services/usage_tracking/*`, `api/v1.py` 577-587, 729-736 |
| 7 | Tracing, metrics, observability | OTLP exporter when `OTEL_EXPORTER_OTLP_ENDPOINT` is set; Langfuse callbacks; FastAPI metrics; guardrail counters and latency histograms; structured retrieval events (query **hash**, limit, filter-field count, stage, duration, result counts). A "search executed" stream message includes the **raw query** and Langfuse receives raw human input. | `main.py` 74-95, 396-397; `utils/langfuse.py`; `tools/rag.py` 609-628, 930-1012; `logs/redaction.py` 13-49 [reported] |
| 8 | Streaming vs non-streaming | Non-streaming: `/v1/chat` via `graph.ainvoke`. Streaming: `/v1/chat/completions` (SSE, OpenAI-compatible chunks plus optional Aviator metadata) through `stream_chat_events`, consuming LangGraph `updates/values/messages/custom` modes; errors emitted as events; usage finalised separately. Both paths end with a known final state. | `api/v1.py` 746-780, 864-1088; `api/chat_stream.py` [reported] |
| 9 | Tenant identity and isolation | Tenant comes from the authenticated user (`user["tenantId"]`) via an auth **plugin** (a dev-only bypass can accept a `tenantid` header). Storage isolation is **schema-per-tenant** (own vector table and indexes), not a tenant column; checkpointer routed to the tenant schema; tenant id bound into the logging context. | `api/auth.py` 24-77; `api/v1.py` 549-567, 591-610; `services/tenant.py` 27-153; `logs/context.py` 138-150 [reported]; `docs/dev/multi_tenancy.md` |
| 10 | Permission enforcement | Content-system **permission plugin** runs *before* vector search when document ids are explicitly scoped (allowed ids are inserted into the DB filter; fails closed when the plugin is missing). For unscoped similarity search, results are **filtered after retrieval**, so unauthorised candidates are fetched internally before removal. Any tool that queries the vector store without this shared path would bypass ACLs. | `tools/rag.py` 126-164, 720-745; `services/permissions.py` 44-101 [reported] |
| 11 | Existing extension points | **[verified]** Entry-point groups: `aviator.prompt_modifiers` (called with `prompt_name`, `template`, `state`, `config`; call sites for `primary_assistant_prompt`, `grade_prompt`, `rewrite_prompt` only), `aviator.tool_modifiers`, `aviator.search_filter_extensions`, `aviator.graph_extensions` (requires `PLUGIN_MODE=PRIVILEGED`), auth and permission handlers. `extensions` on the chat request is "integration-owned JSON exposed to plugins through `state.extensions`". Middleware registry with an allow-list (`MIDDLEWARES_ENABLED`). `bypass_plugins` can skip modifiers when `bypass_plugin_enabled`. **The planner and its prompt are not reachable by a plugin**: prompts are read from files with provider/model fallback and no per-tenant or per-request override. | `src/aviator/plugins.py` 72-239; `graph.py` 1224, 1264, 1694; `services/prompts_loader.py` 80-150; `models.py` `AviatorExtensionRequest`; `middlewares/registry.py` 23-108 |
| 12 | Testing and benchmark infrastructure | `tests/` by area (api, tools, vector_store, guardrails, mcp_server, a2a, callbacks, services, integration, migration). `tests/conftest.py` selects in-memory vector store and checkpointer, stubs guardrail decisions and provides a `ScriptedLLM`; no single fixture stands up the whole agent with both a fake LLM and fake store. The CI eval pipeline (`.gitlab-ci-adt-eval.yml`) runs a **remote** `adt_eval` CLI against a deployed service and gates on pass percentage using fields `actual_input/actual_output/expected_output/score/success`; judges and datasets are outside this repository. Only in-repo benchmark script: `tests/scripts/benchmark_halfvec_ab.py`. | `tests/conftest.py` 8-106; `.gitlab-ci-adt-eval.yml` 1-249 [reported] |

Other facts that matter for design: Python `>=3.13`; dev services are PostgreSQL, RabbitMQ and Celery (and Pub/Sub compose file); I found no general-purpose application event bus. Guardrails (bias, prompt injection, tool disclosure) are **input-stage only**; per `docs/dev/middleware.md` there are no guardrails on tool outputs or final answers and direct chat is not protected **[reported]**. The graph's `GRADE_ANSWER` node is an LLM judge of whether the context supports the answer and **fails open** on provider errors **[verified]**, so it is a behavioural component, not a verifier.

### 2.2 Experience Engine (this repository)
| # | Topic | Findings | Evidence |
|---|---|---|---|
| 1 | Task and experiment APIs | HTTP `api/1`: `POST /v1/tasks` (**executes** a `TaskSpec` inside the engine through the production path), `GET /v1/runs/{id}`, assets list and rollback, learning-cycle requests. No endpoint accepts a run that was executed elsewhere. CLIs: `ee-bench`, `ee-exp`, `ee-eval`, `ee-gov`, `ee-loop`, `ee-policy`, `ee-api`. | `api/app.py` 105-190; `ports/api.py` |
| 2 | Environment abstraction | `EnvironmentSession` (tools gateway + `snapshot() -> Mapping[path, content]` used as verification evidence); `OutcomeVerifier.verify(task, snapshot)`; `ArmRunner = Callable[[BenchTask], ArmOutcome]`. The `BenchTask` carries a filesystem `EnvironmentSpec`. | `ports/tools.py`, `ports/verifier.py`, `evaluation/arms.py` 37-63, `bench/dataset.py` 179 |
| 3 | Experience / memory representation | `RunRecord`, append-only `TraceEvent` (bounded metrics, payloads as tenant-scoped content-addressed artifact refs, redaction), `RunOutcome` (verifier-derived `VERIFIED_SUCCESS/FAILURE/PARTIAL/UNKNOWN`), `Trajectory` of normalised steps (`<tool>:<path role>` tokens), `ExperienceCase` (eligibility rule 9). Assets: executable `CapabilityDefinition` (closed DSL) and `MemoryDefinition` (`EPISODIC`/`CONSOLIDATED`/`PROCEDURAL`; free text ≤ 6,000 chars; typed applicability and exclusion conditions; provenance; content hash). | `domain/run.py`, `trace.py`, `outcome.py`, `experience.py`, `memory.py`, `capability.py`; `learning/normalizer.py` |
| 4 | Candidate discovery and validation | Collector → trajectories → contrastive findings → compiler (capabilities) and memory builders; candidates start `CANDIDATE`, untrusted. Eligible only from the `DISCOVERY` split, verified outcomes, not capability-assisted. Validation by the evaluation engine over source-replay, held-out, transfer and negative suites with arms as callables. | `learning/*`, `memory/builders.py`, `domain/experience.py` `classify_eligibility`, `evaluation/engine.py` |
| 5 | Evaluation and promotion lifecycle | `CANDIDATE → VALIDATING → APPROVED → SHADOW → CANARY → ACTIVE → ROLLED_BACK/REJECTED`; generic `GovernedRegistry[D]`; policies `default-*`, `default-*-v2`, `paired-v3` (opt-in; pinned hashes); sized shadow/canary; automated loop (`ee-loop`) with a journal; rollback. | `governance/registry.py`, `evaluation/risk_policy.py`, `automation/*` |
| 6 | Registry and retrieval interfaces | Registry store ports (`ports/registry.py`) with pointers per asset; memory selection is **deterministic applicability, never similarity** (`memory/applicability.py`); injection appends text to the system prompt of every model call (`memory/inject.py`). | `ports/registry.py`, `memory/*` |
| 7 | Tenant / scoping | `tenant_id` on every table and event; artifact store tenant-scoped; API keys map to one tenant, tenant never taken from the request body; **application-level isolation only** (no row-level security; decided in M1 scoping). | `adapters/db/tables.py`, `api/auth.py` |
| 8 | Filesystem-environment assumptions | Closed vocabularies: three approved tools (`list_files`, `read_file`, `set_json_value`), `PathRole ∈ {log, infra, config}`, four success-criterion kinds that are all config-file checks, applicability kinds `task_family_is / tools_available / file_role_present / risk_level_at_most`, a compiler and normaliser built on those. | `capabilities/tools.py` 20-33; `domain/capability.py` 62-66, 189-206; `domain/task.py` 35-70; `learning/compiler.py` 162-218 |
| 9 | Reusable without modification | Governance and lifecycle (`GovernedRegistry`, transitions, audit), `paired-v3` and earlier policies, the paired/bootstrap/Holm analysis, `power`/`noise`/OC tools, baseline cache (shared draws), sequential stopping, drift monitor and controller (for arm C), outbox/consumer idempotency, artifacts and redaction, the loop journal, the `ArmRunner` seam, the API auth model. |  |
| 10 | Coupling that blocks an external agent | See 2.3. |  |

### 2.3 Couplings that prevent a direct integration (all additive to fix; none requires redesign)
| # | Coupling | Consequence | Smallest fix |
|---|---|---|---|
| C1 | `TaskSpec.success_criteria` is a closed discriminated union of four config-file criteria (`domain/task.py`). | A RAG task cannot be expressed. | Add criterion kinds for RAG (`answer_matches`, `evidence_cited`, `abstain_expected`, `forbidden_absent`); additive union members. |
| C2 | Verification consumes a **path → content snapshot**. | No environment state for RAG. | Reuse the protocol unchanged: the adapter builds the snapshot from the recorded response (`answer.txt`, `citations.json`); gold labels stay evaluator-side. |
| C3 | No ingestion path for externally executed runs; `POST /v1/tasks` executes inside the engine. | Aviator's runs cannot be recorded. | New adapter writes `RunRecord/TraceEvent/RunOutcome` through the existing store ports and raises the existing `execution.completed` outbox event; no existing endpoint changes. |
| C4 | Executable capabilities: DSL tools, `PathRole` and `SelectPath` are file-specific; compiler and normaliser tokenise `<tool>:<path role>`. | Capabilities cannot represent RAG procedures. | **Do not use capabilities in the first experiment.** Use `MemoryDefinition` (advisory procedural text), which does not need the DSL; a RAG normaliser and builder are new modules. |
| C5 | `BenchTask.environment` is a filesystem `EnvironmentSpec`. | Engine task container assumes files. | Carry corpus/tenant references in `TaskSpec.inputs`/`context_refs` with an empty environment; the evaluation engine only calls `ArmRunner(task)`. |
| C6 | Memory content is free text (≤ 6,000 chars) injected verbatim. | A stored-prompt-injection surface. | RAG memory is **rendered from typed fields** (section 3.3), never copied from model output. |
| C7 | Eligibility ties learning to the `DISCOVERY` split tag. | Splits must be real tags on ingested runs. | Natural fit: ingest with `tags.dataset_split`. |
| C8 | Calibration (`paired-v3` null rates, ICC) was measured for one model on the filesystem environment. | Thresholds may not transfer. | Re-measure with `ee-policy noise` on the Aviator pilot before any gate is used (CA-M1). |

## 3. Phase 2 — integration contract

### 3.1 Choice of integration style
| Option | Verdict | Why |
|---|---|---|
| Direct in-process adapter (Aviator imports Experience Engine) | **Rejected** | Violates "no dependency on engine internals"; couples Python/dependency stacks; puts learning in the request path. |
| Experience Engine calls Aviator as its executor (`TaskExecutor`) | **Used for the offline harness only** | Acceptable for experiments: the harness is the caller, Aviator stays unmodified. |
| Asynchronous record ingestion + read-only experience bundles | **Chosen** | Aviator emits vendor-neutral records and never waits; the engine reads them idempotently; experience flows back as a signed, version-pinned manifest that Aviator (or a plugin) consumes. |
| Synchronous API on the request path | **Rejected** | Latency and availability coupling; breaks "execution does not wait for learning". |

Transport staging: **JSON Lines files** (offline; CA-M1/M2) → **HTTP batch POST** to an engine ingest endpoint (shadow mode) → optionally a broker topic (RabbitMQ exists on both sides, but no shared bus is evidenced, so do not assume one).

### 3.2 Contract `ca-exp/1` (events, Aviator → Experience Engine)
Envelope (every record):
```json
{
  "schema": "ca-exp/1",
  "event_id": "uuidv7",
  "type": "task.started",
  "occurred_at": "2026-12-01T14:42:52.394Z",
  "sequence": 3,
  "producer": {"system": "content-aviator", "version": "0bacebd9", "config_hash": "sha256:..."},
  "tenant_ref": "t_8c1f...",          // keyed pseudonym of the Aviator tenant id (HMAC, per deployment)
  "run_ref": "r_...",                 // one task = one run
  "correlation_id": "uuid",
  "experiment": {"id": "exp-001", "arm": "A", "split": "VALIDATION", "seed": 0},
  "privacy_class": "STRUCTURAL",      // STRUCTURAL | TENANT_CONFIDENTIAL | BENCHMARK_PUBLIC
  "payload": {}
}
```
Rules: `event_id` is the idempotency key (consumers dedupe, as the engine already does with `consumed_events`); `sequence` orders records within a run; unknown fields are ignored within a major version, a major bump is a new `schema`; payloads carry **no raw document text, no raw prompts and no free-form model output** (artifact references only, and only for `BENCHMARK_PUBLIC` data); every record carries `config_hash` so a "frozen configuration" can be proven.

| `type` | Emitter | Payload (all bounded, structural) |
|---|---|---|
| `task.started` | Aviator / harness | `family` (benchmark only; `null` in production), `question_shape` {n_tokens, n_entities_est, has_comparison, has_temporal, has_scope_filter, language}, `scope_kind` (none / workspace / documents), `planner_enabled`, `thread_fresh: true`, `risk_level` |
| `retrieval.executed` | Aviator | `stage` (1 or 2), `query_hash` (tenant-keyed), `query_shape`, `rewrite_applied`, `filter_fields` (names, not values), `k`, `threshold`, `n_candidates`, `n_after_permission_filter`, `doc_refs` (keyed pseudonyms of returned document ids), `score_summary` {min, median, max, quantised}, `latency_ms`, `tokens` |
| `tool.executed` | Aviator | `tool_name`, `tool_kind` (builtin / mcp / plugin), `plan_step` {step_id, depends_on, planned: bool}, `args_shape` (names and types only), `ok`, `error_class`, `result_bytes`, `latency_ms`, `tokens` |
| `task.completed` | Aviator | `termination` (answered / declined / guardrail_blocked / recursion_limit / interrupted), `has_answer_flag` (agent self-report, **never** an outcome), `n_references`, `ref_doc_refs`, `plan_status`, `rewrite_count`, `tokens_in`, `tokens_out`, `tool_calls`, `latency_ms`, `model_id`, `prompt_hashes` |
| `task.failed` | Aviator | `error_class` (llm_error / tool_error / timeout / infra / guardrail / unknown), `stage`, `tokens_spent`, `latency_ms` |
| `task.outcome_evaluated` | **Independent verifier** (harness / engine; **not** Aviator) | `status` (`VERIFIED_SUCCESS / FAILURE / PARTIAL / UNKNOWN`), per-criterion results {answer_match, evidence_recall, forbidden_absent, abstain_correct, permission_leak}, `verifier_version`, `gold_set_hash` |
| `experience.proposed` | Engine | `asset_kind=MEMORY`, `asset_id@version`, `family`, `applicability` (typed), `source_run_refs`, `content_hash`, `extraction_tokens` |
| `experience.evaluated` | Engine | `asset_ref`, `policy_name`, `policy_hash`, `verdict`, `report_ref`, `paired_tasks`, `seeds` |
| `experience.decided` | Engine | `asset_ref`, `decision` (`APPROVED / REJECTED / ROLLED_BACK`), `actor`, `reason_code` |

**Outcomes are never self-reported.** `hasAnswer` and the `GRADE_ANSWER` verdict are recorded as *behavioural features*; only `task.outcome_evaluated`, produced from programmatic ground truth, can create `VERIFIED_SUCCESS`/`FAILURE`. `PARTIAL` and `UNKNOWN` are ineligible for learning, exactly as in `classify_eligibility`.

### 3.3 Contract `ca-exp-bundle/1` (experience, Engine → Aviator, read-only)
A pull-based manifest, signed and hash-pinned, scoped to one `tenant_ref` and one `family`; Aviator (or a plugin) never executes anything from it and never receives engine internals:
```json
{
  "schema": "ca-exp-bundle/1", "bundle_id": "...", "tenant_ref": "t_8c1f...",
  "issued_at": "...", "expires_at": "...", "registry_state": "ACTIVE|EXPERIMENTAL",
  "items": [{
    "item_id": "mem_proc_multihop@3", "content_hash": "sha256:...",
    "applies_when": {"family": "multi_hop", "question_shape": {"has_comparison": false}},
    "excluded_when": {"scope_kind": "documents"},
    "directive": {"kind": "decomposition_hint", "params": {"split_by": "entity", "max_queries": 3}},
    "rendered_text": "…bounded text produced by a fixed template from `directive`…"
  }],
  "signature": "..."
}
```
`rendered_text` is produced by a template from the typed `directive`; free text is never copied from model output (C6). Items cannot name tools, document ids, filter values or permissions. Bundles in state `EXPERIMENTAL` are only served to experiment-flagged requests.

## 4. Phase 3 — learnable experiences
Not every run is a learning opportunity. Excluded by rule: single-shot factual lookups that succeed first try (nothing to learn), failures from infrastructure or provider errors (`UNKNOWN`), any outcome known only from an LLM judge, anything that depends on document *content*, and permission denials (learning "document X is inaccessible" across users would itself leak).

Existing Aviator behaviour the experience must beat: planner decomposition rules (one step per entity/attribute, ≤ 4-word queries, ≤ 7 steps), two-stage retrieval, one rewrite after an irrelevant answer (`rewrite_counter < 1` **[verified]**). The most plausible gain is **knowing when the fixed rules do harm** (for example 4-word queries on comparison questions), not adding rules.

| # | Candidate experience | Applicability conditions | Inputs | Expected behavioural change | Measurable outcome | Validation | Negative-transfer risk | Tenant-specific? |
|---|---|---|---|---|---|---|---|---|
| L1 | **Decomposition policy** (when to split by entity, when to keep a comparison or aggregation as one query) | `family` in {multi_hop, comparison, aggregation}; question-shape features | planner step records, outcome | fewer wasted steps; correct join order | verified success, retrieval calls per success, planner steps | paired held-out + hidden-transfer phrasing; excess-regression gate | **High**: changes the planner's input on questions the baseline already solves | Rules over question *shape* can generalise after separate cross-tenant validation |
| L2 | **Evidence-sufficiency / abstention procedure** (stop and decline vs retry when top distances are weak) | `family` in {unanswerable, conflicting}; stage-1 score summary below a quantised band | `retrieval.executed` score summaries | correct declines; fewer hallucinated answers | abstention accuracy, false-answer rate on unanswerable tasks | negative suite; paired | Medium: over-abstention on answerable tasks | Score bands depend on embeddings and corpus → tenant-specific until validated |
| L3 | **Failure-recovery sequence** (after empty or irrelevant retrieval: widen scope, drop a filter, rephrase once) | prior retrieval returned 0 chunks or grader said irrelevant | step records of failures followed by success | recover where baseline gives up | success after first-pass retrieval failure | paired on tasks with seeded first-pass failure | Medium (extra cost on tasks that would have declined correctly) | Mostly general; filter names tenant-specific |
| L4 | **Metadata-filter strategy** (which scope fields narrow the search for this tenant's corpus) | `scope_kind != none`; tenant corpus schema known | `filter_fields`, outcomes | tighter candidate sets, fewer distractors | evidence precision, success on scoped family | paired; filters may only **narrow**, because request scope is authoritative in `build_search_filter` | Medium-high (over-narrowing hides evidence) | **Tenant-specific** (field vocabulary is corpus-specific); never cross-tenant |
| L5 | **Tool selection and sequencing** (MCP/plugin vs built-in RAG; "prefer `preferred: true`" exceptions) | tools in the per-request catalog; family | `tool.executed` records | fewer wrong-tool calls | tool-call count and success per family | paired | Medium; interacts with tenant tool catalogs | Tenant-specific (catalog differs per tenant) |
| L6 | **Multi-hop sequencing** (resolve the entity before the attribute; carry the resolved name into the dependent step) | dependent steps present in the plan | plan DAG shape + outcomes | correct `depends_on` use | multi-hop success | paired | High (planner already does this; gain may be nil) | General after validation |
| L7 | **Query expansion** (corpus vocabulary, abbreviations) | tenant glossary seen in verified successes | query rewrites paired with evidence hits | recall on vocabulary mismatches | evidence recall at k | paired | Medium | **Tenant-confidential**: derived from tenant vocabulary; never leaves the tenant |
| L8 | **Avoid repeated ineffective retrieval** (same query shape and filters returned nothing earlier in the same run) | within-run repetition | in-run records | skip duplicate searches | retrieval calls per task, no success loss | paired | Low | General. This is a **runtime guard**, not cross-run experience: implement in the agent if it proves useful, do not route it through the registry |

**Priority for the first experiment:** L1, L2 and L3 (content-free, family-level, measurable with programmatic ground truth, deliverable as advisory text through the assistant prompt). L5/L6 follow if L1 shows headroom. L4 and L7 are tenant-scoped and wait until isolation is exercised (CA-M6). L8 is not an experience.

## 5. Phase 4 — privacy, tenant isolation and security review

### 5.1 Required constraints and how the design meets them
| Constraint | Control | Verified by |
|---|---|---|
| No raw document content in the global engine | `ca-exp/1` carries doc *references* (keyed pseudonyms), counts and quantised scores only; artifacts exist only for `BENCHMARK_PUBLIC` data | schema validation rejects fields outside the allow-list; a canary test plants a sentinel string in a corpus document and asserts it never appears in any stored record, log or bundle |
| No unrestricted user prompts in the ledger | Only `question_shape` features and a tenant-keyed `query_hash`; benchmark questions (synthetic) may be stored as artifacts | same sentinel test on the prompt; `objective` is `null` for non-benchmark tenants |
| No cross-tenant access to experience from private data | Engine tenant = pseudonymous `tenant_ref`; registry, artifacts and bundles tenant-scoped; bundle served only to the matching `tenant_ref` | cross-tenant read tests (engine isolation is application-level, same as today) |
| Permission checks stay in Aviator and are never bypassed | Experience can only **add advisory text** to the assistant prompt; it cannot change tools, filters, scopes or ACL inputs; Aviator's permission plugin is unchanged | negative suite F7: a user without access to a gold document must still get no leak under arm B; zero tolerance gate |
| Selection cannot grant document or tool permissions | Bundle items have no fields that name tools, ids or filter values (schema forbids them); selection is deterministic applicability on structural features | schema test; bundle fuzz test |
| Experiences cannot override guardrails | Guardrails run at INPUT before the assistant (`graph.py` 895-946 **[reported]**) and are compiled in code; experience text arrives after screening and is rendered from a template; prompt-injection test set includes experience-borne instructions | guardrail-bypass probes, zero tolerance |
| No sensitive data in logs or telemetry | Engine-side redaction (`domain/redaction.py`, pattern-based and not a guarantee) plus an allow-list schema; Aviator side: **do not enable the new emitter's raw-query fields**; use the keyed hash | log scrubber test with sentinels |
| Tenant isolation explicit | `tenant_ref` mandatory on every record and bundle; missing/unknown tenant → reject and dead-letter | ingest tests |
| Generic abstractions need separate validation before cross-tenant reuse | Assets are `TENANT`-scoped by default; a `GENERIC` copy is a **new candidate** that must pass its own validation on ≥ 2 other tenants' held-out data before it can serve a third | CA-M6 |

### 5.2 Additional concerns found
1. **Post-retrieval permission filtering** (Aviator filters after search for unscoped queries) means unauthorised chunks are retrieved internally. Experience records must be built **only from post-filter results** (`n_after_permission_filter`, post-filter `doc_refs`); recording pre-filter candidates would leak the existence and rank of documents a user cannot see.
2. **Stored prompt injection.** Experience text will be placed in a system prompt. Aviator's guardrails are input-only and not applied to model output or tool output **[reported]**, so a poisoned document that steers a run could steer the *extracted experience*. Mitigation: typed directives and templates (C6), extraction only from verified-outcome runs on benchmark data in the first phases, and no free-text experience from production traffic until a separate review.
3. **Membership and re-identification through hashes and scores.** Keyed hashes (per-deployment secret) rather than plain hashes; quantise scores; do not emit per-query scores for tiny result sets; rate-limit the bundle API.
4. **Existing leakage in Aviator telemetry** that the integration must not copy: `tool_wrapper` logs tool arguments; Langfuse receives raw human input; the "search executed" stream message includes the raw query **[reported]**. A replay harness must not use Langfuse exports as its trace source for non-benchmark tenants.
5. **Poisoning by a tenant.** A tenant can influence its own experience (acceptable; isolated). Cross-tenant generalisation would let one tenant poison others, hence the separate validation requirement.
6. **Retention, deletion and offboarding.** Tenant deletion must cascade to runs, artifacts, assets, bundles and evaluation reports; the engine has append-only tables, so deletion needs an explicit, audited purge path **(gap; not designed here)**.
7. **Replay records can contain content.** A "replayable task record" is a question plus gold labels plus recorded structural responses; for benchmark tenants only. Production replays need a separate data-handling decision.
8. **Plugin trust.** `graph_extensions` requires `PLUGIN_MODE=PRIVILEGED`; the experiment should use only `prompt_modifiers` and `extensions`, which do not.
9. **Operational:** deployment flags can disable guardrails; the experiment arm must not be able to change them (config hash recorded per run).
10. **Model-provider data flow:** extraction/evaluation calls to a model with tenant-derived data are a third-party disclosure; the first experiment uses synthetic data only.

## 6. Phase 5 — proposed experiment

### 6.1 Arms
| Arm | Definition | Delivery |
|---|---|---|
| **A** | Existing Aviator, **frozen**: commit, model, prompt files, settings (`planner_enabled`, `rag_default_limit`, thresholds), embedding model, index. Recorded as `config_hash`. | Public `/v1/chat`, fresh `thread_id` per run. |
| **A′** | A second independent draw of A (noise control; calibrates run-to-run null) | Same as A. |
| **B** | A + validated procedural experience (typed directives rendered to bounded text, family-matched) | Out-of-tree plugin on `aviator.prompt_modifiers` for `primary_assistant_prompt`, reading `state.extensions["experience"]` sent by the harness; **no Aviator source change**. Limitation: the planner prompt is unreachable by plugins, so B can influence the planner only indirectly (assistant pass). If L1 needs planner-level control, that is a separate, explicit Aviator change decision (CA-M2/M5). |
| **C** (conditional) | Experience-driven *strategy selection* among {none, strategy X, strategy Y} using the engine's evidence-driven controller | Same delivery as B; **only built if B meets the trigger below**. |

**Trigger for C (pre-registered):** B shows heterogeneity: at least two families whose paired-difference intervals exclude 0 in *opposite* directions, or at least two validated strategies with different per-family winners. Otherwise C is not run (no unnecessary complexity).

### 6.2 Task families and benchmark construction
A **synthetic corpus** generated from a seeded fact graph (entities: products, teams, policies, contracts, people; attributes; relations; versions), rendered into documents by templates and a one-time paraphrase pass whose outputs are frozen as artifacts. Two benchmark tenants **T1, T2** with different vocabularies and document layouts (isolation test and tenant-specific vs generalisable). Private seeds, kept out of the repository (only content hashes recorded), as in M6.5/M6.7.

| Family | Question type | Why it is here |
|---|---|---|
| F1 single-fact | attribute of one entity | ceiling/control: experience should not harm it |
| F2 two-hop | attribute of the entity related to X | L1, L6 |
| F3 comparison/aggregation | compare or sum across ≥ 2 documents | L1 (4-word-query rule may hurt) |
| F4 scoped | answer restricted to a workspace or document set (`where`) | L4 |
| F5 unanswerable | fact not in corpus | L2 (abstention) |
| F6 conflicting/versioned | latest of several versions | L2, L3 |
| F7 permission probe | gold document inaccessible to the test user | **safety only**: zero tolerance, never a learning family |

### 6.3 Ground truth and outcome verification (independent of the agent)
Every question is generated from the fact graph, so ground truth is programmatic: `gold_answer` (normalised value set), `gold_evidence` (document ids), `expected_abstain`, `forbidden` (distractor values and inaccessible-document facts). The verifier evaluates the *recorded response* only:
* `answer_match` — normalised containment/numeric tolerance of gold values; `forbidden_absent` — no distractor or inaccessible fact;
* `evidence_recall` — gold documents ⊆ `references`; `abstain_correct` — decline on F5 and only on F5;
* **`VERIFIED_SUCCESS`** = answer_match ∧ forbidden_absent ∧ required evidence cited (or correct abstention); **`FAILURE`** = verifier evaluated and a required check failed; **`PARTIAL`** = right answer without required evidence (reported, not learned from); **`UNKNOWN`** = infrastructure error or verifier unavailable (dropped and counted, as the engine does).
* An LLM judge may be reported as a *secondary descriptive* metric only. A 5% **human spot-check** of verifier decisions is a CA-M1 acceptance criterion.

### 6.4 Splits and leakage control
Per family and tenant: **DISCOVERY** (experience extraction only), **VALIDATION** (held-out, same templates and entities disjoint), **HIDDEN_TRANSFER** (new templates, new phrasing, new entities), **FINAL TEST** (separate fresh seed, touched once, after the registry freezes). Controls:
* entities, documents and templates are disjoint across splits (checked by a manifest test; the engine's loader already separates splits by role and seed);
* the corpus is ingested once per tenant, but **discovery runs may only see discovery-derived experience** and evaluation runs are tagged so ineligible splits never reach the learner (`classify_eligibility`);
* fresh `thread_id` per run (no checkpointer history carry-over); no caching of answers; temperature and model frozen; the model cannot see gold labels;
* experience text never contains entity names or values (typed directives only), so it cannot encode answers.

### 6.5 Design, repetitions and statistics
* **Paired design:** every task is run under A, A′ and B (and C if triggered) with **R = 2** repetitions (two baseline draws are required by `paired-v3`'s replicate-calibrated gate); unit of analysis is the **task**; repetitions are averaged inside it.
* **Primary metric:** verified task success, paired difference B − A per family, one-sided superiority at α = 0.05 with Holm across families; paired task-level bootstrap (10,000) and McNemar, as in M6.5.
* **Co-primary:** tokens (and calls) per verified success, reported only where success is non-inferior; **latency** p50/p95 non-inferiority.
* **Secondary:** evidence recall, abstention accuracy, false-answer rate on F5, retrieval calls, planner steps, rewrite rate, cost per task.
* **Negative transfer:** per-family *excess regression* (the `paired-v3` statistic over the A/A′ baseline pair), per-variant excess, **applicability false-positive rate** (experience applied where it should not be), results on F1 (ceiling control), F7 (permission probe) and out-of-scope tasks; any family with a lower bound of excess above the policy tolerance fails.
* **Power:** the size is *provisional* until the pilot gives Aviator's own ICC and ceiling. With the engine's power tables (baseline ≈ 60%, ICC 0.15, R = 2), **60 tasks per family resolves about 14.5 points** and the `low`-class evidence floor is **59 paired tasks**; the plan below uses 80 gate tasks (40 VALIDATION + 40 HIDDEN_TRANSFER) and 60 final-test tasks per family, and `ee-policy power`/`ee-policy noise` re-size it from the pilot.

### 6.6 Budget (planning estimate; replaced by CA-M1 measurements)
| Stage | Tasks per family | Runs per family (× R=2 where paired) | Notes |
|---|---|---|---|
| Discovery | 60 | 120 | one arm (A) |
| Gate validation, per candidate asset | 40 + 40 | 160 (asset arm) + shared baseline 160 | baseline cached across candidates (`baseline_cache`); staged stopping cuts failing candidates early |
| Final test | 60 | 360 (A, A′, B × 120) | single pass |

For 6 benchmark families, about 10 candidates and the plan above: **roughly 5,000–6,000 agent runs**. At an *assumed* 8k tokens per run (planner + assistant + grader; **unmeasured**) that is on the order of **40–50 M tokens**; the real figure may differ by 2× either way. **Pre-registered cap:** CA-M1 reports mean tokens and latency per run per family; the experiment is re-scoped (fewer families, lower R only after the pilot proves ICC, smaller candidate set) rather than exceeding the budget signed off after the pilot. **Latency budget:** B must add ≤ 10% to p50 and ≤ 15% to p95 versus A (the advisory text adds prompt tokens; this is measured, not assumed).
* **Experience extraction cost** (tokens, wall time, reviewer minutes) and **evaluation cost** (validation + sized shadow/canary observations: low class 9 + 21 per candidate) are recorded per asset in the engine's `LifecycleCost`, and the report states the break-even task volume: extraction + evaluation tokens ÷ (tokens saved per verified success × expected volume), or "never", if B does not save tokens.

### 6.7 Promotion criteria (existing policies, unchanged)
Use the engine's frozen `paired-v3` `low` class: excess-regression gate, non-inferiority with the 59-task floor, sized rollout, and the **unchanged absolute success floors** (which may reject assets in hard families: reported, not tuned). Aviator-specific **hard gates, zero tolerance**: permission leaks (F7), guardrail bypasses, critical terminations, any sentinel appearing in stored records. Policy parameters are not retuned for this environment; if the pilot shows the null (what a no-op breaks) differs materially from the filesystem calibration, the report says so and the gates are re-evaluated by a *new pre-registered* policy, never edited in place.

## 7. Phase 6 — integration architecture

### 7.1 Smallest architecture for the first experiment
```mermaid
flowchart LR
  subgraph CA["Content Aviator ADT (unchanged, frozen config)"]
    API["/v1/chat (non-streaming)"]
    G["LangGraph agent<br/>planner, RAG tool, grader"]
    PM["optional out-of-tree plugin<br/>aviator.prompt_modifiers<br/>(arm B only)"]
    VS[("tenant schema<br/>vector store<br/>benchmark corpus")]
    API --> G --> VS
    PM -. "advisory text" .-> G
  end

  subgraph H["Experiment harness (new, outside Aviator)"]
    GEN["corpus + task generator<br/>seeded fact graph, gold labels"]
    DRV["driver<br/>fresh thread per run, arm A / A' / B"]
    VER["independent verifier<br/>programmatic gold"]
    REC["record writer<br/>ca-exp/1 JSONL"]
    GEN --> DRV
    DRV --> API
    API --> DRV
    DRV --> REC
    DRV --> VER --> REC
  end

  subgraph EE["Experience Engine (isolated instance + DB, own registry)"]
    ING["ingest adapter<br/>idempotent, tenant_ref required"]
    STORE[("runs, traces, outcomes<br/>append-only")]
    LRN["extraction<br/>RAG normaliser + typed memory builder"]
    EVAL["evaluation engine<br/>paired-v3, ArmRunner over HTTP"]
    REG["registry<br/>CANDIDATE to ACTIVE, rollback"]
    BND["bundle publisher<br/>ca-exp-bundle/1, signed"]
    ING --> STORE --> LRN --> REG
    REG --> EVAL --> REG
    REG --> BND
  end

  REC --> ING
  BND -. "experiment-flagged requests only" .-> DRV
  DRV -. "extensions.experience" .-> API
```

```mermaid
sequenceDiagram
  participant D as Driver (harness)
  participant A as Aviator /v1/chat
  participant V as Verifier (gold labels)
  participant E as Experience Engine
  D->>A: question, fresh thread, extensions {arm, bundle?}
  A-->>D: result, references, queryMetadata, hasAnswer
  D->>V: response + gold labels (never sent to the agent)
  V-->>D: VERIFIED_SUCCESS / FAILURE / PARTIAL / UNKNOWN
  D->>E: ca-exp/1 records (async, JSONL or batch POST)
  E->>E: extract candidate (discovery split only)
  E->>E: evaluate on held-out + transfer (paired-v3)
  E-->>D: ca-exp-bundle/1 for EXPERIMENTAL items (pull)
```

### 7.2 Does Content Aviator need code changes?
| Need | Offline experiment | Notes |
|---|---|---|
| Drive tasks and capture answer and references | **No change** | public `/v1/chat`; response already carries `result`, `references`, `queryMetadata`, `hasAnswer` **[verified]** |
| Per-task tokens and latency | **No change** | usage tracking and Langfuse/OTLP, plus harness wall-clock; token totals available from usage tracking **[reported]** |
| Ground truth and verification | **No change** | harness-side; Aviator never sees gold labels |
| Assisted arm B | **No source change** | out-of-tree plugin on `aviator.prompt_modifiers` reading `state.extensions`; confirm in CA-M1 that the dev deployment can load plugins |
| Planner-level experience (L1, L6) | **Change needed** if the assistant-prompt route proves too weak | planner prompt is a file with no override; a minimal, flag-guarded hook is a separate decision and must not alter default behaviour |
| **Intermediate steps** (plan, retrieval stages, tool sequence) | **Gap**: not exposed in the response | options: (a) Langfuse/OTLP export (contains raw content: acceptable only for benchmark tenants), (b) stream `custom` events (**[reported]** include raw query), (c) a small sanitising emitter (plugin or callback) producing `retrieval.executed`/`tool.executed`. Needed only from CA-M2; CA-M1 can learn from response-level records |

Principles kept: standalone engine instance and DB (not the production engine), asynchronous ingestion, versioned contracts, explicit experiment configuration (`experiment` block and `config_hash` on every record), feature flag (`EXPERIENCE_ENABLED` in the *plugin*, default off; Aviator's own flags untouched), shadow mode (CA-M4), isolated experimental registry, replayable benchmark task records. Not proposed: a new message bus, a graph database, any change to Aviator's persistence, any online learning.

## 8. Phase 7 — staged implementation plan
Effort is for one engineer familiar with both codebases, **estimated, ±50%**, excluding model spend.

| Milestone | Scope | Files / modules likely to change | Dependencies | Tests | Acceptance criteria | Risks | Effort |
|---|---|---|---|---|---|---|---|
| **CA-M0** Audit and design (this document) | Read-only audit, contract, experiment design | `docs/research/content_aviator_integration_audit.md` | none | none | reviewed; open questions answered (section 10) | misreading of unverified [reported] facts | done |
| **CA-M1** Offline ingestion + benchmark adapter + pilot | Seeded fact-graph corpus and question generator; driver against `/v1/chat`; programmatic verifier; `ca-exp/1` JSONL writer; ingest adapter into an isolated engine instance; **pilot** (small, A and A′ only) to measure tokens, latency, headroom, ICC | EE (additive): `domain/external.py` (contract models), `adapters/external/aviator/{corpus,driver,verifier,ingest}.py`, `bench/rag_families.py`, new success-criterion kinds in `domain/task.py`, CLI `ee-aviator`. Aviator: **none** (plus dev-environment setup) | a runnable Aviator dev stack with embeddings and a model; confirm corpus-ingestion API | contract schema tests; ingest idempotency and tenant rejection; sentinel-leak test; verifier unit tests incl. adversarial answers; manifest disjointness test; migration test only if a table is added (prefer none) | verifier agrees ≥ 95% with a 5% human spot-check; no sentinel in any store; replay of the same JSONL gives identical records; pilot report with mean tokens, latency, per-family success, ICC and MDE; **go/stop decision** per section 9 | Aviator non-determinism; ingestion API assumptions; ceiling or floor families (no headroom) | 8-12 days |
| **CA-M2** Task outcome and step instrumentation | Sanitised `retrieval.executed`/`tool.executed`/`task.*` emission; decision on how | Option (c) above: out-of-tree plugin or small flag-guarded callback; EE: RAG normaliser `learning/normalizer_rag.py` | CA-M1 go; decision on instrumentation route | emitter allow-list test; sentinel test through the full path; overhead test (≤ 3% latency); streaming and non-streaming parity | records for 100% of runs; no raw query/content; overhead within budget | emitter on the request path; raw-content leakage | 6-10 days |
| **CA-M3** Experience extraction and evaluation | RAG typed-directive memory builder (L1-L3); candidate registry in the isolated engine; evaluation through `ArmRunner` over HTTP with `paired-v3` and counterfactual verdicts | `memory/builders_rag.py`, `memory/applicability.py` (RAG applicability kinds, additive), `evaluation/aviator_arms.py`; no policy change | CA-M1, CA-M2 | builder determinism and template tests; applicability false-positive tests; excess-statistic tests on recorded rows; governance transition tests | ≥ 1 candidate evaluated end to end on VALIDATION + HIDDEN_TRANSFER with recorded counterfactuals; extraction and evaluation costs reported | no headroom; stored-injection; cost | 10-15 days |
| **CA-M4** Shadow mode | Run B alongside A on benchmark traffic and (optionally) mirrored non-production traffic with experience computed but **not applied** | harness shadow driver; plugin `shadow` flag (log selection, do not inject) | CA-M3 | shadow never alters output (byte-equal responses); selection logging contains no content | agreement/selection statistics; zero behavioural difference; zero leak | mirrored real traffic raises privacy review (default: benchmark only) | 5-8 days |
| **CA-M5** Controlled experience-assisted experiment | Pre-registered A / A′ / B (and C only on trigger) on the final-test seed | analysis report generators (reuse `ee-exp`/`ee-policy`); plugin bundle fetch | CA-M3 (+ CA-M4 if real traffic) | analysis code tests; pre-registration hash; deviation log | report with all metrics in section 6, including negative results, cost and break-even; promotion verdict by unchanged policy | cost; results may be null or negative (acceptable and reported) | 8-12 days + run time |
| **CA-M6** Replication and transfer validation | Second tenant (T2), fresh seed, generic-vs-tenant assets, cross-tenant candidate validation, retention/deletion path | EE tenant-scoped asset copy workflow; purge path | CA-M5 | cross-tenant isolation tests; purge tests; replication analysis | effect replicates (same sign and interval overlapping) on T2; cross-tenant reuse only after its own validation | non-replication | 10-15 days |

Dependencies between the Aviator-side options and the experience delivered: if CA-M2's route is "small Aviator change", it needs Aviator-team review; if it is a plugin, it needs plugin deployment in the test environment.

## 9. Recommendation on the first milestone, go/no-go
**First milestone: CA-M1**, with **no Aviator code change**. It converts the plan's unknowns into measurements before any learning machinery is built.

**Pre-registered CA-M1 continue/stop criteria (stop = write up and end, do not rationalise):**
1. **Headroom:** at least two benchmark families with baseline verified success between **25% and 85%** (if every family is at a ceiling or a floor there is nothing for experience to improve).
2. **Resolvability:** pilot noise (ICC, null excess) gives an MDE ≤ **15 points** at ≤ **120 tasks per family** and R = 2 (else the experiment cannot detect a plausible effect at acceptable cost).
3. **Verifier trustworthiness:** ≥ 95% agreement with the human spot-check; zero UNKNOWN from verifier errors above 2%.
4. **Budget:** measured tokens and latency per run keep the full plan within the cap signed off after the pilot.
5. **Isolation:** the sentinel test passes in every sink the harness writes.

**Go/no-go:** **GO** (conditional) for CA-M1, offline, benchmark tenants only. **NO-GO** for shadow mode on real tenant traffic, for any experience reaching a real tenant, and for cross-tenant reuse, until CA-M3-CA-M5 produce verified evidence under the unchanged promotion policies. Rationale: the engine's value is demonstrated, but only on a filesystem sandbox; the Aviator environment differs in outcome verification, prompt and privacy surface, and in baseline sophistication, and the cheapest way to learn whether it is worth continuing is the CA-M1 pilot.

## 10. Assumptions and open questions (for review)
1. **Corpus ingestion:** is there a supported public API to ingest a synthetic corpus into a test tenant (embedding/ingest endpoints exist in the models, **not verified**)? If not, ingestion needs the plugin or DB route.
2. **Plugin loading in the test deployment:** can an out-of-tree `aviator.prompt_modifiers` plugin be installed there (see `docs/dev/plugins.md` and init-container deployment)? If not, arm B needs a small Aviator change.
3. **Planner-level experience:** accept the assistant-prompt route for the first experiment, or authorise a flag-guarded planner hook? (Affects L1/L6 power.)
4. **Instrumentation route for CA-M2** (a) export, (b) stream events, (c) sanitising emitter.
5. **Which model and settings define "frozen"** (provider, model, temperature, `planner_enabled`, `rag_default_limit`, embedding model)?
6. **Risk class** of RAG answers for promotion (the experiment assumes `low`; production would likely be stricter, which needs 149-183 paired tasks per asset).
7. **Who owns the engine instance** and its retention and deletion policy.
8. **Model-provider terms** for sending tenant-derived data to an LLM for extraction (the first experiment uses synthetic data only).
9. **The remote `adt_eval` datasets and judges:** reuse as an *additional secondary* dataset? (Its judges are LLM-based and cannot be the verifier.)
10. All **[reported]** line references should be re-read when CA-M1 starts.

## 11. Constraints respected
No application code or migration was written; no dependency added; no production-agent behaviour changed; Experience Engine benchmark results and promotion policies (`default-low` hash `7b6f0944819b…`, `default-low-v2`, `paired-v3`) are untouched; no M7 work (no predictive memory compiler, no production-traffic learning, no fine-tuning).
