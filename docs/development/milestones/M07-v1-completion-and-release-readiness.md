# M07 — V1 completion and release readiness: Implementation Issues

**Status:** Proposed issue backlog; implementation not started or verified.

**Authority:** `ARCHITECTURE.md`, `AGENTS.md`, `docs/development/ROADMAP.md` (M07); §§1–12, 14–16; decisions 01–52, 57–62.

**Milestone prerequisite:** M00–M06 accepted by humans.

> **2026-12-12 (developer decision):** Anthropic and Gemini moved to [M07a](M07a-anthropic-and-gemini-providers.md), after the V1 release. V1 ships with OpenAI and Baseten. M07-T01 and M07-T02 below, and the LiteLLM spike (M07-T11 in Linear), moved there; M07-T03 covers OpenAI and Baseten only. Linear (M07 Technical Decisions A13) is the source of truth.
>
> **2026-12-14 (developer clarification):** M07-T10 / REA-104 paid smoke covers Baseten/url-shortener only. OpenAI's paid full-session/report smoke and other scenario paid runs belong to M07a / REA-151; existing V1 adapters remain available with missing smoke evidence explicitly recorded. Older per-provider smoke acceptance text below is superseded by this amendment and the Linear decisions. No new paid run or rerun is authorized here.

**Approval gate:** Review the current repository and relevant module specification before implementation. Obtain human approval for new dependencies, schema/API changes, AI strategy changes and paid calls. No issue grants such approval.

## Roadmap scope and release gate

**Deliverables**
- ~~Integrate Anthropic and Gemini after OpenAI.~~ (Moved to M07a.) Complete explicit Fast/Balanced/Quality settings, dynamic discovery, verified/unverified capability records and compatibility checks; no curated static catalog or automatic fallback.
- Expand static lessons/scenarios to approximately 8–10, including reviewed knowledge, hints, coverage criteria, anchored rubrics and reference designs. Validate content and licensing; preserve existing session snapshots across edits.
- Complete session history, pause/resume, usage display, report UI and minimal Execution Inspector. Complete opt-in trace controls and independent deletion, without building a general tracing platform.
- Complete the custom eval CLI: dataset loader, runner, deterministic and judge evaluators, human labels/calibration, metrics and experiment comparison; local JSON/optional CSV results. Separate development and held-out data; review synthetic expansion. No automatic ingestion of real interviews.
- Complete security, privacy, outbound tests, dependency/content license checks, comprehensive keyless CI, installation and troubleshooting docs. Source distribution only; no CD or image publishing.

**Acceptance criteria**
- Fresh clone supports documented Compose install; production frontend/API same-origin, database volume persists, PostgreSQL port is private. No auth or public deployment claim.
- Each supported provider family has explicitly verified eligible configurations for required V1 features; unverified model capabilities are identified and known incompatible configurations are rejected. No silent fallback. Record gaps rather than claiming blanket model compatibility.
- At least one complete text session including graph, tools and explicit report is exercised for each supported provider through approved smoke runs; deterministic CI exercises equivalent contracts without keys. Missing real-provider verification blocks a verified compatibility claim.
- Validate local access/CSRF, safe rendering, redaction across errors/checkpoints/debug logs and outbound behavior. Explain plaintext `.env`, local process access, provider retention and limits of application-level isolation.
- Review held-out evaluation results and known quality/cost/latency limitations. No invented benchmark or numeric quality threshold; developers approve release readiness based on evidence.
- Required CI checks pass, license/content review complete and human review recorded. V1 contains no voice dependency or feature requirement.


**Learning outcome:** provider portability without automatic routing, capability verification, prompt regressions, evaluation calibration and end-to-end LLM system reliability.

## Issue map

| ID | Title | Local dependencies |
|---|---|---|
| M07-T01 | Anthropic adapter integration (moved to M07a) | — |
| M07-T02 | Gemini adapter integration (moved to M07a) | — |
| M07-T03 | Model profiles and dynamic discovery (OpenAI, Baseten) | None beyond milestone prerequisite |
| M07-T04 | Static lessons and scenario expansion | None beyond milestone prerequisite |
| M07-T05 | History and end-to-end UX polish | M07-T03, M07-T04 |
| M07-T06 | Execution Inspector completion | M07-T05 |
| M07-T07 | Eval CLI completion and held-out review | M07-T03, M07-T04 |
| M07-T08 | Security, privacy and licensing audit | M07-T03, M07-T04, M07-T05, M07-T06 |
| M07-T09 | Source install and release CI | M07-T05, M07-T08 |
| M07-T10 | V1 provider smoke and release gate | M07-T06, M07-T07, M07-T08, M07-T09 |

## Detailed issues

## M07-T01 — Anthropic adapter integration

**Moved to M07a (2026-12-12).**

**Dependencies:** None beyond milestone prerequisite.

**Implementation scope:** Implement Anthropic through existing gateway with normalized structured outputs, streaming, tool calls, usage and errors; explicit provider isolation.

**Acceptance criteria**

- [ ] Fake contract tests pass.
- [ ] authorized real smoke validates eligible configurations or records blocker.
- [ ] no fallback.

**Validation and handoff**

- [ ] Run relevant keyless tests and approved checks; record exact commands and outcomes.
- [ ] For AI behavior changes, add versioned eval cases; paid runs require explicit approval; unrun metrics remain pending.
- [ ] Record changed files, assumptions, blockers, security/failure implications and human review status.

## M07-T02 — Gemini adapter integration

**Moved to M07a (2026-12-12).**

**Dependencies:** None beyond milestone prerequisite.

**Implementation scope:** Implement Gemini through existing gateway with normalized structured outputs, streaming, tool calls, usage and errors; explicit provider isolation.

**Acceptance criteria**

- [ ] Fake contract tests pass.
- [ ] authorized real smoke validates eligible configurations or records blocker.
- [ ] no fallback.

**Validation and handoff**

- [ ] Run relevant keyless tests and approved checks; record exact commands and outcomes.
- [ ] For AI behavior changes, add versioned eval cases; paid runs require explicit approval; unrun metrics remain pending.
- [ ] Record changed files, assumptions, blockers, security/failure implications and human review status.

## M07-T03 — Model profiles and dynamic discovery

**Dependencies:** None beyond milestone prerequisite (was M07-T01, M07-T02 before the M07a move).

**Implementation scope:** Complete Fast/Balanced/Quality settings for OpenAI and Baseten; use provider APIs/LiteLLM metadata for dynamic discovery; maintain verified/unverified capability records.

**Acceptance criteria**

- [ ] Same provider enforced for profiles.
- [ ] known incompatible models rejected.
- [ ] unknown capabilities not falsely verified.
- [ ] no static curated catalog or fallback.

**Validation and handoff**

- [ ] Run relevant keyless tests and approved checks; record exact commands and outcomes.
- [ ] For AI behavior changes, add versioned eval cases; paid runs require explicit approval; unrun metrics remain pending.
- [ ] Record changed files, assumptions, blockers, security/failure implications and human review status.

## M07-T04 — Static lessons and scenario expansion

**Dependencies:** None beyond milestone prerequisite.

**Implementation scope:** Expand toward approximately 8–10 static lessons/scenarios with reviewed knowledge, hints, criteria, rubrics and reference designs; validate licenses.

**Acceptance criteria**

- [ ] Content validates.
- [ ] existing snapshots unchanged.
- [ ] no RAG/assistant.
- [ ] alternative designs and attribution reviewed.

**Validation and handoff**

- [ ] Run relevant keyless tests and approved checks; record exact commands and outcomes.
- [ ] For AI behavior changes, add versioned eval cases; paid runs require explicit approval; unrun metrics remain pending.
- [ ] Record changed files, assumptions, blockers, security/failure implications and human review status.

## M07-T05 — History and end-to-end UX polish

**Dependencies:** M07-T03, M07-T04.

**Implementation scope:** Complete history, pause/resume, usage, canvas and report UI; handle error and retry paths; no previous-session context injection.

**Acceptance criteria**

- [ ] Keyless E2E covers complete text session.
- [ ] history isolated from AI context.
- [ ] provider errors actionable.

**Validation and handoff**

- [ ] Run relevant keyless tests and approved checks; record exact commands and outcomes.
- [ ] For AI behavior changes, add versioned eval cases; paid runs require explicit approval; unrun metrics remain pending.
- [ ] Record changed files, assumptions, blockers, security/failure implications and human review status.

## M07-T06 — Execution Inspector completion

**Dependencies:** M07-T05.

**Implementation scope:** Expose local correlated workflow/call/tool metadata, usage, latency, decision output and opt-in trace deletion; keep UI minimal.

**Acceptance criteria**

- [ ] Inspector matches persisted records.
- [ ] no hidden reasoning/secret exposure.
- [ ] independent trace deletion verified.

**Validation and handoff**

- [ ] Run relevant keyless tests and approved checks; record exact commands and outcomes.
- [ ] For AI behavior changes, add versioned eval cases; paid runs require explicit approval; unrun metrics remain pending.
- [ ] Record changed files, assumptions, blockers, security/failure implications and human review status.

## M07-T07 — Eval CLI completion and held-out review

**Dependencies:** M07-T03, M07-T04.

**Implementation scope:** Complete dataset loader, runner, metrics, judges, human calibration and experiment comparison; local JSON/optional CSV; reviewed synthetic expansion.

**Acceptance criteria**

- [ ] Development/held-out splits separate.
- [ ] no real-user auto-ingestion.
- [ ] judge limitations documented.
- [ ] paid runs explicit.

**Validation and handoff**

- [ ] Run relevant keyless tests and approved checks; record exact commands and outcomes.
- [ ] For AI behavior changes, add versioned eval cases; paid runs require explicit approval; unrun metrics remain pending.
- [ ] Record changed files, assumptions, blockers, security/failure implications and human review status.

## M07-T08 — Security, privacy and licensing audit

**Dependencies:** M07-T03, M07-T04, M07-T05, M07-T06.

**Implementation scope:** Test localhost binding, Host/Origin/CSRF, safe rendering, redaction/checkpoints/debug and outbound policy; review dependency/content licensing.

**Acceptance criteria**

- [ ] DB port private.
- [ ] no external telemetry/assets.
- [ ] plaintext .env and local process/provider retention limitations documented.
- [ ] findings resolved or escalated.

**Validation and handoff**

- [ ] Run relevant keyless tests and approved checks; record exact commands and outcomes.
- [ ] For AI behavior changes, add versioned eval cases; paid runs require explicit approval; unrun metrics remain pending.
- [ ] Record changed files, assumptions, blockers, security/failure implications and human review status.

## M07-T09 — Source install and release CI

**Dependencies:** M07-T05, M07-T08.

**Implementation scope:** Verify fresh clone Compose build, migrations, persisted volume, keyless CI and installation/troubleshooting docs; source distribution only.

**Acceptance criteria**

- [ ] All required CI checks pass.
- [ ] no CD/image publishing.
- [ ] fresh install verified.
- [ ] no public deployment claims.

**Validation and handoff**

- [ ] Run relevant keyless tests and approved checks; record exact commands and outcomes.
- [ ] For AI behavior changes, add versioned eval cases; paid runs require explicit approval; unrun metrics remain pending.
- [ ] Record changed files, assumptions, blockers, security/failure implications and human review status.

## M07-T10 — V1 provider smoke and release gate

**Dependencies:** M07-T06, M07-T07, M07-T08, M07-T09.

**Implementation scope:** Exercise complete text interview, canvas, tools and explicit report for each supported provider with approval; review held-out evidence and known limitations.

**Acceptance criteria**

- [ ] Real provider verification or explicit blocker recorded.
- [ ] no blanket compatibility claims.
- [ ] developers approve release.
- [ ] voice not required.

**Validation and handoff**

- [ ] Run relevant keyless tests and approved checks; record exact commands and outcomes.
- [ ] For AI behavior changes, add versioned eval cases; paid runs require explicit approval; unrun metrics remain pending.
- [ ] Record changed files, assumptions, blockers, security/failure implications and human review status.

## Milestone closure

All roadmap acceptance criteria and the cross-cutting Definition of Done must be reviewed against actual evidence. Do not mark the milestone complete solely because issue files exist. Record outstanding verification and obtain approval before changing scope.
