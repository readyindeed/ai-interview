# M03 — Context management: Implementation Issues

**Status:** Proposed issue backlog; implementation not started or verified.

**Authority:** `ARCHITECTURE.md`, `AGENTS.md`, `docs/development/ROADMAP.md` (M03); §§5–6, 9, 11–12; decisions 27–33, 42, 47–52.

**Milestone prerequisite:** M02 accepted by humans.

**Approval gate:** Review the current repository and relevant module specification before implementation. Obtain human approval for new dependencies, schema/API changes, AI strategy changes and paid calls. No issue grants such approval.

## Roadmap scope and release gate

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

## Issue map

| ID | Title | Local dependencies |
|---|---|---|
| M03-T01 | Context and prompt contracts | None beyond milestone prerequisite |
| M03-T02 | Phase summaries and structured facts | M03-T01 |
| M03-T03 | Token budgeting and compression | M03-T01, M03-T02 |
| M03-T04 | Context integration and telemetry | M03-T02, M03-T03 |
| M03-T05 | Opt-in debug traces and deletion | M03-T04 |
| M03-T06 | Context retention experiment and review | M03-T04, M03-T05 |

## Detailed issues

## M03-T01 — Context and prompt contracts

**Dependencies:** None beyond milestone prerequisite.

**Implementation scope:** Approve independent context assembly interfaces, task-specific information policies and modular LangChain prompt templates with Git versions.

**Acceptance criteria**

- [ ] Decision and response inputs distinct.
- [ ] reference design unavailable to interview.
- [ ] trusted/untrusted boundaries tested.

**Validation and handoff**

- [ ] Run relevant keyless tests and approved checks; record exact commands and outcomes.
- [ ] For AI behavior changes, add versioned eval cases; paid runs require explicit approval; unrun metrics remain pending.
- [ ] Record changed files, assumptions, blockers, security/failure implications and human review status.

## M03-T02 — Phase summaries and structured facts

**Dependencies:** M03-T01.

**Implementation scope:** Summarize raw completed-phase transcripts; retain current-phase verbatim messages, structured requirements/constraints and full original transcript.

**Acceptance criteria**

- [ ] Summary is not derived from prior summary.
- [ ] critical facts remain.
- [ ] no cross-session context.
- [ ] provider policy enforced.

**Validation and handoff**

- [ ] Run relevant keyless tests and approved checks; record exact commands and outcomes.
- [ ] For AI behavior changes, add versioned eval cases; paid runs require explicit approval; unrun metrics remain pending.
- [ ] Record changed files, assumptions, blockers, security/failure implications and human review status.

## M03-T03 — Token budgeting and compression

**Dependencies:** M03-T01, M03-T02.

**Implementation scope:** Specify output reserve, safety margin and deterministic compression order; estimate with LiteLLM and handle oversized mandatory inputs.

**Acceptance criteria**

- [ ] Budget fixtures enforce limits.
- [ ] essential facts/instructions not silently dropped.
- [ ] impossible fit produces controlled recovery/error.

**Validation and handoff**

- [ ] Run relevant keyless tests and approved checks; record exact commands and outcomes.
- [ ] For AI behavior changes, add versioned eval cases; paid runs require explicit approval; unrun metrics remain pending.
- [ ] Record changed files, assumptions, blockers, security/failure implications and human review status.

## M03-T04 — Context integration and telemetry

**Dependencies:** M03-T02, M03-T03.

**Implementation scope:** Wire context into per-turn graph; track summary calls, compression events and estimate versus actual usage.

**Acceptance criteria**

- [ ] Long synthetic session exercises summary and compression.
- [ ] full transcript retained.
- [ ] all calls correlated and counted.

**Validation and handoff**

- [ ] Run relevant keyless tests and approved checks; record exact commands and outcomes.
- [ ] For AI behavior changes, add versioned eval cases; paid runs require explicit approval; unrun metrics remain pending.
- [ ] Record changed files, assumptions, blockers, security/failure implications and human review status.

## M03-T05 — Opt-in debug traces and deletion

**Dependencies:** M03-T04.

**Implementation scope:** Implement redacted prompt/request/response traces, default off, independent deletion, local access and correlation; exclude secrets and hidden reasoning.

**Acceptance criteria**

- [ ] Toggle affects future traces only.
- [ ] debug does not change behavior/add calls.
- [ ] deletion preserves domain data.
- [ ] redaction tests pass.

**Validation and handoff**

- [ ] Run relevant keyless tests and approved checks; record exact commands and outcomes.
- [ ] For AI behavior changes, add versioned eval cases; paid runs require explicit approval; unrun metrics remain pending.
- [ ] Record changed files, assumptions, blockers, security/failure implications and human review status.

## M03-T06 — Context retention experiment and review

**Dependencies:** M03-T04, M03-T05.

**Implementation scope:** Prepare paired full-history versus phase-summary cases with human/semantic checks and critical fact retention.

**Acceptance criteria**

- [ ] Dataset and configs versioned.
- [ ] latency/usage/quality recorded or pending.
- [ ] no claimed improvement without evidence.

**Validation and handoff**

- [ ] Run relevant keyless tests and approved checks; record exact commands and outcomes.
- [ ] For AI behavior changes, add versioned eval cases; paid runs require explicit approval; unrun metrics remain pending.
- [ ] Record changed files, assumptions, blockers, security/failure implications and human review status.

## Milestone closure

All roadmap acceptance criteria and the cross-cutting Definition of Done must be reviewed against actual evidence. Do not mark the milestone complete solely because issue files exist. Record outstanding verification and obtain approval before changing scope.
