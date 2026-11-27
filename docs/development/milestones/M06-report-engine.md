# M06 — Report engine: Implementation Issues

**Status:** Proposed issue backlog; implementation not started or verified.

**Authority:** `ARCHITECTURE.md`, `AGENTS.md`, `docs/development/ROADMAP.md` (M06); §§8–9, 11–12; decisions 13, 19, 37–42, 47–52.

**Milestone prerequisite:** M03–M05 accepted by humans.

**Approval gate:** Review the current repository and relevant module specification before implementation. Obtain human approval for new dependencies, schema/API changes, AI strategy changes and paid calls. No issue grants such approval.

## Roadmap scope and release gate

**Deliverables**
- Explicit report request separate from ending interview; freeze original transcript, canvas evidence, rubric and report-only reference design. Use session provider and Quality profile.
- Establish single-pass evaluation baseline; target LangGraph fan-out/fan-in with bounded concurrency, validated criterion evaluations, synthesis and deterministic aggregation.
- Anchored criteria and explicit weights; define missing-evidence scoring (`not_addressed`, `insufficient_evidence`) before implementation. Distinguish coverage from performance; accept alternative valid designs.
- Evidence references to stored messages/revisions; validate IDs, ownership, criterion and score bounds. Render original quotations directly. Synthesis cannot change scores.
- In-process asyncio report tasks, persistent job state, PostgreSQL LangGraph checkpointing, startup detection of incomplete jobs, explicit resume, duplicate-job protection and shutdown handling. No automatic paid recovery.
- Report UI with progress/status, strengths, weaknesses, actionable feedback and evidence-backed scores; history/progress queries separate from AI context.

**Acceptance criteria**
- Ending interview makes no report calls; explicit request creates one active job. Browser disconnect does not stop it.
- Parallel outputs are validated; deterministic aggregation matches fixture expectations; synthesis cannot overwrite criterion scores. Missing evidence is not fabricated; wrong-session IDs rejected.
- Simulated process restart exposes interrupted job; explicit resume uses available checkpoints without automatic paid calls. Test partial fan-out failure, duplicate request and recovery; disclose possible repeated billing after crash.
- Reports persist as domain data independently of framework checkpoints. User can inspect original evidence and configuration versions.
- Compare single-pass vs parallel and unanchored vs anchored evaluation with curated transcripts/human labels; evaluate semantic evidence support, judge disagreement, cost and latency. No extra runtime verifier or evaluator-optimizer loop.


**Learning outcome:** parallelization, durable workflow state, LLM-as-evaluator, scoring calibration, evidence grounding and recovery semantics.

## Issue map

| ID | Title | Local dependencies |
|---|---|---|
| M06-T01 | Report rubric and evidence contracts | None beyond milestone prerequisite |
| M06-T02 | Explicit report request and frozen evidence | M06-T01 |
| M06-T03 | Criterion evaluation and baseline | M06-T01, M06-T02 |
| M06-T04 | Parallel evaluation and deterministic synthesis | M06-T03 |
| M06-T05 | Persistent report jobs and recovery | M06-T02, M06-T04 |
| M06-T06 | Report persistence and UI | M06-T04, M06-T05 |
| M06-T07 | Report evaluation and recovery review | M06-T05, M06-T06 |

## Detailed issues

## M06-T01 — Report rubric and evidence contracts

**Dependencies:** None beyond milestone prerequisite.

**Implementation scope:** Approve anchored criterion ranges/weights, missing-evidence scoring, task grouping, job/checkpoint identity and frozen evidence schema.

**Acceptance criteria**

- [ ] Coverage and quality separated.
- [ ] alternatives accepted.
- [ ] not_addressed/insufficient_evidence semantics explicit.
- [ ] no unapproved scoring defaults.

**Validation and handoff**

- [ ] Run relevant keyless tests and approved checks; record exact commands and outcomes.
- [ ] For AI behavior changes, add versioned eval cases; paid runs require explicit approval; unrun metrics remain pending.
- [ ] Record changed files, assumptions, blockers, security/failure implications and human review status.

## M06-T02 — Explicit report request and frozen evidence

**Dependencies:** M06-T01.

**Implementation scope:** Separate finish from report request; freeze full original transcript, canvas revisions, rubric/reference design and Quality profile with session provider.

**Acceptance criteria**

- [ ] Ending makes zero report calls.
- [ ] wrong-session evidence rejected.
- [ ] report input independent of future edits or cross-session history.

**Validation and handoff**

- [ ] Run relevant keyless tests and approved checks; record exact commands and outcomes.
- [ ] For AI behavior changes, add versioned eval cases; paid runs require explicit approval; unrun metrics remain pending.
- [ ] Record changed files, assumptions, blockers, security/failure implications and human review status.

## M06-T03 — Criterion evaluation and baseline

**Dependencies:** M06-T01, M06-T02.

**Implementation scope:** Implement single-pass baseline and structured criterion evaluator with rationale/status/score and evidence IDs; validate references, bounds and ownership.

**Acceptance criteria**

- [ ] Fixture validates missing evidence and wrong IDs.
- [ ] quotations from original storage.
- [ ] baseline versioned.
- [ ] no runtime semantic verifier.

**Validation and handoff**

- [ ] Run relevant keyless tests and approved checks; record exact commands and outcomes.
- [ ] For AI behavior changes, add versioned eval cases; paid runs require explicit approval; unrun metrics remain pending.
- [ ] Record changed files, assumptions, blockers, security/failure implications and human review status.

## M06-T04 — Parallel evaluation and deterministic synthesis

**Dependencies:** M06-T03.

**Implementation scope:** Implement LangGraph fan-out/fan-in with bounded concurrency, validated criterion outputs, Python aggregation and qualitative synthesis.

**Acceptance criteria**

- [ ] Scores match deterministic fixtures.
- [ ] synthesis cannot override scores.
- [ ] parallel failures handled.
- [ ] no evaluator-optimizer.

**Validation and handoff**

- [ ] Run relevant keyless tests and approved checks; record exact commands and outcomes.
- [ ] For AI behavior changes, add versioned eval cases; paid runs require explicit approval; unrun metrics remain pending.
- [ ] Record changed files, assumptions, blockers, security/failure implications and human review status.

## M06-T05 — Persistent report jobs and recovery

**Dependencies:** M06-T02, M06-T04.

**Implementation scope:** Implement managed asyncio tasks, PostgreSQL job records/checkpointer, duplicate protection, startup interruption detection, explicit resume and shutdown handling.

**Acceptance criteria**

- [ ] Browser disconnect does not stop task.
- [ ] simulated restart exposes interrupted job.
- [ ] resume uses available checkpoints.
- [ ] no automatic paid recovery.
- [ ] duplicate jobs rejected.

**Validation and handoff**

- [ ] Run relevant keyless tests and approved checks; record exact commands and outcomes.
- [ ] For AI behavior changes, add versioned eval cases; paid runs require explicit approval; unrun metrics remain pending.
- [ ] Record changed files, assumptions, blockers, security/failure implications and human review status.

## M06-T06 — Report persistence and UI

**Dependencies:** M06-T04, M06-T05.

**Implementation scope:** Persist report independently of checkpoints; show progress/status, scores, strengths, weaknesses, recommendations and original evidence; support history queries.

**Acceptance criteria**

- [ ] User can inspect evidence and versions.
- [ ] failed job recoverable.
- [ ] history does not enter future AI context.

**Validation and handoff**

- [ ] Run relevant keyless tests and approved checks; record exact commands and outcomes.
- [ ] For AI behavior changes, add versioned eval cases; paid runs require explicit approval; unrun metrics remain pending.
- [ ] Record changed files, assumptions, blockers, security/failure implications and human review status.

## M06-T07 — Report evaluation and recovery review

**Dependencies:** M06-T05, M06-T06.

**Implementation scope:** Prepare paired single-pass/parallel and anchored/unanchored experiments using human labels and semantic evidence checks; test partial fan-out and crash recovery.

**Acceptance criteria**

- [ ] Deterministic recovery tests pass.
- [ ] judge disagreement and billing repetition risk disclosed.
- [ ] quality/cost/latency measured or pending.

**Validation and handoff**

- [ ] Run relevant keyless tests and approved checks; record exact commands and outcomes.
- [ ] For AI behavior changes, add versioned eval cases; paid runs require explicit approval; unrun metrics remain pending.
- [ ] Record changed files, assumptions, blockers, security/failure implications and human review status.

## Milestone closure

All roadmap acceptance criteria and the cross-cutting Definition of Done must be reviewed against actual evidence. Do not mark the milestone complete solely because issue files exist. Record outstanding verification and obtain approval before changing scope.
