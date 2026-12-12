# M08a — V2 voice sequential baseline: Implementation Issues

**Status:** Proposed issue backlog; implementation not started or verified.

**Authority:** `ARCHITECTURE.md`, `AGENTS.md`, `docs/development/ROADMAP.md` (M08a); §§3–4, 10–13; decisions 02, 21, 53–56.

**Milestone prerequisite:** M07 and M07a accepted by humans (M07a adds Gemini, the first voice target).

**Approval gate:** Review the current repository and relevant module specification before implementation. Obtain human approval for new dependencies, schema/API changes, AI strategy changes and paid calls. No issue grants such approval.

## Roadmap scope and release gate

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

## Issue map

| ID | Title | Local dependencies |
|---|---|---|
| M08a-T01 | Voice protocol and capability contracts | None beyond milestone prerequisite |
| M08a-T02 | Ephemeral audio and push-to-talk UI | M08a-T01 |
| M08a-T03 | Sequential STT and TTS adapters | M08a-T01 |
| M08a-T04 | WebSocket and shared interview integration | M08a-T02, M08a-T03 |
| M08a-T05 | Voice baseline metrics and review | M08a-T04 |

## Detailed issues

## M08a-T01 — Voice protocol and capability contracts

**Dependencies:** None beyond milestone prerequisite.

**Implementation scope:** Approve WebSocket protocol, STT/LLM/TTS eligibility, size/duration limits, cancellation and cleanup; keep provider isolation.

**Acceptance criteria**

- [ ] Unsupported voice configurations rejected.
- [ ] shared interview contract retained.
- [ ] no native speech-to-speech or cross-provider fallback.

**Validation and handoff**

- [ ] Run relevant keyless tests and approved checks; record exact commands and outcomes.
- [ ] For AI behavior changes, add versioned eval cases; paid runs require explicit approval; unrun metrics remain pending.
- [ ] Record changed files, assumptions, blockers, security/failure implications and human review status.

## M08a-T02 — Ephemeral audio and push-to-talk UI

**Dependencies:** M08a-T01.

**Implementation scope:** Implement recording/playback controls, bounded audio buffers and temporary file cleanup including documented crash cleanup.

**Acceptance criteria**

- [ ] Success/failure/cancel clean up audio.
- [ ] no raw audio persistence/debug trace.
- [ ] manual boundaries and no barge-in.

**Validation and handoff**

- [ ] Run relevant keyless tests and approved checks; record exact commands and outcomes.
- [ ] For AI behavior changes, add versioned eval cases; paid runs require explicit approval; unrun metrics remain pending.
- [ ] Record changed files, assumptions, blockers, security/failure implications and human review status.

## M08a-T03 — Sequential STT and TTS adapters

**Dependencies:** M08a-T01.

**Implementation scope:** Add same-provider audio adapters and normalized errors/usage; route through approved AI boundary.

**Acceptance criteria**

- [ ] Fake audio tests keyless.
- [ ] unsupported provider rejected.
- [ ] no local generative inference.
- [ ] secrets redacted.

**Validation and handoff**

- [ ] Run relevant keyless tests and approved checks; record exact commands and outcomes.
- [ ] For AI behavior changes, add versioned eval cases; paid runs require explicit approval; unrun metrics remain pending.
- [ ] Record changed files, assumptions, blockers, security/failure implications and human review status.

## M08a-T04 — WebSocket and shared interview integration

**Dependencies:** M08a-T02, M08a-T03.

**Implementation scope:** Connect recording → STT → existing engine → TTS → playback; preserve transcript and existing state rules; allow explicit TTS retry or text continuation.

**Acceptance criteria**

- [ ] TTS failure preserves successful text.
- [ ] retry does not regenerate turn.
- [ ] no overlapping domain turns.
- [ ] cleanup and disconnect tested.

**Validation and handoff**

- [ ] Run relevant keyless tests and approved checks; record exact commands and outcomes.
- [ ] For AI behavior changes, add versioned eval cases; paid runs require explicit approval; unrun metrics remain pending.
- [ ] Record changed files, assumptions, blockers, security/failure implications and human review status.

## M08a-T05 — Voice baseline metrics and review

**Dependencies:** M08a-T04.

**Implementation scope:** Record STT, decision, LLM TTFT, TTS TTFB, first audio and end-to-end latency where observable; approved compatible provider smoke.

**Acceptance criteria**

- [ ] Keyless E2E passes.
- [ ] measured baseline or pending status recorded.
- [ ] audio not stored.
- [ ] report uses text only.

**Validation and handoff**

- [ ] Run relevant keyless tests and approved checks; record exact commands and outcomes.
- [ ] For AI behavior changes, add versioned eval cases; paid runs require explicit approval; unrun metrics remain pending.
- [ ] Record changed files, assumptions, blockers, security/failure implications and human review status.

## Milestone closure

All roadmap acceptance criteria and the cross-cutting Definition of Done must be reviewed against actual evidence. Do not mark the milestone complete solely because issue files exist. Record outstanding verification and obtain approval before changing scope.
