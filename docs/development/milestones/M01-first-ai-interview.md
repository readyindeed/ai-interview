# M01 — First AI interview: Implementation Issues

**Status:** Proposed issue backlog; implementation not started or verified.

**Authority:** `ARCHITECTURE.md`, `AGENTS.md`, `docs/development/ROADMAP.md` (M01); §§3–6, 9–12; decisions 01–02, 07, 15–18, 20–23, 27, 31, 33, 42–48.

**Milestone prerequisite:** M00 accepted by humans.

**Approval gate:** Review the current repository and relevant module specification before implementation. Obtain human approval for new dependencies, schema/API changes, AI strategy changes and paid calls. No issue grants such approval.

## Roadmap scope and release gate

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

## Issue map

| ID | Title | Local dependencies |
|---|---|---|
| M01-T01 | Scenario content and session snapshot | None beyond milestone prerequisite |
| M01-T02 | Gateway and OpenAI adapter | None beyond milestone prerequisite |
| M01-T03 | BYOK settings and secret controls | M01-T02 |
| M01-T04 | Session and turn persistence | M01-T01 |
| M01-T05 | Streaming baseline and typed REST/SSE transport | M01-T02, M01-T03, M01-T04 |
| M01-T06 | Usage and execution metadata | M01-T02, M01-T05 |
| M01-T07 | First interview UI slice | M01-T05, M01-T06 |
| M01-T08 | Initial eval runner and baseline review | M01-T05, M01-T06, M01-T07 |

## Detailed issues

## M01-T01 — Scenario content and session snapshot

**Dependencies:** None beyond milestone prerequisite.

**Implementation scope:** Define and approve content schemas; author one reviewed scenario with problem, knowledge, rubric, hints and report-only reference; validate on load and freeze versioned content in session.

**Acceptance criteria**

- [ ] Invalid content is rejected.
- [ ] edits do not affect existing sessions.
- [ ] interview projection excludes reference design.

**Validation and handoff**

- [ ] Run relevant keyless tests and approved checks; record exact commands and outcomes.
- [ ] For AI behavior changes, add versioned eval cases; paid runs require explicit approval; unrun metrics remain pending.
- [ ] Record changed files, assumptions, blockers, security/failure implications and human review status.

## M01-T02 — Gateway and OpenAI adapter

**Dependencies:** None beyond milestone prerequisite.

**Implementation scope:** Implement central LiteLLM SDK gateway with explicit session provider, initial eligible model and Fast/Balanced/Quality contract; normalize errors, capability validation and bounded retries; disable external callbacks.

**Acceptance criteria**

- [ ] Fake adapter tests enforce provider identity.
- [ ] transient retry is bounded.
- [ ] permanent errors actionable.
- [ ] partial output never automatically retried.
- [ ] no fallback.

**Validation and handoff**

- [ ] Run relevant keyless tests and approved checks; record exact commands and outcomes.
- [ ] For AI behavior changes, add versioned eval cases; paid runs require explicit approval; unrun metrics remain pending.
- [ ] Record changed files, assumptions, blockers, security/failure implications and human review status.

## M01-T03 — BYOK settings and secret controls

**Dependencies:** M01-T02.

**Implementation scope:** Implement in-memory key input and optional .env, backend-only access and redaction; expose configured status rather than secret.

**Acceptance criteria**

- [ ] Restart clears UI-entered key.
- [ ] no secret in responses, DB, logs or traces.
- [ ] outbound tests reject unexpected destinations.

**Validation and handoff**

- [ ] Run relevant keyless tests and approved checks; record exact commands and outcomes.
- [ ] For AI behavior changes, add versioned eval cases; paid runs require explicit approval; unrun metrics remain pending.
- [ ] Record changed files, assumptions, blockers, security/failure implications and human review status.

## M01-T04 — Session and turn persistence

**Dependencies:** M01-T01.

**Implementation scope:** Approve session/message/turn schema and idempotency contract; persist candidate input before invocation and successful assistant message on completion.

**Acceptance criteria**

- [ ] Duplicate submission/retry does not duplicate input.
- [ ] failure/cancellation preserves candidate input without completed assistant message.
- [ ] transaction tests pass.

**Validation and handoff**

- [ ] Run relevant keyless tests and approved checks; record exact commands and outcomes.
- [ ] For AI behavior changes, add versioned eval cases; paid runs require explicit approval; unrun metrics remain pending.
- [ ] Record changed files, assumptions, blockers, security/failure implications and human review status.

## M01-T05 — Streaming baseline and typed REST/SSE transport

**Dependencies:** M01-T02, M01-T03, M01-T04.

**Implementation scope:** Build isolated single-pass baseline and normalized async application events; expose REST and SSE adapter; implement best-effort stop/disconnect cancellation.

**Acceptance criteria**

- [ ] Fake stream delivers ordered deltas and terminal event.
- [ ] failed partial stream is not committed.
- [ ] no raw internal prompts.
- [ ] retries preserve model/provider.

**Validation and handoff**

- [ ] Run relevant keyless tests and approved checks; record exact commands and outcomes.
- [ ] For AI behavior changes, add versioned eval cases; paid runs require explicit approval; unrun metrics remain pending.
- [ ] Record changed files, assumptions, blockers, security/failure implications and human review status.

## M01-T06 — Usage and execution metadata

**Dependencies:** M01-T02, M01-T05.

**Implementation scope:** Record provider/model/prompt versions, tokens, estimated cost, TTFT and latency; correlate calls and turns including failures.

**Acceptance criteria**

- [ ] Missing usage/pricing is unknown, not zero.
- [ ] usage aggregation matches fixtures.
- [ ] no secrets in metadata.

**Validation and handoff**

- [ ] Run relevant keyless tests and approved checks; record exact commands and outcomes.
- [ ] For AI behavior changes, add versioned eval cases; paid runs require explicit approval; unrun metrics remain pending.
- [ ] Record changed files, assumptions, blockers, security/failure implications and human review status.

## M01-T07 — First interview UI slice

**Dependencies:** M01-T05, M01-T06.

**Implementation scope:** Scenario selection, provider settings, streaming chat, stop/retry controls and running usage display.

**Acceptance criteria**

- [ ] Keyless E2E opens scenario, streams fake reply and handles errors.
- [ ] browser does not call provider directly.

**Validation and handoff**

- [ ] Run relevant keyless tests and approved checks; record exact commands and outcomes.
- [ ] For AI behavior changes, add versioned eval cases; paid runs require explicit approval; unrun metrics remain pending.
- [ ] Record changed files, assumptions, blockers, security/failure implications and human review status.

## M01-T08 — Initial eval runner and baseline review

**Dependencies:** M01-T05, M01-T06, M01-T07.

**Implementation scope:** Add minimal CLI, curated response fixtures and baseline experiment config; record authorized real OpenAI smoke evidence or pending status.

**Acceptance criteria**

- [ ] Keyless deterministic checks pass.
- [ ] baseline versions and measured or pending metrics documented.
- [ ] no paid calls without approval.

**Validation and handoff**

- [ ] Run relevant keyless tests and approved checks; record exact commands and outcomes.
- [ ] For AI behavior changes, add versioned eval cases; paid runs require explicit approval; unrun metrics remain pending.
- [ ] Record changed files, assumptions, blockers, security/failure implications and human review status.

## Milestone closure

All roadmap acceptance criteria and the cross-cutting Definition of Done must be reviewed against actual evidence. Do not mark the milestone complete solely because issue files exist. Record outstanding verification and obtain approval before changing scope.
