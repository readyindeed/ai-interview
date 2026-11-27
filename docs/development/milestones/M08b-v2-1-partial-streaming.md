# M08b — V2.1 partial streaming: Implementation Issues

**Status:** Proposed issue backlog; implementation not started or verified.

**Authority:** `ARCHITECTURE.md`, `AGENTS.md`, `docs/development/ROADMAP.md` (M08b); §13; decisions 53–56.

**Milestone prerequisite:** M08a accepted by humans.

**Approval gate:** Review the current repository and relevant module specification before implementation. Obtain human approval for new dependencies, schema/API changes, AI strategy changes and paid calls. No issue grants such approval.

## Roadmap scope and release gate

**Deliverables**
- Preserve push-to-talk; segment streaming text into meaningful phrases/sentences, overlap response generation with TTS, and queue ordered playback. Keep transcript visible.
- Define buffering, backpressure, cancellation, partial playback and failed-response semantics before implementation. Do not mark partial failed generation as a successful domain turn.
- Tune segment size and concurrency using baseline measurements, not fixed untested latency targets.

**Acceptance criteria**
- Decision and domain guards complete before TTS begins; playback is ordered, without token-by-token TTS calls. Successful text remains recoverable when TTS fails.
- Tests cover ordering, backpressure, cancellation, partial generation failure and ephemeral cleanup. No new interview turn while prior response is active in the push-to-talk model.
- Compare sequential vs partial streaming with matched inputs; record Time to First Audio, total latency, usage/cost and playback quality. If improvement is inconclusive, document and review rather than claiming a win.


**Learning outcome:** streaming overlap, segmentation, perceived latency and distributed failure across a single pipeline.

## Issue map

| ID | Title | Local dependencies |
|---|---|---|
| M08b-T01 | Segmentation and playback contract | None beyond milestone prerequisite |
| M08b-T02 | Streaming response to TTS pipeline | M08b-T01 |
| M08b-T03 | Streaming failure and cleanup tests | M08b-T02 |
| M08b-T04 | Paired latency and quality experiment | M08b-T03 |

## Detailed issues

## M08b-T01 — Segmentation and playback contract

**Dependencies:** None beyond milestone prerequisite.

**Implementation scope:** Specify meaningful text segments, buffer limits, backpressure, cancellation and generated-versus-played failure semantics; approve before implementation.

**Acceptance criteria**

- [ ] Decision completes before TTS.
- [ ] partial failed response never committed as successful turn.
- [ ] no token-by-token calls.

**Validation and handoff**

- [ ] Run relevant keyless tests and approved checks; record exact commands and outcomes.
- [ ] For AI behavior changes, add versioned eval cases; paid runs require explicit approval; unrun metrics remain pending.
- [ ] Record changed files, assumptions, blockers, security/failure implications and human review status.

## M08b-T02 — Streaming response to TTS pipeline

**Dependencies:** M08b-T01.

**Implementation scope:** Implement segmentation and bounded overlap of LLM response with TTS, ordered playback queue and transcript display.

**Acceptance criteria**

- [ ] Audio segments play in order.
- [ ] backpressure bounded.
- [ ] text remains recoverable after TTS failure.
- [ ] no overlapping candidate turn.

**Validation and handoff**

- [ ] Run relevant keyless tests and approved checks; record exact commands and outcomes.
- [ ] For AI behavior changes, add versioned eval cases; paid runs require explicit approval; unrun metrics remain pending.
- [ ] Record changed files, assumptions, blockers, security/failure implications and human review status.

## M08b-T03 — Streaming failure and cleanup tests

**Dependencies:** M08b-T02.

**Implementation scope:** Test partial generation failure, playback cancellation, ordering, retry and ephemeral audio cleanup; preserve existing turn commit rules.

**Acceptance criteria**

- [ ] No failed turn committed.
- [ ] successful text persists.
- [ ] no raw audio retained.
- [ ] keyless tests pass.

**Validation and handoff**

- [ ] Run relevant keyless tests and approved checks; record exact commands and outcomes.
- [ ] For AI behavior changes, add versioned eval cases; paid runs require explicit approval; unrun metrics remain pending.
- [ ] Record changed files, assumptions, blockers, security/failure implications and human review status.

## M08b-T04 — Paired latency and quality experiment

**Dependencies:** M08b-T03.

**Implementation scope:** Compare sequential and partial streaming using matched inputs; tune segment size/concurrency only from evidence.

**Acceptance criteria**

- [ ] First audio/total latency, usage/cost and playback quality recorded or pending.
- [ ] inconclusive results disclosed.
- [ ] human V2.1 review.

**Validation and handoff**

- [ ] Run relevant keyless tests and approved checks; record exact commands and outcomes.
- [ ] For AI behavior changes, add versioned eval cases; paid runs require explicit approval; unrun metrics remain pending.
- [ ] Record changed files, assumptions, blockers, security/failure implications and human review status.

## Milestone closure

All roadmap acceptance criteria and the cross-cutting Definition of Done must be reviewed against actual evidence. Do not mark the milestone complete solely because issue files exist. Record outstanding verification and obtain approval before changing scope.
