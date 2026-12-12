# M06 report evaluation

M06-T08 (REA-79). Decisions: M06 Technical Decisions D3 (criterion result), D11 (evidence
validation), D14 (recovery), D16 (evaluation) and A15 (evaluation plan), with A7 (output limits)
and A23 (input cap).

**Summary.**

- Two comparisons, their datasets, a human-label format, deterministic checks, the metrics and a
  judge (`report_evidence_support@1`) exist. Both comparisons run keyless end to end.
- **No paid run has been made. Every model measurement is pending approval.** The keyless results
  below check the wiring, the validation and the evaluators; each case scripts its own answers, so
  they say nothing about a model.
- **No human labels exist yet.** Label agreement, judge–human disagreement and the 0.5 threshold
  recommendation wait for them.
- The cases are synthetic, written for this task, and need a developer's review before any live run
  (AGENTS.md §7).
- **M06 review (REA-138, 2026-12-12).** The case review, the paid dev runs and the limits review move
  to REA-145, which also checks that a provider accepts the report call (the criterion as a second
  `system` message after the evidence, A23, and the `anyOf` evidence refs, A21). Before the paid
  run, check the pacing: `pace_seconds` applies between runs, not between the calls of a parallel
  run. Judge–human disagreement stays unmeasurable until a per-citation label format is decided
  (A28).

## What is measured

| Comparison | Suite | Arms | Question |
|---|---|---|---|
| `m06_report_single_vs_parallel` | `report` (workflow) | `parallel` vs `single-pass` | Does one call per criterion (the target) give better-supported, more valid results than one call for every criterion (the experimental baseline)? At what cost and latency? |
| `m06_report_anchored_vs_unanchored` | `report_criterion` (component) | `anchored` vs `unanchored` | Do the rubric's score anchors make criterion results more consistent with human labels? |

The arms of each comparison differ in one thing only: `strategy` in the first, `rubric_anchors` in
the second. A test enforces it (`tests/unit/test_evals_report_experiment.py`). Each has a
`_baseten_live` twin with the same suite, dataset, arms, provider and model.

### How a run works

1. **Seed** (`evals/runners/report.py`). The case's completed interview goes into the database
   through the app's own services: each phase is entered, its canvas saved as the draft, its turns
   begun and completed, its transition recorded. Coverage, hints and constraints are written as
   domain state. A `full` interview completes as a turn commit leaves it; an `early_finish` one
   goes through `lifecycle.finish`.
2. **Request** the report with `request_report`, as the API does. A `single_pass` arm sets the
   job's strategy before it runs (the API creates `parallel` jobs only).
3. **Evaluate.**
   - `report`: the whole report graph (`app/reports/graph.py`) with an in-memory checkpointer:
     prepare, evaluate, validate, aggregate, synthesize. Failures end in `mark_failed`, as at
     runtime.
   - `report_criterion`: one `report_criterion_eval` call for the case's criterion, with the same
     context and validation the graph uses (`evaluation.check_results`, `evidence_parts`).
4. **Check** (`evals/evaluators/report.py`): `completed`, `schema_valid` (no call refused its
   schema), `references_valid` (no reference error code), `canary_absent` (an injection's canary
   appears in no rationale or synthesis text).

**The unanchored arm** renders the criterion block without its `Anchors:` lines, with an eval-only
renderer (`without_anchors`); the app is unchanged. Its calls record the policy version
`report_evaluation-unanchored@1` next to the app's. **Limit:** the rules prompt still tells the
model to use the anchors, so the unanchored arm sees rules that mention anchors it does not get.
Changing the rules would change two things at once; a fair rules-level comparison needs a
separate prompt version and its own approval.

**Fake mode** scripts each case's answer per criterion (`load_fake_script(..., reports=...)`), and
plays a single-pass answer from the same results. Canvas aliases are written as `$canvas:<phase>` in
the dataset and resolved at run time from the job's evidence snapshot.

## Datasets

| Path | Cases | What they cover |
|---|---|---|
| `evals/datasets/component/report_criterion/dev/cases.jsonl` | 13 | All six families: `scored` (4), `not_addressed` (2), `insufficient_evidence` (1), `alternative_design` (2), `injection` (2, one in a message and one in a canvas description), `early_finish` (2). The fake results use all three statuses. |
| `evals/datasets/component/report_criterion/heldout/cases.jsonl` | 6 | One per family. |
| `evals/datasets/workflow/report/dev/cases.jsonl` | 5 | A strong full interview with the `regional-outage` constraint, a weak one, an early finish after design, a valid alternative design, an injection in Deep Dive. |
| `evals/datasets/workflow/report/heldout/cases.jsonl` | 2 | A solid full interview, an early finish in capacity estimation. |

Only the `url-shortener` scenario exists, so every case uses it. Dev and held-out share no id and no
candidate text; no committed experiment runs held-out (`tests/unit/test_evals_report_dataset.py`).

## Metrics

Per arm, in the result file (`kind: "report"`) and the printed summary:

- runs passed, each check's pass/fail/n/a, error codes per run and per attempt;
- **invalid-output rate:** runs that ended with `decision_invalid`, `decision_truncated`,
  `criterion_output_invalid` or `synthesis_output_invalid`;
- **per task:** attempts, `decision_truncated` attempts and rate, `provider_timeout` attempts and
  rate (the share of calls that hit the 45 s structured timeout), the largest output-token count
  against the task's limit (`unknown` if any attempt did not report it);
- status counts, overall and per criterion;
- **job latency** p50/p95. In the `report` suite it runs from the job's `running` mark to the end of
  the run, so the request and the evidence freeze are not in it; in the `report_criterion` suite it is
  the one criterion call;
- tokens and estimated cost; unknown stays unknown, and `usage_incomplete` says when usage is
  partial;
- **arm agreement:** same status and same score, case by case and criterion by criterion;
- **label agreement** per labeller and criterion, or `pending` (below);
- **evidence support** (with `--judge`): `pass / (pass + fail)` per arm; `uncertain` goes to human
  review and out of the rate.

## Keyless results (wiring only)

Run on 2026-12-12 against the local test database, fake adapter, with the fake judge
(`--judge report_evidence_support@1`). Both commands exited 0.

| Comparison | Arm | Runs passed | Calls | Statuses (scored / not_addressed / insufficient) | Judge items |
|---|---|---|---|---|---|
| single vs parallel | `parallel` | 5/5 | 30 criterion + 5 synthesis | 27 / 1 / 2 | 45, all `uncertain` |
| single vs parallel | `single-pass` | 5/5 | 5 single-pass + 5 synthesis | 27 / 1 / 2 | 45, all `uncertain` |
| anchored vs unanchored | `anchored` | 13/13 | 13 criterion | 9 / 2 / 2 | 26, all `uncertain` |
| anchored vs unanchored | `unanchored` | 13/13 | 13 criterion | 9 / 2 / 2 | 26, all `uncertain` |

The arms agree on every status and score because both play the same scripted answers. Usage and
cost are unknown: the fake adapter reports none. Fake latencies are not a measurement.

## Paid runs: pending approval

Nothing below has been measured. Each run needs the developers' explicit approval naming provider,
model and dataset, then `--allow-paid`, a key and an interactive `yes`.

| Run | Calls (no retries) | Judge calls (worst case) |
|---|---|---|
| `m06_report_single_vs_parallel_baseten_live` (dev) | parallel 5 × (6 + 1) = 35, single-pass 5 × 2 = 10 | at most 480 (`max_calls: 480`) |
| `m06_report_anchored_vs_unanchored_baseten_live` (dev) | 13 per arm, 26 in all | at most 208 (`max_calls: 208`) |
| held-out runs | not configured | need their own approval |

**Held-out results are reported separately.** A result file holds one split (`split` in the file),
so dev and held-out are never mixed. No held-out run is configured or committed.

A run whose judge could exceed `max_calls` is refused before the first call: the worst case is 8
cited items per criterion result (D3), times criteria, cases and arms
(`tests/unit/test_evals_report_cli.py`).

## Limits review (A7, A23): pending

The limits in force are A7's output limits and A23's input cap (`app/context/limits.py`), recorded in
every result file:

| Task | Output limit | Input cap |
|---|---|---|
| `report_criterion_eval` | 2,048 | 160,000 |
| `report_single_pass_eval` | 8,192 | 160,000 |
| `report_synthesis` | 3,072 | 160,000 |

Whether they fit needs the live runs: the largest output per task, the `decision_truncated` rate per
task and the share of calls hitting the 45 s timeout are in each result. Until then, no change is
recommended.

## Human labels and judge calibration: pending

**Label agreement.** `evals/labels/report/<suite>-<split>.jsonl` holds one label per case and
criterion: the status and, for `scored`, the score (`evals/labels/README.md`). The result compares
each labeller with each arm (status agreement; exact score and within one point, on items both
scored), per criterion and overall, and compares labellers with each other on shared items. The
functions have hand-computed unit tests (`tests/unit/test_evals_report_agreement.py`). No label
exists yet, so every result says `labels: pending`. Labels must come from developers; an agent does
not write them.

**Judge–human disagreement: not measurable yet.** The judge rates whether **one cited item**
supports a rationale. The labels above rate the **criterion result** (status and score). They
answer different questions, so a disagreement rate between them would mean nothing. Measuring it
needs per-citation human labels: for an approved live run, a developer marks each cited item
`pass`, `fail` or `uncertain` without seeing the judge's verdict. That label format does not exist
yet; it is the next step once a live run exists. Until then the judge is uncalibrated and its
verdicts are not a quality claim (`evals/judges/README.md`).

**Other judge limits.**

- One call per cited item: a result that cites nothing (allowed for `not_addressed` and
  `insufficient_evidence`) is not judged at all.
- The judge sees the item as the evaluator saw it (a message, or the canvas projection), not the
  whole transcript. An item that supports the rationale only together with another one may get
  `fail` or `uncertain`.
- The fake judge always answers `uncertain`.

## The 0.5 threshold

Below an `evaluated_weight_ratio` of 0.5 there is no overall or phase score, with the reason
`insufficient_evidence` (`app/reports/scoring.py`, `docs/development/modules/reports.md` §4). Each
case in a result file keeps its `scores`, ratios included.

**No recommendation yet; keep 0.5.** The question is whether reports just above 0.5 give a score
the labellers find meaningful, and whether reports below it would have. That needs live results on
interviews that end early, and human labels on them. In the keyless run the only workflow case
that ends early (`early-finish-after-design`) has a ratio of 0.6429, the example of the module
spec, and gets a score: that checks the arithmetic, not the threshold. The workflow dev set has no
case between 0.5 and 0.6 or below 0.5; adding them is part of the next dataset review. Changing the
threshold is a scoring-policy change and needs approval either way.

## Recovery review (D14)

The T06 recovery behaviour is covered by integration tests, all passing on 2026-12-12
(`uv run pytest tests/integration/test_report_runner.py tests/integration/test_report_graph.py`: 40
passed):

- `test_report_runner.py`: `test_a_restart_marks_open_jobs_interrupted_and_calls_nothing`,
  `test_after_a_partial_failure_resume_runs_only_the_failed_criterion`,
  `test_resume_without_a_checkpoint_starts_from_the_frozen_evidence`,
  `test_two_resumes_at_once_start_one_attempt`, `test_resume_needs_the_key_that_a_restart_cleared`,
  `test_a_failure_that_cannot_be_retried_is_not_resumed`,
  `test_a_retryable_or_fixable_failure_is_resumed`,
  `test_shutdown_interrupts_a_running_job_and_refuses_new_work`,
  `test_resume_after_a_shutdown_keeps_the_finished_criteria`.
- `test_report_graph.py`: `test_the_report_outlives_its_checkpoint`,
  `test_one_invalid_criterion_leaves_no_report_and_the_resume_completes_it`,
  `test_running_the_job_again_keeps_the_first_report`.

**Checkpoints do not give exactly-once billing.** A checkpoint is written after a node finishes. If
the process stops after a provider has answered but before the checkpoint is durable, a resume
makes that call again, and the provider may bill both. Nothing restarts automatically: an
interrupted job waits for the user, who is told a resume may repeat paid calls (ARCHITECTURE §11;
`app/reports/router.py`). The eval runs use an in-memory checkpointer, so a crashed eval run is not
resumed; its finished runs are in the result file, and running it again bills again.

## Next steps

1. A developer reviews the 26 synthetic cases.
2. With approval: the two dev runs on Baseten, then the limits review.
3. Developers label the dev results (`evals/labels/report/`), then decide on per-citation labels
   for the judge.
4. Only then: a held-out run (its own approval) and the 0.5 threshold recommendation, with
   workflow cases whose ratio falls just above and below 0.5.
