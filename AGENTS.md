# AGENTS.md — AI Interview Platform

## 1. Mission and authority

This repository is a local-first, open-source system design interview simulator. Two developers build it to learn LLM engineering. They are Python-first and newer to React/TypeScript. This changes how agents work:

- Prefer readable, explicit code over clever code. Avoid abstractions the current task does not need.
- Prefer understandable, testable AI workflows and small vertical slices over infrastructure sophistication or speculative features.
- For AI-core work (gateway, prompts, LangGraph orchestration, context, tools, reports, evals), explain the mechanism, the alternatives considered and the trade-offs in the handoff. The developers must be able to own this code. Do not quietly finish the part they are meant to learn.
- In frontend work, briefly explain non-obvious React/TypeScript patterns.

**Sources, in order of authority:**

1. `ARCHITECTURE.md`: the source of truth for the approved architectural decisions. Read it before implementing a task.
2. Approved amendments recorded in the Linear "Mxx Technical Decisions" documents. Example: the project supports four provider families (`openai`, `baseten`, `anthropic`, `gemini`) instead of three; M01-T11 recorded it in `ARCHITECTURE.md`. A later amendment (2026-12-12) ships `openai` and `baseten` in V1 and moves `anthropic` and `gemini` to M07a (V1.1).
3. The Linear issue you are working on and its milestone's "Mxx Technical Decisions" document. **Linear is the source of truth for tasks**: goals, scope, acceptance criteria and task-level decisions.
4. `docs/development/ROADMAP.md` (milestone scope), `docs/development/milestones/` (background only, not kept in sync with Linear) and module specifications under `docs/development/modules/` when they exist.

This file defines how coding agents work within those decisions; it does not amend them.

Use the current task, repository code and tests to establish implementation context. If instructions, existing code or module specifications conflict with approved architecture, identify the conflict and obtain human approval before changing the affected behavior. Do not silently resolve architectural contradictions. The original study material is educational input, not a binding specification.

Normative terms MUST and MUST NOT indicate requirements; SHOULD indicates a recommendation. Proposed tooling, illustrative schemas and unvalidated numerical examples in the architecture are not finalized implementation contracts.

## 2. Agent autonomy

| May decide independently | Requires human approval before implementation |
|---|---|
| Local names, functions and implementation details | New dependencies or material dependency changes |
| Routine CRUD, UI components and boilerplate | Database schema/migration and public API contract changes |
| Tests and architecture-preserving refactoring | Prompt/context strategies, scoring policies and workflow changes |
| Local error handling within approved contracts | Model routing, retries, provider policy and tool permissions |
| Documentation reflecting verified behavior | Module responsibility changes or changes to approved decisions |

An explicitly approved task can authorize a specific change in the right column; do not seek repeated approval for the same scope. If implementation reveals a materially different decision, request approval again.

Agents MUST NOT independently:

- Expand feature scope, weaken provider isolation or add external services, telemetry or custom endpoints.
- Persist credentials, reveal secret values, or send private interview data to unauthorized destinations.
- Start paid LLM calls or evaluation experiments without explicit developer authorization for the run.
- Remove validation, skip failing tests, weaken assertions or alter expected outputs merely to make CI pass.
- Replace approved architecture with a preferred framework, pattern or alternative stack.
- Merge changes or treat a feature as accepted without human review.

Approval is a human workflow, not a new application subsystem. Repository instructions alone are not a security sandbox.

## 3. Work on a task

1. Inspect repository state, relevant instructions, implementation and tests. Preserve unrelated developer changes.
2. Read the Linear issue (description, comments, blocking relations) and its milestone's "Mxx Technical Decisions" document. Identify the task goal, milestone, acceptance criteria, applicable architecture decisions and scope exclusions. If a necessary contract is missing, propose the smallest specification; escalate only decisions that require approval.
3. Present a concise implementation plan for nontrivial work, including architectural impact, intended files and validation. Obtain approval for gated changes before performing them.
4. Implement the smallest coherent slice. Reuse existing components and patterns; avoid speculative abstraction and unrelated cleanup.
5. Add or update deterministic tests and, for changed AI behavior, relevant eval cases. Run applicable checks using the repository's actual commands.
6. Review the diff for architecture compliance, privacy, error paths, concurrency and accidental scope expansion.
7. Report changed files, behavior, checks actually executed, failures, unverified assumptions and remaining approval needs. Leave the change ready for human review.

**Git and Linear workflow**

- Work on a task branch, never directly on `main`. Use the branch name the developer gives; otherwise name it after the issue ID, `REA-<n>` (see `CONTRIBUTING.md`), not Linear's suggested branch name.
- Commit only when the developer asks. Start the commit subject with the issue ID (for example `REA-6: add FastAPI app factory and health routes`). One coherent change per commit.
- Do not push, open pull requests, merge or change Linear issue status unless the developer asks.
- Record task-level decision changes in Linear (the issue or the milestone's decisions document) after human approval, not only in code or chat.

Do not claim tests passed unless they ran successfully. If tools, credentials, dependencies or environment limitations block validation, state the exact limitation. Do not fabricate benchmark or evaluation results.

## 4. Architecture invariants

### Runtime and boundaries

- Keep a modular monolith with one supported backend execution process. Use Python/FastAPI, React/TypeScript/Vite, PostgreSQL, async SQLAlchemy 2/asyncpg, Alembic and Docker Compose.
- Use LiteLLM SDK (not proxy), LangChain components and LangGraph orchestration. Keep provider/framework objects out of domain rules. Use explicit ports/adapters at critical AI boundaries and simple in-process services elsewhere.
- Respect module ownership: `interview`, `llm`, `context`, `canvas`, `reports`, `content`, `settings`, `observability`, `persistence`, and `voice` (V2). Context provides mechanisms; workflows select information policy. Do not create brokers, microservices or event sourcing.
- Keep production frontend assets served by FastAPI. Text uses REST + SSE; future voice uses WebSocket. Core workflows emit typed application events independently of transport.

### Provider and credentials

- All runtime AI inference goes through the central LLM Gateway. Each session uses one selected provider for decisions, responses, summaries, reports and future STT/TTS. Never silently change provider or model.
- Four provider families are approved: OpenAI, Baseten, Anthropic and Gemini (approved amendment, see §1). V1 ships OpenAI and Baseten (M01); Anthropic and Gemini follow in M07a (V1.1), after the V1 release. Keep explicit Fast/Balanced/Quality profiles; default to one eligible model. Verify capability requirements, especially structured output and tool calling. Dynamic discovery is not dynamic routing.
- Centralize bounded transient retries; avoid stacked retries. Do not automatically retry a partial streamed response. Permanent failures require user action. Record actual available usage and estimated cost, including retries; unknown values are not zero. Technical limits apply, not a monetary cap.
- UI-entered keys remain in backend memory; `.env` is optional plaintext local configuration. Never persist keys in database, browser storage, prompts, checkpoints, logs or traces. Never return keys to the frontend or call provider APIs directly from it.

### Interview, tools and persistence

- Preserve strict linear phases: Problem Introduction → Requirements Clarification → Capacity Estimation → High-Level Design → Deep Dive → Trade-offs & Wrap-up → Completed. No ordinary skipping/backtracking. Use coverage checklists, soft time targets, phase turn limits, controlled exit, pause/resume and explicit early finish. Record unmet criteria; completion is not competence.
- Decision First, Response Second: model proposes action; deterministic backend validates it; response model streams the approved action without tools. Normal flow uses two calls; tools, summaries and retries may add calls.
- Persist candidate input and immutable canvas revision before execution. Keep turn graph execution temporary; PostgreSQL domain state is authoritative. Commit assistant message, phase/state changes and staged constraints atomically only on successful completion.
- Stop/disconnect triggers best-effort cancellation; keep failed input for idempotent retry with original revision. No resumable token stream. Prevent conflicting writes. Emit committed phase changes after commit.
- Decision-only bounded agent loop: initially 3 tool iterations and 5 total tool calls per turn. Validate authorization, phase, arguments and budgets; reject unauthorized calls, prevent duplicate constraint activation, stop safely at limits. Never fabricate a tool result.

| Tool | Allowed phases | Effect |
|---|---|---|
| `estimate_capacity` | Capacity Estimation, Deep Dive | Read-only deterministic calculations |
| `inspect_canvas` | High-Level Design, Deep Dive | Read-only graph analysis |
| `add_constraint` | Deep Dive | Stage predefined constraint; commit on successful turn only |

No additional V1 tools. No dynamic agent budget or response-stage tool calling.

### Context, content and canvas

- Use modular, task-specific, Git-versioned prompts. Keep current-phase messages verbatim and summarize raw completed-phase transcripts. Retain original transcript; preserve critical facts in structured domain state.
- Apply proactive token budgeting with output reserve and safety margin, deterministic compression and controlled errors if essential context cannot fit. Never silently drop critical evidence. No cross-session AI memory.
- Candidate exclusively owns canvas edits. AI receives semantic graph data, not visual coordinates/screenshots. Debounced REST autosave, stale-write protection and immutable turn snapshots are required. Canvas edits do not trigger LLM calls.
- Load static Markdown/YAML lessons and scenarios with Pydantic validation; snapshot scenario/rubric content per session. Ground decisions in scenario knowledge; reference design is report-only. Do not claim certainty when evidence is insufficient.
- No RAG, embeddings, vector storage, external retrieval, learning assistant or local generative inference.

### Reports

- Finishing an interview does not automatically generate a report. Require explicit report request and session provider/Quality profile. Use original transcript, immutable graph evidence, rubric and reference design.
- Target parallel criterion evaluation plus synthesis; single-pass is an experimental baseline. Use anchored criterion scoring, deterministic weights and score aggregation. Synthesis MUST NOT change scores. Keep coverage separate from quality scoring and accept valid alternative designs.
- Validate evidence IDs, session ownership, criterion IDs and score bounds. Display quotations from original stored messages, not model-generated quotations. Support `not_addressed` and `insufficient_evidence`; do not invent evidence. Semantic verification belongs in evals, not an extra runtime judge call.
- Run report jobs as in-process asyncio tasks with PostgreSQL job state and LangGraph persistent checkpoints. Prevent duplicate active jobs; bound parallel calls. Browser disconnect does not stop report generation. Interrupted jobs resume only after user approval; no automatic paid recovery after restart. Checkpoints do not guarantee exactly-once provider billing.

## 5. Privacy and security review

Treat candidate text and canvas labels as untrusted data, distinct from trusted instructions. Apply input/schema validation, structured decision validation, deterministic guards and tool authorization. Use existing decision call for injection/off-topic intent handling; no separate guardrail framework/model. Sanitize rendered Markdown and block remote assets.

Bind published app port to `127.0.0.1`; do not expose PostgreSQL. Production is same-origin; development permits explicit origins only. Validate Host/Origin and protect state-changing requests against CSRF. CORS alone is not sufficient. No authentication/accounts/RBAC/multi-tenancy or supported public deployment.

Disable external analytics, callbacks, cloud tracing, runtime update checks and remote assets. Test unexpected outbound requests. Installation/build downloads are distinct from runtime data flows. The application-level policy is not an OS sandbox; provider retention is outside local control. Do not make stronger privacy guarantees than the implementation supports.

Use hybrid relational + JSONB persistence. Validate JSONB with Pydantic and retain schema versions. Track scenario, rubric, prompt, workflow, app and model configuration versions as applicable. No full execution replay infrastructure.

## 6. Observability rules

- Maintain structured local logs, persistent execution metadata and a minimal application-native inspector. Correlate session, turn, job, workflow and parent execution IDs.
- Record provider/model/task, usage, estimated cost, timings, structured decisions, tool metadata, retries, errors and context compression events where available. Preserve metadata on failed executions as appropriate.
- Full debug tracing is opt-in, off by default, affects subsequent executions and does not change workflow behavior or add LLM calls. Redact secrets including exception paths. Debug records can be deleted separately from domain data.
- Inspect application-visible outputs only; do not request hidden chain-of-thought. No raw audio in debug records. No external observability stack.

## 7. Testing and evaluation

Software correctness and model quality are separate. Deterministic CI MUST run without real provider keys or paid LLM calls. Use fake provider adapters and test actual domain/workflow behavior, not only mocked happy paths.

| Change area | Relevant validation |
|---|---|
| Interview state | Phase guards, controlled exit, successful commit, failure/cancellation, idempotent retry and concurrency |
| Gateway | Provider isolation, capability checks, retry limits, usage normalization, redaction and outbound behavior |
| Context/canvas | Budget enforcement, semantic graph validation, stale writes, snapshot preservation |
| Tools | Phase authorization, argument validation, limits, staged mutation rollback |
| Reports | Score aggregation, evidence ownership, duplicate jobs, checkpoint recovery and synthesis constraints |
| API/UI | Contract tests, stream ordering, error states, safe rendering and local access controls |

For LLM behavior changes, add appropriate component, workflow or session eval cases using the lightweight Python CLI harness. Use deterministic evaluators where possible, LLM judges for semantic quality, and human labels for calibration. Version judge prompts and datasets. Keep development and held-out datasets separate; review synthetic cases before admitting them. Never automatically add real user sessions to eval datasets.

Paid eval runs require explicit approval; use only approved data and provider configuration. Explicit cross-provider evaluation of curated/synthetic data is distinct from runtime provider isolation. Record quality, latency, token/cost and experiment configuration; report missing measurements. Compare baselines fairly. No automatic paid CI, separate eval database/dashboard, distributed execution or automated prompt optimization.

## 8. Development conventions and commands

Follow existing repository conventions and pinned dependencies. Prefer clear typed Python and TypeScript, small testable functions, async I/O on async execution paths, deterministic domain logic and explicit error handling. Avoid blocking the event loop and swallowing cancellation. Keep transaction boundaries explicit. Do not add dependencies for trivial helpers.

Use AI-first vertical slices: understand the AI pattern, create a baseline where relevant, implement and evaluate the component, integrate API/persistence/UI, and document meaningful findings. Do not wait until all AI components are built before integration. Tests and observability evolve with each slice.

Toolchain: Python 3.14 managed by uv 0.13.x (one uv project at the repo root, package `app` in `backend/app/`), Node 26 with npm for `frontend/`. Lockfiles (`uv.lock`, `package-lock.json`) are committed.

Backend commands, run from the repository root:

| Purpose | Command |
|---|---|
| Install exactly from the lockfile | `uv sync --locked` |
| Lint | `uv run ruff check` |
| Format check | `uv run ruff format --check` |
| Type check (strict, `backend/app`) | `uv run mypy` |
| Unit tests (no database, no network) | `uv run pytest tests/unit` |
| Start / stop the disposable test database (`127.0.0.1:55432`, tmpfs) | `scripts/test-db.sh start` / `scripts/test-db.sh stop` |
| Integration tests (real PostgreSQL; fail if the URL is unset) | `APP_TEST_DATABASE_URL=<url printed by start> uv run pytest tests/integration` |
| Apply migrations, then create the report checkpointer's tables (idempotent; the app does neither itself) | `APP_DATABASE_URL=<url> uv run alembic upgrade head` then `APP_DATABASE_URL=<url> uv run python -m app.reports.setup_checkpointer` |
| Run the API locally (on a Windows host add `--loop asyncio:SelectorEventLoop`: psycopg's async mode needs it) | `APP_DATABASE_URL=<url> uv run uvicorn app.main:app --host 127.0.0.1 --no-access-log --timeout-graceful-shutdown 5` |
| Migration round trip on a throwaway database (upgrade, no-op upgrade, downgrade base, upgrade, current = head) | `APP_DATABASE_URL=<url> scripts/check-migrations.sh` |
| Check the prompt manifest and lock; after a prompt change, bump the task versions and rewrite the lock (refuses a missing bump) | `uv run python -m app.content.prompts` / `uv run python -m app.content.prompts --write-lock` |
| Check that every spike lockfile is current (spikes depend on the app; fix with `uv lock` in the spike) | `scripts/check-spike-locks.sh` |
| Local equivalent of the CI backend, migration and frontend jobs (starts/stops the test database itself) | `scripts/ci-local.sh` |
| Keyless eval run (fake mode, migrated database; writes `evals/results/`) | `APP_DATABASE_URL=<url> uv run python -m evals run evals/experiments/m01_baseline.yaml` |
| Keyless whole-session run: every phase, finish and report (fake mode, migrated database) | `APP_DATABASE_URL=<url> uv run python -m evals run evals/experiments/m07_session_smoke.yaml` |
| Live eval run (PAID: needs approval, `--allow-paid`, a key and an interactive `yes`) | `APP_DATABASE_URL=<url> uv run python -m evals run evals/experiments/m01_baseline_baseten_live.yaml --allow-paid` |
| Re-judge the stored decisions of a canvas grounding run, no interviewer calls (PAID for a live experiment, same gate) | `APP_DATABASE_URL=<url> uv run python -m evals rejudge evals/experiments/m04_canvas_grounding.yaml evals/results/<run>.json --judge canvas_grounding@3` |
| Compare a stored report run with the current human labels (no provider call, no database, no key) | `uv run python -m evals relabel evals/results/<run>.json` |
| Check datasets, provenance, judges, experiments and labels (keyless, no database; CI `evals-keyless`) | `uv run python -m evals validate` |
| Compare two stored runs of the same kind: metric and retry deltas, configuration differences (writes nothing) | `uv run python -m evals compare evals/results/<a>.json evals/results/<b>.json` |
| Label agreement and kappa against a run, or between labellers (no provider call, no database, no key) | `uv run python -m evals calibrate --labels evals/labels/<format>/<file>.jsonl [--result evals/results/<run>.json]` |
| Run the held-out split (needs approval and the typed `heldout` confirmation; PAID gate too when live) | `APP_DATABASE_URL=<url> uv run python -m evals run <experiment.yaml> --split heldout` |

Frontend commands, run from `frontend/`:

| Purpose | Command |
|---|---|
| Install exactly from the lockfile | `npm ci` |
| Lint (ESLint, type-aware) | `npm run lint` |
| Format check (Prettier) | `npm run format:check` |
| Type check | `npm run typecheck` |
| Unit tests (Vitest, jsdom, mocked `fetch`) | `npm test` |
| Production build into `frontend/dist` | `npm run build` |
| Dev server on `127.0.0.1:5173`, `/api` proxied to `127.0.0.1:8000` | `npm run dev` |
| Install the Playwright browser (once) | `npx playwright install chromium` |
| Playwright e2e against a running stack (`E2E_BASE_URL`, default `http://127.0.0.1:18000`) | `npx playwright test` |

Docker Compose commands, run from the repository root (`.env` needs `POSTGRES_PASSWORD`):

| Purpose | Command |
|---|---|
| Build and start db, migrate and app on `127.0.0.1:8000` | `docker compose up --build -d` |
| Development mode (backend hot reload; frontend via `npm run dev`) | `docker compose -f compose.yaml -f compose.dev.yaml up --build -d` |
| Stop, keeping the database volume | `docker compose down` |
| End-to-end smoke test in its own project (`ready-indeed-smoke`, port 18000) | `scripts/compose-smoke.sh` |
| Browser e2e test: starts the smoke project, runs `frontend/e2e/`, tears it down | `scripts/e2e-smoke.sh` |

Never run `docker compose down -v` against the default project unless the developer asks: it deletes their database.

Use `uv add` / `uv add --dev` only for approved dependencies, and commit the updated `uv.lock`. Frontend, migration, Compose and CI commands are added here as those parts land (M00). Inspect `pyproject.toml`, `frontend/package.json`, scripts and CI before using a command that is not listed. Do not invent working commands. Source distribution is GitHub + Docker Compose; no image publishing or automatic deployment.

**Dependency versions** (Python and npm, direct and transitive):

- Default: use the latest patch of the approved minor that is at least 7 days old.
- Two cases may use a younger release without asking first:
  - **Security fix:** a published advisory affects the version we would use, and a younger release fixes it.
  - **Version conflict:** the 7-day-old versions cannot be resolved together, or an approved pin requires a younger version.
- In both cases, take the oldest release that solves the problem, and only if it is safe: not a known malicious release, no published advisory that affects it (if an advisory's version range looks wrong, record it), locked with hashes, and no unexpected startup hooks (`.pth`, `sitecustomize`).
- Exempt only that exact version (in uv: `exclude-newer-package` plus a test that pins the version). Record the reason in the milestone's decisions document and report it in the handoff.
- A new package, or a younger release for any other reason, still needs approval (§2).

## 9. Voice scope (V2 only)

Do not implement voice features as part of unrelated V1 tasks. Reuse the interview engine with cascaded STT → LLM → TTS under the same provider policy. Start with push-to-talk and sequential baseline, then partial streaming with meaningful text segments and ordered playback. VAD follows; full duplex/barge-in and fully streaming STT are optional future work. Preserve successful text if TTS fails. Measure latency before optimizing.

Process audio ephemerally; clean temporary buffers/files on success, failure and cancellation. Never persist raw audio, including debug mode. Report scoring uses text/design evidence, not pronunciation or voice characteristics. Specify partial playback/commit semantics before implementing advanced interruptions.

## 10. Documentation and scope control

Keep `ARCHITECTURE.md` authoritative, `AGENTS.md` instructional, and roadmap/milestone files focused on delivery. Create module specifications incrementally before relevant implementation. Record experiment configurations, results and lessons in development documentation. Update documents when approved changes alter their meaning; avoid duplicating entire specifications across files.

V1 is text interviews, static content, candidate-owned canvas, reports, two provider families (OpenAI, Baseten), usage/inspector and eval CLI. V1.1 (M07a) adds Anthropic and Gemini. V2 adds voice. No SaaS, public deployment, local LLMs, offline inference, RAG, cross-session AI memory, writable AI canvas, dedicated task queue, external telemetry, prebuilt application images, desktop packaging or Kubernetes under the approved baseline. MIT licensing does not override third-party licenses; check dependency and content rights before release.

## 11. Definition of Done and handoff

For every change:

- [ ] Acceptance criteria satisfied within approved scope.
- [ ] Relevant deterministic tests and applicable quality checks executed; failures and skipped checks disclosed.
- [ ] Architectural, privacy and security invariants reviewed.
- [ ] Documentation updated when behavior or contracts change.
- [ ] Diff ready for human review; unrelated work preserved.

For AI changes additionally:

- [ ] Relevant eval cases prepared or updated.
- [ ] Necessary paid experiments run only with explicit approval; otherwise marked pending.
- [ ] Quality, latency, token and estimated cost implications examined or explicitly marked unmeasured.
- [ ] Developers can understand the mechanism, alternatives and trade-offs from the implementation and documentation.

Handoff should state: **Summary**, **Changed files**, **Architecture impact**, **Validation performed/results**, **Evaluation and cost status** (if applicable), and **Open issues/approval required**. Human review and CI are the final acceptance gates. An agent must not certify developer understanding on their behalf.
