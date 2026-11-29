# M00 — Project Foundation: Implementation Tasks

Status: Proposed for human approval; no implementation or tests performed.
Repository destination: `docs/development/milestones/M00-project-foundation.md`.
Authority: `ARCHITECTURE.md` (decisions 03–09, 41–44, 46–49, 57–62), `AGENTS.md`, and `ROADMAP.md` M00. These tasks refine delivery, not architecture. Where an implementation choice is proposed below, obtain approval before changing dependencies, schemas or public contracts.

## Goal and boundaries

Deliver a fresh-checkout, local-only application with a React screen that reaches FastAPI and verifies PostgreSQL connectivity, an initial migration, a keyless fake AI boundary, structured local logs and automated checks. Learn the AI boundary, async I/O and framework-independent domain contracts; delegate routine setup to coding agents. No real provider requests, interviews, scenario engine, report engine, canvas, SSE, voice, eval harness, model discovery, API key UI or production domain tables in M00. No authentication, remote telemetry, additional runtime services, deployment or image publishing.

## Proposed implementation conventions (approval gate)

- Monorepo with `backend/`, `frontend/`, `content/`, `tests/`, `docs/`, `.github/workflows/`, root `compose.yaml`, `.env.example`, README and LICENSE. Keep root architecture/agent docs and place ROADMAP at its documented destination; do not duplicate authoritative copies.
- Backend package `app` with `main.py`, configuration, and only active `persistence`, `llm`, `observability` modules. Do not create empty service layers for future modules. Tests under root `tests/`; frontend tests can be colocated.
- Candidate tooling: uv with committed lockfile for Python, npm with committed lockfile for frontend. Select and document supported Python, Node and PostgreSQL versions after compatibility checks; no version is asserted verified here. Proposed quality tools: Ruff, mypy, pytest, ESLint, Prettier, tsc, Vitest; browser smoke test using Playwright if approved. Approve dependencies before installation/pinning. No paid calls during validation.
- Proposed local contracts: `GET /api/health` returns 200 with `{"status":"ok"}` without DB access; `GET /api/ready` checks DB and migration readiness, returns 200 with `{"status":"ready"}` or 503 with `{"status":"not_ready"}` without leaking internal details. Health/ready are read-only. Agree contracts before T02/T04. No public fake inference endpoint or debug write endpoint.
- Proposed initial migration is a minimal infrastructure revision (may be empty apart from Alembic bookkeeping). Demonstrate persisted test data using a disposable integration-test table in a dedicated test database or Compose test volume, not a speculative production table. Verify a normal DB container restart, never volume deletion. Decide exact schema/test approach before T03.
- Proposed release origin `http://127.0.0.1:8000`; development frontend `http://127.0.0.1:5173` and API `http://127.0.0.1:8000`. Both host bindings loopback. If localhost aliases are supported, enumerate them explicitly and test. No wildcard origins/hosts.

## Task map

| ID | Task | Depends on | Suggested owner |
|---|---|---|---|
| T01 | Repository and development tooling | — | Joint |
| T02 | Backend foundation | T01 | A |
| T03 | PostgreSQL and persistence | T02 | A |
| T04 | Frontend foundation | T01 | B |
| T05 | Local security controls | T02, T04 | B with A review |
| T06 | AI port and fake provider | T02 | A |
| T07 | LLM dependency compatibility | T06 | A |
| T08 | Structured logging and correlation | T02 | A or B |
| T09 | Docker Compose integration | T03, T04, T05 | B |
| T10 | Automated tests and CI | T03–T09 | Joint |
| T11 | Documentation and foundation review | T10 | Joint |

IDs below are prefixed M00 in GitHub issues. Ownership is suggested, not assigned. Tasks can overlap only against agreed contracts and without conflicting edits to shared manifests or app entrypoints.

```mermaid
flowchart TD
 T01 --> T02 & T04
 T02 --> T03 & T05 & T06 & T08
 T04 --> T05 & T09
 T03 --> T09
 T05 --> T09
 T06 --> T07
 T07 --> T10
 T08 --> T10
 T09 --> T10
 T10 --> T11
```

## M00-T01 — Repository and development tooling

Goal: establish reproducible project layout and approved toolchain.

Implementation:
- Preserve existing architecture, agent and roadmap documents; add MIT LICENSE with human-confirmed copyright holder/year, README skeleton, `.gitignore`, `.env.example` with non-secret placeholders, and editor/formatting configuration only as useful.
- Agree on package managers, supported runtime versions, dependency groups and lockfile policy. Create minimal manifests/configuration or coordinate them with T02/T04. Record actual setup commands after validation.
- Establish shared conventions for test locations and PR handoff; no speculative module scaffolding.

Acceptance:
- [ ] Layout and toolchain approved by both developers; dependencies and proposed health contracts reviewed.
- [ ] Clean checkout can install approved development dependencies using documented commands when manifests are available.
- [ ] Secret/local build/cache files are ignored; example env contains no real credentials.
- [ ] Existing authoritative docs preserved; license details confirmed by humans.

## M00-T02 — Backend foundation

Goal: minimal typed FastAPI application with predictable lifecycle and health contract.

Implementation:
- Add app factory or equally simple testable composition, Pydantic-based settings (approved dependencies only), lifespan hook and API routing; keep framework details outside AI domain contract.
- Implement agreed liveness route, readiness interface for T03 and basic error responses. Avoid exposing config, exception internals or secrets.
- Support test injection of settings/dependencies; no network calls at import time. Single backend process in supported release configuration.

Acceptance:
- [ ] Backend starts and liveness returns approved response without DB or API keys.
- [ ] Startup/shutdown and invalid settings tested; readiness is not falsely healthy before T03 integration.
- [ ] Async paths avoid blocking I/O; no interviews or real AI integration.

## M00-T03 — PostgreSQL and persistence

Goal: establish durable local persistence, not future business schema.

Implementation:
- Use SQLAlchemy 2 async engine, asyncpg and explicit session/transaction lifecycle. Configure DB URL via local settings; redact credentials.
- Add Alembic config and approved initial revision; define migration execution policy (proposed explicit migration command or one-shot startup step, never per request).
- Connect readiness check to DB and expected migration state with bounded timeout. Dispose engine at shutdown.
- Integration fixtures use isolated PostgreSQL database/volume and approved test-only persistence probe.

Acceptance:
- [ ] Fresh DB upgrades to head; repeated upgrade is safe; migration state verified.
- [ ] Transaction commit/rollback and connection cleanup tested against real PostgreSQL.
- [ ] Readiness reports unavailable DB or unapplied migration as not ready.
- [ ] No production domain tables invented; no SQLite substitution for PostgreSQL integration tests.
- [ ] Persistence probe available for restart validation in T09.

## M00-T04 — Frontend foundation

Goal: minimal React/TypeScript/Vite application, local assets and API connectivity.

Implementation:
- Scaffold a simple status page with backend and database readiness, loading/error/retry states; use agreed API contracts, mocked responses until T03 is ready.
- Use relative `/api` URLs in production; development uses explicit approved local API origin or proxy with corresponding security tests.
- Configure lint, type checking and production build; no remote fonts/icons, analytics, provider requests, canvas library or state framework without approval.

Acceptance:
- [ ] UI displays success, unavailable and loading states correctly; no credentials required.
- [ ] Type checks, tests and production build pass; static assets bundled locally.
- [ ] No interview UI or placeholder functionality presented as working AI.

## M00-T05 — Local security controls

Goal: establish local trust boundary before real keys/content arrive in M01.

Implementation:
- Explicit Host allowlist and Origin policy, exact development CORS origins, same-origin release; reject unexpected Host and disallowed browser origins, including null origin where relevant.
- Propose and obtain approval for mutation policy: require trusted Origin for browser mutations (reject absent/unknown Origin unless a reviewed non-browser contract exists), JSON content type and a non-simple custom header; no state-changing GET. CORS is complementary, not sole protection. Test the policy with a test-only route, not a deployed mutation endpoint.
- Ensure no runtime analytics, cloud tracing, update checks or remote frontend assets. Add outbound-request regression checks using controlled fake traffic; no firewall/egress proxy claims.
- Document localhost is not authentication, other local processes can access app, public deployment unsupported.

Acceptance:
- [ ] Allowed dev/release requests work; invalid Host, foreign Origin, null/absent mutation Origin and simple cross-origin mutation attempts rejected per approved policy.
- [ ] Security tests cover release and development settings; no wildcard CORS.
- [ ] No unexpected runtime outbound calls in tested keyless paths; no secrets in responses.
- [ ] Actual middleware policy reviewed; deferred M01 key-handling features are not claimed implemented.

## M00-T06 — AI port and fake provider

Goal: demonstrate a framework-independent AI boundary without paid inference.

Implementation:
- Define minimal typed request/result/error contract and async adapter interface with explicit provider/model selection; avoid building complete model profiles, retry, usage normalization or streaming protocol until M01.
- Implement deterministic configurable fake adapter for success/error fixtures. It must not impersonate a real provider silently; composition explicitly selects fake in tests.
- Add minimal provider identity validation at boundary; never fall back to a different model/provider. Domain code imports contract, not SDK response objects.

Acceptance:
- [ ] Async fake success and failure tests pass without credentials or network.
- [ ] Mismatched provider selection rejected; no fallback path.
- [ ] Fake test proves dependency injection and normalized contract; no public fake chat endpoint.
- [ ] Explain where provider SDKs and later LangGraph workflow will sit, without implementing them here.

## M00-T07 — LLM dependency compatibility spike

Goal: verify approved stack can coexist before pinning; not a real-provider integration.

Implementation:
- In isolated environment check LiteLLM SDK (not proxy), LangChain integration including candidate `langchain-litellm`, LangGraph and candidate PostgreSQL checkpoint package compatibility with selected Python runtime.
- Review dependency resolution, imports, supported interfaces, telemetry/callback configuration and license metadata. Run a minimal offline/mock structured invocation and trivial graph with fake adapter where feasible; no provider key or external inference.
- Record candidate versions, commands, observed results, failures and unverified capabilities; request approval for actual manifest/lock updates. If compatibility fails, stop and propose alternatives without silently changing architecture.

Acceptance:
- [ ] Reproducible spike notes include actual resolver/import/mock results and approved version choices or explicit blocker.
- [ ] No paid calls; unexpected network traffic during runtime checks fails validation. Package installation downloads are distinct from runtime.
- [ ] Real provider streaming, tools, usage, checkpoint recovery and capabilities remain unverified until later relevant milestones.
- [ ] No production LangGraph workflow or persistent checkpoint infrastructure built prematurely.

## M00-T08 — Structured logging and correlation

Goal: establish minimal local diagnostic foundation.

Implementation:
- Configure structured local logs with timestamp, level, event, correlation ID and safe error metadata. Use request-scoped generated or validated bounded IDs; propagate through API and test fake boundary.
- Redact authorization, API keys, DB credentials and sensitive payloads; avoid dumping settings or request bodies. Keep debug tracing off; no full prompt storage or inspector UI yet.
- Document log location/retention approach (stdout/local container logs with bounded rotation proposed; approve exact setting).

Acceptance:
- [ ] Tests demonstrate correlation across request and downstream event, including concurrent requests.
- [ ] Sentinel secret values absent from logs and errors; no external log sink.
- [ ] Logging does not alter fake execution behavior; no persistent AI call metadata schema prematurely added.

## M00-T09 — Docker Compose integration

Goal: one supported source-build path on local machine.

Implementation:
- Multi-stage app Dockerfile builds React and serves assets through FastAPI; preserve `/api` routing and avoid SPA fallback swallowing API errors. Compose has app + official PostgreSQL image, persistent named volume, health checks and documented migration order. Publish app on `127.0.0.1:8000` only; DB internal only. One app process; no registry publishing.
- Development uses separate local servers; document DB connectivity without exposing DB port (e.g. backend dev process in Compose with source mount, frontend on host; approve exact dev topology).
- Use test volume/database for persistence verification; never delete user volumes. Ensure no secrets baked into images or copied in build context.

Acceptance:
- [ ] Fresh clone builds and starts with documented commands; UI, health and readiness work in production mode.
- [ ] DB restart preserves committed test probe data; migration state remains valid.
- [ ] Inspect effective Compose configuration for loopback app binding and no published DB port; test startup failures and recovery.
- [ ] Separate dev mode works with approved security settings. No external assets or unexpected runtime network calls in smoke path.

## M00-T10 — Automated tests and CI

Goal: keyless, deterministic regression gate.

Implementation:
- GitHub Actions checks approved backend lint/format/types, unit/integration tests with isolated PostgreSQL, migration validation; frontend lint/format/types/tests/build; Docker Compose build and smoke test.
- Run security, fake adapter, correlation and secret redaction checks. Browser smoke validates UI readiness if approved tooling available. Use timeouts/cleanup; retain safe failure diagnostics.
- CI never reads provider credentials or performs paid calls; block unexpected outbound runtime inference in test paths, while allowing dependency/image downloads in setup. No CD, publishing or scheduled evals.

Acceptance:
- [ ] CI definitions reviewed and local equivalent commands run; actual GitHub run status reported separately, never assumed green.
- [ ] Unit/integration tests fail when key contracts/security assertions regress.
- [ ] Migration, frontend build, Compose smoke and persistence tests pass or blockers explicitly recorded; no secrets required.

## M00-T11 — Documentation and foundation review

Goal: human acceptance gate for M01.

Implementation:
- Complete README with prerequisites, clean install/start/stop, dev commands, migration/test commands, health URLs, troubleshooting, volume persistence and safe cleanup guidance. Clearly distinguish stopping from destructive volume deletion.
- Record approved versions, actual commands, security limitations, spike results and open issues. Add CONTRIBUTING/SECURITY baseline consistent with architecture; keep docs concise. Confirm MIT license attribution and dependency notices as applicable.
- Conduct joint demo: clean source start, UI/DB readiness, restart persistence, keyless fake adapter, CI evidence. Review changes and learning outcome: explain AI port, async DB/session lifecycle and framework boundary.

Acceptance:
- [ ] Both developers review scope, contracts and documented commands; clean-checkout evidence captured.
- [ ] All M00 acceptance criteria verified or explicitly blocked; no milestone completion claim if required checks are missing.
- [ ] No paid calls or production interview data; next milestone scope remains M01.

## Parallel work and integration

After joint T01 approval, A owns backend T02/T03/T06/T07; B owns frontend T04, then security T05 and Compose T09. Assign T08 to available developer once T02 merges. Coordinate shared settings, entrypoint, manifests and test contracts before concurrent edits. T10/T11 are joint integration/review gates. Use short branches per task, human-reviewed PRs and CI; no new approval subsystem.

## Reusable coding-agent task prompt

```text
Implement M00-TXX only, using docs/development/milestones/M00-project-foundation.md.
Read AGENTS.md, ARCHITECTURE.md and ROADMAP.md (at their actual repository paths).
Inspect current repository and prerequisite task status. Identify missing approvals,
propose a concise plan, and stop before unapproved dependencies/schema/API changes.
Implement only the task scope and its acceptance criteria. Add relevant tests and run
actual available checks. Never make real LLM calls, expose secrets, add remote telemetry,
or weaken security to pass tests. Preserve unrelated changes. Report summary, changed
files, architecture impact, validation results, evaluation/cost status (no paid calls),
and open issues/approvals. Do not claim unrun checks passed. Await human review.
```

## Milestone release gate

M00 is complete only when the roadmap's four acceptance bullets are evidenced: fresh source build/UI/API/DB and restart persistence; migration/build/fake adapter/keyless CI; secrets/network/local access checks; documented and reviewed dependency choices/commands/contracts. Neither this document nor a local mock proves provider compatibility, absolute network isolation or actual GitHub CI success. All tasks start pending. No time estimates or fixed developer assignment are imposed.

## Outcome

Recorded when the M00 implementation was finished (REA-15, 2026-11-29). **M00 is not accepted yet:** the human demo and joint review under "Open issues" decide that. The decisions behind it are in the Linear document "M00 Technical Decisions"; this section records what was actually built.

### Versions installed

From `uv.lock`, `frontend/package-lock.json` and the `Dockerfile`:

| Area | Versions |
|---|---|
| Toolchain | Python 3.14 (uv-managed), uv 0.13.9 (Docker and CI), Node 26 (`.nvmrc`), PostgreSQL 18 (`postgres:18-trixie`) |
| Backend runtime | fastapi 0.165.0, uvicorn[standard] 0.54.0, pydantic 2.14.4, pydantic-settings 2.16.3, sqlalchemy[asyncio] 2.1.9, asyncpg 0.32.0, alembic 1.20.1, structlog 26.1.0 |
| Backend dev | pytest 9.2.0, pytest-asyncio 1.5.0, httpx 0.29.0 (approved exception), ruff 0.17.6, mypy 2.4.1, pyyaml 6.0.4 |
| Frontend | react / react-dom 19.3.1, vite 8.3.8, @vitejs/plugin-react 6.3.0, typescript 6.0.3, eslint 10.15.0, typescript-eslint 8.73.0, prettier 3.10.1, vitest 5.1.1, jsdom 31.0.1, @testing-library/react 16.3.3, @playwright/test 1.65.1 |
| Images | `node:26-trixie-slim` (frontend build), `python:3.14-slim-trixie` (builder and runtime), `ghcr.io/astral-sh/uv:0.13.9` |
| CI actions | checkout v7.0.1, setup-node v7.1.0, setup-uv v10.4.0, setup-buildx-action v4.4.1, upload-artifact v7.0.2, each pinned to a commit SHA in `.github/workflows/ci.yml` |

The LLM stack (litellm 1.111.0, the LangChain family, LangGraph, the Postgres checkpointer) is **not** in the app yet. It was checked in the isolated spike: [`docs/development/experiments/M00-llm-dependency-spike.md`](../experiments/M00-llm-dependency-spike.md). Its recommended pin set needs human approval before M01 adds it.

### Commands

The commands that were run and work are in the [README](../../../README.md) and in `AGENTS.md` §8: Compose install and development mode, `scripts/test-db.sh`, unit and integration tests, `scripts/ci-local.sh`, `scripts/check-migrations.sh`, `scripts/compose-smoke.sh` and `scripts/e2e-smoke.sh`.

### Acceptance evidence

| M00 criterion | Evidence |
|---|---|
| A fresh checkout builds and starts with the documented commands; UI → API → DB works; test data survives a container restart | Agent-run fresh clone of `main` at `25dfd1a` (2026-11-29, Windows 11, Docker 29.1.3): the README quick start started all services; `/api/health` was ok and `/api/ready` was ready; the Playwright status-page test passed against it; a probe row survived `docker compose down` and `up`. `scripts/compose-smoke.sh` also proves a row survives a database restart (local and CI). **A fresh-clone run by a developer is still part of the human demo.** |
| Migration and production frontend build succeed; the fake adapter works without credentials; CI runs without paid calls | CI run [46177200101](https://github.com/readyindeed/ai-interview/actions/runs/46177200101) (PR #11): all five jobs passed, including `migrations` (upgrade, no-op upgrade, downgrade, upgrade) and the frontend build. The workflow references no secrets. Fake adapter and gateway tests run in `tests/unit` with no keys. |
| No committed credentials, exposed PostgreSQL port, runtime telemetry or remote frontend assets; local access checks cover dev and release modes | Only `.env.example` (placeholders) is tracked. `compose-smoke` fails if `db` publishes a port. `test_import_no_outbound.py` and the D13 outbound guard cover runtime connections. The e2e test fails on any request outside the page's origin, and the CSP blocks remote assets. `tests/unit/test_security.py` runs the Host, Origin and CSRF checks in both `production` and `development` modes. |
| Dependency choices, commands and initial contracts are documented and reviewed | Decisions D1–D13 and their amendments are in "M00 Technical Decisions"; versions are above; commands are in the README and `AGENTS.md`; the contracts are D6 (HTTP) and D7 (access). **The joint review is part of the human demo.** |

### Known limitations

- The outbound guard is a regression test, not a sandbox, and does not see uvloop's event loop; pytest uses the default asyncio loop (see `SECURITY.md`).
- There is no production endpoint that changes state yet. The CSRF policy is tested through a route that exists only in tests.
- The line-ending and script-mode tests need a git checkout and are skipped in the development container. On Windows, the symlink test is skipped; the proactor event-loop tests run only on Windows.
- vite 8.4 and typescript-eslint 8.74 were deferred, because they were younger than 7 days (D4 amendment).
- Windows clones made before `.gitattributes` (REA-106) can keep CRLF line endings. The README troubleshooting section describes the fix.
- Docker Desktop on Windows sometimes returned transient `500 Internal Server Error` answers during local runs; retrying worked. This is a local environment issue, not a project defect.

### Open issues

- **Human demo** (REA-15 checklist): a developer's fresh-clone run, and both developers explaining the AI port, the async engine and session lifecycle, the framework boundary and the CSRF policy.
- **Branch protection and required checks:** a human repository setting; REA-102 writes the list.
- **M01 pin set** for the LLM stack: needs human approval (spike findings).
- **License review (M07):** psycopg is LGPL-3.0. It is not used in the app yet; it arrives with the LangGraph Postgres checkpointer (M06).
