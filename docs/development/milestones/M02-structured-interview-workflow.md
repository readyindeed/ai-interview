# M02 — Structured interview workflow: Implementation Issues

**Status:** Proposed issue backlog; implementation not started or verified.

**Authority:** `ARCHITECTURE.md`, `AGENTS.md`, `docs/development/ROADMAP.md` (M02); §§4–5, 9–12; decisions 10–14, 21–23, 27, 45, 49–52.

**Milestone prerequisite:** M01 accepted by humans.

**Approval gate:** Review the current repository and relevant module specification before implementation. Obtain human approval for new dependencies, schema/API changes, AI strategy changes and paid calls. No issue grants such approval.

## Roadmap scope and release gate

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

## Issue map

| ID | Title | Local dependencies |
|---|---|---|
| M02-T01 | State and decision contracts | None beyond milestone prerequisite |
| M02-T02 | Deterministic phase guards and lifecycle | M02-T01 |
| M02-T03 | Decision-first LangGraph workflow | M02-T01, M02-T02 |
| M02-T04 | Atomic turn commit and transport integration | M02-T03 |
| M02-T05 | Layered interview guardrails | M02-T03 |
| M02-T06 | Structured interview UI | M02-T02, M02-T04, M02-T05 |
| M02-T07 | Decision evaluation and milestone review | M02-T04, M02-T05, M02-T06 |

## Detailed issues

## M02-T01 — State and decision contracts

**Dependencies:** None beyond milestone prerequisite.

**Implementation scope:** Approve lifecycle, action schema, coverage checklist, phase instructions, max-turn and soft-time policy; separate transition coverage from performance.

**Acceptance criteria**

- [ ] All seven states and valid next-state transitions defined.
- [ ] controlled exits record unmet coverage.
- [ ] no time-driven forced closure.

**Validation and handoff**

- [ ] Run relevant keyless tests and approved checks; record exact commands and outcomes.
- [ ] For AI behavior changes, add versioned eval cases; paid runs require explicit approval; unrun metrics remain pending.
- [ ] Record changed files, assumptions, blockers, security/failure implications and human review status.

## M02-T02 — Deterministic phase guards and lifecycle

**Dependencies:** M02-T01.

**Implementation scope:** Implement linear progression, pause/resume, early finish and separate report action placeholder; validate model actions and concurrent writes.

**Acceptance criteria**

- [ ] Skipping/backtracking rejected.
- [ ] completion differs from success.
- [ ] ending interview makes no report calls.

**Validation and handoff**

- [ ] Run relevant keyless tests and approved checks; record exact commands and outcomes.
- [ ] For AI behavior changes, add versioned eval cases; paid runs require explicit approval; unrun metrics remain pending.
- [ ] Record changed files, assumptions, blockers, security/failure implications and human review status.

## M02-T03 — Decision-first LangGraph workflow

**Dependencies:** M02-T01, M02-T02.

**Implementation scope:** Temporary per-turn graph: context, structured decision, deterministic validation, streamed response, commit; separate versioned prompts; response has no tools.

**Acceptance criteria**

- [ ] Normal turn uses two model calls.
- [ ] invalid output handled.
- [ ] graph does not require persistent interview checkpoints.
- [ ] fake workflow tests pass.

**Validation and handoff**

- [ ] Run relevant keyless tests and approved checks; record exact commands and outcomes.
- [ ] For AI behavior changes, add versioned eval cases; paid runs require explicit approval; unrun metrics remain pending.
- [ ] Record changed files, assumptions, blockers, security/failure implications and human review status.

## M02-T04 — Atomic turn commit and transport integration

**Dependencies:** M02-T03.

**Implementation scope:** Integrate idempotent retries, cancellation, transaction guards and typed events; preserve original input and commit only successful domain effects.

**Acceptance criteria**

- [ ] Failure/cancel rolls back assistant/state changes.
- [ ] conflicting writes rejected.
- [ ] phase_changed emitted only after commit.

**Validation and handoff**

- [ ] Run relevant keyless tests and approved checks; record exact commands and outcomes.
- [ ] For AI behavior changes, add versioned eval cases; paid runs require explicit approval; unrun metrics remain pending.
- [ ] Record changed files, assumptions, blockers, security/failure implications and human review status.

## M02-T05 — Layered interview guardrails

**Dependencies:** M02-T03.

**Implementation scope:** Separate untrusted user input, detect injection/off-topic in existing decision call, enforce hint boundaries and sanitize Markdown/remote images.

**Acceptance criteria**

- [ ] Injection fixtures cannot authorize state transitions.
- [ ] reference answer absent.
- [ ] safe rendering tests pass.
- [ ] no separate classifier call.

**Validation and handoff**

- [ ] Run relevant keyless tests and approved checks; record exact commands and outcomes.
- [ ] For AI behavior changes, add versioned eval cases; paid runs require explicit approval; unrun metrics remain pending.
- [ ] Record changed files, assumptions, blockers, security/failure implications and human review status.

## M02-T06 — Structured interview UI

**Dependencies:** M02-T02, M02-T04, M02-T05.

**Implementation scope:** Show phase, coverage progress as approved, processing states, pause/resume and finish controls; report action does not generate before M06.

**Acceptance criteria**

- [ ] Keyless E2E covers progression, interruption and retry.
- [ ] UI reflects committed state only.

**Validation and handoff**

- [ ] Run relevant keyless tests and approved checks; record exact commands and outcomes.
- [ ] For AI behavior changes, add versioned eval cases; paid runs require explicit approval; unrun metrics remain pending.
- [ ] Record changed files, assumptions, blockers, security/failure implications and human review status.

## M02-T07 — Decision evaluation and milestone review

**Dependencies:** M02-T04, M02-T05, M02-T06.

**Implementation scope:** Extend eval CLI with deterministic intent/action/transition checks, semantic judge interface and versioned curated cases; prepare single-pass comparison.

**Acceptance criteria**

- [ ] Invalid output, injection and transition cases covered.
- [ ] comparison metrics measured only with approval or marked pending.
- [ ] human review recorded.

**Validation and handoff**

- [ ] Run relevant keyless tests and approved checks; record exact commands and outcomes.
- [ ] For AI behavior changes, add versioned eval cases; paid runs require explicit approval; unrun metrics remain pending.
- [ ] Record changed files, assumptions, blockers, security/failure implications and human review status.

## Milestone closure

All roadmap acceptance criteria and the cross-cutting Definition of Done must be reviewed against actual evidence. Do not mark the milestone complete solely because issue files exist. Record outstanding verification and obtain approval before changing scope.
