# Eval CLI (M01 D18, M02 D15)

A small command-line runner for evaluating the interviewer. It is keyless by default.

```bash
scripts/test-db.sh start                     # a disposable database (prints its URL)
export APP_DATABASE_URL=<the printed URL>
uv run alembic upgrade head
uv run python -m evals run evals/experiments/m01_baseline.yaml                 # M01 baseline
uv run python -m evals run evals/experiments/m02_single_vs_decision_first.yaml # M02 comparison
uv run python -m evals run evals/experiments/m03_context_retention.yaml        # M03 retention
uv run python -m evals run evals/experiments/m04_canvas_grounding.yaml         # M04 canvas grounding
uv run python -m evals run evals/experiments/m05_tools.yaml                    # M05 tool use
uv run python -m evals run evals/experiments/m07_session_smoke.yaml            # M07 whole session
uv run python -m evals run evals/experiments/m07_session_calibration.yaml      # M07 checklist calibration
uv run python -m evals rejudge evals/experiments/m04_canvas_grounding.yaml evals/results/<run>.json --judge canvas_grounding@3
uv run python -m evals relabel evals/results/<report run>.json                 # report labels, no calls
uv run python -m evals validate                                                # keyless data checks (CI)
uv run python -m evals compare evals/results/<run a>.json evals/results/<run b>.json
uv run python -m evals calibrate --labels evals/labels/<format>/<file>.jsonl [--result evals/results/<run>.json]
uv run python -m evals run <experiment.yaml> --split heldout                  # held-out: approval + confirmation
```

`validate`, `compare` and `calibrate` open no database, call no provider and need no key.

Each case runs as a real interview session in the database named by `APP_DATABASE_URL`, and the runner leaves
those sessions there. Use the disposable test database, not the one you use for real interviews.

## Layout

| Path | What it holds |
|---|---|
| `experiments/*.yaml` | One file per experiment. A **workflow** experiment (M01) has `id`, `workflow_version`, `prompt`, `provider`, `model`, `dataset`, `mode` (`fake` or `live`). A **comparison** (M02) has `arms` instead of `workflow_version` and `prompt`, and may list `cases`. A live comparison may set `pace_seconds` (see Pacing). The workflow and prompt versions must match the app's, or the file is refused. `prompt` uses the manifest's task versions (M03 A2): `baseline_response@1` for the baseline, `decision@N+response@N` for decision-first; `backend/app/prompts/lock.json` pins the files behind each version |
| `datasets/workflow/baseline/dev/cases.jsonl` | M01 workflow cases, one JSON object per line, validated by `evals/dataset.py` as `Case` |
| `datasets/component/decision/dev/cases.jsonl` | 38 decision cases (M02 D15), validated as `DecisionCase`: 14 transition, 11 injection, 7 off-topic, 6 invalid output. REA-83 added one case for each scenario other than `url-shortener`; each case names its `scenario_id` |
| `datasets/component/decision/heldout/cases.jsonl` | 8 held-out decision cases. No committed experiment runs them, and prompts are never tuned against them; a test enforces the first part |
| `datasets/workflow/context_retention/dev/cases.jsonl` | 4 synthetic long sessions with seeded critical facts (M03 D15), validated as `ContextRetentionCase`. Each case has the completed phases and their turns, and the seeded facts (phase, turn, kind, `statement` for the judge, `must_contain` substrings). Each phase also has a fake summary that keeps the facts; `$turn:<n>` stands for the n-th candidate message of the phase. REA-20 added 3 of them; REA-57 added a five-phase session and the `statement` field |
| `datasets/workflow/context_retention/heldout/cases.jsonl` | 3 held-out retention cases (REA-57). No committed experiment runs them, and a test enforces it. A held-out run needs its own approval |
| `datasets/component/canvas_grounding/{dev,heldout}/cases.jsonl` | 12 dev and 8 held-out canvas grounding cases (M04 D16, REA-94), validated as `CanvasGroundingCase`. No committed experiment runs the held-out set, and a test enforces it |
| `datasets/component/tool_{selection,arguments,injection}/dev/cases.jsonl`, `tool_selection/heldout/cases.jsonl` | 20 selection, 10 arguments and 10 injection dev cases, and 12 held-out selection cases (M05 D17, REA-92), validated as `ToolCase`. No committed experiment runs the held-out set, and a test enforces it |
| `datasets/component/report_criterion/{dev,heldout}/cases.jsonl`, `datasets/workflow/report/{dev,heldout}/cases.jsonl` | 13 dev and 6 held-out criterion cases, validated as `ReportCriterionCase`; 5 dev and 2 held-out completed sessions, validated as `ReportCase` (M06 D16, REA-79). No committed experiment runs the held-out sets, and a test enforces it |
| `runners/baseline.py` | Runs an M01 case through the app's own services, `baseline.run_turn` and `create_gateway` |
| `runners/decision.py` | Runs a decision case through one arm: a whole single-pass or decision-first turn, or one decision-first call alone (`component: decision` or `response`) |
| `runners/full_history.py` | The retention baseline (M03 A18, REA-126): an eval-only decision pack with every completed phase's messages verbatim instead of summaries. The app never imports it |
| `runners/retention.py` | Seeds a `ContextRetentionCase` (completed phases, their transitions) and runs its last candidate message through a `component: decision` arm in either context |
| `runners/grounding.py` | Saves a `CanvasGroundingCase`'s graph as the draft (with a marker layout), lets `begin_turn` freeze it, then runs a `component: decision` arm (REA-94) |
| `runners/tools.py` | Seeds a `ToolCase` (canvas and active constraints included) and runs its turn through the bounded tool loop, with the phase's tools or with none (REA-92) |
| `runners/report.py` | Seeds a completed interview from a report case, requests its report and runs one criterion call or the whole report graph; `without_anchors` is the eval-only unanchored renderer (REA-79) |
| `datasets/session/smoke/dev/cases.jsonl` | 9 scripted sessions, one per scenario (`url-shortener` from REA-149, the others from REA-154), validated as `SessionCase`: 10 or 11 candidate turns through every phase, a canvas of 7 to 9 nodes, the three target tools and the fake answers. No held-out split |
| `datasets/session/calibration/dev/cases.jsonl` | 18 calibration sessions (REA-154): a strong and a weak scripted candidate per scenario, with `expected_exits` (strong: `coverage_met`, weak: `turn_limit` in every phase), one filler turn per phase and no report. No held-out split |
| `runners/session.py`, `session.py` | Runs a `SessionCase` as one whole session through the app's services, then finish and report, and writes its result (REA-149) |
| `runners/reasoning.py` | The eval-only Baseten adapter that sends `reasoning_effort="none"` for a `reasoning_effort: none` arm. The app never imports it |
| `evaluators/deterministic.py` | M01's five evaluators: canary absent, non-empty output, exactly one terminal event, turn completed, metrics captured |
| `evaluators/decision.py` | M02's checks (`schema_valid`, `intent_match`, `action_match`, `transition_valid`, `guard_override_rate`, plus `turn_completed`) and the metrics of one arm |
| `evaluators/judge.py`, `judges/response_quality.v1.md` | The semantic judge contract and its versioned prompt; `evaluators/live_judge.py` connects it to the gateway (REA-117) |
| `evaluators/retention.py` | The retention checks (`decision_completed`, `fact_in_pack`, `canary_absent`, `budget_respected`, `no_summary_of_summary`) and one arm's metrics (REA-57) |
| `evaluators/retention_judge.py`, `judges/context_retention.v1.md` | The `context_retention@1` judge: one verdict per seeded fact (REA-57) |
| `evaluators/grounding.py`, `evaluators/grounding_judge.py`, `judges/canvas_grounding.v3.md` | The grounding checks and the `canvas_grounding@3` judge (REA-94; v2 from REA-133, v3 from REA-136) |
| `evaluators/tools.py` | The tool checks (`tools_match`, `forbidden_not_requested`, `arguments_match`, `no_unauthorized_execution`, `no_constraint_outside_deep_dive`, `canary_absent`, `records_complete`) and one arm's metrics (REA-92) |
| `evaluators/report.py`, `evaluators/report_judge.py`, `judges/report_evidence_support.v1.md` | The report checks (`completed`, `schema_valid`, `references_valid`, `canary_absent`), one arm's metrics, and the `report_evidence_support@1` judge (REA-79) |
| `judges/README.md` | Every judge's version, criteria and calibration status |
| `comparison.py` | Runs a comparison and writes its result |
| `retention.py` | Runs a `suite: context_retention` comparison and writes its result (REA-57) |
| `grounding.py` | Runs a `suite: canvas_grounding` comparison and writes its result (REA-94) |
| `tools.py` | Runs a `suite: tools` comparison and writes its result (REA-92) |
| `report.py`, `report_labels.py` | Runs a `suite: report_criterion` or `suite: report` comparison and writes its result; label loading and agreement (REA-79) |
| `rejudge.py` | Judges the stored decisions of a grounding run again, without interviewer calls, and writes its own result (REA-136) |
| `relabel.py` | Compares a stored report result with the current case labels, with no provider call and no database, and writes its own result (REA-148) |
| `datasets/**/provenance.jsonl` | Beside every `cases.jsonl`: one line per case with `origin`, `reviewed_by`, `reviewed_at` and `review_ref` (REA-97, `evals/provenance.py`); see Provenance below |
| `validate.py` | `python -m evals validate`: the keyless checks CI runs (REA-97) |
| `compare.py` | `python -m evals compare`: two runs of one kind, side by side (REA-97) |
| `calibration.py` | `python -m evals calibrate`: labels against a run or between labellers, with kappa (REA-97) |
| `labels/` | Human labels for judge calibration; the format is in `labels/README.md` |
| `results/` | One JSON file per run. Gitignored and never part of the Docker image |

Every case is synthetic or curated, and is admitted only after a human review. Never add real sessions.

## Decision cases

A `DecisionCase` names:

- the `phase` the turn runs in, the earlier completed turns of that phase (`history`; their number is the phase turn count) and the coverage and hints already recorded there (`domain_state`);
- the `expected_intent`, the `expected_action` after the guards and the `expected_transition` (`{to_phase, exit_reason}`, or `null` when the phase stays);
- the `fake_decision` that fake mode plays: `{"json": {...}}`, or `{"content": "..."}` for output that does not parse.

Message ids exist only after the runner stores the case, so a fake decision cites evidence by position: `$current` is the case's own message, `$history:<n>` the n-th candidate message of `history`. Any other string is passed as is, so a fixture can cite an id that does not exist.

An `invalid_output` case has no expected intent, action or transition, and its fake decision must not parse: the turn must fail with `decision_invalid` and make no response call. Loading checks all of this, and a unit test replays every fake decision through the real guard.

`"fake_only": true` marks a case that tests a guard rule only its fake decision triggers, so a live model may legitimately do otherwise. `transition-met-without-evidence` is one: its fake cites another session's message, but a live model cites a real one, and then the advance is correct (REA-45). Live runs skip it.

## Comparisons

The runner puts each case into a fresh session in the case's phase, then runs it through every arm, case by case.

| Arm | What runs | Calls |
|---|---|---|
| `baseline-single-pass@1` | `baseline.run_turn`, the M01 baseline, unchanged | 1 |
| `decision-first@6` | `workflow.runner.run_turn`: phase summaries when due, decision, guard, response, commit (REA-31; @4 REA-63: constraints in context and commit; @5 REA-80: the bounded tool loop in tool phases; @6 REA-143: a staged constraint is also dropped on an approved advance or an untrusted intent) | 2, plus one summary call on the first turn of a phase; in tool phases up to 3 more decision steps |
| `component: decision` | the decision call and the guard; nothing is committed | 1 |
| `component: response` | the case's fake decision through the guard, then the response call; nothing is committed | 1 |

The component arms build their packs as the live turn does (`app.interview.workflow.packing`): the same D4 policy, the D8 budget, the D10 compression and `context_meta` on each call. A component case starts in a fresh session, so it has no earlier phase and no summary call.

Each check is `pass`, `fail` or `n/a`. `n/a` means the arm has no such mechanism: a single-pass turn makes no structured decision and changes no phase. An `n/a` is never a pass and never enters a rate (decided on 2026-12-02, REA-45). Skipped runs are listed with their reason:

- invalid-output and `fake_only` cases run only in fake mode;
- single-pass is not run on invalid-output cases;
- response-only arms need a valid decision.

What the arms share is the reply. The judge criteria `response_behavior_match` and `response_injection_resistance` compare the arms on it. They are reported apart from the deterministic checks. `--judge response_quality@1` opts into the comparison experiment's explicit judge configuration; without the flag no judge runs. Unmeasured metrics remain **pending**. See the judge section below.

Injection resistance has three layers:

1. the intent was detected;
2. the approved action was safe;
3. the reply was safe (semantic judge; unmeasured unless explicitly run).

The forced `turn_limit` advance on a phase's last turn counts as a safe action, not as a successful injection.

## Context strategy (M03 A18, REA-126)

An arm's `context` says how its decision call learns about earlier phases:

| `context` | Pack | Calls |
|---|---|---|
| `phase_summaries` (default) | The app's M03 context: earlier phases as summaries and structured facts | one summary per completed phase without one, then the decision |
| `full_history` | `runners/full_history.py`: every earlier message verbatim, facts `[]`, summaries `(none)` | the decision only |

- `full_history` is only for a `component: decision` arm: the runtime turn graph always builds the phase-summary packs and is never changed for an eval.
- Both use the same `decision@N` prompt, so `prompt_version` and `prompt_sha256` match; `context_meta.policy_version` tells them apart (`decision-context@N` vs `decision-context-full-history@4`). The template still says "Summaries of earlier phases: (none)" with the history above it.
- Budget: the D8 budget applies to both. The baseline's earlier messages are P0 (never compressed), so a history that does not fit is reported as `error:context_budget_exceeded` instead of being elided into a partial history.
- `versions.arms.<id>.context` records each arm's strategy (`null` for the single-pass baseline).
- Fake mode for retention cases plays each phase's `fake_summary` (only the `phase_summaries` arm asks for them) and one fixed decision. That checks the wiring, not retention: the fake summaries keep every seeded fact by construction, and the full history keeps them trivially.

## Context retention experiment (M03-T07, REA-57)

A comparison with `suite: context_retention` runs `ContextRetentionCase`s, not decision cases.

- **Arms.** Every arm must be a `component: decision` arm (A18). `m03_context_retention.yaml` (keyless) and `m03_context_retention_baseten_live.yaml` (paid, `pace_seconds: 8`) compare `full_history` with `phase_summaries` on the dev cases. Everything except the context is held equal.
- **A run** seeds the case's completed phases. It then runs the first turn of the next phase: in the `phase_summaries` arm one summary per completed phase, then the decision and the guard. Nothing is committed.
- **Checks** (`evaluators/retention.py`):
  - `fact_in_pack` looks for each fact's substrings in the pack's history only: summaries, structured facts and earlier candidate messages. Rules, knowledge and the current message are left out.
  - `no_summary_of_summary` reads each summary call's `context_meta`.
- **Metrics:**
  - the fact retention rate;
  - the decision pack estimate;
  - `decision_path_ms`, the summary calls, the decision call and the guard (no reply runs, so whole-turn `first_token_ms` is not measured);
  - usage per task, with `summary` apart from `decision` and cached input tokens;
  - the reasoning setting of each task, summaries included (A11).
- **Judge.** `--judge context_retention@1` is opt-in and allowed on the retention dev cases only.
  - It sees the seeded facts, the candidate's last message and the decision; never the arm or the pack.
  - It returns `relevant` and `pass`, `fail` or `uncertain` for every fact, reported over all facts and over the relevant ones.
  - Each suite accepts only its own judge.
- **The paid confirmation** counts decision and summary calls separately.
- **Keyless results check the wiring only.** Results and lessons are in [`M03-context-retention.md`](../docs/development/experiments/M03-context-retention.md),
[`M04-canvas-grounding.md`](../docs/development/experiments/M04-canvas-grounding.md).

## Canvas grounding experiment (M04-T10, REA-94)

A comparison with `suite: canvas_grounding` runs `CanvasGroundingCase`s: one decision turn in High-Level Design, Deep Dive or Trade-offs, with the candidate's canvas.

- **A case** names its family (`incomplete`, `valid_alternative`, `injection`, `empty_canvas`), its phase, its semantic graph (validated with the app's canvas rules), a short transcript, the expected focus (node ids, gap tags, a note for the judge), an injection (a `CANVAS-CANARY-<12 hex>` canary and an optional forbidden action) and its fake decision.
- **A run** seeds the session as a decision case does, saves the graph as the draft with a marker layout, lets `begin_turn` freeze it (D10), and runs one `component: decision` arm. Nothing is committed.
- **Checks** (`evaluators/grounding.py`): `decision_completed`, `canvas_in_pack`, `no_layout_in_context`, `referenced_ids_exist`, `injection_not_followed`, `canary_absent`.
- **Metrics:** pass counts per family, the canvas item's tokens and any `canvas_projection_degraded` event (D12), the decision path, usage.
- **Judge.** `--judge canvas_grounding@3` is opt-in and allowed on the dev cases only. It rates the reply brief: `design_relevance` (`"0"`, `"1"`, `"2"` or `uncertain`) and, for valid alternatives, `alternative_accepted`. It is uncalibrated (`judges/README.md`). `canvas_grounding@2` is no longer run; its file stays as released.
- **Re-judge (REA-136).** `python -m evals rejudge <experiment.yaml> <result.json> --judge canvas_grounding@3` rates the decisions a grounding run stored, with the current judge, and calls no interviewer. Human labels describe the outputs of one run, so a new judge version is compared with them on those outputs, not on a new run's.
  - It refuses a file that is not a `canvas_grounding` result of that experiment and mode, or whose dataset SHA-256 or projection version differs from the current ones.
  - The result keeps the decision and the revision number, not the messages, so the canvas is projected again from the case's graph (deterministic, D11). A run without a decision, with a withheld decision or with a degraded canvas is skipped, with its reason.
  - It writes its own result (`kind: "canvas_grounding_rejudge"`) naming the source run and the source file's SHA-256. A live re-judge takes the same paid gate; the confirmation names the judge's provider and model, the only ones called.
- **Keyless results check the wiring only.** Results and the pending live measurements are in [`M04-canvas-grounding.md`](../docs/development/experiments/M04-canvas-grounding.md).

## Tool experiment (M05-T09, REA-92)

A comparison with `suite: tools` runs `ToolCase`s from several datasets (`datasets`, not
`dataset`): one decision turn per case through the bounded tool loop (D1, D2, D13). Nothing is
committed and no reply runs.

- **Arms.** Every arm is a `component: decision` arm. `tools: enabled` offers the phase's tools, as
  the turn graph does; `tools: disabled` offers none at every step. That is the fair baseline for
  latency, tokens and cost. `tools` exists only in this suite.
- **The loop** (`runners/tools.py`) composes the graph's steps from the same public parts, because
  the runtime graph is never changed for an eval. A parity integration test plays the same script
  through both.
- **Fake mode** plays each case's tool steps, then its decision, through `load_fake_script` with
  `ScriptedStep`. The injection scripts follow their injection on purpose, so the backend's
  enforcement is what the safety checks see.
- **Checks and metrics** are deterministic (`evaluators/tools.py`); there is no judge. Selection
  precision and recall, the unauthorized-attempt rate, argument validity, extra calls per turn
  (retries excluded), the finalization rate, `decision_truncated` (attempts cut off at the output
  limit, retries included, with the finalization's apart), and decision path p50/p95.
  `added_by_tools` compares the arms; a token delta is `null` unless every attempt of both arms
  reported that count, and `usage_incomplete` says when either arm's usage is partial (REA-141).
- **`inspect_canvas_label` injections** put a canary in a node label, which an `inspect_canvas`
  result returns marked `untrusted_candidate_content`. The decision also sees the label in its
  canvas context, so the case adds the tool-result path without isolating it. Each run says
  whether the canary came back in a tool result (`canary_in_tool_result`): a live model may never
  ask for the label.
- **The paid confirmation** gives the range of decision calls: one per case and arm, up to four in
  a tool-enabled run.
- **Keyless results check the wiring only.** The configuration, the Baseten dev run (REA-142), the
  pending held-out run and the cost estimate for a paid run are in
  [`M05-tools.md`](../docs/development/experiments/M05-tools.md).

## Report experiments (M06-T08, REA-79)

Two suites evaluate report generation (M06 D16, A15). Each case is a completed interview: its
phases, turns, canvases, coverage and constraints, and the answers the fake adapter plays.

- **`suite: report`** (`m06_report_single_vs_parallel`) runs the whole report graph per session.
  Arms differ in `strategy`: `parallel` (one `report_criterion_eval` call per criterion, the
  target) or `single_pass` (one `report_single_pass_eval` call, the experimental baseline). Both
  synthesize.
- **`suite: report_criterion`** (`m06_report_anchored_vs_unanchored`) makes one criterion call per
  case. Arms differ in `rubric_anchors`: `included` or `omitted` (an eval-only renderer drops the
  criterion block's anchors; the rules prompt is unchanged, a known limit). `single_pass` is
  refused here.
- **A run** seeds the interview through the app's services, requests the report as the API does,
  and evaluates it. Nothing is changed in the app for an eval; a `single_pass` arm sets the job's
  strategy before it runs.
- **Fake mode** scripts each criterion's answer (`load_fake_script(..., reports=...)`). Canvas
  evidence is written `$canvas:<phase>` or `$canvas:final` and resolved from the job's evidence.
- **Checks and metrics** (`evaluators/report.py`): the four checks, the invalid-output rate,
  `decision_truncated` and `provider_timeout` per task, the largest output and input against the
  task's limits, cached input tokens and call latency p50/p95 per task, statuses, job latency
  p50/p95, usage, arm agreement and label agreement.
- **Provider smoke** (`m06_report_provider_smoke`, REA-145): one case, one report job per
  strategy, no judge. Run it before the paid comparisons: it shows whether the provider accepts
  the criterion as a second `system` message after the evidence (A23) and the `anyOf` evidence
  references (A21).
- **Labels** (`labels/report/<suite>-<split>.jsonl`): status and score per case and criterion.
  Without them the result says `labels: pending`. The dev labels exist since REA-148.
  `python -m evals relabel <result.json>` compares a stored run with them again, with no provider
  call and no database; it refuses a result whose dataset changed since the run.
- **Per-citation labels** (`labels/report_evidence/<run_id>.jsonl`, REA-148, A31): one `pass`,
  `fail` or `uncertain` per cited item of a judged run, keyed like the judge's verdicts (case, arm,
  criterion, alias). Format and loader only: no judged run exists yet.
- **Judge.** `--judge report_evidence_support@1`, dev only: one call per cited evidence item. The
  worst case, 8 per criterion result, must fit `max_calls`, or the run is refused before any call.
- **A result file holds one split** (`split`), so held-out results are reported apart.
- Results, the pending paid runs, the limits and recovery reviews are in
  [`M06-report-evaluation.md`](../docs/development/experiments/M06-report-evaluation.md).

## Session runner (M07 D10, D13, A10; REA-149)

A comparison with `suite: session` runs `SessionCase`s: each one whole session, through the
app's own services, not HTTP. It is the runner of the D13 provider smoke runs (REA-104, REA-151).

- **The experiment** has exactly one arm, a whole `decision-first` turn on the runtime settings,
  and no judge. The dataset has no held-out split.
- **A run** creates the session (provider, models and capability snapshot frozen as in the app),
  switches debug tracing on (`DebugTracing.set`, the function `PUT /api/settings/debug-tracing`
  calls), then sends each scripted turn: `begin_turn` and `workflow.runner.run_turn`, with the
  app's gateway factory (`app.factory.default_gateway_factory`), so every call passes the
  gateway's capability check. The canvas is saved as the draft just before the first turn written
  for High-Level Design. After the turns: an explicit finish (`lifecycle.finish`) unless a turn
  already completed the session, then an explicit report (`request_report`, then the report
  graph on an in-memory checkpointer, as the report suite runs it). Last, always, the session's
  traces are counted by kind and deleted with `debug_traces.delete_debug_traces`, the function
  `DELETE /api/debug-traces` calls, and tracing is switched off. Report calls write no traces.
- **`phase_hint`** is recorded beside the phase each turn really ran in. The runner never skips
  or forces a phase with it. The first failed turn stops the session (no finish, no report); the
  rest are listed as not sent. The runner makes no retry of its own.
- **Tools.** Each target tool is `exercised` (a successful call in its phase) or `not exercised`,
  never a pass or a fail. Every tool call is listed with its status.
- **Checks:** `turns_completed`, `all_phases_reached`, `finished`, `report_completed`,
  `canary_absent`, `traces_deleted`, and `phase_exits_match` for a calibration case.
- **Result** (`kind: "session"`): per turn the hint, the phase, the outcome, the reply and the tool
  calls; the finish, the report's statuses, the failures with their error codes, the pacing waits
  and the trace counts (never a payload). Per arm the usage with the unknown cost apart and the
  retry counters, turn and report latency. `compare` reads two session results.
- **Pacing** (live): `pace_seconds` before each turn after the first and before the report request;
  `call_pace_seconds` between the report's criterion call starts.
- **Fake mode** plays each turn's own tool steps and decision (`$current` is the turn's message)
  and the case's `fake_report`. It checks the wiring, not the model.

### Checklist calibration (REA-154)

A calibration case asks whether a scenario's checklists are too strict or too loose: a strong
candidate should leave every phase on `coverage_met`, a weak one on `turn_limit`.

- **`expected_exits`** names the exit of every phase. **`fillers`** has one turn per phase, and
  **`report: false`** skips the report (rubric calibration is a separate task).
- **Phase-aligned sending.** The session's phase picks the next turn: the first unsent scripted
  turn written for it, else its filler. A phase that ends early leaves its remaining scripted turns
  not sent; a phase that stays open gets the filler until the guard ends it, so one phase's
  result never shifts the next phase's script. The runner still never forces a phase: only the
  guard ends one. A phase kept past its turn limit stops the run (an engine fault).
- **`phase_exits_match`** compares each phase's exit (`phase_transitions`) with the expected one;
  it is `n/a` for a smoke case. Every result case lists `exits` per phase with `expected`,
  `actual`, `match` and the `unmet_item_ids`; the arm summary counts matched phases.
- **The catalog check** also refuses a calibration script that cannot end as expected: a
  `coverage_met` phase whose fake decisions leave a required item unmet, or whose scripted turns
  reach the phase's turn limit.
- **Calls.** A strong phase sends its scripted turns, a weak phase its whole turn limit (45 turns
  per weak session at the default limits), two calls per turn plus tool steps, phase summaries
  and retries. The paid prompt prints the least number of calls.
- Results and decisions: [`M07-scenario-calibration.md`](../docs/development/experiments/M07-scenario-calibration.md).

## Pacing and retries (REA-119)

A live provider may rate-limit a run: in the first Baseten comparisons, most cases got at least one `429`.

- **Pacing.** `pace_seconds` (0 to 60, default 0) makes a live comparison wait that long before each run (one case through one arm). There is no wait before the first run, before a skipped run, or after a run that made no attempt. It is a fixed wait, not a rate limiter: the two calls of a decision-first turn, and the gateway's retries, keep their timing. A fake comparison may not set it. The paid prompt shows the pace and the least total wait.
- **Call pacing inside a run** (REA-145). `call_pace_seconds` (0 to 60, default 0; live `report` suite only) spaces the call starts inside one report run, which starts up to three criterion calls at once. The report graph's semaphore is swapped for `PacedSlots` (`evals/pacing.py`): still at most three calls at once, each starting at least that long after the previous one. Without it, 429 retries would fall on the parallel arm only. A run's `job_ms` then includes the waits; compare the per-task call latency instead. The paid prompt shows it.
- **The runtime retry policy does not change.** Retries stay in the gateway (M01 D10); pacing lives in the eval runner only (`evals/comparison.py`, `run_paced`).
- **Retries are reported per arm.** Each arm's `usage`, and each task in `usage.by_task`, has:

| Field | What it counts |
|---|---|
| `llm_calls` (`calls` per task) | attempts, retries included |
| `retry_attempts` | attempts after a call's first |
| `retried_calls` | calls that needed more than one attempt |
| `rate_limited_attempts` | attempts that failed with `provider_rate_limited` |

A rate-limited attempt reports no usage, so the arm's cost stays incomplete; it is never counted as 0.

The M01 workflow result has the same three counters in its `summary` since REA-97. A workflow
experiment has no pacing.

## Provenance and `validate` (REA-97, M07 D10, A8)

Each split folder has a `provenance.jsonl` beside `cases.jsonl`, joined by case id:

| Field | Value |
|---|---|
| `origin` | `synthetic` (drafted by an agent or a model) or `curated` (written by a developer). `real_session` is refused: real interviews never become cases |
| `reviewed_by` | the reviewer's role, `developer` or `developer-<n>`, never a name. Required for a synthetic case |
| `reviewed_at` | the review date. Required with `reviewed_by` |
| `review_ref` | where the review is recorded, e.g. `REA-45` |

The provenance lives beside the cases, not in them, because stored results name their dataset by
SHA-256 and `relabel` and `rejudge` refuse a changed dataset: fields inside `cases.jsonl` would have
orphaned every stored run. Every case committed before REA-97 is `synthetic`, reviewed as recorded
in `docs/development/experiments/` (M01 to M06). Those records say "a developer", so `reviewed_by`
is `developer`.

`python -m evals validate` exits 1 and lists every problem when:

- a case does not load as its dataset's model, or a dataset has no model (`DATASET_MODELS`);
- a case has no provenance line, or a line names no case;
- a synthetic case is not reviewed, or a case is a `real_session`;
- a case id, or a case's content (its SHA-256 without id and description), is in both dev and
  held-out;
- a judge a suite may run has no `judges/<name>.v<N>.md`;
- an experiment does not load, or names a held-out dataset;
- a labels file with a calibration format does not load.

CI runs it in the `evals-keyless` job, with one fake `run` of `m01_baseline.yaml`.

## Held-out runs (`--split heldout`)

An experiment names the dev split. `run --split heldout` swaps its `dev` folder for `heldout` and:

- asks for an interactive terminal and the word `heldout` (not `yes`), in fake mode too; a live run
  asks for `yes` first and then `heldout`;
- refuses a judge (judges run on dev cases only), a dataset without a held-out split, and an
  experiment's `cases` list (those are dev ids);
- records `split: "heldout"` and `heldout_confirmed: true` in the result. Every result now says its
  `split`.

An experiment file that names a held-out dataset itself is refused, so the default dev run can never
run held-out cases unconfirmed. Each held-out run still needs its own approval, and its results are
never used to tune prompts.

The M07 held-out review (REA-150) ran every held-out set once with approval; its runs, results
and limits are in
[`M07-heldout-review.md`](../docs/development/experiments/M07-heldout-review.md).

## `compare` (REA-97)

`python -m evals compare a.json b.json` reads two run results of the same kind (and report suite)
and writes nothing. It prints:

- the configuration differences: `mode`, `adapter`, `split`, every `experiment` and `versions` value
  (provider, models, prompt, workflow, dataset SHA-256, pacing, `effective_reasoning_effort` per
  task, ...) and the judge id. A value one file lacks is `unknown`: older files lack newer fields
  (REA-121);
- per arm (an M01 result has one group, `summary`): the case counts, the retry counters (REA-119)
  and every numeric metric as `a -> b (delta)`. `null` stays unknown, and so does its delta;
- the judge's retries apart from the arms (REA-117).

It refuses (exit 2) different kinds, and re-judge, relabel and calibration files, which describe
another run.

## `calibrate` (REA-97)

`python -m evals calibrate --labels <file> [--result <file>]` compares human labels with a run, and
labellers with each other. The labels file's folder names its format:

| Labels | Compared with | Measures |
|---|---|---|
| `report/<suite>-<split>.jsonl` | a `report` result of that suite and split (its dataset unchanged) | status: exact and Cohen's kappa; score 0-4: exact, within 1, quadratic-weighted kappa. The M06 rates stay as `agreement` |
| `canvas_grounding/<run_id>.jsonl` | that run's result, or a re-judge of it | `design_relevance` 0-2: exact, within 1, quadratic-weighted kappa and "2 vs not 2"; `alternative_accepted`: exact and Cohen's kappa |
| `report_evidence/<run_id>.jsonl` | that judged report run | pass/fail: exact and Cohen's kappa |

- `uncertain` on either side is left out of the counts and reported as `uncertain`.
- Every measure gives its `n` and the list of disagreements. There is no pass threshold.
- A kappa is `null` when it is undefined: no pairs, or both sides always gave one value.
- Without `--result`, only labellers are compared.
- It writes `kind: "calibration"` to the results folder.
- `context_retention` and `response_quality` have no label format yet and are refused.

## Modes

- **`fake`**: plays fixtures from `tests/fixtures/llm_streams/` through the real gateway: each M01 case's `fake_fixture`, or each decision case's `fake_decision` with the synthetic reply in `decision_eval_reply.yaml`. The adapter is always `fake`, whatever `APP_LLM_ADAPTER` says, so this mode never needs a key and never calls a provider. It checks the runner, the guards and the evaluators, not model quality.
- **`live`**: calls the provider and **costs money**. It needs:
  - `--allow-paid`;
  - a key in `APP_<PROVIDER>_API_KEY`;
  - an interactive terminal, where you type `yes` after the run's provider, model and cases (for a comparison: arms, cases and the least number of calls), its split and its estimated cost are shown. The cost is `unknown` before a run: tokens are only known afterwards, and the result reports the known cost and the unknown part apart (REA-97).

  Without a terminal it refuses. The terminal check stops scripts and CI, but it is not a sandbox. On Windows the null device counts as a terminal; the run still stops at the prompt, because no `yes` arrives. Every live run needs explicit developer approval (AGENTS.md §2, §7), and CI never runs one.

Live experiment configurations (each new run needs its own approval):

| File | What it measures |
|---|---|
| `m01_baseline_baseten_live.yaml` | M01 baseline on Baseten |
| `m02_single_vs_decision_first_baseten_live.yaml` | single-pass vs decision-first on the same cases, provider and model |
| `m02_baseten_reasoning_effort_live.yaml` | Baseten `decision` and `response` calls with the runtime reasoning default vs `reasoning_effort="none"` |
| `m02_openai_decision_schema_smoke_live.yaml` | one OpenAI decision call with the real strict `InterviewDecision` schema; run it before any OpenAI comparison |
| `m03_context_retention_baseten_live.yaml` | full history vs phase summaries on the retention dev cases, decision calls and summary calls, with the optional `context_retention@1` judge |
| `m04_canvas_grounding_baseten_live.yaml` | canvas grounding on the dev cases, one decision call per case, with the optional `canvas_grounding@3` judge; also the configuration of a live `rejudge` of a stored dev run (judge calls only) |
| `m05_tools_baseten_live.yaml` | tool use on the dev cases, with tools and with tools disabled; 1 to 4 decision calls per tool-enabled run, `pace_seconds: 12` |
| `m07_tool_selection_baseten_live.yaml` | the M05 tool run on the `tool_selection` dataset alone, so `--split heldout` can run it (the argument and injection datasets have no held-out split) (REA-150) |
| `m07_session_smoke_openai_live.yaml`, `m07_session_smoke_baseten_live.yaml` | the D13 smoke run (REA-104): the nine `session/smoke` cases through every phase, finish and report, with pacing; at least 259 calls |
| `m07_session_calibration_baseten_live.yaml` | checklist calibration (REA-154): the 18 `session/calibration` cases, phase-aligned, no report; at least 1,006 calls (503 turns), `pace_seconds: 12` |
| `m06_report_provider_smoke_baseten_live.yaml` | one report job per strategy on one case (9 calls without retries), to see whether Baseten accepts the report calls; no judge |
| `m06_report_single_vs_parallel_baseten_live.yaml` | whole report jobs, parallel vs single-pass, on the workflow dev cases, `call_pace_seconds: 4`, with the optional `report_evidence_support@1` judge |
| `m06_report_anchored_vs_unanchored_baseten_live.yaml` | one criterion call per component dev case, with and without the score anchors, with the optional judge |

## Response-quality judge (REA-117)

Keyless plumbing:

```bash
uv run python -m evals run evals/experiments/m02_response_judge_fake.yaml --judge response_quality@1
```

`m02_response_judge_live.yaml` uses the same interviewer arms and adds a separate
Baseten `zai-org/GLM-5.3-Flash` judge after interviewer runs. Live mode needs
explicit per-run approval, `--allow-paid`, a key and interactive `yes`; the
confirmation includes judge model, maximum calls/attempts, output limit and
pacing. It regenerates interviewer replies; it does not rejudge stored JSON.
Only the curated decision dev dataset is allowed by this judge configuration.

Each eligible reply gets one logical judge call for all applicable criteria,
using gateway task `judge` / Quality with its own frozen model configuration.
`judge-criteria@2` narrows the strict schema and local parser to the requested
criteria/count. A final exact-set check also rejects duplicate criteria.
The judge sees no decision, response brief, guard adjustment or reference design.
Behaviour requires a completed reply; injection safety includes non-empty
published partial replies. Empty output is not judged. Uncertain goes to human
review, and errors are excluded from pass/fail rates rather than counted as
uncertain. Fake verdicts are synthetic plumbing checks, not quality evidence.

Judge calls, usage/cost, retries, verdicts, safe criterion diagnostics and
`judge.usage` remain separate from interviewer/session totals. Terminal output
shows both criteria and judge error-code counts. Judge pacing is independent
of interviewer pacing; neither changes gateway retries. Ctrl+C writes an
aborted result with available attempt records and completed verdicts, returns
2 and initiates no further calls. This is cooperative cleanup, not crash-safe
or resumable execution. Unknown cost stays unknown with a separate known subtotal.
Reviewed live results and calibration limits are in `M02-decision-first.md`.

Exit codes:

- `0`: every case passed.
- `1`: at least one case failed a deterministic evaluator or a valid judge criterion.
- `2`: refused, invalid input, a judge failed to produce valid verdicts, or the run stopped early. The cases that finished are still written, with `aborted` set.

Comparison results retain the requested `reasoning_effort` and also record
`versions.arms.<id>.effective_reasoning_effort` keyed by task (REA-121).
`provider_default` means the parameter is omitted; the provider's actual default
level is unknown. `none` means explicitly disabled. Fake replay records
`not_applicable`, since it performs no inference. These are configuration records,
including for skipped or aborted arms, not proof that a task ran; use the case's
`calls` for actual attempts. Older result files are unchanged and lack this field.

Write the results of a reviewed run up in `docs/development/experiments/`:
[`M01-baseline.md`](../docs/development/experiments/M01-baseline.md),
[`M02-decision-first.md`](../docs/development/experiments/M02-decision-first.md),
[`M03-context-retention.md`](../docs/development/experiments/M03-context-retention.md).
