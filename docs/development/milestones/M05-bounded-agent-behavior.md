# M05 — Bounded agent behavior: Implementation Issues

**Status:** Proposed issue backlog; implementation not started or verified.

**Authority:** `ARCHITECTURE.md`, `AGENTS.md`, `docs/development/ROADMAP.md` (M05); §§4, 7, 10–12; decisions 34–36, 45, 47–52.

**Milestone prerequisite:** M04 accepted by humans.

**Approval gate:** Review the current repository and relevant module specification before implementation. Obtain human approval for new dependencies, schema/API changes, AI strategy changes and paid calls. No issue grants such approval.

## Roadmap scope and release gate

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

## Issue map

| ID | Title | Local dependencies |
|---|---|---|
| M05-T01 | Tool contracts and authorization | None beyond milestone prerequisite |
| M05-T02 | Capacity estimation tool | M05-T01 |
| M05-T03 | Canvas inspection tool | M05-T01 |
| M05-T04 | Constraint activation tool | M05-T01 |
| M05-T05 | Bounded decision-stage agent loop | M05-T02, M05-T03, M05-T04 |
| M05-T06 | Tool observability and evaluation | M05-T05 |

## Detailed issues

## M05-T01 — Tool contracts and authorization

**Dependencies:** None beyond milestone prerequisite.

**Implementation scope:** Specify exactly three tool schemas, permitted phases, timeout/error policy, staging and safe loop finalization; approve contracts.

**Acceptance criteria**

- [ ] Authorization matrix matches architecture.
- [ ] limits 3 iterations/5 calls.
- [ ] duplicate constraints forbidden.
- [ ] no dynamic budget.

**Validation and handoff**

- [ ] Run relevant keyless tests and approved checks; record exact commands and outcomes.
- [ ] For AI behavior changes, add versioned eval cases; paid runs require explicit approval; unrun metrics remain pending.
- [ ] Record changed files, assumptions, blockers, security/failure implications and human review status.

## M05-T02 — Capacity estimation tool

**Dependencies:** M05-T01.

**Implementation scope:** Implement deterministic QPS/storage/bandwidth computations with explicit units and validated arguments; read-only.

**Acceptance criteria**

- [ ] Arithmetic and invalid inputs tested.
- [ ] only Capacity/Deep Dive allowed.
- [ ] no state mutation.

**Validation and handoff**

- [ ] Run relevant keyless tests and approved checks; record exact commands and outcomes.
- [ ] For AI behavior changes, add versioned eval cases; paid runs require explicit approval; unrun metrics remain pending.
- [ ] Record changed files, assumptions, blockers, security/failure implications and human review status.

## M05-T03 — Canvas inspection tool

**Dependencies:** M05-T01.

**Implementation scope:** Implement read-only paths, disconnected nodes, cycles and dependencies using frozen semantic graph.

**Acceptance criteria**

- [ ] Graph fixtures verify results.
- [ ] only HLD/Deep Dive allowed.
- [ ] no canvas mutation.

**Validation and handoff**

- [ ] Run relevant keyless tests and approved checks; record exact commands and outcomes.
- [ ] For AI behavior changes, add versioned eval cases; paid runs require explicit approval; unrun metrics remain pending.
- [ ] Record changed files, assumptions, blockers, security/failure implications and human review status.

## M05-T04 — Constraint activation tool

**Dependencies:** M05-T01.

**Implementation scope:** Activate only predefined scenario constraints in Deep Dive; stage effects until successful turn.

**Acceptance criteria**

- [ ] Unknown/duplicate constraints rejected.
- [ ] canceled or failed turn leaves state unchanged.
- [ ] successful commit applies once.

**Validation and handoff**

- [ ] Run relevant keyless tests and approved checks; record exact commands and outcomes.
- [ ] For AI behavior changes, add versioned eval cases; paid runs require explicit approval; unrun metrics remain pending.
- [ ] Record changed files, assumptions, blockers, security/failure implications and human review status.

## M05-T05 — Bounded decision-stage agent loop

**Dependencies:** M05-T02, M05-T03, M05-T04.

**Implementation scope:** Integrate model-driven selection and tool observations into decision graph; enforce iterations/calls, authorization and timeouts before execution; response has no tools.

**Acceptance criteria**

- [ ] Unauthorized calls never execute.
- [ ] malformed requests cannot bypass limits.
- [ ] exhaustion finalizes safely without invented results.
- [ ] rollback tests pass.

**Validation and handoff**

- [ ] Run relevant keyless tests and approved checks; record exact commands and outcomes.
- [ ] For AI behavior changes, add versioned eval cases; paid runs require explicit approval; unrun metrics remain pending.
- [ ] Record changed files, assumptions, blockers, security/failure implications and human review status.

## M05-T06 — Tool observability and evaluation

**Dependencies:** M05-T05.

**Implementation scope:** Record tool durations/results metadata, iterations and correlation; prepare selection, arguments, injection and latency/cost experiments.

**Acceptance criteria**

- [ ] Keyless workflow tests cover repeated invalid calls, timeout, exhaustion and rollback.
- [ ] eval results or pending status documented.

**Validation and handoff**

- [ ] Run relevant keyless tests and approved checks; record exact commands and outcomes.
- [ ] For AI behavior changes, add versioned eval cases; paid runs require explicit approval; unrun metrics remain pending.
- [ ] Record changed files, assumptions, blockers, security/failure implications and human review status.

## Milestone closure

All roadmap acceptance criteria and the cross-cutting Definition of Done must be reviewed against actual evidence. Do not mark the milestone complete solely because issue files exist. Record outstanding verification and obtain approval before changing scope.
