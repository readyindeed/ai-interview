# Module: reports

Specification of the report engine, written as it is built. This version covers the contracts and
the scoring (REA-21, M06-T01), the report request with its frozen evidence (REA-37, M06-T03), the
evaluation of criteria with the model (REA-47, M06-T04), the workflow with its synthesis (REA-58,
M06-T05), the job runner with the PostgreSQL checkpointer (REA-64, M06-T06), and the progress
stream, report read, history and UI (REA-73, M06-T07). The report evals (REA-79, M06-T08) are in
[M06-report-evaluation.md](../experiments/M06-report-evaluation.md).
Decisions:
[M06 Technical Decisions](https://linear.app/ready-indeed/document/m06-technical-decisions-a2cee76a5023)
(D1–D16; A1–A28). The milestone review is in
[M06-report-engine.md](../milestones/M06-report-engine.md#milestone-review-rea-138).

## 1. Where things are

| File | Content |
|---|---|
| `content/scenarios/<id>/rubric.yaml` | The rubric of a scenario |
| `backend/app/content/schemas.py` | `Rubric`, `RubricCriterion`. They live in `content`, which validates them at startup; `reports` imports `content`, never the other way round |
| `backend/app/content/projection.py` | `ReportProjection`: what a report may see of the scenario |
| `backend/app/reports/schemas.py` | `CriterionResult`, `SynthesisOutput`: what the model returns. Below them, the JSONB models of the report tables |
| `backend/app/reports/scoring.py` | `aggregate()`: the scores |
| `backend/app/reports/service.py`, `router.py` | The report request and the reads |
| `backend/app/reports/read.py` | The report read, with its evidence resolved to stored rows (§12) |
| `backend/app/reports/stream.py` | The progress stream of one job (§12) |
| `frontend/src/reports/` | Request, progress, report and history views (§13) |
| `backend/app/reports/evidence.py` | Freezing the evidence, loading it, checking the references a model returns |
| `backend/app/reports/prompts.py`, `backend/app/prompts/report_*` | The evaluation prompts |
| `backend/app/reports/evaluation.py` | `evaluate_criterion()`, `evaluate_single_pass()`: the model calls |
| `backend/app/reports/synthesis.py` | `synthesize()`: the feedback |
| `backend/app/reports/graph.py` | The LangGraph workflow, `run_report()` |
| `backend/app/reports/persistence.py` | `save_report()`: the only writer of report rows |
| `backend/app/reports/progress.py`, `events.py` | Counting finished criteria; live events in this process |
| `backend/app/reports/errors.py` | `ReportRunError`: the report's own failure codes; which failed jobs can be resumed |
| `backend/app/reports/runner.py` | `ReportRunner`: the job tasks, resume, shutdown |
| `backend/app/reports/checkpointer.py`, `setup_checkpointer.py` | The psycopg pool and saver; the one-shot `setup()` |
| `backend/app/reports/models.py` | `report_jobs`, `feedback_reports`, `criterion_results` (migration `0009_reports`) |

## 2. The rubric

```yaml
schema_version: 1        # of this format
rubric_version: 1        # of this content; bump it when scoring changes
scenario_id: url-shortener
scale: {min: 0, max: 4}
criteria:
  - id: capacity         # kebab-case, unique
    phase: capacity_estimation
    kind: performance
    title: Capacity estimation
    description: What is judged.
    weight: 2            # whole number, 1 to 5
    anchors:             # what each score looks like; all five, quoted keys
      "0": ...
      "1": ...
      "2": ...
      "3": ...
      "4": ...
    evidence_hints:      # where to look
      - Links per second derived from a daily volume
    alternatives_note: Which other answers are equally good.
```

An invalid rubric stops startup with a `content_load_failed` log line. Anchor keys are strings,
because the rubric is stored as JSONB, where every key is a string.

`url-shortener` has no criterion for `problem_introduction`: restating the problem leaves too little
to score. The other phases have at least one.

A session keeps the rubric it started with, in its scenario snapshot. Snapshots below version 4 hold
the M01 rubric, which has no anchors, so those sessions cannot get a report.

**Coverage is not quality.** Coverage (the phase checklists) says which topics came up. A score says
how well they were handled. Coverage is never a rubric criterion, and a report shows it separately.

## 3. A criterion result

| Field | Rule |
|---|---|
| `criterion_id` | The criterion that was judged |
| `rationale` | 1–600 characters. Written before the score, so the score follows from it |
| `status` | `scored`, `not_addressed` or `insufficient_evidence` |
| `score` | 0–4 when `scored`, otherwise null |
| `evidence_refs` | 0–8; at least one when `scored` |

Default meaning of a score, refined by each criterion's anchors: 0 incorrect or harmful, 1 weak,
2 partial, 3 solid, 4 strong with trade-offs.

The statuses in plain words:

- **`scored`**: the candidate dealt with it, and we can say how well.
- **`not_addressed`**: the candidate had the chance and said nothing about it. The interview reached
  the criterion's phase, but the topic never came up. **It counts as 0 points.**
- **`insufficient_evidence`**: we cannot tell. Usually the candidate never had the chance, for
  example because the interview ended before that phase. **It does not count at all**, neither for nor
  against the candidate.

`not_addressed` and `insufficient_evidence` must never be merged, in code or in the UI: one is a
finding about the candidate, the other is a gap in what we know. A score of 0 is different again: the
candidate did address it, and the answer was wrong.

An evidence ref is `{kind: "message", alias}` or `{kind: "canvas_revision", alias, node_ids,
edge_ids}`, where `node_ids` and `edge_ids` are lists or null. The schema checks what one answer shows
on its own. Whether the criterion, the alias, the nodes and the edges exist is checked against the
job's frozen evidence (M06-T04).

## 4. Scores

Python computes every score from the criterion results. The model never does.

- A criterion counts if it is `scored` or `not_addressed` (with 0 points).
- `score = 100 × Σ(weight × points) / Σ(weight × 4)` over the criteria that count, rounded half up to
  2 decimals.
- The same formula gives each phase score and the overall score. The overall score is over all
  criteria; it is **not** the average of the phase scores.
- `evaluated_weight_ratio` is the counted weight divided by the total weight. Below 0.5 there is no
  score, with the reason `insufficient_evidence`. Exactly 0.5 is enough. The exact ratio is compared;
  the stored one is rounded to 4 decimals.
- A phase without criteria has no score and no ratio, with the reason `no_criteria`.

Example with the `url-shortener` weights, for an interview that ended after High-Level Design:

| Criterion | Weight | Result | Weight × points |
|---|---|---|---|
| requirements | 2 | scored 3 | 6 |
| capacity | 2 | not_addressed | 0 |
| code-generation | 2 | scored 4 | 8 |
| architecture | 3 | scored 2 | 6 |
| scaling | 3 | insufficient_evidence | – |
| trade-offs | 2 | insufficient_evidence | – |

Counted weight is 9 of 14 (ratio 0.6429), so there is an overall score: 100 × 20 / (9 × 4) =
**55.56**. `capacity_estimation` scores 0.00. `deep_dive` and `tradeoffs_wrapup` have no score.

The scale, the 0.5 threshold and the meaning of the statuses change only with human approval. They
are not calibrated against human labels yet.

## 5. Synthesis

`SynthesisOutput` has `strengths`, `weaknesses` and `recommendations`, each with 0–5 items. An item has
a `text` (1–400 characters), at least one criterion ID and 0–8 evidence refs. Refs are optional: a
topic that never came up has nothing to cite. There is no score field, so synthesis cannot change a
score.

`synthesize` makes one call. The model sees the problem, how the interview went, the criterion results
and the scores as facts. It does not see the transcript, so it may cite only what the results cite.
An alias it was not shown would be a guess, even if the job has it. An unknown criterion or such a
reference fails the call with `synthesis_output_invalid` (retryable). Rationales are escaped like
candidate text, because they are written about it.

## 6. Requesting a report

Finishing an interview never requests a report. The candidate does, with
`POST /api/sessions/{id}/report-jobs` and the body `{}`: 202 with `{job}`. No model is called.

In one transaction the server locks the session row, checks the request, freezes the canvas, stores
the evidence and inserts the job as `pending`. A refusal leaves nothing behind. The checks, in order:

| Status and code | When |
|---|---|
| 404 `session_not_found` | No such session |
| 409 `session_not_finished` | The interview is not completed (an early finish counts as completed) |
| 409 `report_unsupported_snapshot` | The scenario snapshot is older than version 4 |
| 409 `report_exists` | The session has a report; V1 makes one per session |
| 409 `report_job_exists` | The session has a job that is not completed, a failed one included |
| 422 `provider_key_missing` | No key for the session's provider; not checked in fake mode |
| 422 `model_capability_missing` | The Quality model's `structured_output` is `known_incompatible` (M07 A1; until REA-77, LiteLLM's map saying no); not checked in fake mode. Unverified and unknown are allowed |

Before these checks, a request while the app shuts down gets 503 `shutting_down` (§10).

Two things stop a second job: the session lock, which makes parallel requests wait for each other,
and the partial unique index `uq_report_jobs_open`, the database's own guarantee.

| Read | Result |
|---|---|
| `GET /api/report-jobs/{job_id}` | `{job}`, or 404 `report_job_not_found` |
| `GET /api/sessions/{id}/report-job` | The session's `{job}`, for a client that lost the job id in a reload |
| `GET /api/sessions/{id}/report` | `{report}`, or 404 `report_not_found`; scores are JSON strings, so no digit is lost. Evidence resolved (§12) |
| `GET /api/report-jobs/{job_id}/events` | The job's progress as SSE (§12) |
| `GET /api/reports?scenario_id=` | `[{report_id, session_id, scenario_id, created_at, overall_score}]`, newest first; 422 without `scenario_id` |

`usage_totals` of a job sums the known values of its calls; `incomplete: true` means some were
unknown, so the sums are a lower bound.

## 7. Frozen evidence

`report_jobs.evidence_snapshot` (`evidence.v1`) lists what the report is judged on. It holds ids,
sha256 hashes and recorded facts, never message or canvas text: the rows it points at cannot change
any more, and a hash shows it if one did.

- The messages and canvas revisions of **completed** turns. A failed or cancelled turn is not
  evidence: what the candidate wrote there was never answered.
- The canvas at request time.
- Coverage, hints used, constraints introduced and how each phase ended.
- The versions: scenario hash, rubric, reference design hash, provider, Quality model, workflow and
  prompts.

**Aliases.** A model sees `M1..Mn` for messages (transcript order, the candidate before the
assistant) and `R<revision_no>` for canvas revisions, because it copies short names more reliably
than UUIDs. Revision numbers can have gaps: `R1, R3` means revision 2 belongs to a failed turn.

**Checking a reference.** `validate_ref` resolves the alias within the job and, for a canvas, checks
that the nodes and edges exist in that revision. Otherwise it raises `EvidenceRefError` with
`unknown_alias`, `unknown_node_id`, `unknown_edge_id` or `revision_not_in_session`. A bad reference
is never dropped or repaired, and no reference can reach another session.

## 8. Evaluating criteria

`evaluate_criterion` judges one criterion with one structured call on the session's Quality model.
`evaluate_single_pass` judges all of them in one call; it is the baseline the evals compare with, and
runtime jobs never use it. Both work in three steps:

1. **Load** (`load_report_input`). Read the text behind the snapshot and hash every message again. The
   database session is closed before the model is called.
2. **Call.** Render the prompt, count its tokens, make one call. A prompt over the budget (160,000
   tokens) fails with `context_budget_exceeded` before the call. Evidence is never shortened to fit.
3. **Check.** The answer must be for the criterion that was asked about, and every reference must name
   evidence the model was shown.

**The prompt** is three messages: the rules, scenario and interview facts (`system`), the evidence
(`user`), then the criterion (`system`). The first two are the same for every criterion, so a
provider's prompt cache can reuse them. The saving is unmeasured. The single pass uses the same rules
file, so only the number of criteria per call differs.

**What the model sees:**

- The problem, `knowledge.md`, and the reference design as one valid approach.
- The whole transcript, grouped by phase.
- The last canvas of each phase and the one at report time, at most seven. Others are listed as
  `dropped` in `llm_calls.context_meta` and cannot be cited.
- How each phase ended, its checklist, the hints given and the constraints introduced. These are
  context: a hint does not lower a score by itself.

It sees no weights, no other criterion's result and no aggregate score.

**Failures.** There is no repair call and no fallback.

| Code | Retryable | When |
|---|---|---|
| The gateway's own, such as `decision_invalid` | as in `ERROR_TABLE` | No answer, or one that does not match the schema |
| `criterion_output_invalid` | yes | The schema matches, but a criterion ID or a reference is wrong |
| `evidence_integrity_failed` | no | A frozen message changed or is gone |
| `context_budget_exceeded` | no | The evidence does not fit |
| `synthesis_output_invalid` | yes | The synthesis matches its schema, but a criterion ID or a reference is wrong (§5) |
| `internal_error` | yes (as in `ERROR_TABLE`) | Any other exception in the run; only its type is logged (§9) |

Each attempt is an `llm_calls` row with `session_id`, `report_job_id` and `parent_execution_id`. So a
session's usage totals include its report. An answer that fails the report's own checks is a
`succeeded` row: the call worked.

## 9. The workflow

```mermaid
flowchart LR
    P[prepare] -->|one Send per criterion| E[evaluate_criterion]
    P -->|single_pass| S1[evaluate_single_pass]
    E & S1 --> V[validate] --> A[aggregate] --> S[synthesize] --> W[persist]
```

`run_report(graph, deps, thread_id=…)` runs one attempt and returns the report id;
`resume=True` continues from the checkpoint. `job_deps` builds `deps` from a job row.

- **Three calls at once.** All criterion tasks start together and wait for a semaphore inside the node.
  LangGraph's own `max_concurrency` would also delay the checkpoint writes, so a crash could lose
  finished, paid results.
- **A node checks the model's answer before it returns.** What a node returns is stored as finished.
  If `validate` found the bad answer, a resume would not ask again and the job would fail forever. So
  `validate` only checks that every criterion has exactly one result.
- **The state holds no interview text**, only ids, results and scores. A node that needs the evidence
  loads it, and that hashes it again before every call.
- **One failure ends the run.** Finished results stay in the checkpoint. Calls in flight are cancelled,
  run again on resume, and may be billed twice.
- **Errors carry fixed text.** LangGraph stores an error's `repr` in the checkpoint, so anything but
  `LlmError` and `ReportRunError` becomes `internal_error`.

**Saving.** `save_report` writes the report, its criterion results and `status = completed` in one
transaction, and only if the job is `running`; otherwise it raises `invalid_job_state`. If the job
already has its report, that one is kept. `criterion_results.llm_call_id` is the successful call of
that criterion, or null if the call's row could not be recorded.

**Progress.** Each finished or failed criterion updates `report_jobs.progress` and publishes one
`job.progress` event (`JobEvents`, in memory, no replay). A resume starts `done` from the checkpoint
and `failed` from 0. A progress write that fails is only logged. The terminal events `job.completed`
and `job.failed` are published by the job runner (section 10).

## 10. Running jobs

```mermaid
stateDiagram-v2
    [*] --> pending: request
    pending --> running: the job's task starts
    running --> completed: save_report
    running --> failed: an error
    pending --> interrupted: startup sweep
    running --> interrupted: startup sweep or shutdown
    failed --> running: resume (retryable or fixable code)
    interrupted --> running: resume
```

`pending → interrupted` is the startup sweep's: a job whose process died before its task started
(approved for REA-64, 2026-12-11).

**A job is an `asyncio` task of the app process** (`ReportRunner`, in `app.state.report_runner`). The
request or resume route starts it once its transaction has committed and returns 202. The task is not
tied to the request: closing the client, or an SSE stream, does not stop it. One process only.

**Each attempt** gets a new gateway from `app.state.gateway_factory` for the session's provider and
frozen models, the report recorder, and a new `parent_execution_id`. Its log lines carry
`report_job_id` (bound inside the task): `report_job_started`, `report_job_resumed`,
`report_job_completed`, `report_job_failed`, `report_job_interrupted`, and after a completion
`report_checkpoint_deleted` or `report_checkpoint_delete_failed` (§11). Debug traces are not written
for report calls yet.

**Failure.** `running → failed` with the error's code and a fixed message by code (never exception or
provider text), and a `job.failed` event.

**Resume** (`POST /api/report-jobs/{id}/resume`, body `{}`, 202):

| Check, in order | Refusal |
|---|---|
| The app is shutting down | 503 `shutting_down` |
| The job exists | 404 `report_job_not_found` |
| It is `failed` or `interrupted` | 409 `invalid_job_state` |
| A `failed` job's code is resumable (below) | 409 `job_not_retryable` |
| The provider key is in memory (skipped in fake mode) | 422 `provider_key_missing` |
| Compare-and-set `failed | interrupted → running`, `attempt + 1` | 409 `invalid_job_state` |

A code is resumable if `ERROR_TABLE` marks it retryable, or its user action is `configure_key` or
`check_provider_account` (the user can fix those, A22), or it is a report code marked retryable
(`criterion_output_invalid`, `synthesis_output_invalid`). Anything else, including an unknown code,
is not. Of two resumes at once, exactly one gets 202.

With a checkpoint for the job's thread, LangGraph continues from it: finished criteria are not asked
again. Without one (the job was `pending` when its process died), the run starts again from the frozen
evidence. If the prompt versions changed since the request, the resume continues with the current
prompts and logs `report_prompt_versions_changed`; each `llm_calls` row records the version it used.

**Billing.** After any resume the job view has `repeat_billing_possible: true`. Calls in flight at a
failure or a shutdown run again, and a crash can lose finished results that were not yet checkpointed:
checkpoints do not give exactly-once billing.

**Startup** (lifespan, before any job can start): `pending | running → interrupted`. Best effort, with
the 2 s budget of the turn sweep: if it fails, `report_startup_sweep_failed` is logged, the app starts,
and such a job stays `running` and cannot be resumed until a later startup sweeps it. Nothing resumes
on its own. Once the checkpointer is open, the checkpoint sweep runs (§11).

**Shutdown:** new requests and resumes get 503 `shutting_down`; the tasks are cancelled, given 10 s, and
their jobs marked `interrupted` under `asyncio.shield`. A job that did not get its task is left for the
next startup sweep. Compose gives the app 20 s to stop (`stop_grace_period`).

## 11. The checkpointer

`AsyncPostgresSaver` on its own psycopg pool (`min_size=1`, `max_size=4`, `autocommit=True`,
`prepare_threshold=0`, `row_factory=dict_row`), opened in the lifespan without waiting for the
database and closed after the jobs stop. The DSN is `APP_DATABASE_URL` without `+asyncpg`; it is never
logged. `LANGGRAPH_STRICT_MSGPACK=true` (set with the offline environment) restores only the types the
state names.

**Connections per app process:** SQLAlchemy 5 + 5 overflow, plus 4 for the checkpointer: at most 14.

**Tables.** `checkpoint_migrations`, `checkpoints`, `checkpoint_blobs`, `checkpoint_writes` are created
by `python -m app.reports.setup_checkpointer` (idempotent), which the Compose `migrate` service runs
after `alembic upgrade head`; the integration tests' database fixture does the same. The app never
calls `setup()`, and Alembic never touches these tables. They hold recovery state only; the report
never depends on them.

**Retention (REA-146).** The rows hold criterion results and synthesis text written about the
candidate, never keys, the DSN or the transcript (the state holds ids only, §9). A thread is kept only
while a resume can use it:

| Job | Its thread `report:{job_id}` |
|---|---|
| `completed` | Deleted by the job's task once the run has ended, after `job.completed` is published. The report reads only the report tables. |
| `failed`, resumable code (§10) | Kept: the resume continues from it. |
| `failed`, not resumable (`job_not_retryable`) | Deleted by the next startup's checkpoint sweep. |
| `interrupted`, `pending`, `running` | Kept. |

- **When.** The delete runs after the graph's stream has ended, not inside `persist`: with
  `durability="sync"` LangGraph writes one more checkpoint after `persist`, which would bring the rows
  back. It uses the saver's `adelete_thread`, three `DELETE`s on an autocommit connection, so not
  one transaction.
- **A failed delete** is logged as `report_checkpoint_delete_failed` with the error's type only (its
  text could quote the DSN). The job stays `completed`.
- **Checkpoint sweep.** At startup, after the checkpointer opens, `threads_to_delete` finds the threads
  of `completed` jobs and of failed jobs that cannot be resumed that still have rows in any of the three
  tables, and deletes each. It cleans up after a failed delete, a shutdown that cancelled the delete,
  a crash between the report's commit and the delete, and rows left before REA-146. Best effort, with
  the 2 s startup budget: `report_checkpoint_sweep_failed` (type only) or `report_checkpoint_sweep_done`
  (`deleted_threads`); what is left waits for the next startup.
- **No session delete in V1**, so the threads of resumable `failed` and `interrupted` jobs stay until
  the job completes. The tables still have no foreign key to `report_jobs`.

**Windows host:** psycopg's async mode refuses the default `ProactorEventLoop`. Run uvicorn with
`--loop asyncio:SelectorEventLoop`; the integration tests and `setup_checkpointer` select it
themselves. Docker and CI run on Linux. Not verified on Windows in REA-64.

## 12. Reading a report and following a job (REA-73)

**Progress stream.** `GET /api/report-jobs/{id}/events` is SSE (FastAPI's `EventSourceResponse`, a
`: ping` every 15 s). Each event's envelope is `{type, seq, job_id, data}`; SSE `event` is the type and
`id` the seq, which starts at 1 per stream. The order, enforced by `JobEventSequencer`:

```
job.status -> job.progress* -> (job.completed {report_id} | job.failed {code, message, retryable})?
```

* The stream subscribes to the job's in-process events **before** it reads the `job.status` snapshot
  (status, progress, attempt, error, `repeat_billing_possible`). A job that ends in between is not
  missed, and the sequencer lets exactly one terminal event through.
* A `completed` or `failed` snapshot is followed by its terminal event; the stream then ends.
* An `interrupted` snapshot ends the stream at once, with no terminal event: only the user resumes,
  and the resumed attempt gets a new stream.
* While it waits, the stream reads the job again every 5 s (`RECHECK_SECONDS`). The runner publishes
  no event when it cannot store a failure, finds the job no longer pending, or shuts down; the stream
  then ends with what the database says instead of waiting for ever.
* An unknown job (404) or one whose stored data is broken (500, e.g. completed without its report) is
  refused as JSON before the stream starts: once it runs, the 200 is sent.
* No replay: a reconnecting client gets a fresh snapshot. A GET needs no CSRF header.
* Closing the stream only unsubscribes; the job runs in its own task.

`retryable` (also in the job view's `error`) says whether Resume can help: `failure_resumable()`.

**Shutdown.** Uvicorn waits for open streams before the lifespan shutdown, and a job's stream stays
open while it runs. The app runs uvicorn with `--timeout-graceful-shutdown 5`: open streams are
cancelled after 5 s, then the runner's 10 s grace follows, inside Compose's 20 s stop grace period.

**The report read** resolves every evidence alias of the criteria and the synthesis through the job's
frozen snapshot, and reads the rows within the session:

* message: `{kind, alias, message_id, role, content}`, the content from `messages`;
* canvas revision: `{kind, alias, revision_id, revision_no, node_ids, edge_ids}`.

A quotation is therefore always a stored message. Rationales and synthesis texts are model output and
are never shown as quotations. The report also carries each criterion's `title`, `versions` (rubric,
prompts, workflow, provider, Quality model, app), the job's `usage_totals`, and
`coverage.checklist_labels`. Each `coverage.phase_transitions[]` item also has `active_ms`, the
phase's active time (REA-144, which replaces A4's "no per-phase timing"). It is read from
`phase_transitions` at read time, not from the frozen evidence: a report exists only for a completed
session, whose transition rows no longer change. `null` (a row from before `0010_phase_active_time`)
is shown as "unknown". Timing is shown beside coverage and never enters a score or a prompt.

**History** is read from SQL only. No report or history data enters any prompt (D15); a test renders
the prompts of a later turn and a later report after a report exists and finds none of it.

**Fake mode.** Report calls run in parallel, so the fake adapter answers them by request, not in
order: a criterion call by the id in its prompt's `## Criterion` heading, a synthesis call by task.
A fixture may script them under `reports:` (the browser E2E does); otherwise a criterion gets
`insufficient_evidence` and the synthesis empty lists, so the app can produce a report keyless.

## 13. The report UI

No router: `#/session/<id>/report` is the report view, next to `#/session/<id>`.

* The completed view asks for the session's job (`GET …/report-job`). With one it offers
  **Open report**; without, **Request report**, which POSTs only on a click. Finishing never does.
* The report view reads the report; without one, the job, then follows its stream. A reload never
  POSTs. A broken stream of a live job, or one that could not connect, is opened again after 2 s.
* **Resume** appears for `interrupted` and for a `failed` job whose error is `retryable`, with the
  notice that resuming can repeat provider calls and their cost. It is a click only, never on load.
* Scores show 1 decimal, rounded half-up; `null` is "Not enough evidence". `not_addressed` reads
  "Not addressed (counts as 0)", `insufficient_evidence` "Not enough evidence to judge".
* Quotations are plain text in `blockquote.evidence-quote`. Rationales and synthesis go through
  `SafeMarkdown` with `plainQuotes`, so a model's `> quote` renders as plain text.
* Canvas evidence opens the frozen revision in `CanvasRevisionViewer`, built on `CanvasEditor` with
  `readOnly`; it never writes.
* The setup screen lists the chosen scenario's past reports.
