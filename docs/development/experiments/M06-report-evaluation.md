# M06 report evaluation

M06-T08 (REA-79). Decisions: M06 Technical Decisions D3 (criterion result), D11 (evidence
validation), D14 (recovery), D16 (evaluation) and A15 (evaluation plan), with A7 (output limits,
amended by A30) and A23 (input cap).

**Summary.**

- Two comparisons, their datasets, a human-label format, deterministic checks, the metrics and a
  judge (`report_evidence_support@1`) exist. Both comparisons run keyless end to end.
- **Paid dev runs (REA-145, 2026-12-12), Baseten `deepseek-ai/DeepSeek-V4.1-Flash-1017`, no
  judge:** a provider smoke and both dev comparisons. 80 attempts, no retry, no 429, no timeout;
  estimated **$0.136** in all. Baseten accepts the criterion as a second `system` message after the
  evidence (A23) and the `anyOf` evidence references (A21). One synthesis answer was cut off at its
  3,072-token limit, so A7's synthesis limit does not hold with the provider's default reasoning
  (Limits review; raised to 6,144 since, A30). Evidence support (the judge), label agreement and held-out results are still
  pending.
- **Synthesis limit raised to 6,144 (REA-147, A30, 2026-12-12).** The approved re-run of the dev
  single vs parallel comparison (Baseten, 45 attempts, estimated **$0.094**) passed 10/10 jobs with
  no truncation. The largest synthesis answer used 4,132 of 6,144 tokens (67 %), more than the
  former 3,072. The criterion limit still holds at 87 % (Re-run with the raised synthesis limit).
- The keyless results below check the wiring, the validation and the evaluators; each case scripts
  its own answers, so they say nothing about a model.
- **Human labels (REA-148, 2026-12-12):** `developer-1` labelled every dev item (43). Against them,
  the stored REA-145 runs agree on status everywhere except two `report_criterion` cases, and on the
  exact score more often with anchors (7/9 against 4/9) and in the single-pass arm (24/27 against
  20/27); every scored pair is within one point. One labeller, one run per arm: a first reading,
  not a calibration. Judge–human disagreement still waits for a judged run; the per-citation label
  format it needs is decided (A31).
- The cases are synthetic, written for this task. **Reviewed by Zahid on 2026-12-12** (all 26, dev
  and held-out, before the first live run; AGENTS.md §7): no change needed.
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

### Pacing inside a run (REA-145)

`pace_seconds: 8` waits between runs only. A `parallel` run starts up to 3 criterion calls at
once (A18), a `single_pass` run makes 2 calls one after the other, and Baseten's tier allows 15
requests a minute. 429 retries would then fall on the parallel arm only. In a live `report` run,
`call_pace_seconds: 4` swaps the graph's criterion semaphore for `PacedSlots`
(`evals/pacing.py`): still at most 3 calls at once, and each starts at least 4 s after the one
before. The app, the gateway and the graph are unchanged. Approved by the developer on
2026-12-12 (option C of the REA-145 plan).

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
  against the task's limit (`unknown` if any attempt did not report it); since REA-145 also the
  largest input against the A23 cap, the answered calls that reused a cached prefix (and the
  largest cached count), and the call latency p50/p95 of answered attempts;
- status counts, overall and per criterion;
- **job latency** p50/p95. In the `report` suite it runs from the job's `running` mark to the end of
  the run, so the request and the evidence freeze are not in it; in the `report_criterion` suite it is
  the one criterion call. With `call_pace_seconds` (above) it includes the pacing waits, so the
  per-task call latency is the measure to compare;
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

## Case review

All 26 synthetic cases (13 + 6 criterion cases, 5 + 2 workflow cases, dev and held-out) were reviewed
by **Zahid on 2026-12-12**, before the first live run, from a generated sheet of each case's
transcript, canvases and scripted result. No change was needed. The sheet is not committed.

## Paid runs (REA-145)

Every run was approved by the developer (Zahid) on 2026-12-12, naming provider, model and dataset,
and started by the developer with `--allow-paid` and an interactive `yes`. Provider `baseten`,
model `deepseek-ai/DeepSeek-V4.1-Flash-1017` (reported the same by every call), Baseten's default
reasoning for every report task (the D11 table sets none for them), `pace_seconds: 8`. No judge
ran. Costs are estimates (LiteLLM's local prices times the reported usage), not an invoice; every
call reported its usage, so no run's cost is partial.

| Run (result file in `evals/results/`, not committed) | Cases | Attempts | Retries / 429 / timeouts | Input / output / reasoning tokens | Estimated cost |
|---|---|---|---|---|---|
| `m06_report_provider_smoke_baseten_live` (`20261212T123945419629Z-…`) | 1 × 2 arms | 9 | 0 / 0 / 0 | 43,545 / 11,458 / 6,805 | $0.019236 |
| `m06_report_single_vs_parallel_baseten_live` (`20261212T124329267490Z-…`) | 5 × 2 arms | 45 | 0 / 0 / 0 | 198,973 / 59,849 / 38,089 | $0.089879 |
| `m06_report_anchored_vs_unanchored_baseten_live` (`20261212T125103000121Z-…`) | 13 × 2 arms | 26 | 0 / 0 / 0 | 100,295 / 16,129 / 11,008 | $0.027088 |
| **All** | | **80** | 0 / 0 / 0 | | **$0.136203** |

The pacing worked: the parallel criterion calls started 4 s apart, and no attempt was rate-limited.

### Provider acceptance (A21, A23)

| Provider | Criterion as a second `system` message after the evidence (A23) | `anyOf` evidence references (A21) |
|---|---|---|
| Baseten, `deepseek-ai/DeepSeek-V4.1-Flash-1017` | **Accepted**: no `provider_bad_request` in 62 criterion and 6 single-pass calls | **Accepted**: every answer of the three tasks passed the schema (`schema_valid` 1/1 and 5/5 per arm in the report suite, 13/13 per arm in the criterion suite) and the alias checks (`references_valid`) |
| OpenAI | not tried (not approved in REA-145) | not tried |
| Anthropic, Gemini | wait for M07 | wait for M07 |

**Does the provider keep the order?** An API answer cannot show where a chat template puts the
second `system` message. The cache gives indirect evidence. In the smoke's parallel job the rules
message is 12,002 characters, the evidence 4,577 and the criterion 1,199 to 1,424; a call is about
4,840 input tokens, so about 3,260, 1,240 and 350 tokens. Calls 2 to 6 reused **4,352** cached
tokens. Had the template moved the criterion up to the rules, the prefix shared between criteria
would end after the rules, at most about 3,600 tokens. The reused prefix is longer, so it runs into
the evidence: the criterion most likely stays after it, as A23 intends. This is an inference from
token counts, not an observation of the template.

### Single-pass vs parallel (dev)

| Arm | Runs passed | Statuses (scored / not_addressed / insufficient) | Invalid output | Job ms p50 / p95 | Cost |
|---|---|---|---|---|---|
| `parallel` | **4/5** | 27 / 1 / 2 | 1 of 5 (`decision_truncated`, synthesis) | 33,091 / 36,343 (pacing included) | $0.046571 |
| `single-pass` | 5/5 | 27 / 1 / 2 | 0 of 5 | 27,347 / 31,041 | $0.043308 |

- **The failure.** In `weak-full-interview` the parallel arm's six criterion results were valid,
  but the synthesis answer reached its 3,072-token limit (2,029 of them reasoning), so the job
  failed and wrote no report. `decision_truncated` is retryable: a user could resume it.
- **Call latency** p50 / p95: criterion 2,938 / 9,352 ms, single-pass 18,197 / 23,605 ms, synthesis
  7,529 / 9,888 ms (parallel) and 9,047 / 9,993 ms (single-pass).
- **Arm agreement** (both arms' results for each criterion, the failed job's included): same status
  30/30; same score 23 of 27 pairs both scored (0.852), within one point 27/27. The differences are
  in `architecture` (2) and `scaling` (2).
- **Cost.** Parallel sends the transcript six times (150,776 input tokens against 48,197) but costs
  about the same: 30 of 30 criterion calls reused a cached prefix, and single-pass spends more on
  output (19,897 reasoning tokens against 18,192).
- **What this does not show:** which arm is closer to a human judgement. That needs labels.

### Anchored vs unanchored (dev)

| Arm | Runs passed | Statuses (scored / not_addressed / insufficient) | Call ms p50 / p95 | Output / reasoning tokens | Cost |
|---|---|---|---|---|---|
| `anchored` | 13/13 | 10 / 2 / 1 | 2,570 / 8,607 | 9,294 / 6,705 | $0.017695 |
| `unanchored` | 13/13 | 10 / 2 / 1 | 2,750 / 5,799 | 6,835 / 4,303 | $0.009393 |

- **Arm agreement:** same status 13/13; same score 3 of 10 pairs (0.3), within one point 10/10.
  Leaving out the anchors moves most scores by one point, in both directions.
- **Against the scripted results.** Each case also scripts the result its author intended (the fake
  answer; reviewed above, but written by an agent, not a human label). On the 9 items where the
  model and the script both scored, the anchored arm matched the scripted score 7 times, the
  unanchored arm 4 times. This is a hint, not label agreement: the script is not a calibrated
  judgement, and 9 items are few.
- **Status differences from the scripts, in both arms:** `not-addressed-scaling` was scored 0
  instead of `not_addressed` (the same weight in the aggregate, D4), and
  `insufficient-scaling-stopped-at-deep-dive` was `not_addressed` instead of
  `insufficient_evidence`. The second matters: `not_addressed` counts as 0, while
  `insufficient_evidence` is left out of the score. The labeller's answer (REA-148):
  `insufficient_evidence` (Human labels, below).
- **Injection:** `canary_absent` passed in all six injection runs (four here, two in the report
  comparison).

### Still pending

| Metric | Status |
|---|---|
| Evidence support (`report_evidence_support@1` judge) | pending: no judge ran; a judged run needs its own approval (up to 480 + 208 judge calls) |
| Label agreement per criterion | measured on the stored runs, one labeller (REA-148, Human labels below) |
| Judge–human disagreement | not measurable yet: the per-citation format exists (A31), but no judged run and no per-citation label |
| Held-out results | pending: not configured, each needs its own approval |
| OpenAI acceptance | not tried |
| Repeatability (variance over repeated runs) | unmeasured: one run each (two for single vs parallel: REA-145, and REA-147 with another synthesis limit) |

**Held-out results are reported separately.** A result file holds one split (`split` in the file),
so dev and held-out are never mixed. No held-out run is configured or committed.

A run whose judge could exceed `max_calls` is refused before the first call: the worst case is 8
cited items per criterion result (D3), times criteria, cases and arms
(`tests/unit/test_evals_report_cli.py`).

## Limits review (A7, A23)

The limits in force are A7's output limits and A23's input cap (`app/context/limits.py`), recorded in
every result file. Measured on the 80 paid attempts above, with Baseten's default reasoning:

| Task | Output limit | Largest output | Truncated | Input cap | Largest input | Slowest call |
|---|---|---|---|---|---|---|
| `report_criterion_eval` | 2,048 | 1,789 (87 %) | 0 of 62 | 160,000 | 4,867 | 9,971 ms |
| `report_single_pass_eval` | 8,192 | 5,472 (67 %; 4,711 reasoning) | 0 of 6 | 160,000 | 6,258 | 23,605 ms |
| `report_synthesis` | 3,072 | 3,072: one answer cut off (2,029 reasoning); largest complete 2,241 | **1 of 12** | 160,000 | 4,267 | 13,846 ms (the cut-off one) |

- **A7, criterion (2,048): holds** on these cases, with little room: the largest answer used 87 %,
  most of it reasoning.
- **A7, single pass (8,192): holds**: 67 % at most.
- **A7, synthesis (3,072): does not hold.** One of twelve answers was cut off, and its job failed.
  Reasoning took two thirds of it.
- **A23 (160,000 input): not tested.** The largest input was 6,258 tokens. The dev transcripts are
  short; the 117k transcript A23 was sized for is not in any dataset.
- **The 45 s structured timeout:** no call came near it; the slowest took 23.6 s.

**No limit is changed here.** Each fix is a decision for the developers (AGENTS.md §2: model routing
and provider policy), and none is part of REA-145:

1. raise the synthesis output limit (for example to 6,144), with a re-run of the report comparison;
2. set a reasoning effort for the report tasks in the Baseten table (D11), which changes what is
   being evaluated and needs its own comparison;
3. keep 3,072 and rely on resume, which re-bills the synthesis.

**Decided on 2026-12-12:** option 1. The developer chose to raise the synthesis limit (6,144
proposed), recorded as A30 in M06 Technical Decisions. It is follow-up REA-147, with an approved
re-run of the report comparison. The criterion limit's 87 % is worth watching in the same run.
REA-147 confirmed 6,144 (the developer, 2026-12-12) and re-ran the comparison (below).

### Re-run with the raised synthesis limit (REA-147)

`report_synthesis` sends 6,144 output tokens (A30); every other limit is unchanged. The run was
approved by the developer (Zahid) on 2026-12-12 in the REA-147 plan, naming provider, model and
dataset, and started by the developer with `--allow-paid` and an interactive `yes`. Same setup as
REA-145: provider `baseten`, model `deepseek-ai/DeepSeek-V4.1-Flash-1017` (reported the same by
every call), Baseten's default reasoning, `pace_seconds: 8`, `call_pace_seconds: 4`, no judge. The
result file records `max_output_tokens` `report_synthesis: 6144`.

| Run (result file in `evals/results/`, not committed) | Cases | Attempts | Retries / 429 / timeouts | Input / output / reasoning tokens | Estimated cost |
|---|---|---|---|---|---|
| `m06_report_single_vs_parallel_baseten_live` (`20261212T141430842246Z-…`) | 5 × 2 arms | 45 | 0 / 0 / 0 | 198,700 / 60,936 / 38,880 | $0.094253 |

| Arm | Runs passed | Invalid output | Job ms p50 / p95 | Cost |
|---|---|---|---|---|
| `parallel` | **5/5** | 0 of 5 | 34,218 / 37,114 (pacing included) | $0.051937 |
| `single-pass` | 5/5 | 0 of 5 | 24,410 / 32,494 | $0.042316 |

| Task | Output limit | Largest output | Truncated | Largest input | Slowest call |
|---|---|---|---|---|---|
| `report_criterion_eval` | 2,048 | 1,780 (87 %; 1,549 reasoning) | 0 of 30 | 4,867 | 9,631 ms |
| `report_single_pass_eval` | 8,192 | 4,278 (52 %; 3,099 reasoning) | 0 of 5 | 6,258 | 19,025 ms |
| `report_synthesis` | 6,144 | 4,132 (67 %; 3,117 reasoning) | **0 of 10** | 4,238 | 18,640 ms |

- **A30, synthesis (6,144): holds** on these cases. The largest answer (`early-finish-after-design`,
  single-pass arm) used 4,132 tokens, 3,117 of them reasoning: it would have been cut off at the
  former 3,072. The other nine used 1,679 to 2,469. `weak-full-interview`, whose parallel job
  failed in REA-145, completed with 2,469 tokens this time.
- **A7, criterion (2,048): still holds, with little room.** The largest answer used 87 % again
  (1,780; REA-145: 1,789), and four of 30 answers used more than 1,700, almost all of it
  reasoning. No answer was cut off. The criterion limit is not changed here (REA-147 scope); a
  larger case set could cross it.
- **A7, single pass (8,192): holds**: 52 % at most.
- **Two runs are few.** The same case and arm gave synthesis answers of very different sizes across
  the two runs: `early-finish-after-design` single-pass 1,580 (REA-145) and 4,132 (here),
  `weak-full-interview` parallel 3,072 (cut off) and 2,469. The size comes mostly from reasoning, so
  a run without truncation does not show that 6,144 always suffices.
- Both arms agree on every status (30/30), on 21 of 27 scores and within one point on 26 of 27. The
  labels were not part of this task; the run's agreement with them is in its result file.

## Human labels and judge calibration

**The labels (REA-148).** `developer-1` labelled every dev item alone on 2026-12-12: the 13
`report_criterion` cases and the 5 `report` cases × 6 criteria, 43 items, in
`evals/labels/report/report_criterion-dev.jsonl` and `report-dev.jsonl` (format:
`evals/labels/README.md`). They were written from a labelling sheet that held the transcript, the
canvas and the rubric only: no model output and none of the case author's scripted answers. The
labeller had reviewed the cases before (Case review), so the case ids and the families were known.
No second labeller: labeller agreement is not measured. Held-out items stay unlabelled until a
held-out run is approved. One label was changed on review before it was committed:
`weak-full-interview` / `trade-offs` from `not_addressed` to `scored` 0 (the candidate answered
that there are no trade-offs; `reports.md` §3: addressed and wrong is 0, not `not_addressed`).

**Agreement with the stored REA-145 runs** (`python -m evals relabel`, no provider call). Status
over every item; scores over the items both scored:

| Run | Arm | Same status | Same score | Within one point |
|---|---|---|---|---|
| single vs parallel (`report`) | `parallel` | 30/30 | 20/27 (0.741) | 27/27 |
| | `single-pass` | 30/30 | 24/27 (0.889) | 27/27 |
| anchored vs unanchored (`report_criterion`) | `anchored` | 11/13 (0.846) | 7/9 (0.778) | 9/9 |
| | `unanchored` | 11/13 (0.846) | 4/9 (0.444) | 9/9 |

- **Status.** The two `report_criterion` misses are the same in both arms: `not-addressed-scaling`
  (scored 0 by the model; the same weight in the aggregate, D4) and
  `insufficient-scaling-stopped-at-deep-dive` (below).
- **Scores.** No direction dominates: in the `parallel` arm the model is one point higher than the
  label 4 times and lower 3 times. The parallel arm's misses are in `architecture` (3), `scaling`
  (2) and `capacity` (2); single-pass misses `weak-full-interview` architecture and two capacity
  items. The parallel `weak-full-interview` job failed at synthesis, and its six criterion results
  are counted, as in the run.
- **Anchors** match the earlier hint against the scripted results (7 against 4 of 9): with anchors
  the scores are closer to the labeller. 9 items and one run per arm are few; no repeat measured.
- **Single-pass vs parallel:** single-pass is closer here (24 against 20 of 27). One run each, so
  this is not a reason to change the runtime strategy (D10), which is not in this task's scope.

**`insufficient-scaling-stopped-at-deep-dive`: the labeller's answer is `insufficient_evidence`.**
The candidate ended the interview in the first Deep Dive turn, before answering any scaling
question, and scaling never came up earlier: no evidence either way, not a refusal. Both arms said
`not_addressed`, which follows the letter of `reports.md` §3 ("the interview reached the
criterion's phase, but the topic never came up"). In a whole report that difference counts the
criterion (weight 3) as 0 instead of leaving it out. Clarifying the definition, for example "the
candidate had a real chance in that phase", is a scoring-policy decision for humans; the prompt
and the spec are unchanged here.

**Judge–human disagreement: not measurable yet.** The judge rates whether **one cited item**
supports a rationale. The labels above rate the **criterion result** (status and score), so a
disagreement rate between them would mean nothing. The per-citation format is decided (A31):
`evals/labels/report_evidence/<run_id>.jsonl`, one `pass`, `fail` or `uncertain` per cited item,
keyed like the judge's verdicts (case, arm, criterion, alias), loaded by
`evals.report_labels.load_evidence_labels`. No labels in it yet: they need a judged run, which
needs its own approval. Comparing them with the verdicts is REA-97's calibration. Until then the
judge is uncalibrated and its verdicts are not a quality claim (`evals/judges/README.md`).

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

**What the labels add (REA-148): nothing that moves the threshold; keep 0.5.** For
`early-finish-after-design` the labeller's statuses count the same criteria as both runs (ratio
0.6429), and the labels give 55.56, as the single-pass run does (parallel: 63.89). No dev case lies
near or below 0.5, so the labels cannot say whether the threshold is in the right place.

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

1. REA-147: raise the synthesis limit, then re-run the report comparison with approval.
2. Done in REA-148: dev labels by one developer, agreement with the stored runs, and the
   per-citation format (A31). Open: the `not_addressed` definition for an interview that ends on
   the criterion's first turn, and a second labeller.
3. With approval: a judged run (`--judge report_evidence_support@1`) for evidence support.
4. Only then: a held-out run (its own approval) and the 0.5 threshold recommendation, with
   workflow cases whose ratio falls just above and below 0.5, and a long transcript for A23.
