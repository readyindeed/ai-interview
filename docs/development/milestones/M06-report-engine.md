# M06 — Report engine: Implementation Issues

**Status:** Implemented through Linear M06-T01 to M06-T08 (REA-21, REA-28, REA-37, REA-47, REA-58, REA-64, REA-73, REA-79), with REA-134. The [milestone review](#milestone-review-rea-138) at the end lists the evidence for each acceptance criterion; human review is pending.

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

## Milestone review (REA-138)

Prepared by an agent on 2026-12-12 for human review. Each roadmap acceptance criterion and deliverable above is split into checkable parts and paired with the evidence that exists. The milestone is not marked accepted here; the developers do that.

The issue map above is the original proposal (T01–T07). Linear split the work differently: M06-T01 to M06-T08 are REA-21, REA-28 (checkpointer spike), REA-37, REA-47, REA-58, REA-64, REA-73 and REA-79; REA-134 (license notes, an M04 follow-up) was done in M06 too. The review range is `52cf141..5786e67` (the REA-143 merge, the last M05 work, to the REA-79 merge): 9 pull requests (#92–#100), 181 files.

The status says what the evidence shows:

- **met**: covered by keyless tests or a recorded human check;
- **pending**: needs an approved paid run or a human;
- **not met**: a known gap.

Model quality is not covered by any keyless test. **M06 made no paid call**: the report evals exist and run keyless. The approved dev runs followed in REA-145 (2026-12-12); see [M06-report-evaluation.md](../experiments/M06-report-evaluation.md).

Evidence sources:

- the tests named below, all keyless (fake adapter, no provider key);
- `scripts/ci-local.sh` on the review branch (2026-12-12): green, with 4,211 unit, 701 integration and 383 Vitest tests, ruff, ruff format, mypy (157 files), ESLint, Prettier, tsc, the build and the migration round trip. A first run had one integration failure (`test_debug_traces.py::test_a_payload_over_256_kib_is_stored_truncated`, an `IntegrityError`) while a review agent ran integration tests against the same test database; the rerun alone passed;
- the issue descriptions, every issue comment and the pull request bodies of the range.

The behavior as built is in [`docs/development/modules/reports.md`](../modules/reports.md).

### Acceptance criteria

Unit tests are in `tests/unit/`, integration tests (real PostgreSQL) in `tests/integration/`, frontend tests next to their component in `frontend/src/`.

| # | Criterion | Evidence | Status |
|---|---|---|---|
| 1 | Ending an interview makes no report call | integration `test_report_request.py` (`test_an_early_finish_creates_no_job_and_calls_no_model`, `test_a_full_finish_creates_no_job_and_adds_no_call`); `CompletedSummary.test.tsx` ("requests a report only on a click, with the CSRF header, then opens it"); `frontend/e2e/structured.spec.ts` (no POST on finishing, exactly one after the click, none after a reload) | met. A full completion happens inside the last turn, so the rule is "no call beyond that turn's own" (A22) |
| 2 | An explicit request creates one active job | integration `test_report_request.py` (`test_a_request_creates_one_pending_job`, `test_an_open_job_refuses_another`, `test_ten_parallel_requests_create_one_job`, `test_the_index_is_the_final_guard`, `test_a_stored_report_is_read_and_refuses_another_request`, `test_a_key_is_needed`, `test_the_quality_model_must_support_structured_output`, `test_csrf_and_origin_rules_apply`); `test_report_runner.py::test_two_resumes_at_once_start_one_attempt` | met |
| 3 | A browser disconnect does not stop the job | integration `test_report_runner.py::test_closing_the_client_after_the_202_does_not_stop_the_job`; integration `test_report_progress_api.py::test_closing_the_stream_leaves_the_job_running` (raw ASGI disconnect); `test_report_events.py::test_a_subscriber_that_never_reads_does_not_block_the_job` | met |
| 4 | Parallel outputs are validated | `test_report_evaluation.py` (`test_a_bad_reference_fails_the_result`: 9 kinds of bad reference, `test_another_criterion_fails_the_result`, `test_a_gateway_failure_keeps_its_code`, `test_the_error_never_quotes_the_answer`); `test_report_synthesis.py::test_an_item_that_does_not_hold_fails_the_synthesis`; `test_report_graph.py::test_a_criterion_whose_schema_fails_keeps_the_gateways_code` | met. No repair call, no fallback, no reference is dropped |
| 5 | Deterministic aggregation matches fixture expectations | `test_report_scoring.py` (`test_not_addressed_counts_as_zero`, `test_insufficient_evidence_is_excluded_from_both_sides`, `test_a_ratio_of_exactly_one_half_is_scored`, `test_the_threshold_uses_the_unrounded_ratio`, `test_a_phase_without_criteria_is_not_scored`, `test_overall_is_not_the_average_of_the_phase_scores`, `test_scoring_uses_no_floats_and_no_llm_framework`); `test_report_graph.py::test_the_report_holds_the_results_the_scores_and_the_synthesis` (the worked example in `reports.md` §4: 55.56, ratio 0.6429) | met for the arithmetic. The 0–4 anchors and the 0.5 threshold are not calibrated against human labels (pending) |
| 6 | Synthesis cannot overwrite criterion scores | `test_report_schemas.py::test_the_synthesis_has_no_numeric_field`; `test_report_synthesis.py::test_a_synthesis_with_a_score_fails_the_schema`; integration `test_report_graph.py::test_a_synthesis_with_scores_stores_nothing_and_never_changes_them` | met |
| 7 | Missing evidence is not fabricated | `test_report_schemas.py` (`test_an_inconsistent_result_is_rejected`, `test_an_unscored_result_may_have_evidence_or_not`); integration `test_report_read.py` (`test_a_quote_never_comes_from_model_output`, `test_every_evidence_ref_resolves_to_stored_content`); `ReportView.test.tsx` ("quotes only stored messages, as plain text") | met for the mechanism. Whether a real model cites evidence that does not support its claim is unmeasured (criterion 15). Nothing in code stops `not_addressed` (counts as 0) for a phase the interview never reached; only the prompt says so (open items) |
| 8 | Wrong-session IDs are rejected | `test_report_evaluation.py::test_an_alias_of_another_session_fails_the_result`; integration `test_report_evidence.py` (`test_no_other_session_appears_in_the_snapshot`, `test_an_alias_of_another_sessions_job_is_rejected`, `test_a_revision_of_another_session_is_rejected`); the report read filters by session (`reports/read.py`) | met. The runtime checks references with `check_ref`; the integration tests go through `validate_ref`, which only tests use |
| 9 | A simulated process restart exposes the interrupted job | integration `test_report_runner.py` (`test_a_restart_marks_open_jobs_interrupted_and_calls_nothing`, for `pending` and `running`; `test_the_startup_sweep_leaves_other_states_alone`); `test_report_startup.py::test_a_failed_report_sweep_is_logged_and_startup_continues` | met |
| 10 | An explicit resume uses the available checkpoints, without automatic paid calls | integration `test_report_runner.py` (`test_resume_after_a_shutdown_keeps_the_finished_criteria`, `test_resume_without_a_checkpoint_starts_from_the_frozen_evidence`, `test_resume_needs_the_key_that_a_restart_cleared`, `test_a_failure_that_cannot_be_retried_is_not_resumed`, `test_a_retryable_or_fixable_failure_is_resumed`); `ReportPage.test.tsx` ("never resumes on its own; Resume is a click, then a new stream") | met |
| 11 | Partial fan-out failure, duplicate request and recovery are tested | `test_report_graph.py` (`test_a_failed_criterion_fails_the_run_and_keeps_what_had_finished`, `test_cancelling_the_run_keeps_what_had_finished`); integration `test_report_runner.py::test_after_a_partial_failure_resume_runs_only_the_failed_criterion`; integration `test_report_graph.py::test_one_invalid_criterion_leaves_no_report_and_the_resume_completes_it`; duplicates: criterion 2; [M06-checkpointer-spike.md](../experiments/M06-checkpointer-spike.md) (PostgreSQL saver) | met |
| 12 | Possible repeated billing after a crash is disclosed | `ProgressView.test.tsx` ("interrupted: Resume and the cost notice", "says a resumed job may have repeated calls"); `CompletedSummary.tsx` notice before the request; `repeat_billing_possible` in the job view; `reports.md` §10; [M06-report-evaluation.md](../experiments/M06-report-evaluation.md) "Recovery review (D14)" | met |
| 13 | Reports persist as domain data, independently of framework checkpoints | integration `test_report_graph.py` (`test_the_report_outlives_its_checkpoint`, `test_a_report_is_written_whole_or_not_at_all`) | met. Checkpoint rows are never deleted, although D13 says they go with the session (REA-146) |
| 14 | The user can inspect the original evidence and the configuration versions | integration `test_report_read.py::test_the_report_carries_versions_usage_and_coverage_labels`; `ReportView.test.tsx` ("opens canvas evidence through its handler"); `ReportPage.test.tsx` ("opens canvas evidence as the frozen revision, read-only"); `structured.spec.ts` (stored quote, read-only canvas revision) | met |
| 15 | Single-pass vs parallel and unanchored vs anchored are compared with curated transcripts and human labels | `evals/experiments/m06_report_single_vs_parallel*.yaml`, `m06_report_anchored_vs_unanchored*.yaml`; `test_evals_report_experiment.py` (`test_single_vs_parallel_differs_in_the_strategy_only`, `test_anchored_vs_unanchored_differs_in_the_anchors_only`); integration `test_evals_report.py::test_the_report_experiments_run_keyless_under_the_outbound_guard`; `test_evals_report_dataset.py::test_dev_and_held_out_do_not_overlap` | **partly met** (REA-145): the 26 cases were reviewed by a developer and both dev comparisons ran on Baseten; human labels and held-out runs are pending |
| 16 | Semantic evidence support, judge disagreement, cost and latency are evaluated | judge `report_evidence_support@1` (`test_evals_report_judge.py`, `test_evals_report_cli.py::test_the_configured_judge_budget_covers_the_worst_case`); label agreement (`test_evals_report_agreement.py`); token, cost, latency, `decision_truncated` and timeout metrics (`evals/evaluators/report.py`) | Cost and latency **measured** on the dev runs (REA-145). **Pending** for the support rate (no judged run). **Not met as designed** for judge–human disagreement: labels are per criterion result, the judge rates single citations, and a per-citation label format is not defined |
| 17 | No extra runtime verifier or evaluator-optimizer loop | `test_report_graph.py` (`test_one_call_per_criterion_and_one_synthesis_at_most_three_at_once`, `test_a_single_pass_makes_one_evaluation_call_and_the_same_report`); no judge, repair call or LangGraph `RetryPolicy` in `backend/app/reports/` | met |

### Deliverables

| Deliverable | Evidence | Status |
|---|---|---|
| Explicit report request separate from ending; frozen transcript, canvas evidence, rubric and report-only reference design; session provider and Quality profile | `reports/service.py` (one transaction, session lock, canvas freeze), `reports/evidence.py` (`evidence.v1`: ids and sha256 only); integration `test_report_evidence.py::test_only_completed_turns_are_evidence_in_transcript_order`, `::test_the_snapshot_records_the_session_facts`; `test_report_request.py::test_later_canvas_edits_change_nothing`; reference design only in report prompts (`test_content_projection.py::test_only_the_report_projection_carries_the_reference_design`, integration `test_decision_first_api.py::test_the_reference_design_never_reaches_a_prompt_or_an_event`); criteria 1–2 | met |
| Single-pass baseline; LangGraph fan-out/fan-in with bounded concurrency, validated criterion results, synthesis and deterministic aggregation | `reports/graph.py` (`Send` per criterion, semaphore of 3 inside the node (A18), `durability="sync"`, results keyed by `criterion_id`); `evaluate_single_pass` used by the evals only (runtime jobs are `parallel`); criteria 4–6, 17 | met |
| Anchored criteria and explicit weights; `not_addressed` and `insufficient_evidence` defined; coverage separate from performance; valid alternative designs accepted | `content/scenarios/url-shortener/rubric.yaml` (A21 weights; `test_content_loader.py::test_every_phase_but_the_introduction_is_scored`, `::test_rejects_invalid_rubric`); D3/D4 in `reports/scoring.py`; coverage stored apart from the scores (`ReportCoverage`); `alternatives_note` and "one valid approach" in `criterion_eval.v1.md` | met for the contracts. Calibration and the effect of anchors are pending (criteria 5, 15) |
| Evidence references to stored messages and revisions; IDs, ownership, criterion and score bounds validated; original quotations rendered; synthesis cannot change scores | criteria 4, 6–8; the M04 validator `canvas/evidence.py` is used for the first time (`reports/evidence.py`) | met |
| In-process asyncio jobs, persistent job state, PostgreSQL checkpointing, startup detection, explicit resume, duplicate protection, shutdown; no automatic paid recovery | `reports/runner.py`, `reports/checkpointer.py`, `setup_checkpointer.py` in the Compose `migrate` service; integration `test_report_runner.py::test_shutdown_interrupts_a_running_job_and_refuses_new_work`, `::test_shutdown_marks_a_job_that_will_not_stop_after_the_grace`; `test_compose_services.py::test_the_app_gets_more_time_to_stop_than_its_jobs`; integration `test_checkpointer_setup.py`; criteria 2, 9–13 | met. Windows hosts: the selector loop is wired but not run on Windows (REA-64) |
| Report UI with progress, strengths, weaknesses, actionable feedback and evidence-backed scores; history and progress queries separate from AI context | `frontend/src/reports/`; integration `test_report_progress_api.py::test_a_running_job_streams_its_snapshot_first_then_progress_then_one_end`; integration `test_report_history.py` (`test_two_sessions_two_reports_are_listed_newest_first`, `test_no_report_data_enters_a_later_interview_or_report_prompt`); `ReportView.test.tsx` ("renders no script, javascript: link or remote image from synthesis text"); `SafeMarkdown.test.tsx` ("never renders an <img>, whatever the input") | met. No per-phase timing in V1 (A4, REA-144) |

### Experiments

- [M06-checkpointer-spike.md](../experiments/M06-checkpointer-spike.md): the LangGraph PostgreSQL checkpointer (REA-28). Its four open decisions were approved as A18 (semaphore instead of `max_concurrency`), A19 (`orjson`), A20 (Windows selector loop) and the D14 wording.
- [M06-report-evaluation.md](../experiments/M06-report-evaluation.md): the report evals (REA-79). Keyless wiring results, and the REA-145 paid dev runs, provider acceptance and limits review.

### Open items for the reviewer

Findings and their classification are recorded on REA-138. Follow-ups: REA-145 (paid report eval runs and provider acceptance of the report call) and REA-146 (delete a job's checkpoint thread when it completes).

- **No paid run, no labels** (REA-145). Quality, evidence support, cost, latency, the `decision_truncated` and timeout rates, the 160k input cap and the output limits (A7, A23) are unmeasured. The 26 synthetic eval cases have no recorded developer review (AGENTS.md §7), and nobody is named to label them.
- **Provider acceptance of the report call** (REA-145). The criterion prompt sends a second `system` message after the `user` evidence (A23), and the result schema uses a plain `anyOf` union (A21). No provider has received either; the interview never sends a `system` message after a `user` one.
- **Checkpoint retention.** No code deletes checkpoint threads, and V1 has no session delete, so the rows of every job stay. They hold criterion results and synthesis text written about the candidate, no keys and no transcript. D13 says they are deleted with the session. The follow-up REA-146 is to delete a job's thread when the job completes (chosen by the developer on 2026-12-12).
- **Needs a decision:** a deterministic guard against `not_addressed` for a phase the interview never reached; judge–human disagreement needs a per-citation label format; the 0.5 threshold cannot be re-validated with the current workflow cases (none is near it); `llm_calls.report_job_id` has no `ON DELETE` rule, so the "report rows are deleted with their session" of A22 would not hold once sessions can be deleted; a request or resume that races with shutdown leaves its job without a task until the next startup (documented in `reports.md` §10); the REA-88 `?session=<id>` URL was dropped by M07 A11, which keeps `#/session/<id>/report`.
- **Decision document.** Task decisions approved only in pull request bodies (REA-58, REA-73, REA-134, REA-79) are recorded as A25–A28 in the M06 Technical Decisions document, and its stale lines are marked (approved by the developer on 2026-12-12).
- **Dependency audit** (2026-12-12). `npm audit`: 1 low advisory (`minimatch`, transitive, dev only), unchanged. `pip-audit` on the exported `uv.lock`: 34 advisories in 2 packages, both known: `filelock` 4.2.12 (30, fixed in 4.3.0) and `orjson` 3.13.0 (4, no fixed release; accepted for M06 as A19). M06 adds `langgraph-checkpoint-postgres`, `psycopg[binary]` and `psycopg-pool` (D13) with license notes (REA-134); no npm change.
- **From earlier reviews, still open:** `LITELLM_MODE` missing in `spikes/llm-compat` and `spikes/m01-baseten-eligibility`; eval token totals that sum only known values (the report suite inherits it, with a `usage_incomplete` flag); a disconnect during the commit transaction; the main bundle over Vite's 500 kB warning (710 kB, +15 kB for the report UI); a `pagehide` keepalive meeting a 412. Untouched: the hint limit against intent, the 100-node and 200-edge limits, `summary@1`, unused React Flow parts. Done: the license notes (REA-134). Holding: the turn workflow does not receive the reference design (REA-129).

### Human review

A human reviewer fills this in; an agent must not.

| Reviewer | Date | Result | Notes |
|---|---|---|---|
| | | | |
