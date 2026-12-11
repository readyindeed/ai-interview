# M05 — Bounded agent behavior: Implementation Issues

**Status:** Implemented through Linear M05-T01 to M05-T09 (REA-32 to REA-92), with REA-135, REA-136 and REA-140. The [milestone review](#milestone-review-rea-137) at the end lists the evidence for each acceptance criterion; human review is pending.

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

## Milestone review (REA-137)

Prepared by an agent on 2026-12-11 for human review. Each roadmap acceptance criterion and deliverable above is split into checkable parts and paired with the evidence that exists. The milestone is not marked accepted here; the developers do that.

The issue map above is the original proposal (T01–T06). Linear split the work differently: M05-T01 to M05-T09 are REA-32, REA-40, REA-49, REA-56, REA-63, REA-70, REA-80, REA-85 and REA-92. The review range is `9f6b5a9..96c1d3a` (the REA-133 merge, the last M04 work, to the REA-92 merge): 12 pull requests, 189 files.

The status says what the evidence shows:

- **met**: covered by keyless tests or a recorded human check;
- **pending**: needs an approved paid run or a human;
- **not met**: a known gap.

Model quality is not covered by any keyless test. The only paid calls in M05 are the T02 spike smoke (10 calls, 2026-12-09) and the REA-136 grounding re-judge (11 judge calls, 2026-12-09); no paid tool eval has run.

Evidence sources:

- the tests named below, all keyless (fake adapter, no provider key);
- `scripts/ci-local.sh` on the review branch (2026-12-11): green, with 3,782 unit, 541 integration and 328 Vitest tests, ruff, ruff format, mypy, ESLint, Prettier, tsc, the build and the migration round trip;
- the issue descriptions, every issue comment and the pull request bodies of the range.

The behavior as built is in [`docs/development/modules/interview.md`](../modules/interview.md) §16 (tools, loop, records) and §10 (events and error codes).

### Acceptance criteria

Unit tests are in `tests/unit/`, integration tests (real PostgreSQL) in `tests/integration/`.

| # | Criterion | Evidence | Status |
|---|---|---|---|
| 1 | Allowed tools execute with validated arguments and correct deterministic results | `test_interview_tools_capacity.py` (`test_the_base_case_matches_the_hand_computed_values`, `test_rounding_to_significant_figures_is_exact_and_half_up`); `test_canvas_analysis.py` (`test_cycles_match_a_brute_force_enumeration`, `test_paths_match_a_brute_force_enumeration`); `test_interview_tools_canvas_inspection.py::test_every_analysis_gives_the_d8_fields`; `test_interview_tools_executor.py::test_an_allowed_call_runs_and_its_result_is_the_serialized_tool_result`; integration `test_tool_loop.py::test_each_tool_runs_in_an_allowed_phase_and_the_turn_commits` | met |
| 2 | Unauthorized phase or tool calls cannot execute | `test_interview_tools_authorization.py` (`test_authorize_tool_matches_d3`, `test_an_unknown_name_is_unknown_in_every_phase`); `test_interview_tools_executor.py::test_an_unauthorized_call_is_never_executed`; `test_workflow_tool_loop.py` (`test_an_unauthorized_call_in_a_tool_phase_is_answered_but_never_run`, `test_a_tool_less_phase_offers_no_tools_and_never_runs_a_stray_call`, `test_each_phase_offers_exactly_its_d3_tools_with_the_tools_prompt_descriptions`); integration `test_tool_loop.py::test_an_unauthorized_call_is_answered_and_never_executed` | met |
| 3 | Limits and timeouts hold, also with repeated malformed requests | `test_interview_tools_executor.py` (`test_refused_and_malformed_calls_cannot_raise_the_limits`, `test_seven_calls_in_one_step_run_at_most_five`, `test_a_slow_tool_times_out_and_the_next_call_still_runs`); `test_interview_tools_authorization.py::test_rejected_and_duplicate_calls_consume_budget`; `test_interview_tools_budget.py::test_the_sixth_call_is_refused`; `test_workflow_tool_loop.py` (`test_a_model_that_always_asks_for_tools_stops_after_three_iterations`, `test_seven_calls_in_one_step_run_five_and_then_finalize`, `test_a_slow_tool_times_out_and_the_loop_still_decides`, `test_hitting_the_recursion_limit_is_agent_loop_aborted`) | met. Repeated invalid calls over three iterations are tested per step and in the executor, not as one graph-level run. An `asyncio` timeout cannot stop a tool that never awaits; the input bounds keep the pure tools fast (documented in `interview.md` §16) |
| 4 | No tools in response generation | `test_workflow_tool_loop.py::test_the_response_call_never_receives_tools`; integration `test_tool_loop.py::test_the_response_call_never_receives_tools`; `test_llm_decision_step.py::test_streams_and_plain_structured_calls_never_carry_tools` | met |
| 5 | No invented tool result when a call fails or the budget is spent | `test_interview_tools_executor.py` (`test_every_requested_call_gets_exactly_one_result_in_order`, `test_a_failing_tool_is_tool_failed_with_a_generic_message`); `test_workflow_tool_loop.py::test_the_finalization_ignores_stray_tool_calls_and_records_them`; integration `test_tool_loop.py::test_seven_calls_in_one_step_execute_at_most_five`; `decision@6` says a result that was not returned must never be claimed | met for the mechanism. Whether a real model ever claims a result it did not get is unmeasured (REA-142) |
| 6 | A constraint is committed only with a successful turn | integration `test_session_constraints.py::test_a_successful_turn_commits_exactly_one_constraint_row`; integration `test_tool_loop.py::test_a_constraint_staged_for_a_changed_action_is_never_committed`; `test_workflow_tool_loop.py::test_a_constraint_is_dropped_when_the_guard_changes_the_action` | met. Since REA-143 a constraint staged with an approved `advance_phase` or an untrusted intent is dropped too (`test_workflow_tool_loop.py::test_a_constraint_is_dropped_on_an_approved_advance_or_an_untrusted_intent`, integration `test_tool_loop.py::test_a_constraint_staged_with_an_advance_or_an_untrusted_intent_is_never_committed`) |
| 7 | A failed or cancelled turn leaves constraint state unchanged | integration `test_session_constraints.py` (`test_a_failed_turn_leaves_session_constraints_unchanged`, `test_a_cancelled_turn_leaves_session_constraints_unchanged`); integration `test_tool_loop.py` (`test_a_cancellation_after_staging_changes_nothing`, `test_a_failed_response_after_staging_changes_nothing_and_a_retry_starts_fresh`); `test_workflow_tool_loop.py::test_cancelling_during_a_tool_commits_nothing`; `test_interview_tools_executor.py::test_cancellation_is_never_swallowed` | met. A disconnect during the commit transaction itself is still untested (open since REA-120) |
| 8 | Duplicate activation is rejected | `test_interview_tools_constraints.py` (`test_an_active_constraint_is_rejected_as_duplicate`, `test_the_checks_run_in_the_d9_order`); integration `test_session_constraints.py` (`test_a_duplicate_activation_is_blocked_by_the_unique_index`, `test_two_concurrent_commits_cannot_both_activate_the_constraint`) | met |
| 9 | Tests cover authorization, arithmetic and graph results, exhaustion, rollback and retries | Rows 1–3 and 5–8; retries: integration `test_session_constraints.py::test_a_retry_of_a_failed_turn_commits_the_constraint_once`, `test_interview_tools_budget.py::test_budgets_are_independent`, `test_llm_decision_step.py::test_a_transient_error_then_success_is_one_step_with_two_recorded_attempts` | met |
| 10 | Tool-selection accuracy and added latency and cost are evaluated with approved cases | 52 cases approved by a developer on 2026-12-10 (REA-92): selection dev 20 and held-out 12, arguments 10, injection 10; `test_evals_tools_dataset.py`, integration `test_evals_tools.py` (`test_the_tool_experiment_runs_keyless_under_the_outbound_guard`, `test_the_eval_loop_matches_the_turn_graph`); [M05-tools.md](../experiments/M05-tools.md) | **partly measured**. REA-141 fixed the injection case and the token deltas (53 cases). The approved Baseten dev run (REA-142) made no tool call in 36 tool-phase runs: recall 0.0, and precision, arguments, unauthorized attempts and tool-step latency unmeasured; tool definitions added 34,803 input tokens and USD 0.0012. The held-out run is pending |

### Deliverables

| Deliverable | Evidence | Status |
|---|---|---|
| Decision-only, model-driven tool loop inside LangGraph; phase, permission, argument, timeout and budget checks in the backend | `backend/app/interview/workflow/turn_graph.py` (custom `StateGraph`, no `ToolNode`), `interview/tools/executor.py` and `authorization.py` (`screen_tool_call`: budget, then authorization, arguments and duplicates); criteria 2–4 | met |
| Exactly three tools: `estimate_capacity` (Capacity Estimation, Deep Dive), `inspect_canvas` (High-Level Design, Deep Dive), `add_constraint` (Deep Dive) | `interview/tools/specs.py`; `test_interview_tools_authorization.py::test_authorize_tool_matches_d3`; `inspect_canvas` reads only the turn's frozen revision and cannot write the canvas (`test_canvas_write_boundary.py`, REA-135) | met |
| Hard limits of 3 tool iterations and 5 tool calls per turn; safe finalization on exhaustion; structured errors; no duplicate constraint activation | `interview/tools/budget.py` (`MAX_TOOL_ITERATIONS = 3`, `MAX_TOOL_CALLS = 5`); finalization with `decision/finalize.v1.md`; `ToolErrorCode` and the turn-level `agent_loop_aborted`; criteria 3, 5 and 8 | met |
| Tool timing, outcome, decision iterations and correlation recorded | Migrations `0007_agent_tools` and `0008_tool_execution_trace` (`test_migrations.py::test_0007_agent_tools_tables_and_constraints`, `test_0008_debug_traces_accept_tool_execution`); integration `test_tool_executions.py` (`test_two_iterations_with_three_calls_give_three_correlated_rows`, `test_every_requested_call_gets_a_row_with_its_status`, `test_rows_of_a_failed_attempt_stay_and_the_retry_writes_the_next_attempt`, `test_rows_of_a_cancelled_attempt_stay`, `test_arguments_and_labels_reach_only_the_debug_trace_and_secrets_never`, `test_a_failing_metadata_write_leaves_the_turn_result_identical`) | met |
| Representative tool-selection and injection eval cases | `evals/datasets/component/tool_selection/`, `tool_arguments/`, `tool_injection/`; `test_evals_tools_dataset.py` (counts, dev and held-out disjoint, no committed experiment on held-out) | met for selection and arguments; injection through an `inspect_canvas` result is not covered (REA-141) |

### Experiments

- [M05-tool-spike.md](../experiments/M05-tool-spike.md): tools and the structured decision in one call (REA-40). `tools_with_structured_output` is verified for `openai` and `baseten`; one approved paid smoke of 10 calls (USD 0.007938, 2026-12-09). Baseten open items O2 (no tool call under `tool_choice="auto"`) and O3 (finalization cut off at 1,024 output tokens) are measured in REA-142: O2 0 of 38 tool calls, O3 3 of 82 decisions cut off.
- [M05-tools.md](../experiments/M05-tools.md): the tool eval (REA-92). One approved Baseten dev run (REA-142): no tool call; the held-out run is pending.
- [M04-canvas-grounding.md](../experiments/M04-canvas-grounding.md): the REA-136 re-judge with `canvas_grounding@3` (10 of 11 agree with two labellers; tuned on the same decisions, so still uncalibrated).

### Open items for the reviewer

Findings and their classification are recorded on REA-137. Follow-ups: REA-141 (eval fixes before the paid run), REA-142 (paid runs and the Baseten O2/O3 decisions, blocked by REA-141) and REA-143 (constraint drop on advance or untrusted intent, and two misleading error texts).

- **Paid tool eval.** The dev run ran on Baseten (REA-142, USD 0.0774): no tool call. O2 has no change for now; O3 (3 of 82 decisions cut off) stays open; a catalog constraint was introduced in a brief without `add_constraint` in 2 runs. The held-out run is pending its own approval.
- **Approvals not recorded.** REA-63 marked the two `url-shortener` constraints (`viral-traffic-surge`, `regional-outage`) and the `new_constraint` section and rule of `response/response.v5.md` for human review. No recorded approval was found; both stay pending human review. The wording of `decision.v6.md`, `finalize.v1.md` and `tools.v1.md` was approved on 2026-12-10 (REA-80).
- **The D15 reserve.** 6,000 tokens are reserved for tool results against the unchanged 40,000-token decision cap, while the never-compressed worst case was measured at about 34k (fake estimate) or 31k (LiteLLM counter) on REA-80. The tool definitions (about 4,000 characters in Deep Dive) are counted in neither check. A later step that does not fit fails with `tool_context_exceeded`, retryable (REA-143).
- **Decision document.** Task decisions approved only in issue comments (REA-32, REA-49, REA-56, REA-63) are recorded in the M05 Technical Decisions document by this review, and its stale lines are marked.
- **Dependency audit.** `npm audit`: 1 low advisory (`minimatch`, transitive, dev only). `pip-audit`: `filelock` 4.2.12 (advisories fixed in 4.3.0, unchanged since M03) and, new, `orjson` 3.13.0 with four advisories and no fixed release yet. `orjson` is pulled in by `langgraph-sdk` and `langsmith`; the app does not call it on its own data. Re-check before the M06 checkpointer work.
- **From earlier reviews, still open:** `LITELLM_MODE` missing in `spikes/llm-compat` and `spikes/m01-baseten-eligibility` (the new `spikes/m05_tools` uses the app's offline env); eval token totals that sum only known values (now also in the tool deltas, REA-141); a disconnect during the commit transaction; the main bundle over Vite's 500 kB warning; a `pagehide` keepalive meeting a 412. Untouched: the hint limit against intent, the 100-node and 200-edge limits. Fixed and holding: the turn workflow no longer receives the reference design (REA-129).
- **License notes** for the M04 frontend packages stay deferred to the end of M06 (REA-134). M05 adds no dependency.

### Human review

A human reviewer fills this in; an agent must not.

| Reviewer | Date | Result | Notes |
|---|---|---|---|
| | | | |
