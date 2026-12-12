# AI Interview Platform — Architecture

**Status:** Approved architectural baseline; implementation and empirical validation pending  
**Scope:** Local, single-user system design interview simulator  
**Decision baseline:** 62 approved decisions  
**Language:** English

## 1. Purpose and architectural principles

This open-source project is being built by two Python developers to learn LLM engineering through a realistic system design interview simulator and to demonstrate that experience in a public portfolio. It is not a commercial SaaS product. Optimize for understandable AI workflows, measurable experiments, reproducible development and a small operational footprint, rather than distributed scale or mastery of every infrastructure component.

Normative terms **MUST**, **MUST NOT** and **SHOULD** distinguish requirements from recommendations. This document is the architectural source of truth; module specifications may refine implementation details but must not silently override approved decisions. The initial study material is educational input, not a binding specification. Later approved decisions supersede its suggestions (notably RAG, writable AI canvas, Celery and cross-session memory).

### Release boundaries

| Scope | Features |
|---|---|
| V1 | Text interviews, approximately 8–10 static lessons/scenarios, interactive candidate-owned canvas, structured feedback reports, two supported provider families (OpenAI, Baseten), usage tracking, local inspector, eval CLI |
| V1.1 | Anthropic and Gemini provider families (milestone M07a, after the V1 release; amended 2026-12-12) |
| V2.1 | Cascaded voice, push-to-talk; sequential baseline followed by partial streaming |
| V2.2 | Automatic turn detection and streaming audio |
| Optional future | Barge-in/full duplex, fully streaming voice, prebuilt images if justified |
| Out of scope | SaaS, public deployment, accounts, multi-tenancy, local LLM inference, offline AI interviews, RAG, embeddings, vector database, learning assistant, cross-session AI memory, autonomous canvas editing, external telemetry, automatic provider fallback, dedicated queue infrastructure |

Static content and existing local data remain local; AI features need connectivity and a valid user-supplied provider key. No promise of offline AI operation is made.

## 2. System topology and technology stack

```mermaid
flowchart TD
    subgraph Local[Local machine]
        UI[Browser: React + TypeScript]
        subgraph Compose[Docker Compose]
            API[FastAPI: API and static production assets]
            IE[Interview engine / LangGraph]
            RE[Report engine / LangGraph]
            CT[Context manager]
            CV[Canvas / Content / Settings]
            OB[Observability]
            GW[LLM gateway: LiteLLM SDK + LangChain adapter]
            PS[Persistence]
            DB[(PostgreSQL)]
            FS[Versioned Markdown and YAML]
            VO[Voice module V2]
            API --> IE & RE & CV & OB & VO
            IE & RE --> CT
            IE & RE & VO --> GW
            IE & RE & CV & OB --> PS
            PS --> DB
            CV --> FS
        end
        UI <-->|REST / SSE / future WebSocket| API
    end
    GW -->|Only selected provider for session| P["OpenAI OR Baseten (V1); Anthropic OR Gemini (V1.1)"]
```

The diagram describes logical dependencies, not independently deployed services. LangGraph orchestrates workflows in interview/report modules; it is not itself the provider gateway.

| Concern | Approved choice |
|---|---|
| Runtime architecture | Modular monolith; one backend deployment/process for the supported execution model |
| Backend | Python, FastAPI, Pydantic |
| Frontend | React, TypeScript, Vite; separate dev servers, production assets served by FastAPI |
| Persistence | PostgreSQL, SQLAlchemy 2 async, asyncpg, Alembic |
| AI integration | LiteLLM SDK (not proxy); LangChain components; LangGraph orchestration |
| Deployment | Docker Compose, app and PostgreSQL, persistent database volume |
| Text transport | REST + SSE |
| Voice transport | WebSocket (V2) |
| Distribution | GitHub source-based; MIT license |

Use a pragmatic hybrid module design: explicit ports/adapters for critical AI boundaries, simple services and direct in-process calls elsewhere. Avoid microservices, message brokers, event sourcing, unnecessary layers and speculative abstractions. Dependency versions and frontend helper libraries are not finalized. Validate the proposed `langchain-litellm` integration and compatible checkpoint packages before pinning.

### Module responsibilities

| Module | Owns |
|---|---|
| `interview` | Session lifecycle, phase state machine, turn execution, decision/response orchestration, domain guards |
| `llm` | Provider policy, model discovery/profiles, invocation, capability validation, retries, usage normalization |
| `context` | Shared context assembly, token budgeting, compression and summarization mechanisms |
| `canvas` | Candidate-owned graph, validation, autosave and immutable revisions |
| `reports` | Explicit report requests, background jobs, evaluation and synthesis |
| `content` | Static lesson/scenario loading, validation, snapshot creation |
| `settings` | Local preferences, provider credentials and model configuration |
| `observability` | Structured logs, execution metadata, optional debug traces and inspector |
| `persistence` | Database access, migrations and transaction boundaries |
| `voice` (V2) | Audio input/output, STT/TTS, turn detection and playback orchestration |

The context module provides mechanisms; calling workflows decide information policy. The voice module reuses the interview engine. Domain rules remain ordinary Python, independent of provider/framework response objects.

## 3. Provider gateway and model policy

### Provider isolation

The user supplies API credentials (BYOK). Each interview session selects exactly one provider; all its AI operations, including summaries, tool-related decisions, reports and future STT/TTS, MUST use that provider. Different models within that provider are permitted. No automatic cross-provider or cross-model fallback. The gateway validates the session provider for every call. Do not silently switch endpoints, providers or models on error. The first release (V1) targets OpenAI and Baseten (Model API only); Anthropic and Gemini follow in V1.1 (milestone M07a, after the V1 release; amended 2026-12-12, user-approved). Develop with OpenAI first, then Baseten, then the others.

### Model selection

| Profile | Task |
|---|---|
| Fast | Decision, classification, summarization |
| Balanced | Response generation and tool-capable operations |
| Quality | Report evaluation and synthesis |

Default configuration uses one eligible model for all profiles; advanced settings allow explicit per-profile models within the selected provider. No dynamic model routing. Where a decision requires tools, the configured decision model must satisfy tool and structured output requirements; profile names do not override capability checks. Exact mapping for tool-bearing decision calls must be validated during integration.

Discover models dynamically through LiteLLM metadata and provider APIs where available. Maintain verified/unverified capability status and test records rather than a manually curated model catalog. Hide known incompatible models; unknown capabilities are not automatically incompatible. Validate required capabilities before use and expose uncertainty. Discovery outside an interview is an explicit provider settings operation; it must not send interview content to another provider.

### Reliability and cost

Centralize transient retries in the gateway, avoid stacked SDK/framework retries, use bounded backoff and honor provider rate-limit information where supported. Permanent errors require user action. Never automatically retry a partially streamed answer. An initial retry count of up to two was suggested, not finalized. Expose actionable errors; do not log secrets. Cancellation is best effort, and a canceled provider call may still incur charges.

Record usage per invocation, including failed/retried calls where available: provider/model, task, correlation IDs, token counts, cached tokens when reported, latency, finish status, and estimated cost. Display ongoing session totals. Estimates are not invoices; unavailable prices or usage should be represented as unknown rather than zero. No monetary cap; enforce technical context/output/retry/tool limits instead.

## 4. Interview engine

### State machine

```mermaid
stateDiagram-v2
    [*] --> ProblemIntroduction
    ProblemIntroduction --> RequirementsClarification
    RequirementsClarification --> CapacityEstimation
    CapacityEstimation --> HighLevelDesign
    HighLevelDesign --> DeepDive
    DeepDive --> TradeoffsWrapup
    TradeoffsWrapup --> Completed
    Completed --> [*]
```

Strict linear progression: no phase skipping or backtracking in ordinary flow. Candidates may refer to previous topics. Scenario-specific checklists define coverage, and the decision model evaluates coverage and proposes an action. The backend alone authorizes transitions. Controlled exit may occur at the phase turn limit or when the candidate asks to move on; record unmet criteria. Completion is not evidence of competence. Time targets are soft, not hard timeouts. Support pause/resume and explicit early session finish, distinct from ordinary full phase completion. Do not force an automatic time-based closure when a browser disconnects.

### Turn workflow

```mermaid
flowchart TD
    A[Validate request; persist candidate input and canvas revision] --> B[Assemble context and enforce token budget]
    B --> C[Decision model: classify, evaluate, propose action]
    C --> D{Authorized tool needed and budget remains?}
    D -->|Yes| E[Validate and execute; stage mutations]
    E --> C
    D -->|No| F[Validate structured decision and domain guards]
    F --> G[Response model: stream natural language]
    G --> H[Commit completed turn and state atomically]
    H --> I[Emit completion and committed phase change]
    B & C & E & F & G -->|Failure or cancellation| J[No turn-state commit; retain input for retry]
```

Decision First, Response Second is the normal two-call strategy. The first call classifies intent, assesses coverage and proposes the next action; the second expresses the approved decision naturally. Additional calls may be required for tools, summaries or retries. The UI shows processing status before the response stream. Response generation MUST NOT execute tools. The model proposes; deterministic guards decide. Include phase-specific rules, hint boundaries, off-topic and injection handling in structured decisions. Exact schemas and action enums are module-specification work.

Per-turn LangGraph execution is temporary and independent. PostgreSQL domain state is authoritative, not a persistent interview graph checkpoint. Report workflow checkpointing is different (see §8). Measure latency before changing the architecture, particularly for voice.

### Turn durability and transport

- Text execution is request-bound. Stop or disconnect triggers best-effort cancellation; no resumable token stream.
- Save candidate input and the immutable canvas revision before invoking the workflow. Retain them after failure. Retry the failed turn using a stable idempotency identity; avoid duplicate candidate messages and duplicate state effects.
- Commit assistant message, approved phase/state updates and staged constraints only after successful turn completion. Failed/partial streamed text is not a completed assistant turn. Execution/usage records may survive failure.
- Prevent conflicting concurrent turn/state writes through transactional/version guards. Precise locking and request contracts are deferred.
- Transport-independent typed Pydantic application events are exposed through an async iterator; adapters serialize them to SSE or later WebSocket. Normalize framework-specific events. No event bus or broker.

Illustrative event vocabulary: `turn_started`, `decision_started`, `usage_updated`, `message_delta`, `phase_changed` (after commit), `turn_completed`, `error`. Exact event names and payloads remain to be specified. Never expose raw internal prompts or hidden reasoning through the normal stream. REST handles session/canvas/settings operations and report requests; report execution is independent of the requesting HTTP connection.

## 5. Context and prompt engineering

Use task-specific modular prompt templates, composed of shared rules and phase-specific instructions, versioned in Git using LangChain components. No external prompt management service. Prompt changes are evaluated rather than assumed beneficial.

Context assembly uses scenario snapshot, current structured domain facts, semantic canvas, phase-specific instructions and conversation evidence according to the task. Keep current-phase messages verbatim and summarize completed phases; retain full original transcript in PostgreSQL. Summarize the raw phase transcript rather than repeatedly summarizing summaries. Critical requirements, constraints and other domain facts belong in structured state rather than relying solely on free-text summaries. Do not introduce previous interview results into new sessions or reports; SQL-based progress tracking is separate from AI context.

Proactively estimate context size, reserve output tokens and safety margin, and apply deterministic compression priorities. Preserve critical instructions, domain facts and required evidence; do not silently discard essential information. If a valid request cannot fit, surface a controlled error or supported recovery. Exact compression order, thresholds and reserve sizes are to be specified and evaluated. Compare LiteLLM token estimates with actual provider usage. Use full-history context as an experimental baseline. No adaptive budget optimizer, long-term LLM memory or retrieval infrastructure.

## 6. Canvas and static content

### Canvas

The candidate exclusively owns design edits. AI reads a compact semantic graph (node types, labels, meaningful attributes and edges), not screenshots, coordinates or viewport metadata. UI representation and model representation are separate. Deterministic validation checks graph structure and references. AI may propose constraints in interview state but cannot mutate the graph.

Use debounced REST autosave, stale-write protection and immutable per-turn snapshots. No LLM invocation on canvas edits. A retry must use its original turn revision, not silently replace it with newer edits. UI graph-library and schema details are deferred.

### Content

Static Markdown lessons and YAML scenarios/rubrics are versioned in Git, validated via Pydantic and captured as session-specific snapshots in PostgreSQL so that content edits do not retroactively change evaluation context.

Illustrative scenario directory:

```text
content/scenarios/<scenario-id>/
  scenario.yaml
  problem.md
  rubric.yaml
  knowledge.md
  reference-design.md
  hints.yaml
```

`knowledge.md` contains technical truths, acceptable alternatives, trade-offs and common mistakes. Decision evaluation is grounded in this static scenario knowledge; the response model receives the approved action and evaluation result rather than the reference answer. The reference design is reserved for reports. If evidence is insufficient, avoid definitive technical judgments. Static grounding is not a guarantee against hallucination; evaluate it.

No RAG, embeddings, pgvector, chunking/indexing, external knowledge search or learning assistant. Lessons are static. The candidate can access repository content by design; secrecy is not an anti-cheating guarantee.

## 7. Bounded agent behavior

The deterministic interview workflow remains the main controller. Only the decision stage may use a bounded model-driven tool loop. The backend validates authorization, input schema, session/phase, execution budgets and effects. Tool outputs inform subsequent decision calls; the response model cannot invoke tools.

| Tool | Allowed phases | Effect |
|---|---|---|
| `estimate_capacity` | Capacity Estimation, Deep Dive | Read-only deterministic QPS, storage, bandwidth calculations |
| `inspect_canvas` | High-Level Design, Deep Dive | Read-only graph analysis: paths, disconnected nodes, cycles, dependencies |
| `add_constraint` | Deep Dive | Stage activation of predefined scenario constraint; commit only on successful turn |

Initial hard limits: 3 tool iterations and 5 total tool calls per turn; tool-specific timeouts; duplicate constraint activation forbidden. Unauthorized calls are rejected, invalid arguments return structured errors, and exhaustion ends the loop. Define a safe finalization path that never requires an unauthorized call or invents tool results. No dynamic agent budget. Limits are approved starting configuration, not measured optima. Tool results need not be exposed to the candidate. No additional V1 tools.

## 8. Report engine and evaluation of candidates

Finishing an interview and generating a report are separate actions. A report is generated only upon explicit request, with the session's provider and Quality model profile. Use original transcript, immutable canvas evidence, scenario rubric and reference design; summaries alone are not sufficient evidence. No cross-session personalization.

```mermaid
flowchart TD
    A[Explicit report request and frozen evidence] --> B[Prepare evidence and rubric tasks]
    B --> C1[Evaluation task 1]
    B --> C2[Evaluation task 2]
    B --> C3[Evaluation task N]
    C1 & C2 & C3 --> D[Validate criterion evaluations]
    D --> E[Synthesize qualitative feedback]
    D --> F[Deterministic score aggregation]
    E & F --> G[Validate and persist report]
```

Parallel evaluation plus synthesis (fan-out/fan-in) is the target; single-pass evaluation is the baseline for experiments. Grouping of evaluation tasks and bounded concurrency are implementation details. Do not assume parallel evaluation is necessarily faster or more accurate. Synthesis cannot change criterion scores. No evaluator-optimizer loop in V1.

### Rubrics and evidence

Use anchored criterion-based scoring: each criterion has explicit performance anchors, an allowed range and deterministic weight. LLMs assign criterion scores; Python computes phase and overall scores. Coverage/transition criteria are distinct from performance criteria. Valid alternative designs must be accepted. Scoring ranges and weights in examples are illustrative, not global requirements.

Each evaluation includes criterion ID, score/status, concise rationale and structured references to original message IDs and/or canvas revision IDs. Validate criterion existence, score range, reference existence and session ownership. Render quotations from persisted original evidence, not model-generated quotations. Support `not_addressed` and `insufficient_evidence`; define their scoring/aggregation semantics explicitly in the report specification so missing evidence is not confused with an incorrect answer. Semantic evidence validity is measured in the eval harness, not through an extra verifier on every report. Valid references alone do not establish semantic support.

Reports should provide strengths, weaknesses, actionable recommendations and evidence-backed criterion feedback. Store structured output and relevant versions. Timing and other deterministic metrics should be derived from persisted facts rather than invented by the model.

### Execution, recovery and job state

Use an in-process asyncio task managed by the backend, with a persistent PostgreSQL job record and a LangGraph PostgreSQL checkpointer. The browser can close while the backend continues execution. No Celery, Redis, separate worker queue or dedicated scheduling service.

```mermaid
stateDiagram-v2
    [*] --> Pending
    Pending --> Running
    Running --> Completed
    Running --> Failed
    Running --> Interrupted
    Failed --> Running: user requests recovery
    Interrupted --> Running: user requests recovery
```

On startup identify incomplete jobs from a previous process and expose explicit user-controlled recovery; do not automatically initiate paid calls. Resume from persisted checkpoints when possible. Prevent duplicate active jobs for the same report, bound parallel LLM calls and manage task shutdown. Checkpointing may avoid repeating completed work, but cannot guarantee exactly-once provider billing. A crash between provider completion and durable persistence can repeat a call. Exact job identity, checkpoint lifecycle and recovery behavior require integration tests. The single-process assumption is important; multi-worker execution would require additional coordination and is not supported by this baseline.

## 9. Database, durability and versioning

Use hybrid relational + JSONB modeling. Relational columns represent identities, ownership, relationships, status, timestamps and frequently queried metrics; validated JSONB represents graphs, snapshots and evolving structured AI outputs. Validate JSONB through Pydantic and store schema versions. PostgreSQL is the source of truth for domain state; framework-managed checkpoint tables store report workflow recovery state, not the authoritative report.

Illustrative tables (not a finalized schema):

| Table | Purpose |
|---|---|
| `interview_sessions` | Session identity, lifecycle, provider/model configuration, scenario snapshot and domain state |
| `turns`, `messages` | Turn lifecycle, idempotency, original candidate and completed assistant transcript |
| `canvas_revisions` | Immutable graph revisions with semantic and UI data |
| `phase_transitions`, `phase_summaries` | Progress history and derived summaries |
| `llm_calls`, `tool_executions` | Usage, latency, execution metadata and outcomes |
| `report_jobs`, `feedback_reports` | Job state and validated reports |
| `app_settings` | Non-secret local settings |
| Framework checkpoint tables | Report LangGraph checkpoints |

Keep scenario/rubric version and snapshot, provider and model profile configuration at session level; actual model ID, prompt version and model parameters per invocation; workflow version per turn/report; schema version per structured output; app version per session/report. Store enough provenance to compare experiments and understand output conditions, not to guarantee identical replay. Provider model behavior may change even with identical model identifiers. Full execution replay infrastructure is out of scope; optional debug traces are described below.

## 10. Privacy and security

### Credentials and outbound data

UI-entered API keys live only in backend process memory; optional `.env` configuration permits persistent local setup. Do not persist keys to PostgreSQL, browser storage, logs, traces, prompts or checkpoints, or return them to frontend after submission. Frontend does not invoke provider APIs directly. Ignore `.env` in Git and explain that it stores plaintext secrets. No encrypted credential store in V1.

Enforce application-level provider policy at the gateway. Disable external telemetry and callbacks (including LiteLLM and LangSmith integrations), analytics, automatic update checks and remote frontend assets. Package fonts/icons locally. Do not support custom provider endpoints. Test unexpected outbound requests and inspect dependency behavior. This is application-level isolation, not an OS/network sandbox; faulty or malicious dependencies could bypass it. Provider-side retention and use of submitted data are governed by the provider, not local cleanup. Document this distinction. Installation/build downloads are distinct from runtime interview data flows.

### Layered guardrails

Validate candidate input lengths, graph schemas and session identities. Treat candidate messages and canvas text as untrusted content, separate from trusted instructions. Use existing decision call for injection/off-topic intent handling, enforce hint boundaries, validate structured output and authorize tools/state changes deterministically. Render model text safely; sanitize Markdown and block remote images/assets. No dedicated guardrail model/framework. Evaluate injection resistance; do not promise immunity. Open source users can inspect prompts and reference solutions; the goal is consistent interviewer behavior, not cheating prevention.

### Local access

No authentication, account system, RBAC or multi-tenancy. Bind published app port to `127.0.0.1` only (e.g. `127.0.0.1:8000:8000`); container may listen on `0.0.0.0`. Do not publish PostgreSQL port. Production uses same-origin UI/API; development permits explicit frontend origins only. Validate Host and Origin, apply appropriate cross-origin/CSRF protection to state-changing endpoints, and test these boundaries. CORS alone is not CSRF protection. Other local processes may access the application; this risk is accepted for the single-user local threat model. Public deployment is unsupported. Exact middleware/CSRF policy is deferred to implementation specification.

## 11. Observability and debugging

Application-native observability combines structured local logs, persistent execution metadata and a minimal Execution Inspector UI. No LangSmith Cloud, dedicated observability stack or external telemetry. The inspector is specific to our workflows, not a general tracing product.

| Always recorded metadata | Optional debug mode (off by default) |
|---|---|
| Provider/model/task, tokens, estimated cost, latency/TTFT where available, node durations | Rendered prompts and redacted LLM request payloads |
| Prompt/workflow versions, structured decision, tool metadata | Raw application-visible LLM response and detailed tool inputs/outputs |
| Errors/retries, context compression events, outcome | Context assembly details and structured-output validation failures |

Correlate execution records with session, turn, report job, workflow and parent execution identifiers. Expose timing, call count, usage, action and phase outcome. Never request hidden chain-of-thought; inspect returned structured decisions and application-visible outputs only. Debug mode affects subsequent executions, not AI behavior, and incurs no extra LLM calls. Allow deletion of debug records independently of domain data. Redact credentials and authorization headers at every level, including exception paths. Raw audio is excluded even in debug mode. Full traces may duplicate sensitive local interview content; communicate that fact. Retention, rotation and exact inspector design remain implementation work.

## 12. Software testing and LLM evaluation

Separate deterministic software correctness from probabilistic model quality. Software tests use fake provider adapters and run without API keys or paid calls. Unit, integration, API contract, workflow and end-to-end tests verify phase guards, tool authorization, state transactions, retry/idempotency, context budgets, score math, evidence references, network policy, migrations and streaming/recovery behavior.

LLM evaluation is a manually initiated, developer-controlled experiment using explicit BYOK credentials. Use a lightweight custom Python CLI harness and reuse application components/workflows, not a separate evaluation service. The judge configuration is independent of runtime profiles; explicit cross-provider evaluation of approved synthetic/curated data is allowed, not cross-provider transfer of real user interviews by default.

| Method | Example metrics |
|---|---|
| Deterministic | Intent/action/transition accuracy, tool selection, schema validity, latency, token/cost metrics |
| LLM-as-a-judge | Question relevance, technical correctness, hint leakage, evidence semantic support |
| Human labels/calibration | Anchored scoring agreement, judge reliability, ambiguous or nuanced cases |

Judge prompts and criteria are versioned. Judge scores are not ground truth; compare against human labels and inspect disagreements/bias. No multi-judge orchestration in V1.

### Dataset and experiment strategy

Manually curate a small core, expand with synthetic candidate profiles (strong, beginner, incomplete, verbose, inconsistent, adversarial, early-exit, etc.), and review synthetic cases before admission. Store YAML/JSONL datasets in Git. Separate development from held-out sets. Real user interviews are never automatically added. Synthetic candidate simulation is eval-only, not a runtime feature.

Evaluate components (classification, summarization, criterion scoring), workflows (turn, agent loop, report), and complete sessions. A suggested starting scale is roughly 120 component/workflow cases and 5–10 full transcripts; it is not a release gate or a requirement to prepare them upfront. Add cases as meaningful failures emerge.

| Experiment | Baseline vs target |
|---|---|
| Interview orchestration | Single-pass vs decision-first |
| Context | Full history vs phase summaries |
| Report generation | Single-pass vs parallel evaluation/synthesis |
| Scoring | Unanchored vs anchored rubric |
| Models/prompts | Explicit profile/model configurations and prompt versions |
| Agent/guardrails | Tool selection, authorization outcomes, injection resistance |

Measure quality together with latency, token usage and estimated cost. Record dataset/config/prompt versions and judge parameters. Minimal CLI concepts: dataset loader, runner, evaluator interface, deterministic and judge evaluators, metrics aggregation, experiment comparison and JSON/optional CSV result writer. Names and command signatures are illustrative. No separate eval database, dashboard, distributed execution, continuous paid evaluation or automated prompt optimization.

```text
tests/{unit,integration,contracts,workflows,e2e}/
evals/{datasets,evaluators,runners,experiments,results}/
```

## 13. Voice architecture (V2)

```mermaid
flowchart LR
    A[Microphone / push-to-talk] --> B[STT]
    B --> C[Shared interview engine]
    C --> D[Text transcript]
    C --> E[Text segment buffer]
    E --> F[TTS]
    F --> G[Ordered playback queue]
```

Cascaded STT → existing Interview Engine → TTS, not native speech-to-speech. All inference uses the selected session provider; only expose voice for providers with the required supported capabilities. Local audio processing is allowed, local generative inference is not. Reuse phase/context/decision/tools/report/observability logic. Use WebSocket transport for voice, keeping the core transport-independent.

Start with push-to-talk and a fully sequential working pipeline as baseline. Then overlap streaming response generation with TTS using meaningful sentence/phrase segments, not individual tokens. Preserve ordered playback and show text transcript. Decision and guards finish before audio response generation. TTS failure does not discard successfully completed text; allow text continuation or explicit TTS retry from that text. Fully streaming STT is a later consideration. VAD/automatic turn detection follows the first voice version; full duplex/barge-in is optional and requires a separate policy for what the candidate heard versus what was generated/committed. System design candidates may pause to think, so silence alone can be misleading.

Measure STT latency, decision latency, LLM TTFT, TTS time to first byte, Time to First Audio (candidate finishes speaking to audible response), and end-to-end latency. No latency guarantees or predetermined segment/buffer/concurrency settings before measurements. Partial playback followed by a failed generation requires explicit handling in the voice specification; it must not silently create a successful domain turn.

Audio is ephemeral: process in memory where practical; clean temporary files on success, failure and cancellation, with crash cleanup considered during implementation. Do not persist raw candidate or generated audio, even in debug mode. Keep transcript and execution metadata. Report scoring is based on text and design evidence, not pronunciation, tone or fluency. Original audio cannot be replayed or used to investigate STT mistakes after deletion. Local deletion does not dictate provider retention.

## 14. Distribution, CI and open source

Source-based GitHub distribution only. Users clone the repository and build/run via Docker Compose (`docker compose up --build -d`, illustrative command pending repository setup). Use official PostgreSQL image and a persistent volume. No prebuilt application images, GHCR publishing, desktop packages, Kubernetes or public cloud deployment. Prebuilt images may be revisited if needed.

Comprehensive CI without CD via GitHub Actions: backend/frontend lint, formatting, types, unit/integration tests, migration validation, production build and Docker smoke tests. Fake provider adapters make CI keyless and free of paid LLM calls. Paid evals remain explicit/manual. Suggested tools: Ruff, mypy, pytest, ESLint, Prettier, tsc, Vitest, Playwright. Confirm compatibility during implementation; tool choices are recommendations, not all pinned architectural dependencies. Use semantic versioning as a suggested release convention, with exact release process deferred.

MIT license. Preserve required notices and check third-party dependency/content license compatibility before public release. MIT licensing our code does not relicense external material. No dependency license audit has yet been performed.

## 15. Development and coding agents

AI-first vertical slices: understand an AI pattern, experiment with a baseline, implement/test the isolated component, integrate a small end-to-end slice, evaluate and document what was learned. Do not wait for the entire AI core before integration. Testing, observability and eval cases evolve alongside features.

Suggested milestone order (detailed acceptance criteria belong in ROADMAP.md): foundation; first single-provider/single-scenario streaming interview; structured workflow; context management; canvas; bounded tools; report engine; V1 completion (other providers/content/security/usability); voice. Foundation and routine CRUD/UI/CI can be agent-heavy; humans own and understand LLM design, prompts, orchestration, context and evaluation.

### Documentation hierarchy

```text
README.md
ARCHITECTURE.md
AGENTS.md
CONTRIBUTING.md
SECURITY.md
LICENSE
CHANGELOG.md
.env.example
docs/architecture/       # Incremental module specifications
docs/development/ROADMAP.md
docs/development/milestones/
docs/development/experiments/
backend/
frontend/
content/
tests/
evals/
```

This is a proposed organization, not a frozen package tree. ARCHITECTURE.md is the architectural source of truth; AGENTS.md defines agent instructions; ROADMAP.md defines milestone dependencies and scope; module specifications are prepared before relevant milestones. Avoid formal specifications for every minor change.

### Bounded autonomy and review

Agents may choose local implementation details, names, tests, boilerplate and architecture-preserving refactors. Human approval is required for new dependencies, schema/public API changes, prompt/context strategies, workflow/routing/retry changes and module responsibility changes. Agents must not independently change approved decisions, weaken provider isolation, add external services/telemetry, persist secrets, start paid evaluations, expand scope or remove validation to pass tests. No separate software approval system; use instructions, PRs, CI and human review. These controls require active human enforcement.

AI feature Definition of Done: implementation complete; deterministic tests pass; architectural compliance reviewed; relevant eval cases prepared; necessary paid experiments run only with approval; latency/token/cost effects examined; developers understand mechanism; meaningful trade-offs documented. If an experiment has not been performed, record that limitation rather than invent a result.

## 16. Verification and open implementation details

This document specifies design intent, not a tested implementation. The following must be resolved incrementally rather than treated as validated facts:

| Area | Pending validation/design |
|---|---|
| Provider integrations | Actual structured output, streaming, tool support, discovery, usage reporting, retry control and telemetry behavior across all target providers |
| Workflow persistence | LangGraph/PostgreSQL checkpoint compatibility, interrupted fan-out recovery and duplicate job/turn protection |
| Context | Exact token reserves/compression order, summary fidelity and full-history comparison |
| Interview | Exact action schema, turn limits per scenario, cancellation/transaction behavior and safe loop finalization |
| Reports | Rubric weights/anchors per scenario, missing-evidence scoring, evidence partitioning and concurrency |
| Data/API | Concrete tables, migrations, version guards, REST/SSE event contracts, frontend graph library |
| Privacy | Host/Origin/CSRF implementation, outbound network tests and complete secret redaction |
| Evaluation | Dataset coverage, human calibration, quality/cost/latency baseline measurements |
| Voice | Provider eligibility, playback/commit synchronization, segment tuning and measured latency |
| Distribution | CI compatibility, dependency licensing and setup documentation |

No benchmark, integration test, provider capability audit or license audit was conducted while writing this document. Numerical examples from prior discussions are not empirical findings. Use evidence from implementation to propose revisions; significant architectural changes require human approval.

## Appendix A — Approved decision register

This register preserves the numbered decision history as a compact cross-reference. The normative sections above provide their integrated meaning. Decision 32 reflects its final revised form, not the earlier RAG proposal.

| ID | Approved decision | Section |
|---:|---|---|
| 01 | Local-first, self-hosted, BYOK; external inference only | 1–3 |
| 02 | Session-level provider isolation | 3, 13 |
| 03 | Modular monolith | 2 |
| 04 | Python + FastAPI | 2 |
| 05 | React + TypeScript + Vite; production static serving | 2 |
| 06 | PostgreSQL + async SQLAlchemy/asyncpg + Alembic + Compose | 2, 9 |
| 07 | LiteLLM SDK, LangChain, LangGraph; no cloud tracing | 2–3 |
| 08 | Pragmatic hybrid modular architecture | 2 |
| 09 | Domain modules with independent shared context mechanisms | 2 |
| 10 | Strict linear interview progression | 4 |
| 11 | Checklist-based transition with controlled exit | 4 |
| 12 | Decision first, response second | 4 |
| 13 | Temporary turn execution; persistent report checkpoints | 4, 8 |
| 14 | Soft time targets, phase turn limits and pause/resume | 4 |
| 15 | Fast/Balanced/Quality explicit model profiles | 3 |
| 16 | Centralized retries, explicit recovery, no fallback | 3 |
| 17 | Dynamic model discovery and capability verification | 3 |
| 18 | Continuous token/cost monitoring; technical limits | 3 |
| 19 | Explicit report generation separate from interview ending | 8 |
| 20 | OpenAI, Baseten, Anthropic, Gemini provider families; amended 2026-11-27 (user-approved): adds Baseten (Model API only), provider isolation unchanged; amended 2026-12-12 (user-approved): V1 ships OpenAI and Baseten, Anthropic and Gemini follow in V1.1 (M07a) | 3 |
| 21 | REST + SSE text; WebSocket voice | 4, 13 |
| 22 | Request-bound text turns; idempotent retry and success-only commit | 4 |
| 23 | Typed internal application events | 4 |
| 24 | Semantic graph rather than visual canvas input | 6 |
| 25 | Debounced autosave and immutable turn snapshots | 6 |
| 26 | Candidate-owned canvas; AI read-only | 6 |
| 27 | Versioned modular task-specific prompts | 5 |
| 28 | Phase-based summaries and current phase verbatim | 5 |
| 29 | Proactive deterministic token budgeting | 5 |
| 30 | Session isolation; no cross-session LLM memory | 5 |
| 31 | File-based content and session snapshots | 6 |
| 32 | No RAG, embeddings or vector database (revised) | 6 |
| 33 | Static scenario knowledge grounding; reference design report-only | 6 |
| 34 | Bounded agent loop within deterministic workflow | 7 |
| 35 | Focused three-tool set | 7 |
| 36 | Model-driven bounded decision-stage tool execution | 7 |
| 37 | Parallel evaluation plus synthesis | 8 |
| 38 | Anchored criterion-based scoring | 8 |
| 39 | Structured evidence references | 8 |
| 40 | In-process report background execution and explicit recovery | 8 |
| 41 | Hybrid relational + JSONB | 9 |
| 42 | Configuration/version tracking and optional debug traces | 9, 11 |
| 43 | In-memory and environment-based API keys | 10 |
| 44 | Application-level privacy enforcement | 10 |
| 45 | Layered guardrails | 10 |
| 46 | No authentication; localhost security controls | 10 |
| 47 | Application-native observability | 11 |
| 48 | Standard metadata + optional full tracing | 11 |
| 49 | Traditional testing + dedicated LLM eval harness | 12 |
| 50 | Hybrid evaluation methodology | 12 |
| 51 | Human-curated core + synthetic expansion | 12 |
| 52 | Lightweight custom Python eval harness and CLI | 12 |
| 53 | Cascaded voice pipeline | 13 |
| 54 | Incremental voice interaction | 13 |
| 55 | Sequential baseline then partial streaming | 13 |
| 56 | Ephemeral audio processing | 13 |
| 57 | Source-based distribution | 14 |
| 58 | Comprehensive CI without CD | 14 |
| 59 | MIT license | 14 |
| 60 | AI-first vertical slice development | 15 |
| 61 | Hierarchical documentation and incremental specifications | 15 |
| 62 | Bounded coding-agent autonomy + human review | 15 |
