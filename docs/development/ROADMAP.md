# AI Interview Platform — Development Roadmap

**Status:** Proposed delivery plan for developer review; implementation progress not verified  
**Authority:** `ARCHITECTURE.md` (62 approved decisions) and `AGENTS.md`  
**Location:** `docs/development/ROADMAP.md`. Task-level issues live in Linear, which is the source of truth for tasks.

## 1. Delivery approach

Build AI-first vertical slices: understand the AI pattern, implement a small isolated experiment, test/evaluate it, integrate a working API/persistence/UI slice, and record findings. Do not build every backend layer or the entire AI core before delivering a usable slice. The goal is LLM engineering experience and a demonstrable local system design interview simulator, not commercial scalability.

This roadmap proposes sequencing and acceptance criteria; it does not authorize new dependencies, schema/API changes, paid calls, or changes to approved architecture. Prepare a small module specification before each relevant milestone and obtain approvals under `AGENTS.md`. Dates, estimates, task ownership and exact interfaces are deliberately not fixed.

### Release boundaries

- **V1:** text interviews; approximately 8–10 static lessons/scenarios; candidate-owned canvas; structured reports; OpenAI and Baseten (Model API only); local usage tracking, inspector and eval CLI; source-based Docker Compose installation.
- **V1.1:** Anthropic and Gemini provider families (M07a), after the V1 release and before voice. Moved out of V1 on 2026-12-12 (developer decision).
- **V2.1:** cascaded voice with push-to-talk, sequential baseline then partial streaming.
- **V2.2:** automatic turn detection (VAD) and streaming audio.
- **Optional:** full duplex/barge-in, fully streaming voice, prebuilt images if justified. No commitment to these extensions.
- **Excluded:** SaaS/public hosting, authentication/accounts, multi-tenancy, RAG/embeddings/vector store, learning assistant, local generative inference, offline AI interviews, cross-session AI memory, writable AI canvas, automatic provider/model fallback, external telemetry, separate job queue, desktop packaging and Kubernetes.

## 2. Milestone map

All milestones are planned, not marked complete. IDs are delivery labels, not architecture decision IDs.

| ID | Milestone | Depends on | Demonstrable outcome | Learning focus |
|---|---|---|---|---|
| M00 | Foundation | — | Local app boots; keyless CI | AI boundary design |
| M01 | First AI interview | M00 | One scenario, OpenAI, streaming text | Invocation, streaming, usage |
| M02 | Structured interview | M01 | Controlled linear interview | Structured output, LangGraph |
| M03 | Context management | M02 | Long session with budgeted context | Context engineering |
| M04 | Canvas integration | M02, M03 | Candidate graph influences interview | Structured context |
| M05 | Bounded agent behavior | M04 | Three authorized tools | Tool calling, agent loops |
| M06 | Report engine | M03–M05 | Evidence-backed recoverable report | Parallelization, LLM evaluation |
| M07 | V1 completion | M00–M06 | Source-installable V1 (OpenAI, Baseten) | Capability verification, regression eval |
| M07a | Anthropic and Gemini providers (V1.1) | M07 | Two more provider families | Provider portability |
| M08a | Voice sequential baseline | M07a | Push-to-talk STT → LLM → TTS | Cascaded voice |
| M08b | Voice partial streaming | M08a | Ordered audio while text streams | Pipeline overlap, latency |
| M08c | Voice turn detection | M08b | VAD-based turn boundaries | Audio streaming, turn detection |

```mermaid
flowchart TD
    M00[Foundation] --> M01[First AI interview]
    M01 --> M02[Structured interview]
    M02 --> M03[Context management]
    M03 --> M04[Canvas integration]
    M04 --> M05[Bounded agent behavior]
    M05 --> M06[Report engine]
    M06 --> M07[V1 release gate]
    M07 --> M07a[Anthropic and Gemini / V1.1]
    M07a --> M08a[Voice sequential baseline]
    M08a --> M08b[Partial streaming / V2.1]
    M08b --> M08c[VAD / V2.2]
    M08c -. optional .-> F[Barge-in or fully streaming exploration]
```

The main chain is deliberately sequential for AI integration. Independent UI, content authoring, test fixtures and documentation may proceed in parallel against approved contracts. Do not interpret a baseline as permission to release a weaker architecture: experimental paths remain internal until the target behavior is implemented.

## 3. Milestone specifications

### M00 — Project foundation

**Architecture references:** §§2, 9–12, 14–15; decisions 03–09, 41–44, 46–49, 57–62.

**Deliverables**
- Establish repository layout, MIT license, architecture/agent docs, development instructions and `.env.example` without secrets.
- FastAPI/Pydantic backend, React/TypeScript/Vite frontend, async SQLAlchemy/asyncpg, Alembic and official PostgreSQL image in Compose. Serve built frontend from FastAPI; separate dev servers with explicit origins.
- Establish module boundaries and a minimal AI port/fake provider; validate compatibility of LiteLLM SDK, LangChain integration and LangGraph before pinning. Do not implement unused modules wholesale.
- Initial migration, database access, local structured logging, correlation IDs, test fixtures and CI. Start minimal and grow checks with subsequent slices.
- Establish local access and secret-handling controls before accepting real keys or interview content. Bind host port to localhost, keep DB port private, configure Host/Origin and cross-origin protections.

**Acceptance criteria**
- Fresh checkout can be built and started using documented commands; UI reaches API and DB; persisted test data survives normal container restart.
- Migration and production frontend build succeed; fake adapter works without credentials; initial CI runs without paid calls.
- No committed credentials, exposed PostgreSQL port, runtime telemetry or remote frontend assets; local access checks cover supported dev and release modes.
- Dependency choices, commands and initial contracts are documented and reviewed rather than assumed.

**Learning outcome:** explain the provider boundary, async I/O and separation of domain code from framework responses. Routine infrastructure can be agent-heavy.

### M01 — First AI interview

**Architecture references:** §§3–6, 9–12; decisions 01–02, 07, 15–18, 20–23, 27, 31, 33, 42–48.

**Deliverables**
- One validated Markdown/YAML scenario with versioned problem, knowledge, rubric, hints and report-only reference design; capture session snapshot.
- Central LLM Gateway with OpenAI first, explicit session provider and one eligible model as initial profile configuration. Introduce profile contract, centralized bounded retry, normalized usage/errors and capability validation. Broader discovery completed in M07.
- In-memory UI key input and optional `.env`; never return or persist secrets. Disable telemetry/callbacks before real calls.
- Isolated single-pass streaming baseline, then simple chat vertical slice with typed async application events, REST/SSE and persisted session/messages. Baseline is a development experiment, not the final interviewer.
- Record call/model/prompt versions, token usage, cost estimates and latency; display processing/streaming/error states and running usage. Prepare initial eval runner and small curated response/stream fixtures.

**Acceptance criteria**
- Developer can open one scenario, configure OpenAI and receive streamed responses after explicit authorization for real calls; fake-provider E2E path remains keyless.
- Candidate input is persisted before inference; completed assistant response is persisted on success only. Stop/disconnect is best-effort cancellation; retry does not duplicate input or silently switch model/provider.
- Partial streams are not automatically retried; permanent errors are actionable. Missing usage/prices appear unknown, not zero.
- No reference-design leakage into interview prompts; all outbound inference passes through gateway; test secret redaction and unexpected outbound destinations.
- Baseline configuration and any measured quality, TTFT, latency, tokens and cost are documented. Unrun paid experiments remain pending.

**Learning outcome:** understand streaming events, provider request/response normalization, structured errors, retries and token accounting.

### M02 — Structured interview workflow

**Architecture references:** §§4–5, 9–12; decisions 10–14, 21–23, 27, 45, 49–52.

**Deliverables**
- Specify session/turn states, exact action schema, coverage checklists, phase-specific instructions, turn limits and transaction/event contracts.
- Implement linear phases: Problem Introduction → Requirements Clarification → Capacity Estimation → High-Level Design → Deep Dive → Trade-offs & Wrap-up → Completed.
- Temporary per-turn LangGraph: context → structured decision → deterministic guards → streaming response → atomic commit. Two normal LLM calls; response has no tools.
- Support controlled phase exit with unmet coverage, soft time targets, pause/resume, explicit early finish and separate report action (report generation implemented in M06).
- Add intent/off-topic/injection handling in the existing decision call, trusted/untrusted context separation, safe Markdown rendering and hint boundaries.
- Extend CLI eval harness with deterministic action/intent/transition checks, semantic judge interface and versioned datasets. Keep judge runs explicit and paid only with approval.

**Acceptance criteria**
- No ordinary skipping/backtracking; deterministic guards reject invalid transitions even if model proposes them. Controlled exits retain unmet criteria; completion does not imply competence.
- Failed/canceled turns retain original input, do not commit assistant/state effects and can be retried idempotently. Conflicting writes are prevented; phase change event emitted only after commit.
- Pause/resume and early finish work; time targets never force automatic closure on disconnect. PostgreSQL is authoritative, not a persistent interview graph checkpoint.
- Decision and response prompts are separately versioned; compare single-pass vs decision-first with fixed curated cases when authorized. Add regression cases for injection, off-topic and invalid structured output.

**Learning outcome:** structured output, deterministic control around probabilistic decisions, conditional graph routing and transaction boundaries.

### M03 — Context management

**Architecture references:** §§5–6, 9, 11–12; decisions 27–33, 42, 47–52.

**Deliverables**
- Independent shared context mechanisms with workflow-specific information policies. Modular task/phase prompts using LangChain components; Git-versioned templates.
- Keep current phase verbatim, summarize completed phases from original transcripts, store critical requirements/constraints as structured domain facts and preserve full transcript.
- Proactive token estimation, output reserve, safety margin and deterministic compression priorities. Specify handling when mandatory inputs cannot fit.
- Static scenario grounding; only approved action/evaluation result informs response, not reference solution. No retrieval or cross-session AI memory.
- Instrument compression, summary calls and estimates vs actual usage. Introduce optional redacted debug tracing and independent deletion as execution observability matures.

**Acceptance criteria**
- Long synthetic session exercises summary creation and budget enforcement; prior-phase critical facts survive; full original transcript remains intact.
- No summary-of-summary pipeline; essential instructions/facts/evidence are not silently discarded. Oversized essential context produces a controlled recovery/error.
- New sessions do not receive earlier session results; provider policy applies to summaries. Debug off by default and does not alter workflow or add calls.
- Prepare full-history vs phase-summary experiment with information-retention checks and human/semantic review; record quality, latency and usage where measured.

**Learning outcome:** context assembly, compression trade-offs, token estimation error and information-retention evaluation.

### M04 — Canvas integration

**Architecture references:** §§4–6, 9–10; decisions 22, 24–26, 29, 41, 45.

**Deliverables**
- Approve graph library, graph schemas, revision identity and API contracts. Candidate-owned interactive nodes/edges and separate semantic projection for models.
- Debounced REST autosave, stale-write protection, immutable turn revision and graph validation. Store relational revision metadata with validated JSONB payload/version.
- Include semantic graph in task-specific context; treat labels/attributes as untrusted data. No screenshots, viewport or UI layout in model input.
- Update turn retry and evidence contracts for immutable revisions.

**Acceptance criteria**
- Candidate can edit and restore a graph; invalid references and stale writes are handled. Canvas autosave triggers no inference.
- Each submitted turn captures exact revision before invocation; retry uses original revision even after subsequent edits. Concurrent edits cannot alter a frozen snapshot.
- AI can discuss graph but cannot edit it; semantic projection excludes visual layout and is bounded by context policy.
- Test valid/invalid graphs, stale writes, snapshots, retry and untrusted labels; evaluate question relevance on incomplete and alternative designs.

**Learning outcome:** semantic graph representation, multimodal-free structured grounding and versioned evidence.

### M05 — Bounded agent behavior

**Architecture references:** §§4, 7, 10–12; decisions 34–36, 45, 47–52.

**Deliverables**
- Add decision-only model-driven tool loop inside LangGraph. Validate phase, permissions, arguments, timeouts and execution budget in backend.
- Implement only `estimate_capacity` (Capacity/Deep Dive, deterministic read-only), `inspect_canvas` (High-Level Design/Deep Dive, read-only) and `add_constraint` (Deep Dive, staged activation of predefined constraint).
- Initial hard limits: 3 tool iterations and 5 total tool calls per turn. Define safe finalization on exhaustion and structured errors. Disallow duplicate constraint activation.
- Record tool timing, outcome, decision iterations and correlation metadata; build representative tool-selection and injection eval cases.

**Acceptance criteria**
- Allowed tools execute with validated arguments and correct deterministic results; unauthorized phase/tool calls cannot execute. Limits and timeouts enforced even with repeated malformed model requests.
- No tools in response generation; no invented tool result when a call fails or budget is exhausted.
- Constraint mutation commits only with successful turn; failure/cancellation leaves constraint state unchanged. Duplicate activation rejected.
- Test tool authorization, arithmetic/graph results, exhaustion, rollback and retries. Evaluate tool-selection accuracy and added latency/cost with approved cases.

**Learning outcome:** bounded ReAct-like orchestration, model-driven selection, observation feedback and safe side effects.

### M06 — Report engine

**Architecture references:** §§8–9, 11–12; decisions 13, 19, 37–42, 47–52.

**Deliverables**
- Explicit report request separate from ending interview; freeze original transcript, canvas evidence, rubric and report-only reference design. Use session provider and Quality profile.
- Establish single-pass evaluation baseline; target LangGraph fan-out/fan-in with bounded concurrency, validated criterion evaluations, synthesis and deterministic aggregation.
- Anchored criteria and explicit weights; define missing-evidence scoring (`not_addressed`, `insufficient_evidence`) before implementation. Distinguish coverage from performance; accept alternative valid designs.
- Evidence references to stored messages/revisions; validate IDs, ownership, criterion and score bounds. Render original quotations directly. Synthesis cannot change scores.
- In-process asyncio report tasks, persistent job state, PostgreSQL LangGraph checkpointing, startup detection of incomplete jobs, explicit resume, duplicate-job protection and shutdown handling. No automatic paid recovery.
- Report UI with progress/status, strengths, weaknesses, actionable feedback and evidence-backed scores; history/progress queries separate from AI context.

**Acceptance criteria**
- Ending interview makes no report calls; explicit request creates one active job. Browser disconnect does not stop it.
- Parallel outputs are validated; deterministic aggregation matches fixture expectations; synthesis cannot overwrite criterion scores. Missing evidence is not fabricated; wrong-session IDs rejected.
- Simulated process restart exposes interrupted job; explicit resume uses available checkpoints without automatic paid calls. Test partial fan-out failure, duplicate request and recovery; disclose possible repeated billing after crash.
- Reports persist as domain data independently of framework checkpoints. User can inspect original evidence and configuration versions.
- Compare single-pass vs parallel and unanchored vs anchored evaluation with curated transcripts/human labels; evaluate semantic evidence support, judge disagreement, cost and latency. No extra runtime verifier or evaluator-optimizer loop.

**Learning outcome:** parallelization, durable workflow state, LLM-as-evaluator, scoring calibration, evidence grounding and recovery semantics.

### M07 — V1 completion and release readiness

**Architecture references:** §§1–12, 14–16; decisions 01–52, 57–62.

Anthropic and Gemini moved to M07a on 2026-12-12 (developer decision); V1 ships with OpenAI and Baseten.

**Deliverables**
- Complete explicit Fast/Balanced/Quality settings, dynamic discovery, verified/unverified capability records and compatibility checks for OpenAI and Baseten, provider-generic so M07a only adds providers; no curated static catalog or automatic fallback.
- Expand static lessons/scenarios to approximately 8–10, including reviewed knowledge, hints, coverage criteria, anchored rubrics and reference designs. Validate content and licensing; preserve existing session snapshots across edits.
- Complete session history, pause/resume, usage display, report UI and minimal Execution Inspector. Complete opt-in trace controls and independent deletion, without building a general tracing platform.
- Complete the custom eval CLI: dataset loader, runner, deterministic and judge evaluators, human labels/calibration, metrics and experiment comparison; local JSON/optional CSV results. Separate development and held-out data; review synthetic expansion. No automatic ingestion of real interviews.
- Complete security, privacy, outbound tests, dependency/content license checks, comprehensive keyless CI, installation and troubleshooting docs. Source distribution only; no CD or image publishing.

**Acceptance criteria**
- Fresh clone supports documented Compose install; production frontend/API same-origin, database volume persists, PostgreSQL port is private. No auth or public deployment claim.
- Record verified configurations and gaps for each V1 provider family (OpenAI, Baseten); unverified model capabilities are identified and known incompatible configurations are rejected. No silent fallback or blanket model compatibility claim.
- Baseten's url-shortener text session including graph, tools and explicit report is exercised through an approved smoke run, or a blocker is recorded. OpenAI's paid smoke and other scenario paid runs moved to M07a / REA-151 by developer clarification on 2026-12-14; existing V1 adapters remain available with missing evidence explicitly recorded. Deterministic CI exercises equivalent contracts without keys. Missing real-provider verification blocks a verified compatibility claim.
- Validate local access/CSRF, safe rendering, redaction across errors/checkpoints/debug logs and outbound behavior. Explain plaintext `.env`, local process access, provider retention and limits of application-level isolation.
- Review held-out evaluation results and known quality/cost/latency limitations. No invented benchmark or numeric quality threshold; developers approve release readiness based on evidence.
- Required CI checks pass, license/content review complete and human review recorded. V1 contains no voice dependency or feature requirement, and claims no Anthropic or Gemini support.

**Learning outcome:** capability verification, prompt regressions, evaluation calibration and end-to-end LLM system reliability.

### M07a — Anthropic and Gemini providers (V1.1)

**Architecture references:** §3; decisions 15–18, 20 (amended 2026-12-12).

**Deliverables**
- LiteLLM bump and capability spike for Anthropic and Gemini; paid probes only with approval.
- Integrate Anthropic and Gemini (Google AI Studio only) behind the existing gateway: normalized structured output, streaming, tool calls, usage and errors; provider isolation, no fallback.
- Add both families to the provider CHECK migration, settings, key checks, redaction, outbound tests, capability records and discovery built in M07.
- One approved smoke run per new family through the M07 session runner; update the release record.
- Complete the deferred OpenAI paid full-session/report smoke (REA-151, moved from M07 on 2026-12-14); revalidate the configuration and obtain fresh approval before execution.
- Run the deferred non-url-shortener scenario paid smokes (REA-151); each run needs its own reviewed configuration and approval. Shared fake cases remain available for deterministic CI.

**Acceptance criteria**
- Each new family has explicitly verified eligible configurations or recorded blockers; unverified capabilities are labeled; known incompatible configurations are rejected. No silent fallback.
- Deterministic CI covers both families without keys; existing OpenAI and Baseten behavior is unchanged.
- At least one complete text session including graph, tools and explicit report per new family through approved smoke runs, or a recorded blocker.

**Learning outcome:** provider portability without automatic routing and LiteLLM behavior differences per provider.

### M08a — V2 voice sequential baseline

**Architecture references:** §§3–4, 10–13; decisions 02, 21, 53–56.

**Deliverables**
- Specify voice protocol, model capability eligibility, audio duration/size limits, cancellation and cleanup before implementing WebSocket transport.
- Push-to-talk recording, sequential STT → shared Interview Engine → TTS → playback. User controls turn boundaries; no barge-in.
- Keep all inference in the selected provider; only expose voice when STT, required LLM capabilities and TTS are supported. No cross-provider fallback or local generative inference.
- Ephemeral audio buffers/files; retain text transcript and execution metadata only. Add cleanup for success, failure, cancellation and a documented crash-cleanup approach.
- Capture STT, decision, LLM TTFT, TTS time-to-first-byte, Time to First Audio and end-to-end latency where observable.

**Acceptance criteria**
- Approved compatible provider completes push-to-talk turn using existing phase/context/tool/report rules. Voice-disabled provider cannot start voice session.
- Audio is absent from persistent storage and debug traces; cleanup paths tested. Text persists only according to normal turn success semantics.
- TTS failure preserves successfully committed text; user can continue in text or explicitly retry TTS without regenerating the interview turn.
- Fake audio/provider integration tests run keylessly; real audio experiments use approved data/credentials and report measured baseline or pending status.

**Learning outcome:** cascaded audio pipeline, transport adapters, provider capability differences and latency decomposition.

### M08b — V2.1 partial streaming

**Architecture references:** §13; decisions 53–56.

**Deliverables**
- Preserve push-to-talk; segment streaming text into meaningful phrases/sentences, overlap response generation with TTS, and queue ordered playback. Keep transcript visible.
- Define buffering, backpressure, cancellation, partial playback and failed-response semantics before implementation. Do not mark partial failed generation as a successful domain turn.
- Tune segment size and concurrency using baseline measurements, not fixed untested latency targets.

**Acceptance criteria**
- Decision and domain guards complete before TTS begins; playback is ordered, without token-by-token TTS calls. Successful text remains recoverable when TTS fails.
- Tests cover ordering, backpressure, cancellation, partial generation failure and ephemeral cleanup. No new interview turn while prior response is active in the push-to-talk model.
- Compare sequential vs partial streaming with matched inputs; record Time to First Audio, total latency, usage/cost and playback quality. If improvement is inconclusive, document and review rather than claiming a win.

**Learning outcome:** streaming overlap, segmentation, perceived latency and distributed failure across a single pipeline.

### M08c — V2.2 automatic turn detection

**Architecture references:** §13; decisions 53–56.

**Deliverables**
- Specify VAD/automatic end-of-turn behavior and streaming audio lifecycle; account for thinking and canvas-editing pauses common in system design interviews.
- Preserve shared interview logic and provider boundaries; maintain explicit recovery for misdetected turns. Local non-generative audio processing is permitted.
- Measure false starts/ends and latency with representative audio cases. Do not introduce native speech-to-speech or require full-duplex behavior.

**Acceptance criteria**
- Automatic boundaries work on reviewed representative speech/silence cases; premature turn detection and silence errors have defined recovery behavior.
- No accidental overlapping domain turns, raw audio persistence or provider switching. Cancellation and cleanup are tested.
- Developers review turn-detection accuracy and latency before accepting V2.2. Fully streaming STT, barge-in and full duplex remain optional separate decisions; require heard-versus-generated transcript/commit policy before implementation.

**Learning outcome:** audio turn detection, streaming state and UX trade-offs under realistic pauses.

## 4. Cross-cutting work and quality gates

Do not postpone these workstreams until M07. The milestone indicates when a capability first becomes useful, not when its maintenance ends.

| Workstream | Start | Continue through |
|---|---|---|
| Keyless deterministic tests and CI | M00 | Every slice |
| Secret handling, outbound policy, local access | M00 | Every provider/UI/voice change |
| Usage, correlation IDs and execution metadata | M00–M01 | Every AI invocation |
| Minimal eval CLI and curated cases | M01–M02 | All AI changes |
| Prompt/workflow/config/schema version tracking | M01 | All AI/data changes |
| Optional debug traces and inspector | M03 | M07 and later voice metadata |
| Human calibration and held-out evaluation | M02 onward | M07 and future regressions |
| Incremental specs and experiment notes | M00 | Every relevant milestone |

### Definition of Done (per slice)

- [ ] Approved acceptance criteria are satisfied; no unapproved dependency, schema, API or architecture changes.
- [ ] Relevant deterministic tests and quality checks have actually run; failures, skips and blockers are disclosed.
- [ ] Privacy, provider isolation, state integrity, failure and cancellation paths reviewed as applicable.
- [ ] AI changes include versioned eval cases and an appropriate comparison baseline; paid runs require explicit approval and unrun experiments remain marked pending.
- [ ] Quality, latency, token usage and estimated cost effects are recorded or marked unmeasured; unknown usage is not zero.
- [ ] Developers review the mechanism and its alternatives; agent does not certify human understanding.
- [ ] Documentation reflects verified behavior and human review is complete before merge.

A roadmap checkbox is not a substitute for a passing test, actual provider validation, or explicit approval. If a milestone cannot satisfy a criterion, record the blocker and obtain human agreement before changing scope or proceeding to a dependent release gate.

## 5. Evaluation experiment backlog

| Experiment | Earliest milestone | Comparison and measures |
|---|---|---|
| Interview orchestration | M02 | Single-pass vs decision-first; action/transition correctness, relevance, leakage, latency, usage |
| Context management | M03 | Full history vs phase summaries; retention of critical facts, context size, quality, usage |
| Canvas grounding | M04 | Semantic graph fixtures; relevance, correct graph interpretation, injection resistance |
| Tool behavior | M05 | Correct selection/arguments, unauthorized attempts, exhaustion, additional latency/cost |
| Report architecture | M06 | Single-pass vs parallel evaluation; criterion agreement, evidence support, latency/cost |
| Rubric anchors | M06 | Anchored vs unanchored; human-label agreement and score variability |
| Model/profile and prompt changes | M02–M07 | Fixed datasets; compare explicit configurations, quality, latency and cost |
| Voice overlap | M08b | Sequential vs partial streaming; first audible response, total latency, playback quality |
| VAD | M08c | Manual boundary vs automatic detection; premature/late ends and latency |

Use the same versioned cases and comparable configurations for paired experiments where practical. Record model IDs, parameters, prompt/workflow versions, dataset split, evaluator/judge configuration, sample counts, failures, metrics and limitations. Treat judge outputs as fallible; use human labels and inspect disagreement. Keep held-out data separate from prompt tuning. The architecture's suggested 120 cases and 5–10 full transcripts are planning references, not mandatory release quotas. Store approved datasets in Git; results locally as JSON/optional CSV, with curated non-sensitive experiment summaries in documentation. No continuous paid eval or automatic prompt optimization.

## 6. Collaboration and coding-agent workflow

Two developers can work in parallel on isolated tasks with stable contracts; no fixed person-to-role assignment is assumed. Suggested split: one explores the AI mechanism and evaluation while the other integrates the approved slice or prepares UI/content/test fixtures. Rotate responsibilities so both understand core LLM mechanisms. Coordinate shared contracts, migrations and workflow edits before parallel changes.

For each milestone:
1. Review architecture sections and identify decisions requiring human approval.
2. Write a focused module specification and milestone tasks with scope, dependencies, acceptance criteria and test/eval plan.
3. Prototype the AI mechanism with fake or explicitly approved real calls, then integrate the smallest end-to-end slice.
4. Use coding agents for bounded implementation; require approval for gated changes and real paid calls per `AGENTS.md`.
5. Review diffs, tests and experiment evidence. Record trade-offs, unresolved questions and verified findings before closing the milestone.

Suggested task record: milestone/task ID, objective, dependencies, allowed scope, relevant decision IDs, acceptance criteria, validation commands (after repository setup), experiment authorization status, owner/reviewer and open questions. Keep specifications incremental; avoid formal paperwork for trivial changes.

## 7. Open decisions and release risks

| Area | Resolve before | Evidence needed |
|---|---|---|
| Dependency/toolchain compatibility and commands | M00/M01 | Actual build, tests and adapter smoke checks |
| Exact provider retry/capability/usage behavior | M01; V1 providers by M07, Anthropic and Gemini by M07a | Approved provider tests and outbound checks |
| Action schema, phase limits, cancellation and transaction contracts | M02 | Module spec and failure-path tests |
| Token reserves, compression order and summary fidelity | M03 | Budget tests and retention experiment |
| Graph library, schema and revision semantics | M04 | Approved contracts and concurrency tests |
| Safe loop finalization/tool timeouts | M05 | Exhaustion and rollback tests |
| Report weighting, missing evidence, fan-out concurrency and checkpoints | M06 | Approved spec, recovery tests, calibration |
| Local access controls, trace redaction and licensing | Start M00; finish M07 | Security tests and license review |
| Voice eligibility, playback/commit semantics and buffer settings | M08a/M08b | Approved voice specs and actual latency tests |

No calendar commitments, implementation status, empirical performance gains or provider compatibility guarantees are made by this roadmap. Update status only from verified implementation and human acceptance. If architecture changes are needed, obtain approval and update the authoritative architecture before adjusting dependent milestones.

## 8. Immediate next step

Prepare the M00 foundation specification and a small implementation task list. Inspect the actual repository state, settle package/tool versions and development commands, agree the initial module boundaries and local access configuration, and define the first keyless CI and Compose smoke checks. Do not generate all future module implementations or specifications upfront. After M00 acceptance, start the M01 single-scenario streaming baseline.
