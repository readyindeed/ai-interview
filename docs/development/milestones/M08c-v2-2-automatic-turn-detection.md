# M08c — V2.2 automatic turn detection: Implementation Issues

**Status:** Proposed issue backlog; implementation not started or verified.

**Authority:** `ARCHITECTURE.md`, `AGENTS.md`, `docs/development/ROADMAP.md` (M08c); §13; decisions 53–56.

**Milestone prerequisite:** M08b accepted by humans.

**Approval gate:** Review the current repository and relevant module specification before implementation. Obtain human approval for new dependencies, schema/API changes, AI strategy changes and paid calls. No issue grants such approval.

## Roadmap scope and release gate

**Deliverables**
- Specify VAD/automatic end-of-turn behavior and streaming audio lifecycle; account for thinking and canvas-editing pauses common in system design interviews.
- Preserve shared interview logic and provider boundaries; maintain explicit recovery for misdetected turns. Local non-generative audio processing is permitted.
- Measure false starts/ends and latency with representative audio cases. Do not introduce native speech-to-speech or require full-duplex behavior.

**Acceptance criteria**
- Automatic boundaries work on reviewed representative speech/silence cases; premature turn detection and silence errors have defined recovery behavior.
- No accidental overlapping domain turns, raw audio persistence or provider switching. Cancellation and cleanup are tested.
- Developers review turn-detection accuracy and latency before accepting V2.2. Fully streaming STT, barge-in and full duplex remain optional separate decisions; require heard-versus-generated transcript/commit policy before implementation.


**Learning outcome:** audio turn detection, streaming state and UX trade-offs under realistic pauses.

## Issue map

| ID | Title | Local dependencies |
|---|---|---|
| M08c-T01 | VAD and turn boundary specification | None beyond milestone prerequisite |
| M08c-T02 | Automatic turn detection integration | M08c-T01 |
| M08c-T03 | Recovery, privacy and regression tests | M08c-T02 |
| M08c-T04 | VAD evaluation and V2.2 review | M08c-T03 |

## Detailed issues

## M08c-T01 — VAD and turn boundary specification

**Dependencies:** None beyond milestone prerequisite.

**Implementation scope:** Approve local non-generative audio processing/streaming contract, silence handling, thinking/canvas pauses and explicit recovery for misdetections.

**Acceptance criteria**

- [ ] No forced full-duplex or barge-in.
- [ ] manual recovery defined.
- [ ] audio/provider policy unchanged.

**Validation and handoff**

- [ ] Run relevant keyless tests and approved checks; record exact commands and outcomes.
- [ ] For AI behavior changes, add versioned eval cases; paid runs require explicit approval; unrun metrics remain pending.
- [ ] Record changed files, assumptions, blockers, security/failure implications and human review status.

## M08c-T02 — Automatic turn detection integration

**Dependencies:** M08c-T01.

**Implementation scope:** Implement approved VAD and streaming audio lifecycle with shared interview engine, turn locks and cancellation.

**Acceptance criteria**

- [ ] Representative speech/silence fixtures produce expected boundaries.
- [ ] no accidental overlapping turns or provider switching.

**Validation and handoff**

- [ ] Run relevant keyless tests and approved checks; record exact commands and outcomes.
- [ ] For AI behavior changes, add versioned eval cases; paid runs require explicit approval; unrun metrics remain pending.
- [ ] Record changed files, assumptions, blockers, security/failure implications and human review status.

## M08c-T03 — Recovery, privacy and regression tests

**Dependencies:** M08c-T02.

**Implementation scope:** Handle false starts, premature/late ends and silence; test cancellation and cleanup; preserve text fallback/recovery.

**Acceptance criteria**

- [ ] No raw audio persistence.
- [ ] misdetected turns recover explicitly.
- [ ] keyless tests cover pauses and failures.

**Validation and handoff**

- [ ] Run relevant keyless tests and approved checks; record exact commands and outcomes.
- [ ] For AI behavior changes, add versioned eval cases; paid runs require explicit approval; unrun metrics remain pending.
- [ ] Record changed files, assumptions, blockers, security/failure implications and human review status.

## M08c-T04 — VAD evaluation and V2.2 review

**Dependencies:** M08c-T03.

**Implementation scope:** Compare manual and automatic boundaries on reviewed representative audio; measure false starts/ends and latency.

**Acceptance criteria**

- [ ] Results or pending status recorded.
- [ ] developers review accuracy/latency before acceptance.
- [ ] fully streaming STT and barge-in remain optional.

**Validation and handoff**

- [ ] Run relevant keyless tests and approved checks; record exact commands and outcomes.
- [ ] For AI behavior changes, add versioned eval cases; paid runs require explicit approval; unrun metrics remain pending.
- [ ] Record changed files, assumptions, blockers, security/failure implications and human review status.

## Milestone closure

All roadmap acceptance criteria and the cross-cutting Definition of Done must be reviewed against actual evidence. Do not mark the milestone complete solely because issue files exist. Record outstanding verification and obtain approval before changing scope.
