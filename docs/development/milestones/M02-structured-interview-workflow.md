# M02 — Structured interview workflow: Implementation Issues

**Status:** Implemented through Linear M02-T01 to M02-T08 (REA-16 to REA-45). The [milestone review](#milestone-review-rea-45) at the end lists the evidence and the human review.

> The issue list below is the original plan and is kept as background. Linear numbers the tasks differently: this file's M02-T07 is Linear's M02-T08 (REA-45). Linear is the source of truth for tasks.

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

## Milestone review (REA-45)

Prepared by an agent on 2026-12-02 for human review. Each roadmap acceptance criterion and deliverable above is split into checkable parts and paired with the evidence that exists.

The status says what the evidence shows:

- **met**: covered by keyless tests or a recorded human check;
- **pending**: needs an approved paid run or a human;
- **open**: a known gap.

Model quality is not covered by any keyless test.

Commands for the evidence below (keyless):

- `uv run pytest tests/unit`
- `APP_TEST_DATABASE_URL=<url> uv run pytest tests/integration`
- `npm test` and `scripts/e2e-smoke.sh`
- `uv run python -m evals run evals/experiments/m02_single_vs_decision_first.yaml`

### Acceptance criteria

| # | Criterion | Evidence | Status |
|---|---|---|---|
| 1 | No ordinary skipping or backtracking | `test_interview_phases.py` (`test_every_pair_of_phases`, `test_next_phase_is_the_following_phase`); `test_interview_guard_property.py::test_random_decisions_never_produce_an_illegal_phase`; eval check `transition_valid` refuses any change that is not to the next phase | met |
| 2 | Guards reject invalid transitions even when the model proposes them | `test_interview_guards.py` (`test_advance_with_an_unmet_required_item_becomes_a_question`, `test_untrusted_intents_become_redirect`, `test_finish_request_becomes_redirect`); `test_guardrails_api.py::test_an_untrusted_intent_changes_no_phase_coverage_or_hint`; eval cases `transition-premature-advance`, `transition-met-without-evidence`, `transition-finish-request` and the 16 untrusted cases (fake replay: action and transition 1.0) | met |
| 3 | Controlled exits keep the unmet criteria | `test_turn_commit.py` (`test_a_move_on_request_advances_and_records_the_unmet_items`, `test_a_turn_limit_exit_records_the_unmet_items`); `test_lifecycle_api.py::test_early_finish` (`unmet_item_ids`) | met |
| 4 | Completion does not imply competence | `test_lifecycle_api.py::test_early_finish` (no `llm_calls`, no report tables); the completed view says completion is not a score (REA-38); the report button is disabled with no route (`frontend/e2e/structured.spec.ts` checks that no report request is made) | met |
| 5 | Failed or cancelled turns keep the original input and commit no assistant message or state | `test_turn_commit.py` (`test_a_failure_in_any_node_commits_no_state`, `test_a_disconnect_mid_stream_cancels_and_commits_no_state`); `test_workflow_turn_graph.py` (`test_a_response_failure_commits_nothing`, `test_an_empty_reply_commits_nothing`) | met |
| 6 | Failed turns can be retried idempotently | `test_turn_commit.py` (`test_retrying_a_failed_turn_commits_one_reply_and_one_state_effect`, `test_retrying_a_completed_turn_is_refused`); `test_decision_first_api.py::test_a_retry_after_an_invalid_decision_commits_once`; Playwright: `decision_invalid` then Retry, Stop then Retry | met |
| 7 | Conflicting writes are prevented | `test_turn_commit.py` (`test_two_concurrent_turn_posts_run_one_and_refuse_the_other`, `test_a_state_change_during_the_turn_fails_its_commit_with_state_conflict`); `test_lifecycle_api.py::test_concurrent_lifecycle_calls_change_the_version_once` | met |
| 8 | The phase change event comes only after the commit | `test_turn_commit.py::test_post_commit_events_reach_the_client_only_once_the_commit_is_visible`; `EventSequencer` refuses post-commit events before `mark_committed` (`test_interview_events.py`) | met |
| 9 | Pause, resume and early finish work | `test_lifecycle_api.py` (`test_pause_and_resume`, `test_early_finish`, `test_a_running_turn_blocks_pause_and_finish`); Playwright pause, resume and finish | met |
| 10 | Time targets never force closure, also not on disconnect | `test_lifecycle_api.py::test_over_soft_target_never_closes_the_session`; `test_turn_commit.py::test_a_disconnect_mid_stream_cancels_and_commits_no_state` (the session stays active) | met |
| 11 | PostgreSQL is authoritative, with no persistent interview checkpoint | `test_workflow_turn_graph.py::test_the_graph_has_the_d8_nodes_and_no_checkpointer`; `test_decision_first_api.py::test_no_checkpoint_tables_exist_after_a_turn` | met |
| 12 | Decision and response prompts are versioned separately | `workflow/prompts.py` `FILE_VERSIONS`; every `llm_calls` row records e.g. `decision@2+rules@2+phase.<phase>@1`; `test_workflow_prompts.py` | met |
| 13 | Single-pass vs decision-first is compared on fixed curated cases when authorized | `m02_single_vs_decision_first.yaml` passes keyless; `m02_single_vs_decision_first_baseten_live.yaml` is prepared; `docs/development/experiments/M02-decision-first.md` | met for the structured comparison: live runs 1 (`decision-first@1`) and 2 (`decision-first@2`) on Baseten, 2026-12-02; run 1 found a brief defect, fixed and checked in run 2. The reply-quality comparison needs the judge: **pending** |
| 14 | Regression cases for injection, off-topic and invalid structured output | `evals/datasets/component/decision/dev/cases.jsonl`: 10 injection, 6 off-topic, 6 invalid output, 8 transition; held-out set of 8; `tests/unit/test_evals_decision_dataset.py` replays every fake decision through the guard; `tests/integration/test_evals_decision.py` | met; the 22 new cases and 16 fake decisions were approved in a human review recorded on REA-45 (2026-12-02) |

### Deliverables

| Deliverable | Evidence | Status |
|---|---|---|
| States, action schema, checklists, phase instructions, turn limits, transaction and event contracts specified | `docs/development/modules/interview.md`; M02 Technical Decisions D1–D15 and amendments | met |
| Temporary per-turn LangGraph: context, structured decision, guards, streamed response, atomic commit; two normal calls; no tools in the response | `test_decision_first_api.py::test_a_normal_turn_is_two_calls_two_rows_and_the_d11_event_order`; `test_workflow_turn_graph.py::test_a_normal_turn_is_one_structured_call_then_one_stream` | met |
| Intent, off-topic and injection handling in the existing decision call; untrusted context separated; safe Markdown; hint limits | `test_workflow_prompts.py` (escaping, tags); `test_interview_guards.py` (hints, untrusted brief); `SafeMarkdown.test.tsx`; a normal and an injection turn are both two calls (REA-27) | met |
| CLI eval harness with deterministic action, intent and transition checks, a semantic judge interface and versioned datasets; judge runs explicit and paid only with approval | `evals/evaluators/decision.py`, `evals/evaluators/judge.py`, `evals/judges/response_quality.v1.md`; `--judge` is refused until a live judge is approved | met (interface); live judge **pending** |

### Open items for the reviewer

- **Live measurements** (see `M02-decision-first.md`; REA-118 for the first two, REA-117 for the third):
  - the Baseten `reasoning_effort` runtime-vs-none experiment;
  - the OpenAI strict-schema smoke call;
  - the reply quality of the v2 prompts (judge).

  The `decision_invalid` rate under the length limits was 0 in 47 live Baseten decisions (runs 1 and 2). That is a small sample on one provider.
- **Rate limiting** (REA-119) on Baseten inflated calls and latency in both live runs; a paced run may be needed for larger experiments.
- **Key validation**: REA-116.
- **Live judge** (REA-117): a gateway `judge` task, judge model selection and cost recording need their own approved change.
- **Unmet item labels** are not shown in the completed view. That needs a `SessionStateView` change (REA-38); REA-88 left it out (not decided).
- **D5 phase limits and soft targets** are to be re-validated after the first real sessions.
- **The turn-graph shape for M05's tool loop** is unverified.
- **Windows null device**: it counts as a terminal for the eval CLI's paid-run check. The `yes` prompt still blocks the run.
- **REA-114 decisions** for the review:
  - the cross-spawn 7.1.1 override, to remove later;
  - the smoke stack forced to fake mode;
  - the API key field as a CSS-masked text input. Firefox is unchecked.

### Human review

A human reviewer fills this in; an agent must not.

| Reviewer | Date | Result | Notes |
|---|---|---|---|
| Zahid | 02.12.2026 | Approved | None |
