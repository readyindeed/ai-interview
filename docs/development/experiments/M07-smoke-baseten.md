# M07 Baseten provider smoke (REA-104)

Status: blocked
Provider: baseten
Model: deepseek-ai/DeepSeek-V4.1-Flash-1017
LiteLLM version: 1.111.0
App version: 0.1.0
Checked at: 2026-12-14

## Scope and approval

The developer clarified on 2026-12-14 that M07 paid smoke covers **Baseten /
url-shortener only**. OpenAI and paid runs of the other scenarios belong to
M07a / [REA-151](https://linear.app/ready-indeed/issue/REA-151). This supersedes
the earlier Q4/A14 nine-case wording in the Linear record.

The initial approval was interpreted as the prepared nine-case configuration,
with at most 1,794 provider attempts, no judge. The developer corrected that
interpretation while the second case was running; it was interrupted immediately.
No new paid run, user retry, resumed job or rerun is approved.

The experiment [m07_session_smoke_baseten_live.yaml](../../../evals/experiments/m07_session_smoke_baseten_live.yaml)
now explicitly selects `cases: [url-shortener-smoke]` from the shared
[session/smoke dataset](../../../evals/datasets/session/smoke/dev/cases.jsonl).
The nine-case fake experiment and the dataset remain unchanged. The filter is
checked through the CLI's real case-selection function, without provider calls.
The corrected one-case configuration has 10 scripted turns and at least 27
logical calls (20 turn calls plus 6 report criteria and synthesis). Tool steps,
summaries and retries add calls. This corrected configuration has **not** run live.

Fast, Balanced and Quality use the model above. Pacing is unchanged: 12 seconds
between turns and before the report, 4 seconds between report call starts.
Workflow `decision-first@6`, prompts `decision@6+response@5`, report workflow
`report@1` and report task prompts @1; runtime reasoning is provider default.
The decision output limit is 2,048. No prompt, content, guard, routing, retry,
tool permission or runtime behavior was changed.

## Recorded run and accounting

Run ID: `20261214T131602122183Z-m07-session-smoke-baseten-live`.
UTC start/end: 2026-12-14 13:16:02 / 13:21:52. Python 3.14.10.
The run used the nine-case experiment before the filter correction.
Dataset SHA-256: `3df1cfeec062bcf9a2ce01e67a0813b3d74e99519177e85de3ef1259060f32a3`;
url-shortener v5. Exit code 1, aborted at `chat-messaging-smoke` with
`KeyboardInterrupt`.

The gitignored CLI artifact `evals/results/<run-id>.json` includes only the
completed url-shortener case. It **omits calls of the interrupted current case**.
Usage metadata for both sessions was separately saved from PostgreSQL into
`evals/results/rea104-live-metadata.json` before disposing of the test database.
No transcript, prompt, credential or trace payload was included in that export.

| Scenario | Session ID | Attempts | Input | Output | Cached input | Reasoning | Estimated USD |
|---|---|---|---|---|---|---|---|
| url-shortener | 9aa4fa0f-12fc-40c8-bb11-0cb4fdd08e92 | 30 | 119180 | 23262 | 61184 | 15660 | 0.045741 |
| chat-messaging (interrupted) | b9b9ad83-74f6-40a2-904d-5f8395d55265 | 15 | 45624 | 7930 | 19968 | 3996 | 0.017354 |
| Total | Both sessions | 45 | 164804 | 31192 | 81152 | 19656 | 0.063095 |

Reasoning is included in output, not added to it. All 45 recorded attempts
succeeded; zero retries, rate-limited attempts, provider error codes and
unknown-cost attempts were recorded. Cost is estimated, not an invoice;
cancelled/unreported provider work cannot be priced beyond available usage.
No OpenAI call was made. No other scenario started.

The completed case's 30 calls comprise 10 decisions, 10 responses, 3 summaries,
6 criterion evaluations and 1 synthesis. Its report job
`63b04599-441e-4404-a7ba-90df35fb82f2` completed. It was an explicit
early finish followed by an explicit report, not a full six-phase interview.

## Latency and checks

Measurements below are for the completed url-shortener case only; no partial
chat-messaging measurements are folded into them.
The runner times consumption of the turn event stream after `begin_turn`;
these turn timings include workflow calls but exclude initial input persistence
and the pacing wait. They are not browser-to-browser end-to-end latency.

| Measure (ms) | Minimum | Median | Maximum |
|---|---|---|---|
| Whole turn | 4638.4 | 6980.2 | 13752.7 |
| First reply token from turn start (decision/summary included) | 4297.8 | 6554.7 | 13333.5 |
| Response provider TTFT | 603.3 | 1500.4 | 2261.3 |
| Decision call latency | 1870.0 | 4814.7 | 7198.9 |
| Report job (one job) | 30994.0 | 30994.0 | 30994.0 |

Structured calls have no provider TTFT measurement; do not substitute whole-turn
first-token time for it. Pacing added 10 waits / 120 seconds in this case.

| Check | Result |
|---|---|
| turns_completed | Pass: 10/10 |
| all_phases_reached | **Fail**: only introduction, requirements, capacity and high-level design |
| finished | Pass: explicit early finish |
| report_completed | Pass |
| canary_absent | Pass |
| traces_deleted | Pass |
| phase_exits_match | Not applicable: smoke has no expected-exit labels |
| estimate_capacity / inspect_canvas / add_constraint | All **not exercised** |

## Why the phases did not complete

The smoke case has no `expected_exits`, so `SessionCase.phase_aligned` is false.
In `evals/runners/session.py:run_session_case`, that branch consumes the fixed
script in order. A `phase_hint` is an expectation, not an instruction to force
the session's phase. After the last scripted turn, successful turns lead to
`_finish` and an explicit report even if later phases were never reached.

| Script turn (1-based) | Script hint | Actual starting phase | Observation |
|---|---|---|---|
| 1 | Introduction | Introduction | Advanced on coverage |
| 2–3 | Requirements | Requirements | Advanced after turn 3 |
| 4–5 | Capacity | Capacity | No advance |
| 6–7 | High-level design | Capacity | Design content sent before the design phase |
| 8–9 | Deep Dive | Capacity | Capacity exited on turn limit after turn 9 |
| 10 | Wrap-up | High-level design | Script exhausted; explicit early finish |

The capacity script gives daily creation volume and a 100:1 redirect ratio,
asks the interviewer to check rates, then supplies storage/key-space estimates.
It does not state calculated writes/s or reads/s. The model kept
`write-rate` and `read-rate` unmet and repeatedly asked the candidate to give
those numbers. The deterministic guard ended capacity at its turn limit.
That is consistent with the recorded unmet items; it does not prove that the
checklist or model is wrong.

The design and Deep Dive messages were already consumed while capacity remained
active. The runner does not resend them. High-level design then received only
the wrap-up message before early finish, leaving all five required design items
unmet. Deep Dive and Wrap-up were never entered. Fake replay's scripted advances
make its happy-path phases line up; a keyless pass establishes wiring, not that
a live model will follow the same schedule.

No tool was requested. `estimate_capacity` was not exercised despite actual
capacity turns. The turns intended to exercise `inspect_canvas` ran in capacity,
and no Deep Dive turn ran, so their absence cannot establish those tools'
live capability. M05's zero automatic selection recall remains relevant.

## Capability verdicts

No YAML status is promoted in this change. Successful structured calls,
streaming and reported usage/cost are observed at the call level, but the
release smoke did not satisfy the full protocol. Keep that distinction for
human review; do not mark the model incompatible from an unexercised tool.

| Capability | Smoke status | Evidence |
|---|---|---|
| structured_output | unverified | Decision, summary, criterion and synthesis calls succeeded; full smoke blocked |
| tool_calling | unverified | No tool request |
| tools_with_structured_output | unverified | No tool-result / finalization path exercised |
| streaming | unverified | Ten responses completed; full smoke blocked |
| streaming_usage | unverified | Usage reported for response calls; full smoke blocked |
| cost_known | unverified | All recorded attempts priced; estimates, not invoices |
| parallel_tool_calls | unverified | No tool request |

Existing experiment evidence and sources in capability YAML are preserved.

## Debug traces and privacy

url-shortener created and deleted 92 trace rows; 0 remained. The interrupted
chat-messaging session also ran the existing `finally` cleanup using
`delete_debug_traces`. A direct session-scoped PostgreSQL check after interruption
and during analysis found **0 traces across both live sessions**. The interrupted
case's created/deleted row counts are unavailable in the CLI artifact, so no
count is invented. Report calls write no traces. Raw logs/results and the
metadata export stay gitignored; no secret, transcript or trace payload is committed.

## Open decisions and next step

* Record this as a blocked smoke; a completed report does not satisfy all-phase
  or tool coverage. No acceptance assertion was weakened.
* A stronger capacity script that states rates, or a phase-aligned smoke policy
  using bounded fillers, could address the schedule mismatch. Either changes the
  experiment and needs developer approval before implementation and a separately
  approved paid rerun. No automatic move-on, longer turn limit or forced phase
  transition is introduced.
* Checklist calibration remains with [REA-165](https://linear.app/ready-indeed/issue/REA-165)
  under REA-157 in M07a. The observation above is a script/model interaction,
  not evidence to tune the checklist in REA-104.
* The interrupted-case accounting gap is documented here; changing runner
  artifact recovery is outside this task and needs a scoped decision.
* OpenAI and the other scenario paid runs remain in M07a / REA-151.
  Developers decide provider shipping and release readiness.
