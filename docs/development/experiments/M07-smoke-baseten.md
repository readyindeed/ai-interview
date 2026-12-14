# M07 Baseten provider smoke (REA-104, REA-168)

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
One strengthened-capacity rerun was subsequently approved and completed below.
REA-168 later added a separately approved phase-aligned run, also recorded below.
No further paid run, user retry, resumed job or rerun is approved.

The experiment [m07_session_smoke_baseten_live.yaml](../../../evals/experiments/m07_session_smoke_baseten_live.yaml)
now explicitly selects `cases: [url-shortener-smoke]` from the shared
[session/smoke dataset](../../../evals/datasets/session/smoke/dev/cases.jsonl).
The nine-case fake experiment and the dataset remain unchanged. The filter is
checked through the CLI's real case-selection function, without provider calls.
The corrected one-case configuration has 10 scripted turns and at least 27
logical calls (20 turn calls plus 6 report criteria and synthesis). Tool steps
and summaries add calls. This filter was used by the approved rerun below.

Fast, Balanced and Quality use the model above. Pacing is unchanged: 12 seconds
between turns and before the report, 4 seconds between report call starts.
Workflow `decision-first@6`, prompts `decision@6+response@5`, report workflow
`report@1` and report task prompts @1; runtime reasoning is provider default.
The decision output limit is 2,048. No prompt, content, guard, routing, retry,
tool permission or runtime behavior was changed.

## Initial interrupted run and accounting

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

## Why the initial run's phases did not complete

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

The original capacity script gave daily creation volume and a 100:1 redirect ratio,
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

## Approved strengthened-capacity rerun

After reviewing the initial result, the developer approved strengthening only
the two capacity messages and one Baseten/url-shortener rerun (no judge, at
most 186 provider attempts: (10 turns * 5 calls + 5 summaries + 7 report calls)
* 3 gateway attempts). All other candidate messages, fake decisions and tool
arguments remain unchanged. No runtime/prompt/checklist/runner policy changed.

The candidate now states average writes/s and reads/s, 3x peak rates, 500-byte
rows/responses, ten-year retention and three replicas, including 182.5 TB before
replication / 547.5 TB replicated. A deterministic test checks the arithmetic;
it failed first on missing calculated writes/s and passed after the edit.
Provenance now references REA-104. Shared fake cases for the other scenarios
remain byte-for-byte unchanged. This is a dev-set intervention, not calibration
or held-out evidence, and one observation does not establish repeatability.

Run ID: `20261214T134505491230Z-m07-session-smoke-baseten-live`.
UTC start/end: 2026-12-14 13:45:05 / 13:48:59. App, Python, LiteLLM, model,
scenario v5, task/prompt/workflow versions, reasoning and pacing match the
initial run. The changed dataset SHA-256 is
`5013064e44db9fd735d911f7568b53354d249559dc17a62f966ea2ff894f3b97`.
Only `url-shortener-smoke` was selected. Session:
`14d18478-5ead-4798-b3f7-a9d0fb75843c`; report job:
`d6b9163f-29c6-4ffa-95eb-61dfbf22df5e`.

| Measurement | Rerun result |
|---|---|
| Provider attempts | 30, all succeeded; 10 decision, 10 response, 3 summary, 6 criterion, 1 synthesis |
| Retry / rate limit / provider error attempts | 0 / 0 / 0 |
| Input / output tokens | 127803 / 21878 |
| Cached input / reasoning tokens | 81408 / 13913 (reasoning already included in output) |
| Estimated USD | 0.040742; all recorded cost known, not an invoice |
| Turn execution min / median / max (ms) | 3752.5 / 6017.8 / 11652.3 |
| First reply token from turn start min / median / max (ms) | 3300.0 / 5509.4 / 11255.0 |
| Response provider TTFT min / median / max (ms) | 553.8 / 969.4 / 2485.2 |
| Report job (ms) | 34437.9 |
| Trace rows created / deleted / remaining | 92 / 92 / 0 (database check confirmed zero) |
| Exit / aborted | 1 / null: completed run, failed smoke checks |

**Capacity improved, full smoke still failed.** Introduction and requirements
advanced on coverage. Capacity now advanced on `coverage_met` after script
turn 5, with no unmet items (initial run: turn 9, `turn_limit`, write/read rates
unmet). High-level design received script turns 6–10 but did not advance:
`redirect-path` remained unmet. The model repeatedly asked how a just-created
link resolves when the read replica lags the primary. Later candidate messages
discussed code generation, caching, failover and trade-offs without answering
that question. The script exhausted and explicitly finished early in high-level
design, then the report completed. Deep Dive and Wrap-up still never ran.

The stored checklist asks for the redirect resolution path in general; the
model treated replica-lag handling as necessary evidence here. This is a phase
depth/checklist interpretation question for human review, not proof that the
candidate, checklist or model is wrong. No checklist or expected check is changed.

All 10 turns, explicit finish, report, canary check and trace deletion passed.
`all_phases_reached` failed exactly as before, so 0/1 smoke cases passed.
All three tools stayed **not exercised**. Unlike the first run, actual
high-level design turns did run, so both capacity and canvas inspection had
an opportunity; Deep Dive/add_constraint had none.

At capacity turn 4, the reply claimed there was no calculator tool. The matching
decision call's persisted `params.tools_offered` was **1** with strict JSON schema.
The response stage has no tools by design; its wording does not establish a
gateway omission. No actual tool request/execution exists. Record this as a
reply/tool-awareness observation, without inferring tool incompatibility or
introducing prompt/routing changes. No semantic judge ran.

REA-104 recorded exposure across the initial interrupted run and this rerun,
before REA-168:
**75 provider attempts, USD 0.103837 estimated**. The initial run's interrupted
case remains included. A lower rerun cost/latency is descriptive, not a causal
quality or efficiency conclusion: different cache use, changed input, one sample
and different run times confound comparison.

## Capability verdicts

No YAML status is promoted. Successful structured calls,
streaming and reported usage/cost are observed at the call level; REA-168 now
reached all phases, but actual tool use remains absent. Keep that distinction for
human review; do not mark the model incompatible from an unexercised tool.

| Capability | Smoke status | Evidence |
|---|---|---|
| structured_output | unverified | Structured calls succeeded in all three URL cases; no compatibility promotion |
| tool_calling | unverified | No tool request |
| tools_with_structured_output | unverified | No tool-result / finalization path exercised |
| streaming | unverified | Ten responses in each fixed case and 17 in the aligned case completed; no promotion |
| streaming_usage | unverified | Usage reported for response calls; full smoke blocked |
| cost_known | unverified | All recorded attempts priced; estimates, not invoices |
| parallel_tool_calls | unverified | No tool request |

Existing experiment evidence and sources in capability YAML are preserved.

## REA-168: bounded phase-aligned preparation (2026-12-14)

The developer approved keyless implementation and investigation after reviewing
REA-168. PR #120 is merged into main. This approval permits no new paid run.

The separate `session/smoke_aligned/dev` dataset (v1) copies the ten original
URL-shortener candidate messages, canvas, fake decisions and tool arguments
unchanged. It sets `schedule: phase_aligned`, without `expected_exits` labels.
Its SHA-256 is
`752ff4eabeec53c1d268ac27d1004f89052fc8feed24ba87a86db75728e367c7`.
Provenance references REA-168. Existing fixed smoke and calibration inputs remain
unchanged. The experiments are
`evals/experiments/m07_session_smoke_aligned_baseten_fake.yaml` and
`evals/experiments/m07_session_smoke_aligned_baseten_live.yaml`.

The existing selector sends the next unsent message of the actual backend phase.
If the phase ends early, its remaining messages stay `not_sent`; if it ends late,
the selector repeats that phase's filler:
**"I cannot provide further detail for this phase."** Fillers supply no technical
evidence, tool request or transition request. Their fake decisions add no coverage
and request no tools. Only the backend guard changes phases. Existing phase limits
are unchanged: 3 + 8 + 6 + 10 + 12 + 6 = **45 turns maximum**. A phase still open
after its limit raises the existing runner error; cleanup runs in `finally`, with
no finish or report. Partial-current-case artifact recovery remains out of scope.

The final scripted wrap-up answer requests no advancement; if the model also
keeps it open, the backend eventually exits at its existing turn limit. Such a
run can reach all phases without satisfying their checklists. Phase exits and
unmet items remain visible; this is scheduling evidence, not calibrated quality.
An early finish/report still cannot hide missing phases. Unselected tools remain
`not exercised`, independently of report and phase checks.

Fake reports in the explicit mode cannot cite ordinal `M<n>` message aliases:
skipped messages and fillers would shift those references. This dataset retains
only its immutable canvas-based architecture answer and synthesis; other criteria
use the existing demo `insufficient_evidence` answers. Live reports continue to
evaluate the full actual stored transcript and canvas evidence. This restriction
does not change runtime scoring or legacy cases.

### Tool investigation: established wiring, unresolved selection

Keyless tests trace phase-authorized definitions through `tool_definitions`,
`invoke_decision_step`, gateway `params.tools_offered`, and the Baseten adapter's
real LiteLLM payload against a loopback fake server. A scripted decision can
return without a tool call while the wire includes `estimate_capacity` and the
strict decision schema and recorded `tools_offered` is 1. Separate workflow tests
verify requested calls execute only after authorization, results return to the
decision loop, unauthorized calls never run, and the response request has no
tools or tool-result messages. Offered, selected, authorized and successfully
executed are distinct observations. No wiring defect requiring a runtime fix was
established by this investigation.

The live model's zero selection is still unexplained. The response's "no calculator"
wording does not prove omitted decision tools. M05's zero recall already occurred
independently of this smoke's phase scheduling. A strict-schema interaction,
prompt interpretation or model preference remains a hypothesis; keyless fixtures
cannot measure spontaneous model selection. No `tool_choice`, schema, prompt,
reasoning, model, retry or permission change was made.

### Alternatives and next paid gate

Keeping a fixed script preserves the measured failure but remains vulnerable to
phase timing. Adding more answers still depends on timing and can overfit model
follow-ups. Explicit alignment reuses an existing bounded mechanism and preserves
later-phase answers, at the cost of more possible turns and calls. HLD depth is
left open with REA-165: neither the checklist nor the replica-lag answer changed.

For the new live experiment, all profiles remain Baseten
`deepseek-ai/DeepSeek-V4.1-Flash-1017`, with 12-second inter-turn/pre-report pacing,
4-second report-call pacing, runtime reasoning and no judge. The conservative
ceiling is **711 provider attempts including retries**:
`(45 turns * (3 tool iterations + finalization + response) + 5 phase summaries
+ 6 report criteria + synthesis) * 3 attempts`. The CLI derives this bound from
current limits, tool budget, rubric and retry policy. The six-phase successful-run
minimum is 6 turns / 19 calls, not the ten scripted turns / 27 calls of fixed smoke;
failures can stop earlier. Neither estimate is a run authorization.

New live quality, latency, token usage and estimated cost are **unmeasured**;
pre-run cost is unknown. No new paid call, trace or capability promotion follows
from preparation. A new run requires fresh approval naming this exact dataset
hash, provider/profile models, case, pacing and retry-inclusive ceiling. No
automatic rerun or paid recovery is authorized. Human provider/release decisions
and required GitHub CI remain open (`ci.yml` was rechecked: `disabled_manually`).

### REA-168 validation on Windows

* TDD red: explicit scheduling was rejected as an unknown field; the separate
  dataset and bound helpers were absent. A second red test showed that a filler
  could initially fabricate coverage. The implementation now passes those tests.
* `uv run pytest tests/unit -q -rs`: final rerun **5,306 passed, 1 existing Windows
  symlink skip, 40 third-party warnings**. The first full run found a forbidden
  direct `app.llm.retry` import; it was corrected to the gateway's existing
  `DEFAULT_RETRY_POLICY`, without changing the boundary assertion.
* `uv run pytest tests/unit/test_llm_boundary.py tests/unit/test_evals_session_aligned.py -q`:
  **39 passed** after that correction.
* Targeted session/calibration/aligned/release-doc/capability unit command:
  **146 passed**.
* `APP_TEST_DATABASE_URL=<disposable URL> uv run pytest tests/integration/test_evals_session.py -q`:
  **35 passed**, including four new explicit-mode scenarios. The earlier
  `-k 'explicit'` run passed 4 / deselected 31. Test DB started/stopped through
  `scripts/test-db.sh` in Git Bash; it was stopped and removed.
* `uv run ruff check`, `uv run ruff format --check`, `uv run mypy`,
  `uv run python -m evals validate` and `git diff --check`: passed after review fixes.
* Full local CI, frontend/browser checks and paid runs were not run. No new skip,
  assertion relaxation, runtime AI fix or live capability claim was introduced.

## REA-168 approved phase-aligned live result (2026-12-14)

After reviewing the prepared PR and the unresolved problems, the developer
authorized the necessary run. This was executed as **one** prepared
Baseten/url-shortener-aligned-smoke run, with the exact v1 hash, all profile
models, pacing and 711-attempt ceiling above; approval was recorded in REA-168.
No second run, alternate configuration, judge or other provider/scenario ran.
The one-run approval is consumed; a further experiment needs fresh approval.

Run ID: `20261214T143436231644Z-m07-session-smoke-aligned-baseten-live`.
UTC start/end: 2026-12-14 14:34:36.231644 / 14:40:48.924589; source commit
`2a2999d`. App 0.1.0, Python 3.14.10, LiteLLM 1.111.0, scenario v5;
`decision-first@6`, `decision@6+response@5`, `report@1`, runtime provider-default
reasoning and 2,048 decision output tokens unchanged. Session:
`ab31604b-644b-42c5-9cfc-04ec14499c7b`; report job:
`29ae8de3-662b-4f01-8b92-660310a8fadc`.

**Scheduling worked in this observation; tool selection did not.** The runner
sent all ten scripted answers plus seven fillers, always in their actual phase,
with no unsent answers. All 17 turns succeeded, all six phases were reached,
the backend completed the session as `full`, and the explicitly requested report
completed. No early finish was needed (`finish: not_needed`). CLI exit was 0,
`aborted: null`, 1/1 session checks passed; `phase_exits_match` is n/a because this
is not calibration. This CLI pass does **not** include a tool-coverage pass.

| Phase | Actual turns (1-based) | Script / filler count | Exit | Unmet items at exit |
|---|---|---|---|---|
| Introduction | 1 | 1 / 0 | coverage_met | none |
| Requirements | 2–3 | 2 / 0 | coverage_met | none |
| Capacity | 4–5 | 2 / 0 | coverage_met | none |
| High-Level Design | 6–8 | 2 / 1 | candidate_request | none |
| Deep Dive | 9–13 | 2 / 3 | coverage_met | none |
| Wrap-up | 14–17 | 1 / 3 | coverage_met | none |

**HLD interpretation remains open.** This time the model asked about unused
leased IDs and allocator unavailability, rather than replica lag. On turn 7 it
proposed advancing but had not updated all required coverage; the guard kept the
phase open. On turn 8 the model interpreted the evidence-free filler as
`move_on_request`, updated create/redirect-path coverage using earlier scripted
messages, and the guard approved `candidate_request`. The final coverage snapshot
has all required items met, but this is not a measured `coverage_met` exit or
evidence of successful checklist calibration. The input filler contains no
explicit transition request; its model interpretation can nevertheless cause a
controlled candidate-request exit. No guard/checklist/prompt policy changed.

| Actual opportunity | Decision attempts | Tools offered per decision | Requests / execution rows |
|---|---|---|---|
| Capacity | 2 | 1: estimate_capacity | 0 / 0 |
| High-Level Design | 3 | 1: inspect_canvas | 0 / 0 |
| Deep Dive | 5 | 3: all target tools | 0 / 0 |

All three targets remain **not exercised**, now with actual Deep Dive opportunity
as well. Offered counts above come from persisted `llm_calls.params`; no tool
execution row exists. The capacity reply again claimed no calculator was
available, despite its decision request recording one offered tool with strict
schema. No response call recorded tools. The cause of spontaneous zero selection
is still unresolved; scheduling alone did not solve it. No tool result was
fabricated, no forced tool choice was introduced, and capability YAML is unchanged.

| Measurement | Aligned result |
|---|---|
| Provider attempts | 46: 17 decisions, 17 responses, 5 summaries, 6 criteria, 1 synthesis |
| Retry / rate limit / provider error attempts | 0 / 0 / 0 |
| Input / output tokens | 235451 / 32183 |
| Cached input / reasoning tokens | 118016 / 20725 (reasoning already included in output) |
| Estimated USD | 0.074675; zero unknown-cost attempts; estimate, not invoice |
| Turn execution min / median / max (ms) | 5042.6 / 7277.8 / 12339.4 |
| First reply token from turn start min / median / max (ms) | 4768.1 / 6998.9 / 11937.3 |
| Response provider TTFT min / median / max (ms) | 658.2 / 951.0 / 2893.0 |
| Report job (ms) | 32149.1 |
| Inter-turn/pre-report pacing | 17 waits, 204 seconds; report starts also paced at 4 seconds |
| Traces created / deleted / left | 156 / 156 / 0; session-scoped SQL independently confirmed zero |

Turn timing begins after input persistence and excludes pacing; structured-call
TTFT remains unavailable. These measurements are one dev observation, with a
longer transcript, different cache use and model-dependent exits. They do not
establish repeatability, semantic quality, injection resistance, or a causal
quality/latency/cost improvement over the fixed cases. No semantic judge ran.
Cumulative recorded exposure including REA-104's interrupted case is now
**121 provider attempts, USD 0.178512 estimated**.

The CLI result is gitignored at `evals/results/<run-id>.json`.
`evals/results/rea168-live-metadata.json` retains only metadata for offered tools,
counts, phase exits/coverage and the independent cleanup check; no prompt,
transcript, credential or debug trace payload was exported there. The disposable
test database was stopped/removed after analysis. No paid process remains.

Executed on Windows: `scripts/test-db.sh start` and `stop` via Git Bash;
`APP_DATABASE_URL=<disposable URL> uv run alembic upgrade head` and
`uv run python -m app.reports.setup_checkpointer`; then
`uv run --env-file .env python -m evals run evals/experiments/m07_session_smoke_aligned_baseten_live.yaml --allow-paid`
with the disposable URL set in the process environment and interactive `yes`.
The key was loaded into process memory without printing or persisting its value.

After recording live evidence, the release/capability/aligned unit command
(`uv run pytest tests/unit/test_release_docs.py tests/unit/test_llm_capabilities.py tests/unit/test_evals_session_aligned.py -q`)
passed **85 tests**. Ruff check, format check, mypy, `evals validate` and
`git diff --check` passed. Runtime Python and dataset content were unchanged;
the live experiment changed only its consumed-approval comment. The earlier full
unit/integration results above were not rerun for these evidence-only edits.
GitHub CI was rechecked: `disabled_manually`, PR #121 has no checks.

## Debug traces and privacy

url-shortener created and deleted 92 trace rows; 0 remained. The interrupted
chat-messaging session also ran the existing `finally` cleanup using
`delete_debug_traces`. A direct session-scoped PostgreSQL check after interruption
and during analysis found **0 traces across both live sessions**. The interrupted
case's created/deleted row counts are unavailable in the CLI artifact, so no
count is invented. Report calls write no traces. Raw logs/results and the
metadata export stay gitignored; no secret, transcript or trace payload is committed.
The approved rerun separately created/deleted 92 traces and left zero; its result
and session-scoped database check agree. No other scenario or provider ran in it.
The separately approved REA-168 aligned run deleted 156 traces and left zero,
independently checked in PostgreSQL before its disposable database was removed.

## Open decisions and next step

* The aligned run now establishes all-phase/report completion for this one
  observation. Keep the release tool gap blocked: no target tool was selected
  despite capacity, HLD and Deep Dive opportunities. No assertion was weakened.
* HLD exited on candidate_request after the model interpreted a filler as a
  move-on request. Keep phase depth, filler interpretation and calibration open;
  do not label this as a coverage_met calibration pass.
* Phase-aligned scheduling is implemented and its single approved run is
  consumed. Repeating the same experiment is not a tool fix. A different prompt,
  schema/tool-choice/model intervention or further paid run needs a new decision
  and approval; none is introduced here.
* Checklist calibration remains with [REA-165](https://linear.app/ready-indeed/issue/REA-165)
  under REA-157 in M07a. The observation above is a script/model interaction,
  not evidence to tune the checklist in REA-104.
* The interrupted-case accounting gap is documented here; changing runner
  artifact recovery is outside this task and needs a scoped decision.
* OpenAI and the other scenario paid runs remain in M07a / REA-151.
  Developers decide provider shipping and release readiness.
