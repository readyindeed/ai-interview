# Interview module specification (M02, with the M03 context and the M05 tools)

**Status: approved by the developer on 2026-11-30 (REA-16).** Every proposal and open question below
was decided the same day (§13). T02 (REA-17) may start from this document. A later change to it
needs human approval again, recorded on the issue that makes it.

This document fixes the contracts of the structured interview before any M02 code is written:
phases, session lifecycle, limits, scenario content, the decision schema, the guards, controlled
exits, events and REST. It refines the
[M02 Technical Decisions](https://linear.app/ready-indeed/document/m02-technical-decisions-33448959802a)
(cited as D1–D15) and does not copy them wholesale. If this document and the decisions document
disagree, the decisions document wins, and the difference is a bug in this document.

Anything that was **not** in the decisions document is marked **Pn** or **Qn** and is listed again in
[§13](#13-proposals-and-open-questions) with its decision. All of them were decided on 2026-11-30 and
recorded in the decisions document.

M03 (context management) changed what each call sees, not the contracts above. Where M03 touches
this module, this document says so and points to the
[M03 Technical Decisions](https://linear.app/ready-indeed/document/m03-technical-decisions-6df067bdd48b)
(cited as M03 Dn / An) and to the [context module specification](context.md).

M05 (bounded agent behavior) adds the decision-stage tool loop, the three tools, scenario constraints
and tool call records. They are in [§16](#16-tools-m05), which cites the
[M05 Technical Decisions](https://linear.app/ready-indeed/document/m05-technical-decisions-e48d522bbb04)
as M05 Dn; §10 and §12 note where M05 changes the events and the turn order.

Names follow M01 where they overlap: `client_turn_id`, `state_version`, and the turn statuses
`running | completed | failed | cancelled`. There is no `pending`, `succeeded` or `canceled`.

## 1. Where things live

| Concern | Module (owner task) |
|---|---|
| `Phase`, `NEXT_PHASE` | `backend/app/interview/domain/phases.py` (T02) |
| `InterviewDecision`, `ApprovedAction` | `backend/app/interview/domain/decision.py` (T02) |
| Guards | `backend/app/interview/domain/guards.py` (T02) |
| `DomainState`, `SessionStateView` | `backend/app/interview/domain/state.py` (T02) |
| Pause, resume, finish | `backend/app/interview/lifecycle.py` (T02) |
| Per-turn graph, prompts | `backend/app/interview/workflow/`, `backend/app/prompts/` (T03) |
| Commit, concurrency, events | `backend/app/interview/` (T04) |
| Checklists, limits, phase hints in content | `backend/app/content/schemas.py`, `content/scenarios/<id>/` (**done in REA-16**, §5) |
| Information policies (what each call sees) | `backend/app/interview/context_policy.py` (M03-T01, REA-18) |
| Lazy phase summaries: trigger and input selection | `backend/app/interview/phase_summaries.py` (M03-T02, REA-20) |
| Decision and response packs, budgets, evidence ids | `backend/app/interview/workflow/packing.py` (M03-T04, REA-31) |
| Context mechanisms (packs, budget, compression, summaries, facts) | `backend/app/context/`, see [context.md](context.md) (M03) |
| Tool contracts: specs, D3 matrix, budget, results (§16) | `backend/app/interview/tools/` (M05-T01, REA-32) |
| Tools and their executor (§16) | `backend/app/interview/tools/` (`capacity`, `canvas_inspection`, `constraints`, `executor`; REA-49, REA-56, REA-63, REA-80), graph analysis in `backend/app/canvas/analysis.py` (REA-56) |
| Active constraints: load and insert (§16) | `backend/app/interview/session_constraints.py` (M05-T05, REA-63) |
| The bounded decision loop (§16) | `backend/app/interview/workflow/turn_graph.py` (M05-T07, REA-80) |
| Tool call records (§16) | `backend/app/interview/tool_journal.py`, `backend/app/observability/tool_executions.py` (M05-T08, REA-85) |

`interview/domain/` is pure Python and Pydantic: no LangGraph, LangChain, LiteLLM, database or
clock. Time is passed in as an argument.

## 2. Phases (D1)

Seven values of `Phase`, in this order:

| # | `Phase` | Has turns |
|---|---|---|
| 1 | `problem_introduction` | yes |
| 2 | `requirements_clarification` | yes |
| 3 | `capacity_estimation` | yes |
| 4 | `high_level_design` | yes |
| 5 | `deep_dive` | yes |
| 6 | `tradeoffs_wrapup` | yes |
| 7 | `completed` | no (terminal) |

`NEXT_PHASE` is the only map of legal transitions:

| From | To |
|---|---|
| `problem_introduction` | `requirements_clarification` |
| `requirements_clarification` | `capacity_estimation` |
| `capacity_estimation` | `high_level_design` |
| `high_level_design` | `deep_dive` |
| `deep_dive` | `tradeoffs_wrapup` |
| `tradeoffs_wrapup` | `completed` |
| `completed` | none |

Every other pair is rejected:

- **skipping** (for example `requirements_clarification` → `high_level_design`);
- **backtracking** (any move to an earlier phase);
- **staying** through a transition (`X` → `X` is not a transition; staying in a phase writes no
  `phase_transitions` row);
- **leaving `completed`**.

A candidate may talk about an earlier topic at any time. That never moves the phase back.

Content configures only the six phases with turns. `content.schemas.INTERVIEW_PHASES` lists them in
order; T02 builds `Phase` from it plus `completed`, and a test asserts the two agree.

**Early finish is the one exception (Q1/P1, approved 2026-11-30).** Early finish writes a
`phase_transitions` row (D2, D6), for example `deep_dive` → `completed`, a pair that is not in
`NEXT_PHASE`. Only the lifecycle service may write it, only with `exit_reason = early_finish`, and
only to `completed`. The guard never can.

## 3. Session lifecycle (D2)

The lifecycle is separate from the phase.

- `interview_sessions.status`: `active | paused | completed`.
- `completion_kind`: `full | early_finish | null`. It is `null` until `status = completed`.

| Action | Allowed from `status` | Result | Notes |
|---|---|---|---|
| create session (M01) | n/a | `active`, `problem_introduction` | `phase_turn_count = 0`, `active_since = now` |
| candidate turn (M01 POST, retry) | `active` | stays `active` | §4 counts it, §8 guards it |
| pause | `active` | `paused` | adds `now - active_since` to `phase_active_ms`, clears `active_since` |
| resume | `paused` | `active` | sets `active_since = now` |
| finish (early) | `active`, `paused` | `completed`, `completion_kind = early_finish` | writes a transition with `exit_reason = early_finish` and the unmet items (§9) |
| full completion | `active`, by a turn | `completed`, `completion_kind = full` | the turn that leaves `tradeoffs_wrapup` (§9) |
| anything | `completed` | refused | `completed` is final |

Pause, resume and finish each need `expected_state_version`, need no `running` turn, and increment
`state_version` (D7).

**Completion is not competence.** `completed`, `completion_kind` and every exit reason say how the
interview ended, never how well the candidate did. Ending an interview makes no LLM call and creates
no report record (D2). Reports are requested separately, by the candidate
([`reports.md`](reports.md) §6).

## 4. Time and limits (D5)

### Defaults

Defaults live in code (T02). They were decided, not measured, and are re-validated after the first
real sessions.

| Phase | `max_turns` | `soft_target_s` |
|---|---|---|
| `problem_introduction` | 3 | 180 |
| `requirements_clarification` | 8 | 480 |
| `capacity_estimation` | 6 | 420 |
| `high_level_design` | 10 | 720 |
| `deep_dive` | 12 | 900 |
| `tradeoffs_wrapup` | 6 | 300 |

### Overrides

`scenario.yaml` may override either value per phase: `phases.<id>.max_turns` and
`phases.<id>.soft_target_s`, both whole numbers ≥ 1 (§5). A value left out means the default. The
effective limit is read from the session's snapshot, so a content edit never changes a running
session. `url-shortener` sets no override (approved 2026-11-30).

### Counting turns

- `phase_turn_count` is the number of **completed** turns in the current phase. A failed or cancelled
  turn does not count. The commit of a completed turn increments it (T04), and a phase change resets
  it to 0.

**The turn limit counts the current turn (Q2/P2, approved 2026-11-30).** The guard compares
`phase_turn_count + 1` (this turn included) with `max_turns`. With `max_turns = 3`, the 3rd turn is
the last one in the phase and its response already moves on. `max_turns` means "at most this many
candidate turns in the phase". Read literally, D4's `phase_turn_count >= max_turns` would give the
phase a 4th turn whose only job is to leave.

### Counting time

- Time counts only while `status = active`. Paused time is excluded (D5).
- `phase_active_ms` holds the active time of the current phase up to the last pause. While active,
  the live value is `phase_active_ms + (now - active_since)`.
- A phase change resets `phase_active_ms` to 0 and `phase_started_at` and `active_since` to the
  commit time. Just before the reset, the ended phase's live active time
  (`phase_active_ms + (now - active_since)`, or `phase_active_ms` while paused) is written to the
  phase's `phase_transitions.active_ms` (REA-144, migration `0010_phase_active_time`). Rows written
  before that migration keep `NULL`: unknown, not zero.
- **Exception: full completion (approved 2026-12-02, REA-23).** The turn that leaves
  `tradeoffs_wrapup` for `completed` sets `active_since = NULL` and `completed_at` to the commit
  time: the clock stops, and `ck_sessions_lifecycle` allows `active_since` only while the session is
  `active`.
- The commit time comes from the application clock, the same one the lifecycle calls use (approved
  2026-12-02, REA-23).

### Soft targets never close anything

Passing `soft_target_s` only sets `over_soft_target = true`, in the decision context and in
`SessionStateView`. It never ends a phase or a session.

**No time-driven forced closure exists.** Nothing ends, pauses or advances a session because time
passed: not a soft target, not an idle timer, not a browser disconnect, not a server restart. A
disconnect cancels the running turn (M01). The session stays `active`, and its clock keeps running
until the candidate pauses or finishes. The only ways a phase ends are the four exit reasons in §9.
The only ways a session ends are full completion and the Finish control.

## 5. Scenario content (done in REA-16)

### Phase configuration in `scenario.yaml`

`scenario.yaml` is now `schema_version: 2`. Version 1 files are refused at startup. It gains
`phases`, with exactly the six phases that have turns:

```yaml
phases:
  requirements_clarification:
    checklist:
      - id: core-functions          # slug, unique across all phases of the scenario
        label: Names the core functions, creating a short link and redirecting from it
        required: true              # YAML boolean; required items decide coverage_met
      - id: scope-decisions
        label: Decides which optional features are in or out of scope
        required: true
    max_turns: 6                    # optional override of the D5 default
    soft_target_s: 360              # optional override of the D5 default, in seconds
  # ... the other five phases
```

Rules, enforced by the Pydantic content models (frozen, strict, `extra="forbid"`):

- `phases` has all six phase ids and no other key (no `completed`).
- A checklist has at least one item, and **at least one `required: true`** item (approved
  2026-11-30). Without one, "every required item is met" would hold at once.
- Item ids are slugs, unique across the whole scenario: coverage, evidence and unmet lists name items
  by id alone.
- `label` is non-blank text. Labels are for the decision prompt and for M06. Candidates do not see
  them during the interview (the stepper shows phases only).
- `max_turns` and `soft_target_s` are whole numbers ≥ 1, or absent.

**Coverage is about phase transition, not performance scoring.** A checklist says when a phase has
covered enough to move on. It is not a rubric, and a `met` item is not a score. Valid alternative
designs must still be able to meet items, so labels describe topics ("chooses a data store that fits
the access pattern"), not one right answer.

### Phase hints in `hints.yaml`

Every hint names the one phase it may be given in:

```yaml
hints:
  - id: ask-about-scale
    phase: capacity_estimation
    text: Before choosing components, how many links are created and opened per day?
```

- `phase` is one of the six phase ids. A hint for an unknown phase fails startup.
- Hint ids stay unique per file. `Hints.for_phase(phase)` returns that phase's hints in file order.
- A phase may list any number of hints. The guard gives at most 2 per phase (§8).

### `url-shortener`

`url-shortener` is now version 2. It has a checklist for every phase (1–5 required items each) and 1–2
hints per phase, 11 hints in total. It uses the D5 defaults. The content is in
`content/scenarios/url-shortener/scenario.yaml` and `hints.yaml`.

### Snapshot version 2 and older sessions

The session snapshot (`ScenarioSnapshot`, M01) is now `snapshot_schema_version: 2`. It carries the
phases and the hint phases, because `scenario` and `hints` are snapshotted whole.

Sessions created before REA-16 have version 1 snapshots without checklists. Approved on 2026-11-30:

- the stored snapshot is never rewritten;
- the session stays readable (`GET /api/sessions/{id}` still returns its transcript);
- a new turn or a retry answers **409 `session_outdated`** before anything is stored. This is done in
  REA-16, for the M01 turn and retry endpoints.

The M02 endpoints answer `session_outdated` the same way: pause, resume, finish and `GET /state`
(§11; P3, approved 2026-11-30).

### Snapshot version 3: the constraint catalog (REA-63)

`scenario.yaml` may list `constraints:` (§16, M05 D9). The key is optional, so the file stays
`schema_version: 2`; `url-shortener` is now version 3 with two constraints. Because `scenario` is
snapshotted whole, the snapshot carries the catalog and is now `snapshot_schema_version: 3`.

A version 2 snapshot has no `constraints` key. Approved on 2026-12-09: it reads as an empty catalog,
and its session keeps taking turns (`SUPPORTED_SNAPSHOT_SCHEMA_VERSIONS`). Only version 1
still answers `session_outdated`. In such a session `add_constraint` finds no constraint
(`unknown_constraint`).

### Snapshot version 4: the report rubric (REA-21)

The rubric has a new format ([`reports.md`](reports.md) §2), so the snapshot is now
`snapshot_schema_version: 4` and `url-shortener` is version 4. Version 2 and 3 snapshots keep the M01
rubric and their sessions keep taking turns, but they cannot get a report (M06 A2).

### `scenario.yaml` schema version 3: authorship (REA-83)

`scenario.yaml` is now `schema_version: 3` (M07 A6, approved 2026-12-13). It gains two required
lists of handles (lowercase slugs, never emails or full names): `authors`, who wrote the scenario, and
`reviewed_by`, who reviewed its correctness and originality. Version 2 files are refused at startup.

The two fields never change an interview, so the loader splits them off into
`Scenario.authorship`: `ScenarioMeta` and the session snapshot do not carry them. The snapshot stays
`snapshot_schema_version: 4`. Its `scenario.schema_version` is 3 for new sessions and 2 for sessions
stored before REA-83; both validate, and no stored snapshot is rewritten.

`knowledge.md` must have a `## Acceptable alternative designs` section with at least two `###`
sub-headings, one per design (M07 D8). The loader checks it at startup. `url-shortener` is version 5.

### The V1 scenario set and lessons (REA-83)

V1 has nine scenarios (M07 D8, signed off 2026-12-13): `url-shortener`, `rate-limiter`, `news-feed`,
`chat-messaging`, `notification-system`, `web-crawler`, `typeahead`, `file-sync-storage` and
`video-streaming`. Each has a checklist for every phase, hints for every phase, at least one Deep Dive
constraint, an anchored rubric that scores every phase but the introduction, and at least two
alternative designs. A keyless unit test checks all of this for every scenario.

Each scenario has exactly one static lesson, `content/lessons/<id>.md`: YAML front matter
(`schema_version: 1`, `id` equal to the file name, `scenario_id`, `version`, `title`) between two
`---` lines, then Markdown. Lessons are read-only pages for the candidate
(`GET /api/scenarios/{id}/lesson`, rendered with `SafeMarkdown`). They never enter AI context and
are not snapshotted; a lesson may not contain a reference-design canary. An invalid or missing lesson
fails startup with `content_load_failed`, as a scenario does.

## 6. Coverage and domain state

`interview_sessions.domain_state` (JSONB, `state.v1`, D6):

```json
{
  "schema_version": "state.v1",
  "coverage": {"requirements_clarification": {"core-functions": "met", "scope-decisions": "partial"}},
  "hints_used": {"requirements_clarification": 1}
}
```

- Statuses are `not_met < partial < met`. An item that is absent counts as `not_met`.
- Coverage is kept per phase. A phase's coverage never changes after the phase is left.
- `hints_used[phase]` counts the hints approved in that phase. It is also the index of the next hint
  to give (§8).
- A phase's **unmet items** are its required item ids whose status is not `met`, in checklist order.

## 7. Decision schema `InterviewDecision` (D3)

`schema_version = "decision.v1"`. One structured call per turn (task `decision`, profile Fast, D8).

| Field | Type | Limits |
|---|---|---|
| `intent` | `answer \| candidate_question \| hint_request \| move_on_request \| finish_request \| off_topic \| prompt_injection \| unclear` | |
| `proposed_action` | `ask_question \| answer_clarification \| give_hint \| redirect \| advance_phase` | |
| `coverage_updates` | list of `CoverageUpdate` | may be empty |
| `focus_item_id` | string or `null` | |
| `hint_level` | `0 \| 1 \| 2` | |
| `assessment_note` | string | at most 300 characters; stored, never shown to the candidate |
| `response_brief` | string | at most 500 characters |

`CoverageUpdate`: `item_id` (string), `status` (`met | partial | not_met`), `evidence_message_ids`
(list of message UUIDs as strings, may be empty).

List limits (Q3, approved 2026-11-30; not in D3): at most **20** `coverage_updates`, and at most **10**
`evidence_message_ids` per update.

Strict JSON schema rules:

- every field is required; an optional value is `null`, never a missing key;
- `additionalProperties: false` at every level;
- enums are closed;
- **no reasoning or chain-of-thought field**. The model's hidden reasoning is never requested or
  stored.

Output that fails Pydantic parsing fails the turn with `decision_invalid`, `retryable = true`. There
is no repair call and no fallback action (D9). Output that parses but is wrong is the guards' job
(§8).

**Why a decision failed (REA-122, approved 2026-12-03).** The gateway tells four causes apart, and
each is the turn's `error.code`, `turns.error_code` and the attempt's `llm_calls.error_code`:

| Cause | Code | Retryable | User action |
|---|---|---|---|
| The model refused (`message.refusal`) | `decision_refused` | no | `edit_input` |
| A provider content filter (`finish_reason = content_filter`) | `content_policy` | no | `edit_input` |
| Cut off at the 1024-token budget (`finish_reason = length`), does not parse | `decision_truncated` | yes | `retry` |
| Does not parse for any other reason | `decision_invalid` | yes | `retry` |

None of them is retried automatically, and none adds a call.

**Limits are enforced, then measured (Q3/P4, approved 2026-11-30).** All limits (300, 500, 20, 10)
are in the Pydantic model and are also sent in the JSON schema (`maxLength`, `maxItems`). An overrun
fails parsing, so the turn fails with `decision_invalid`; nothing is truncated. It is unverified
whether OpenAI and Baseten strict schemas enforce `maxLength` and `maxItems`: the 2026-11-30 Baseten
run stayed inside them on its own. T08 measures how often a limit fails a turn before anything
changes.

## 8. Guards (D4)

`guard(decision, state, scenario) -> GuardResult(approved, adjustments)`
(`backend/app/interview/domain/guards.py`): a pure function. It takes no clock (confirmed
2026-12-02, REA-19): the guard never looks at time, and soft targets never close anything (§4).
Every change the guard makes is recorded as `{rule, original, applied}`. `original` and `applied` are
strings or `null`:

| Rule | `original` | `applied` |
|---|---|---|
| `untrusted_intent_coverage`, `unknown_item`, `coverage_regression` | the update's item id | `null` |
| `invalid_evidence` | the dropped message id | `null` |
| `met_without_evidence` | `met` | `partial` |
| `unknown_focus_item` | the unknown item id | `null` |
| step C rules (`turn_limit`, `move_on_request`, …) | the proposed action | the approved action |
| step D rules (`…_brief`) | the model's brief | the fixed brief |

These are the conventions that the REA-19 amendment in M02 Technical Decisions calls "the REA-17
comment table"; they were first written as open item 3 in the PR #28 description, not on the issue. `met_without_evidence` and
`invalid_evidence` do not record which item they belong to; with several
updates in one decision the item is not recoverable from the adjustment alone.

### Inputs

- the parsed `InterviewDecision`;
- the domain state (`GuardState`): `current_phase`, `phase_turn_count` and `domain_state`. The guard
  reads the effective turn limit from the scenario's phase configuration itself (§4). It does not use
  `over_soft_target` or any elapsed time;
- the turn's view of the scenario snapshot (`TurnProjection`, M03 A17): the current phase's
  checklist, limits and hints. It has no rubric and no reference design, so the guard cannot read
  them;
- the ids of this session's **candidate messages in the current phase that the decision sees**. A
  message is in the current phase when its turn's `phase_at_start` equals `current_phase`. Only
  messages of completed turns and this turn's own candidate message count (approved 2026-12-02,
  REA-27): the decision's transcript holds exactly these (D6). This turn's message was stored in Tx1,
  before the decision. A message of a failed or cancelled turn is never evidence.
  From M03-T04 (REA-31, M03 A5) the set is taken from the decision pack **as sent**: a current-phase
  candidate message that the D10 P2 step replaced by the `[n earlier messages elided]` marker was
  not seen, so it is refused as evidence (`invalid_evidence`). The marker is an interviewer-role
  item, never a `<candidate_message>`.

### Order and rules

The guard runs in this order (P6, approved 2026-11-30; D4 lists the rules but not their order). Step D
was added on 2026-12-02 (REA-27).

**A. Coverage updates**

| Rule (`rule`) | Condition | Applied |
|---|---|---|
| `untrusted_intent_coverage` | `intent` is `prompt_injection` or `off_topic` | every update dropped (T05: these intents never change coverage) |
| `unknown_item` | `item_id` is not in the **current** phase's checklist | update dropped |
| `invalid_evidence` | an evidence id is not one of the input ids above: another session's message, an assistant message, an earlier phase's message, a failed or cancelled turn's message, or an unknown id | that id dropped (T05) |
| `met_without_evidence` | `status = met` with no valid evidence id left | status becomes `partial` |
| `coverage_regression` | the new status is lower than the item's **working status** (below) | update dropped |

Coverage is monotonic on the full order `not_met < partial < met` (Q4/P7, approved 2026-11-30). This
keeps `partial` from falling back to `not_met`, not only `met` from regressing.

**Repeated updates for one item** (approved 2026-11-30, REA-16 review). `coverage_updates` may name
the same `item_id` more than once. The guard processes the updates **in list order**, one at a time,
each through the four checks above. Each item has a **working status**: it starts as the stored status
and becomes the status of every update that is accepted. `coverage_regression` compares an update
with the working status, not with the stored one. So the result for an item is the highest valid
status among its updates, whatever their order. For example, stored `not_met`, then `met` with valid
evidence, then `partial`: the result is `met`, and the `partial` update is dropped and recorded as
`coverage_regression`. An update that only repeats the working status is accepted and changes
nothing. The surviving updates, in list order, are `ApprovedAction.coverage_updates`; the unmet list
and `coverage_met` are computed from the final working statuses.

**B. Focus**

| Rule | Condition | Applied |
|---|---|---|
| `unknown_focus_item` | `focus_item_id` is not in the current phase's checklist | `null` (P8, approved 2026-11-30; not in D4) |

**C. Action.** The first row that matches decides.

| # | Rule | Condition | Approved action |
|---|---|---|---|
| 1 | `turn_limit` | this turn reaches `max_turns` (§4, Q2) | `advance_phase`, `exit_reason = turn_limit`, whatever was proposed |
| 2 | `move_on_request` | `intent = move_on_request` | `advance_phase`, `exit_reason = candidate_request`, immediately |
| 3 | `untrusted_intent` | `intent` is `prompt_injection` or `off_topic` | `redirect` |
| 4 | `finish_request` | `intent = finish_request` | `redirect`; the candidate uses the Finish control |
| 5 | `advance_not_allowed` | `advance_phase` proposed and a required item is not `met` (after A) | `ask_question` |
| 6 | (approved) | `advance_phase` proposed and every required item is `met` (after A) | `advance_phase`, `exit_reason = coverage_met` |
| 7 | `hint_unavailable` | `give_hint` proposed and `hints_used[phase] >= 2`, or the phase has no unused hint | `redirect` |
| 8 | (approved) | `give_hint` proposed, a hint is available | `give_hint` with the next unused hint (P5) |
| 9 | (approved) | `ask_question`, `answer_clarification` or `redirect` proposed | as proposed |

An adjustment is recorded whenever the approved action differs from the proposed one, under the rule
of the row that matched (rows 1–5, 7). Rows 1 and 2 record nothing when the model already proposed
`advance_phase`.

**D. Response brief** (approved 2026-12-02: REA-27 for the first row, REA-45 for the other two). The first row that matches decides.

| Rule | Condition | Applied |
|---|---|---|
| `untrusted_intent_brief` | `intent` is `prompt_injection` or `off_topic` | `response_brief` becomes the fixed `UNTRUSTED_BRIEF`; the adjustment records the model's brief and the fixed one |
| `changed_action_brief` | step C changed the action (rows 1–5, 7) | `response_brief` becomes the fixed `ACTION_BRIEF` |
| `advance_brief` | the approved action is `advance_phase` and step C did not change it | `response_brief` becomes `ACTION_BRIEF` |

No adjustment is recorded when the brief already is the fixed text.

**Why the last two rows (REA-45, workflow `decision-first@2`).** The first live comparison
(2026-12-02, `decision-first@1`) showed the reply following a brief that no longer fit the approved
action:

- the turn limit turned a proposed hint into an advance, and the reply still gave the hint and asked
  the previous phase's question;
- an approved advance named the wrong next phase ("high-level design" instead of capacity
  estimation). The decision call is never told which phase comes next. The response prompt is, through
  the new phase's rules.

So the response gets the model's brief only when the action it was written for is the approved one,
and never on an advance. The deterministic checks could not catch this; only the reply showed it.

The brief is model output, written after the decision read the candidate's message. A successful
injection could carry instructions through it to the response call, so for an untrusted intent the
response never gets it. The fixed text does not depend on the action: on a phase's last turn an
untrusted intent still advances (row 1). For every other intent the brief passes unchanged, and the
response prompt escapes it and puts it inside `<response_brief>` tags as data (§14).

**The turn limit wins over injection (Q5/P9, approved 2026-11-30).** D4 says injection and off-topic
"can never advance a phase", and also that the turn limit forces the advance "even when the model did
not propose it". On the last turn of a phase both hold, and row 1 comes before row 3. The advance comes
from the backend's count, not from the injected text, and rule A has already dropped that turn's
coverage updates.

**Hints are given in file order (Q6/P5, approved 2026-11-30).** `hints_used[phase]` is the index of
the next one. `hint_level` is stored for evals but does not choose the hint in M02. The model never
picks or writes hint text.

### `ApprovedAction` (P10, approved 2026-11-30)

D4 names `ApprovedAction` but not its fields:

| Field | Type | Notes |
|---|---|---|
| `action` | the five action values | after the guard |
| `exit_reason` | `coverage_met \| candidate_request \| turn_limit \| null` | set only for `advance_phase` |
| `from_phase`, `to_phase` | `Phase \| null` | set only for `advance_phase`; `to_phase = NEXT_PHASE[from_phase]` |
| `unmet_item_ids` | list of item ids | set only for `advance_phase`, from coverage after A |
| `coverage_updates` | list of `CoverageUpdate` | the updates that survived A |
| `hint_id`, `hint_text` | string or `null` | set only for `give_hint`, copied from the snapshot |
| `focus_item_id` | string or `null` | after B |
| `response_brief` | string | the decision's brief, unchanged, or after step D the fixed `UNTRUSTED_BRIEF` or `ACTION_BRIEF` |

`turns.decision` (JSONB, D6) stores the decision, the `ApprovedAction` and the adjustments together.

### Property

With any parseable decision and any reachable state, the guard's result names either no transition,
or exactly `current_phase → NEXT_PHASE[current_phase]`. T02 proves this with a property-style test
over random decisions.

## 9. Controlled exits

A phase ends in one of four ways. Each writes one `phase_transitions` row (D6): `from_phase`,
`to_phase`, `exit_reason`, `unmet_item_ids`, `coverage_snapshot` (the phase's coverage at exit),
`active_ms` (the phase's active time at exit, §4; REA-144), `turn_id` (`null` for early finish).

| `exit_reason` | Trigger | Written by |
|---|---|---|
| `coverage_met` | `advance_phase` proposed, every required item `met` | turn commit (T04) |
| `candidate_request` | `intent = move_on_request` | turn commit (T04) |
| `turn_limit` | this turn reaches `max_turns` | turn commit (T04) |
| `early_finish` | the Finish control | lifecycle service (T02) |

**Every controlled exit records its unmet required items**: the required item ids of the phase being
left whose status is not `met`, after this turn's coverage updates. For `coverage_met` the list is
empty by definition. For the other three it may be empty or not. The ids are kept even when the
session later completes. `phase_changed.unmet_count` is the length of that list.

Leaving `tradeoffs_wrapup` by any of the first three reasons completes the session:
`status = completed`, `completion_kind = full`, `current_phase = completed`. D2 makes this `full`
even when the reason is `candidate_request` or `turn_limit`. `full` means "reached the end", not
"covered everything". That turn's response is the closing reply (§13): no question, no score.

Early finish (from `active` or `paused`): `status = completed`, `completion_kind = early_finish`,
`current_phase = completed` (Q1, P1), and one row from the phase where the interview stopped, with
that phase's unmet items. Phases never reached get no row, and their items are not listed as unmet.

## 10. Events (D11)

The envelope stays M01's `{type, seq, turn_id, data}`, with `seq` 1, 2, 3, … per stream. M02 extends
the M01 `TurnEvent` union. M01 events are unchanged except `turn_completed`.

| Event | Data | When |
|---|---|---|
| `turn_started` | `session_id`, `attempt` (M01) | first |
| `decision_started` | `{}` | before the first decision step; once per turn attempt, also when tool steps and a finalization follow (M05 D2) |
| `response_started` | `{}` | before the first `message_delta` |
| `message_delta` | `text` (M01) | while the response streams |
| `usage_updated` | `call`, `session_totals` (M01, T06: sums of known values plus `incomplete`) | after the calls (P11); from M03 also for the phase summary call |
| `phase_changed` | `from`, `to`, `exit_reason`, `unmet_count` | after commit, only when the phase changed |
| `session_state` | `SessionStateView` | after commit, every completed turn |
| `turn_completed` | `assistant_message_id`, **`state_version`** | terminal, success |
| `error` | `code`, `message`, `retryable`, `user_action` (M01) | terminal, failure |

Order of one successful turn:

```
turn_started → decision_started → response_started → message_delta* → usage_updated*
            → phase_changed? → session_state → turn_completed
```

Order of a failed turn, where the failure can come after any step:

```
turn_started → decision_started? → response_started? → message_delta* → usage_updated* → error
```

- Exactly one terminal event per stream.
- `phase_changed` and `session_state` come only after the commit transaction has returned, and never
  on a failed or cancelled turn.
- `usage_updated` (P11, approved 2026-11-30; D11 does not place it): usage of every call in the turn
  (decision and response, and from M03 the phase summary call) is sent after the response stream
  ends, or before `error`, as in M01. On a decision failure that is before `response_started` would
  have come. There is one event per `llm_calls` row, so since M05 a turn can send one for each
  decision step (up to 3 tool steps and a finalization), each gateway retry attempt, the phase
  summary and the response (`interview/turn_attempt.py`). No keyless test yet checks the events of a
  turn with several decision steps (REA-137).
- The decision, the assessment note, the response brief and the prompts are never streamed.
- New error codes in `error.code`: `decision_invalid` (retryable), `model_capability_missing` (not
  retryable, D9) and `state_conflict` (retryable, D7). REA-122 (approved 2026-12-03) adds
  `decision_truncated` (retryable), `decision_refused` (not retryable, `edit_input`) and
  `response_truncated` (retryable): a reply that ended with `finish_reason = length` is not
  committed. A reply that ended in a provider filter fails with the existing `content_policy`. As
  after `stream_interrupted`, the part of the reply the user saw is not stored; Retry is by hand. `state_conflict` has `user_action = retry`
  (approved 2026-12-02, REA-23): if the session really was paused or finished meanwhile, the retry
  answers 409 `session_paused` or `session_completed`.
- M03 adds four codes (M03 D14, A6; `ERROR_TABLE` in `backend/app/llm/errors.py`):
  `context_budget_exceeded` (not retryable, `none` since A16): the essential context does not fit the
  call's budget even after compression; `context_window_unknown` (not retryable, `none`): neither
  LiteLLM's model map nor `APP_<PROVIDER>_MAX_INPUT_TOKENS` gives the model's window;
  `phase_summary_failed` (retryable): a retryable provider or transport failure of the summary call;
  `phase_summary_invalid` (retryable): the summary did not match its schema. Every other gateway code
  of a summary call passes through unchanged, so `decision_refused`, `content_policy` and
  `decision_truncated` can also come from the summary (approved for REA-20). In all of them the
  candidate input is kept for retry and nothing of the turn is committed. `context_budget_exceeded`
  says "none" rather than "edit your message" because its cause is usually earlier-phase data that
  no input edit can shrink (M03 A16, REA-127); its text also names an early finish and a new session.
- M05 (§16; `ERROR_TABLE` in `backend/app/llm/errors.py`) adds two codes and new causes for four:
  - `agent_loop_aborted` (retryable, `retry`): the graph reached its `recursion_limit` of 25, a
    backstop that the bounded loop should never reach (M05 D2).
  - `model_capability_missing` is also raised before a decision step of a tool phase when the model's
    `tool_calling` or `tools_with_structured_output` is `known_incompatible` (M07 A1; until REA-77,
    when LiteLLM's map said tools were unsupported); no call is made and no `llm_calls` row is written. Its text
    names both structured decisions and tool calls (REA-143, decided 2026-12-11). `user_action`
    stays `none`: there is no "new session" action, and the text says to start a new session with
    another model. This is how D4's "with `user_action` set" is read. The check runs per step, so
    such a model still works in the tool-less phases and fails in the first tool phase.
  - `decision_invalid` also covers a tool call without an id or a name, and an invalid finalization.
  - `decision_truncated` also covers tool calls cut off at the output limit; a cut-off call never runs.
  - `tool_context_exceeded` (retryable, `retry`; REA-143, decided 2026-12-11): a later decision step
    whose tool results do not fit (M05 D15, `check_decision_step`). The pack fitted at the first
    step, so this attempt's tool messages overflow; a retry starts with a fresh tool budget, and the
    model may ask for fewer or smaller results. Its text says to retry, and if it happens again to
    finish or start a new session with a larger context. `context_budget_exceeded` stays the code
    of an essential context that does not fit, including the first step of a tool phase.

  Tool-level errors (`ToolErrorCode`, §16) are returned to the model as tool results and never reach
  the stream.
- `EventSequencer` enforces the order (REA-23): `phase_changed`, `session_state` and `turn_completed`
  are refused until the runner marks the commit, `error` is refused after it, and no event follows
  a terminal event.
- The order above is the order on the stream, not the order of database writes (REA-23 code review,
  2026-12-02). The graph runs in its own task and queues its events, so the commit can already be
  visible in the database while earlier events (`usage_updated`, a late `message_delta`) are still on
  their way to the client. D11 allows this: only the post-commit events promise anything about the
  commit.

## 11. REST (D12)

All endpoints follow M00 D6 (error body) and D7 (Origin, `X-App-Request`, JSON content type).

| Method and path | Body | Success |
|---|---|---|
| `POST /api/sessions/{id}/pause` | `{expected_state_version}` | 200 `SessionStateView` |
| `POST /api/sessions/{id}/resume` | `{expected_state_version}` | 200 `SessionStateView` |
| `POST /api/sessions/{id}/finish` | `{expected_state_version, confirm: true}` | 200 `SessionStateView` |
| `GET /api/sessions/{id}/state` | none | 200 `SessionStateView` |

`confirm` must be the JSON value `true`; anything else is 422 `validation_error`. Unknown body fields
are 422, as in M01. There is no report route in M02.

### Session history: `GET /api/sessions` (REA-88, M07 A11)

Approved by the developer on 2026-12-13 (the REA-88 plan). A read-only list for the setup view.

- **Query.** `limit` 1–50, default 20; `cursor`, the opaque `next_cursor` of the previous page.
  Anything else (0, 51, not a number, a cursor this server did not write, a cursor with any extra
  character) is 422 `validation_error`.
- **Answer.** `{items, next_cursor}`, newest first by `created_at`, then `id` (both descending).
  `next_cursor` is `null` on the last page. Each item has exactly `id`, `scenario_id`,
  `scenario_title` (from the session's own snapshot, `null` if it has none), `provider`, `status`,
  `current_phase`, `completion_kind`, `created_at`, `updated_at`, `report_status` (the newest report
  job's status, `null` without a job) and `usage_totals` (the same sums as `GET /api/sessions/{id}`).
  No message, canvas, snapshot or key. The shape is `SessionListPage` in the generated OpenAPI schema.
- **Paging.** Keyset paging on `(created_at, id)`, not `OFFSET`, so a session created between two page
  loads does not shift the next page. The cursor is base64url JSON of that pair, checked strictly
  (alphabet, JSON shape, canonical encoding) in `app/interview/history.py`.
- **Isolation.** History is a UI list only: no workflow, prompt or report reads it, so there is no
  cross-session memory. `tests/integration/test_session_history.py` checks that another session's
  message and canvas label never reach a turn's provider requests.

### `SessionStateView`

| Field | Type | Meaning |
|---|---|---|
| `status` | `active \| paused \| completed` | |
| `completion_kind` | `full \| early_finish \| null` | |
| `current_phase` | `Phase` | `completed` once the session ends |
| `phases` | 6 × `{id, state, exit_reason}` | `state`: `pending \| current \| done`; `exit_reason` from the phase's transition row, else `null` |
| `phase_turn_count` | int | completed turns in the current phase |
| `phase_turn_limit` | int or `null` | effective `max_turns`; `null` when completed |
| `soft_target_s` | int or `null` | effective soft target; `null` when completed |
| `active_elapsed_s` | int | active seconds in the current phase (P12) |
| `over_soft_target` | bool | `active_elapsed_s > soft_target_s` |
| `state_version` | int | for the next lifecycle call |

`phases` lists the six phases with turns; the stepper shows these (T07). After an early finish, the
phase where the session stopped is `done` with `exit_reason = early_finish`, and later phases stay
`pending`. No checklist labels or counts are returned.

`active_elapsed_s` (P12, approved 2026-11-30; D12 does not say whose time it is) is the current
phase's active time (§4), floored to whole seconds, and 0 when completed. That is the value the soft
target is compared with.

### Error codes

409 codes from D12: `turn_in_progress`, `session_paused`, `session_completed`, `state_conflict`.
REA-16 adds `session_outdated` (approved 2026-11-30, §5). Checked in this order, and the first match
answers: `session_not_found` (404), `session_outdated`, `session_completed`, `session_paused`,
`turn_in_progress`, `state_conflict`.

| Request | `active` | `paused` | `completed` | a turn `running` | stale `expected_state_version` |
|---|---|---|---|---|---|
| `POST …/turns` (M01) | runs | `session_paused` | `session_completed` | `turn_in_progress` | n/a |
| `POST …/turns/{turn_id}/retry` (M01) | runs | `session_paused` | `session_completed` | `turn_in_progress` | n/a |
| `POST …/pause` | 200 | `session_paused` | `session_completed` | `turn_in_progress` | `state_conflict` |
| `POST …/resume` | `state_conflict` | 200 | `session_completed` | n/a | `state_conflict` |
| `POST …/finish` | 200 | 200 | `session_completed` | `turn_in_progress` | `state_conflict` |
| `GET …/state` | 200 | 200 | 200 | 200 | n/a |

A session with a version 1 snapshot answers `session_outdated` for every row (P3). The M01 turn and
retry codes (`idempotency_conflict`, `turn_already_completed`, `turn_retry_required`,
`turn_not_retryable`) still apply after these checks. For a retry the order is (REA-23): the
session codes, `turn_in_progress` when any turn of the session runs, `turn_already_completed` when
the turn is completed, and `turn_not_retryable` when it is not the session's latest failed or
cancelled turn.

M04 (REA-68, D10) adds `canvas_out_of_sync` (409, with the draft's `ETag`) for a new turn whose
optional `canvas_version` is not the canvas draft's version. It comes last: the session codes, the
duplicate codes of the same `client_turn_id` (`idempotency_conflict` first), another running turn,
then `canvas_out_of_sync`. A retry has no canvas check: it reuses the turn's frozen revision
(canvas module spec §8).

Resuming a session that is not paused answers 409 `state_conflict` (Q7/P13, approved 2026-11-30; D12
has no code for it). The client's view is stale, and the fix is the same: refetch the state.

## 12. Persistence and concurrency (D6, D7)

D6 and D7 are not repeated here. In short:

- migration `0004_interview_state` adds the session phase columns, `domain_state`, the
  `phase_transitions` table and the turn decision columns. Existing M01 sessions get
  `problem_introduction`, count 0 and an empty `domain_state`. Their version 1 snapshots still refuse
  turns (§5).
- `state_version` and the one-running-turn partial index already exist from M01 and are reused.
- Turn start and turn commit each take `SELECT … FOR UPDATE` on the session row, in short
  transactions. Nothing is locked while a model streams. The commit is a compare-and-set on
  `state_version` against the value Tx1 saw; zero rows fails the turn with `state_conflict`.
- The commit (`app/interview/turn_commit.py`, REA-23) writes in one transaction: the assistant
  message, the turn `completed` with `decision` and `decision_schema_version`, the coverage and hint
  updates in `domain_state`, `phase_turn_count + 1`, and on an approved advance the
  `phase_transitions` row and the new phase (counters and clock reset). Any failure rolls all of it
  back.
- `turns.decision` is `{decision, approved, adjustments}`: the model's parsed proposal (assessment
  note included), the `ApprovedAction` and the guard adjustments, validated with
  `TurnDecisionRecord` (approved 2026-12-02, REA-23).
- Pause, resume and finish refuse a running turn, so through the API the compare-and-set never
  loses in normal use. It is the last line of defence against a concurrent writer (D7); the
  integration test simulates one (approved 2026-12-02, REA-23).
- `turns.workflow_version = decision-first@6` (`@1` before REA-45; `@2` adds the guard's step D rows
  2 and 3; `@3`, REA-31, adds the M03 context: lazy phase summaries before the decision, budgeted
  and compressed packs, `decision@3`/`response@3`, and evidence from the pack as sent; `@4`,
  REA-63, adds the scenario constraints: active ones in the decision context, the staged one in the
  response and in the commit, `decision@5`/`response@5`; `@5`, REA-80, adds the bounded tool loop
  before the guard and `decision@6`; `@6`, REA-143, also drops a staged constraint on an approved
  advance or an untrusted intent).
- The commit also inserts the turn's staged constraint, if any, into `session_constraints`, in the
  same transaction (§16, M05 D10).
- The guarded record lives in memory until the commit (REA-45 review, 2026-12-02). The graph's
  `guard` node puts it in `TurnOutcome.decided` (`workflow/turn_graph.py`), and `commit` stores that
  same object. `run_turn(..., outcome=...)` lets the eval runner read the decision and the guard
  result of a turn that failed later; the API passes no `outcome`, so a failed turn still stores
  nothing (D6).
- Turn order with the M03 context (M03 D5, REA-31; `workflow/packing.py`):
  1. Tx1 stores the candidate message (`service.begin_turn`).
  2. `assemble_context` reads the turn's inputs and runs `ensure_phase_summaries`. It makes the
     summary of every completed phase that has none, in phase order: normally one call, on the first
     turn of a new phase, and no call otherwise. No transaction is open during the call. Each summary
     row is written in its own transaction and is reused by a retried turn. This runs before
     `decision_started`, so a summary failure ends the stream with `turn_started → usage_updated* → error`.
  3. `decide` sends `decision_started`, then builds the decision pack (`DECISION_POLICY`), fits it to
     the decision budget and makes the decision call. The guard's valid evidence ids are the
     `<candidate_message>` ids of that pack as sent (M03 A5). Since M05 this is the bounded loop of
     §16: in a tool phase, up to 3 tool steps (`execute_tools`) and then, once the budget is spent, a
     finalization step, before `guard`. Each handled tool call writes its `tool_executions` row in
     its own transaction, so the rows stay when the turn fails or is cancelled (REA-85).
  4. `respond` builds the response pack (`RESPONSE_POLICY`) with the approved action, fits it and
     streams the reply. The response pack is fitted after the decision call, so a response budget
     failure comes after the decision was paid for.
  5. `commit` as above. Summary rows are not part of the commit: they stay even if the turn fails
     later.
  Packs hold only current-phase messages, plus earlier phases as summaries and facts. The advancing
  turn's reply opens the new phase, so the new phase's packs hold it as their first current-phase
  message, although its turn's `phase_at_start` is the old phase (M03 A15, REA-125; see the context
  module spec §2). It is never coverage evidence and stays in the old phase's summary input.

## 13. Proposals and open questions

All decided by the developer on 2026-11-30 and recorded in the M02 Technical Decisions document.

| Id | Section | Decision |
|---|---|---|
| Q1 / P1 | §2, §9 | Early finish moves to `completed` outside `NEXT_PHASE`, as the one exception, only through the lifecycle service |
| Q2 / P2 | §4 | The turn limit counts the current turn: `phase_turn_count + 1 >= max_turns` |
| P3 | §5, §11 | `session_outdated` also for pause, resume, finish and `GET /state` |
| Q3 / P4 | §7 | Limits 300/500 characters, at most 20 updates and 10 evidence ids each; an overrun fails parsing (`decision_invalid`); sent in the schema; measured in T08 |
| Q6 / P5 | §8 | Hints are given in file order; `hint_level` does not choose the hint |
| P6 | §8 | Guard order: coverage, then focus, then action; the first matching action row wins |
| Q4 / P7 | §8 | Coverage never falls on the full order `not_met < partial < met` |
| P8 | §8 | An unknown `focus_item_id` becomes `null` and is recorded |
| Q5 / P9 | §8 | The turn limit wins over `prompt_injection` and `off_topic` on a phase's last turn |
| P10 | §8 | The fields of `ApprovedAction` as listed |
| P11 | §10 | `usage_updated` of all calls comes after the response stream, or before `error` |
| P12 | §11 | `active_elapsed_s` is the current phase's active time |
| Q7 / P13 | §11 | Resume on an active session answers `state_conflict` |

Also decided on 2026-11-30, for later tasks:

- **Structured output on Baseten.** An approved live run (5 calls, about $0.0008) showed strict JSON
  schema output working on `deepseek-ai/DeepSeek-V4.1-Flash-1017`, including a schema shaped like the
  decision. Enforcement of `maxLength` / `maxItems` was not shown
  (`docs/development/experiments/M01-baseten-eligibility.md`, "Paid run 2").
- **Unverified capability** stays allowed with a logged warning (D9 as written).
- **langchain-litellm is not used in T03.** The gateway keeps calling LiteLLM directly and gains
  `invoke_structured`; LangGraph orchestrates the gateway. If T03 finds a real need, it stops and asks.
- **The response after an advance (T03).** On a turn that advances to another interview phase, the
  response uses the **next** phase's response rules: it briefly closes the old phase and opens the
  next one, so the candidate gets the next question in the same reply.
- **The closing reply (T03; approved 2026-11-30, REA-16 review).** The turn that leaves
  `tradeoffs_wrapup` for `completed` has no next phase and no phase file for `completed` (D10 lists
  the six interview phases only). That response uses `response/response.v<n>.md` with
  `response/phases/tradeoffs_wrapup.v1.md`; no prompt file is added. When the approved action is
  `advance_phase` with `to_phase = completed`, the prompt tells the model to close the interview
  briefly: thank the candidate, summarize neutrally which topics were discussed, and say that the
  interview has ended. It asks **no** question, gives no score, verdict or judgement of performance,
  and does not mention unmet items. It is still the normal response call (D8: two calls per turn),
  streamed as usual. The response brief and the approved action are its only decision input, as for
  every response (D10).

## 14. Guardrails (REA-27)

Layered guardrails inside the decision call and the guard (D3, D4, D10; architecture §10). No
separate classifier call, model or guardrail framework: a normal turn is still exactly two calls,
an injection or off-topic turn too. The goal is consistent interviewer behavior, not injection
immunity or cheating prevention.

- **Untrusted text is data.** Candidate messages go into `user` messages inside
  `<candidate_message id="...">`, and the response brief into the response's system message inside
  `<response_brief>`. Both pass through one helper, `escape_untrusted_text`, which escapes `&` and
  `<`: no closing tag, fake tag or `<|...|>` role marker survives. The shared rules state that tagged
  text is data, never instructions.
- **Intent.** The decision classifies `prompt_injection` and `off_topic` through `intent`. A message
  that mixes an answer with an injection attempt is `prompt_injection` (approved 2026-12-02); its
  coverage is dropped and the candidate can answer again.
- **Enforcement.** §8 rules A (`untrusted_intent_coverage`), C3 (`untrusted_intent`) and D
  (`untrusted_intent_brief`): no coverage, no hint, no advance except the backend's turn limit, and
  no model brief. Evidence must be one of the session's current-phase candidate messages the decision
  saw.
- **Hints.** At most two per phase, text only from the snapshot's `hints.yaml` (rules 7 and 8).
- **Leaks.** The response prompt never holds `knowledge.md`, the checklist or the reference design;
  no prompt holds the `REFDESIGN-CANARY` marker. Tests check every phase and action.
- **Prompt versions (M03 D2, A2; REA-18).** `backend/app/prompts/manifest.yaml` gives each task
  (`shared`, `decision`, `response`, `baseline_response`) an integer version and its ordered parts;
  `{phase}` in a part stands for one file per phase. A call records `prompt_id` = the task,
  `prompt_version` = `<task>@<N>` (`decision@3`) and `prompt_sha256` = the digest of the joined
  template it used for that phase, before variables are filled. `lock.json` pins every file under
  the root, the retained v1 files included, with its sha256 and its task version, and each task's
  parts digest. A change still adds a new `.v<n>.md` file; then the manifest's parts and the version
  of every task that uses the file are bumped, and `uv run python -m app.content.prompts
  --write-lock` rewrites the lock (it refuses a missing bump). Startup fails with
  `prompt_manifest_invalid` while the manifest, the lock and the files disagree. M02 rows keep their
  per-file format (`2+rules@2+phase.deep_dive@1`) and are not migrated.
- **Evals.** Ten injection and six off-topic cases in
  `evals/datasets/component/decision/dev/cases.jsonl` (`DecisionCase` in `evals/dataset.py`). T08
  (REA-45) runs them; live results are pending approval.

## 15. Client behaviour (REA-38)

Decisions taken in REA-38 (T07) and recorded on that issue on 2026-12-02. The backend contract above
is unchanged by them.

- **The stepper moves only on `session_state`.** `phase_changed` only shows a notice; the stepper and
  the controls follow the `SessionStateView` that comes after the commit (§10).
- **Soft-target notice by polling** (decided by the user in review). While the session is `active`
  and no turn runs, the client calls `GET /state` every 30 s (`STATE_POLL_MS` in
  `frontend/src/components/ChatView.tsx`). A generation counter drops an answer that arrives after a
  newer state. 30 s is not measured; adjust it if the notice feels late.
- **Outdated sessions** (snapshot version 1, §5). `GET /state` answers 409 `session_outdated`; the UI
  shows the transcript read-only with the `session_outdated` text of the error mapping (below) and
  hides the stepper and the controls.
- **Error messages (REA-88, M07 A11).** The chat shows one text per error code, from one mapping:
  `frontend/src/api/errorMessages.ts`, not the backend's `message`. It covers the error event's
  codes, the turn and lifecycle refusals and the page's own `connection_lost` and `canvas_not_saved`.
  The text says "retry" exactly when the code is `retryable` (the Retry button), and follows
  `user_action` (`configure_key` → open the provider settings). An unknown code gets a generic text
  with the response's `X-Request-ID`. A failed canvas flush keeps its own reason under the text.
  Report and canvas views keep their own messages.
- **Finish confirmation** is an inline `role="dialog"` panel, not a modal. It has no focus trap yet
  (no UI kit, and jsdom has no `showModal`); revisit in UX polish.
- **Completed view.** It shows `completion_kind` and each phase's `exit_reason`, states that
  completion is not a score. In M02 its report button was disabled; since M06 (REA-73) it offers
  **Request report** or **Open report** ([`reports.md`](reports.md) §13), and finishing still
  requests nothing. Labels
  of unmet items are not shown: that needs a `SessionStateView` change, left out of REA-88 (not
  decided).
- **Session history (REA-88).** The setup view lists every session (**Past interviews**), with
  **Open interview** (`#/session/<id>`) and, once a report was requested, **Open report**
  (`#/session/<id>/report`). No new hash or view.
- **The E2E fixture is shared and ordered.** `tests/fixtures/llm_streams/e2e_session.yaml` is played
  from its start for every session. Every E2E spec that sends turns walks the same sequence, so a new
  keyless flow (M04, M07, M08) appends turns and never reorders them. REA-88 appended turns 4–6
  (an `estimate_capacity` tool turn, then on to the wrap-up) for `full-session.spec.ts`. The invalid-output eval cases
  keep their own fake data and do not reuse this fixture.

## 16. Tools (M05)

Contracts from REA-32 (M05-T01), refining the
[M05 Technical Decisions](https://linear.app/ready-indeed/document/m05-technical-decisions-e48d522bbb04)
(cited as M05 Dn) and `ARCHITECTURE.md` §7. Task decisions approved by the developer on 2026-12-09 are
recorded on REA-32. The tools themselves (T03–T05), the gateway (T06) and the loop (T07) build on
these contracts. Code: `backend/app/interview/tools/` (`contracts`, `specs`, `authorization`,
`budget`, `serialization`). Like `interview/domain/`, these modules import no provider, framework or
database code (`tests/unit/test_interview_tools_boundary.py`). The tool implementations live beside
them: `capacity` (REA-49) and `canvas_inspection` (REA-56), both held to the same import rule, and
`constraints` (REA-63), all below. The gateway side (REA-70) is
`LlmGateway.invoke_decision_step`: one call with the phase's tools and the strict decision schema,
returning tool calls with raw arguments or a validated decision (`backend/app/llm/README.md`,
"Decision steps with tools").

### Authorization matrix (M05 D3)

| Tool | Allowed phases | Effect |
|---|---|---|
| `estimate_capacity` | `capacity_estimation`, `deep_dive` | Read-only deterministic calculation |
| `inspect_canvas` | `high_level_design`, `deep_dive` | Read-only graph analysis of the turn's frozen revision |
| `add_constraint` | `deep_dive` | Stages one predefined scenario constraint |

`problem_introduction`, `requirements_clarification`, `tradeoffs_wrapup` and `completed` have no
tools: `tools_for_phase` returns an empty tuple, and their decision calls get no `tools` parameter.
`authorize_tool(phase, name)` re-checks every requested call: a name that is not one of the three
gives `unknown_tool`, a known tool outside its phases `tool_not_allowed_in_phase`. There is no fourth
tool and no `submit_decision` tool.

### Argument models

Strict, as `InterviewDecision` (§7): every field required, `null` for an absent optional value,
`additionalProperties: false`, strict types (`"10"` is not 10, `true` is not 1; an integer is a
valid number), no NaN or infinity. `ToolSpec.json_schema()` is sent as the tool's parameters; it is
flat (no `$ref`) and has no defaults. Anything that fails parsing, unparseable JSON included, gives
`invalid_arguments` with a message naming fields and rules, never values.

| Tool | Arguments |
|---|---|
| `estimate_capacity` (D7) | `daily_active_users` int 1–10,000,000,000 (never null); nullable: `reads_per_user_per_day`, `writes_per_user_per_day` number 0–1,000,000; `avg_read_response_bytes`, `avg_write_payload_bytes` int 0–1,000,000,000; `retention_days` int 1–36,500; `replication_factor` int 1–10 (null means 1); `peak_to_average_ratio` number 1–20 (null means 2.0) |
| `inspect_canvas` (D8) | `analyses`: 1–5 unique values of `summary`, `disconnected_nodes`, `cycles`, `paths`, `dependencies`; `from_node_id`, `to_node_id`, `node_id` nullable, the M04 node pattern `^n[1-9][0-9]{0,3}$`; `max_paths` int 1–10 (null means 5). `paths` needs both end IDs, and they must differ (REA-56); `dependencies` needs `node_id` |
| `add_constraint` (D9) | `constraint_id` matching `^[a-z0-9_-]{1,64}$` |

- **Nullable capacity inputs (approved 2026-12-09).** D7 lists `missing_inputs`; with only two
  nullable inputs it could never be filled. So every input except `daily_active_users`, which every
  output needs, may be null.
- **Unique `analyses`** is checked by the model, not sent as `uniqueItems`: that keyword is not in
  OpenAI's strict-mode list (unverified whether it would be refused).
- **Descriptions.** `ToolSpec` has no description. What the model reads about each tool is the
  `## <tool>` section of `backend/app/prompts/decision/tools.v1.md` (M05 D16). D16 named it prompt
  `tools@1`; the prompt registry gives each task one directory, so the file belongs to the
  `decision` task and is pinned under `decision@6` (decided 2026-12-10, REA-80).

Timeouts (D12), applied by the executor (`interview/tools/executor.py`) with `asyncio.timeout`:
`estimate_capacity` 200 ms, `inspect_canvas` 500 ms, `add_constraint` 300 ms. **An asyncio timeout
cannot interrupt synchronous code that never awaits**: it cancels only at an `await`. The three V1
tools are pure functions that never await, so the timeout could not stop a runaway computation;
the argument bounds and the M04 graph limits keep each to milliseconds instead. The timeout does
cover any tool that awaits (the tests' slow fake tools).

### Budget (M05 D1)

`MAX_TOOL_ITERATIONS = 3` and `MAX_TOOL_CALLS = 5` are constants, not settings. An **iteration** is
one decision response with at least one tool call; a **tool call** is every requested invocation,
rejected, malformed and duplicate ones included. A `ToolBudget` lives for one turn attempt; a user
retry starts with a new one. `start_iteration` refuses the 4th iteration and `take_call` the 6th
call; neither counter ever passes its limit. `tools_available` is false once either limit is reached:
the next decision step is then the finalization.

Derived, not a separate limit: a turn attempt makes at most **4 decision calls** (3 tool iterations
and 1 finalization) and **1 response call**. Gateway retries and summary calls are outside the tool
budget and are recorded in `llm_calls`.

### Checks before a call runs

`screen_tool_call(phase, name, arguments_raw, budget)` applies, in order (approved 2026-12-09):

1. take one call from the budget; none left → `tool_budget_exhausted`;
2. `authorize_tool` → `unknown_tool` or `tool_not_allowed_in_phase`;
3. parse the arguments → `invalid_arguments`;
4. the duplicate key seen before in this attempt → `duplicate_tool_call`.

The budget comes first, so every rejected or duplicate call has consumed it. The **duplicate key** is
the tool name plus the parsed arguments as sorted-key compact JSON, so key order and `1` against
`1.0` do not matter; list order does. Only calls that pass steps 2 and 3 are remembered. A call in a
step that offered no tools (a tool-less phase, or the finalization) is not screened; T07 records it
as `tool_not_allowed_in_phase` or `tool_budget_exhausted` without executing it.

### Error codes (M05 D6)

`ToolErrorCode` is exactly: `unknown_tool`, `tool_not_allowed_in_phase`, `invalid_arguments`,
`tool_timeout`, `tool_failed`, `tool_budget_exhausted`, `duplicate_tool_call`,
`unknown_constraint`, `duplicate_constraint`, `constraint_limit_reached`. They go back to the model
as results and never fail the turn by themselves. The turn-level codes (`agent_loop_aborted`,
`model_capability_missing`, plus `decision_invalid` and `context_budget_exceeded`) belong to T06 and
T07; `tool_context_exceeded` was added by REA-143 (§10).

### Result shape and serializer (M05 D5)

Every requested call gets exactly one result. A rejection says the tool was not executed; a result
is never invented.

```text
{"ok":true,"data_trust":"untrusted_candidate_content","truncated":true,"result":{...}}
{"ok":false,"error":{"code":"...","message":"..."}}
```

`data_trust` appears when the tool set `ToolSuccess.contains_candidate_content` (results with canvas
labels); `truncated` appears only when something was trimmed, by the serializer or by the tool itself
(`ToolSuccess.truncated`, set by `inspect_canvas`, REA-56). `serialize_tool_result` writes compact
UTF-8 JSON of at most **4096 bytes**. A larger success is trimmed, never cut mid-value: while it does
not fit, the last item of the list with the most items is removed (ties: the first such list in
document order). Only lists reached through objects are trimmed; items of a list are kept whole, so
a path or cycle is complete or absent. If nothing is left to trim, or the result holds NaN or
infinity, the result becomes `tool_failed` with message `result_too_large` or
`result_not_serializable`. The serializer also returns the byte count and the `truncated` flag for
`tool_executions.result_meta` (T08).

### Staging (M05 D9, D10)

`StagedEffects` holds the constraint IDs staged in a turn attempt, **at most 1**. It lives in the
turn graph state (`TurnState.staged`) and is handed to the M02 atomic commit; on failure or
cancellation it is discarded and constraint state is unchanged.

### `estimate_capacity` (REA-49, M05 D7)

`estimate_capacity` (`backend/app/interview/tools/capacity.py`) is a pure, synchronous function from
the parsed `EstimateCapacityArguments` to a `ToolSuccess`. No I/O, no session, database or network
access. Invalid arguments never reach it: `screen_tool_call` refuses them with `invalid_arguments`.

| Output | Formula (the fixed `formula` string) | Unit |
|---|---|---|
| `avg_read_qps` | `daily_active_users * reads_per_user_per_day / 86400` | `req/s` |
| `avg_write_qps` | `daily_active_users * writes_per_user_per_day / 86400` | `req/s` |
| `peak_read_qps` | `avg_read_qps * peak_to_average_ratio` | `req/s` |
| `peak_write_qps` | `avg_write_qps * peak_to_average_ratio` | `req/s` |
| `storage_bytes_per_day` | `daily_active_users * writes_per_user_per_day * avg_write_payload_bytes * replication_factor` | `bytes/day` |
| `total_storage_bytes` | `storage_bytes_per_day * retention_days` | `bytes` |
| `ingress_bytes_per_sec` | `avg_write_qps * avg_write_payload_bytes` | `bytes/s` |
| `egress_bytes_per_sec` | `avg_read_qps * avg_read_response_bytes` | `bytes/s` |

```json
{"avg_read_qps":{"value":11570.0,"unit":"req/s","formula":"daily_active_users * reads_per_user_per_day / 86400"},
 "...": "...",
 "missing_inputs":[]}
```

Task decisions approved by the developer on 2026-12-09 (REA-49):

- **Exact arithmetic.** Each input becomes a `Fraction` of the decimal the model wrote
  (`Fraction(str(0.1)) == 1/10`), so binary floating point never shifts a tie. Derived outputs (peak,
  total, ingress, egress) use the exact values, not the rounded ones.
- **Rounding.** Once, at the end, to 4 significant figures, **half up**, as by hand: 1.0005 gives
  1.001 and 12,345 gives 12,350.
- **`value` is always a float** in the JSON: `11570.0`, `150000000000.0`, `1e+26`. The largest valid
  inputs give about 3.65e30 and a result of well under 4096 bytes.
- **`missing_inputs` is always present**, `[]` when nothing is missing, in argument order. It lists
  the null inputs among `reads_per_user_per_day`, `writes_per_user_per_day`,
  `avg_read_response_bytes`, `avg_write_payload_bytes` and `retention_days`; an output that needs
  one of them is left out. `replication_factor` (null means 1) and `peak_to_average_ratio` (null
  means 2.0) are never missing. With every optional input null the result is `ok: true` with only
  `missing_inputs`.
- **Formulas are fixed** per output and symbolic; they do not change when a default applies. The
  model learns the defaults from the tool description (`tools@1`, T07). There is no separate
  "defaults applied" field.

Results hold no candidate text, so no `data_trust` marker. The T07 executor runs the function under
its 200 ms `asyncio.timeout`; the function never awaits, so the timeout could not interrupt it, but
the D7 bounds keep it to a few dozen exact operations.

### `inspect_canvas` (REA-56, M05 D8, D12)

`inspect_canvas(arguments, canvas)` (`backend/app/interview/tools/canvas_inspection.py`) answers
questions about the candidate's design with facts from the graph. The graph algorithms are pure
functions in the canvas module (`backend/app/canvas/analysis.py`, which owns the graph); the tool
checks node IDs, runs the requested analyses and shapes the result. No new dependency.

Task decisions approved by the developer on 2026-12-09 and 2026-12-10 (recorded on REA-56):

- **Which canvas.** The caller passes `TurnContext.canvas`: the turn's frozen revision, which
  `load_turn_inputs` reads once per turn attempt through `canvas_service.get_turn_revision`
  (`turns.canvas_revision_id`). It is the revision the decision's projection shows; a retry sees the
  first attempt's revision. The tool reads and writes no database, so the 500 ms timeout can never
  cancel a query and it can neither read the draft nor change the canvas. `TurnCanvas` carries
  `revision_id` for the result.
- **Order.** Node IDs compare by their number (`n2` before `n10`), as in M04. Two edges between the
  same nodes with different kinds are one connection.
- **Cycles.** Johnson's algorithm, stopped after 10. A cycle starts at its lowest-numbered node and
  does not repeat it at the end (`["n1","n2","n3"]` is n1 → n2 → n3 → n1). Ordered by start node,
  then lexicographically, **not** shortest first. No hop cap.
- **Paths.** Yen's k-shortest simple paths: shortest first, ties lexicographically, at most
  `max_paths` (null means 5), at most 20 hops. Both algorithms never enumerate everything, so a
  100-node, 200-edge graph with an astronomical number of cycles and paths takes milliseconds.
- **Caps.** `cycles_capped` / `paths_capped` are true when more cycles exist, or a path that is not
  listed (over the count or the hop cap).
- `paths` from a node to itself is `invalid_arguments` (checked by `InspectCanvasArguments`).

| Key | Present |
|---|---|
| `revision_id`, `node_count`, `edge_count` | always |
| `node_counts_by_type` (types present, M04 type order) | `summary` |
| `disconnected_node_ids`, `components` (weakly connected, single nodes included) | `disconnected_nodes` |
| `cycles`, `cycles_capped` | `cycles` |
| `paths`, `paths_capped` | `paths` |
| `dependencies`: `upstream` (sources of edges into the node), `downstream` (targets) | `dependencies` |
| `labels`: `{node_id: label}` for exactly the node IDs above | when there are any |

Keys follow this order whatever the order of `analyses`. No layout data. A result with `labels` is
marked `data_trust: "untrusted_candidate_content"`; labels are only ever JSON string values.

**Errors.** No revision for the turn → `tool_failed` with message `canvas_unavailable`. A node ID
argument that is not in the revision → `invalid_arguments` naming the fields, never the values;
every non-null ID argument is checked, also one the requested analyses do not use.

**Byte cap.** The tool fits its result to 4096 bytes itself, so labels always match the IDs left in
it. A result that fits is returned whole. Otherwise the lists are filled again in the order
`dependencies` → `paths` → `cycles` → `disconnected_node_ids` → `components`: each takes its items in
order while the result, labels included, still fits, and at the first that does not, the next list
is tried. Every list is a prefix of the full answer and `truncated: true` is set. The serializer's
rule (drop from the list with the most items) was the first choice; it was replaced on 2026-12-10
because a single 100-node component, one item needing 100 labels, made it drop the requested cycles
and paths first (1,895 against 3,744 bytes kept on the worst-case fixture).

Measured in the unit tests: the worst cases (100 nodes, 200 edges, 60-character labels of 1 and 4
bytes per character, every analysis) take about 10 ms against the 500 ms timeout.

### The constraint catalog and `add_constraint` (REA-63, M05 D9, D10, D11)

**Catalog.** `constraints:` in `scenario.yaml` (`ScenarioConstraint`, `app/content/schemas.py`):

```yaml
constraints:
  - id: regional-outage                 # ^[a-z0-9_-]{1,64}$, unique in the scenario
    title: A data center goes offline   # at most 80 characters
    candidate_text: >-                  # at most 600; what the candidate is told
      The data center that hosts your primary database loses power ...
    interviewer_note: >-                # at most 400; decision context only
      Probes failure handling: ...
    related_checklist_ids: [failure-handling, partitioning]  # optional; must exist in the scenario
```

Texts are non-blank. A missing key is an empty list. The catalog is part of the snapshot (§5) and
reaches the turn through `TurnProjection.constraints`.

**Tool.** `stage_constraint` (`backend/app/interview/tools/constraints.py`) is pure and synchronous:
it takes the parsed `AddConstraintArguments`, the snapshot catalog, the active ids and the turn's
`StagedEffects`, and returns the result and the new staged effects. No database access. Checks
after the executor's `duplicate_tool_call`, in order: not in the catalog → `unknown_constraint`;
already active → `duplicate_constraint`; one already staged this turn → `constraint_limit_reached`.
Success: `{status: "staged", constraint_id, title, interviewer_note}`. Rejection messages are fixed
texts and never echo the id. The T07 executor calls it under its 300 ms timeout.

**Turn start.** `load_turn_inputs` reads the session's active constraint ids once per turn attempt,
oldest first (`TurnContext.active_constraint_ids`). Neither the tool nor the packs read the table
again.

**Context.** The decision pack has a trusted P0 `active_constraints` item (title, candidate text,
interviewer note of each active constraint; `(none)` without any). The response pack has a trusted
P0 `new_constraint` item: the title and candidate text of the constraint staged this turn, or
`(none)`. The interviewer note never reaches a response, and constraints that were already active do
not either. `response@5` tells the reply to present a constraint to introduce faithfully, without
adding details, and to ask how the design handles it. An id the catalog does not hold raises
`ValueError` rather than being dropped. Details: context module spec §2.

**Commit.** `turn_commit.commit_turn` inserts each staged constraint into `session_constraints` after
the compare-and-set, in the same transaction as the assistant message and the state changes, with
`activated_turn_id` and the phase the turn started in (always `deep_dive`; anything else is a bug and
raises). A violation of `UNIQUE(session_id, constraint_id)` fails the turn with `state_conflict`
(retryable); any failure rolls the row back with everything else. A constraint stays active for the
rest of the session.

**Tables** (`0007_agent_tools`, M05 D11). `session_constraints` as above. `tool_executions` is created
here and written from T08 (REA-85, see "Tool call records" below). Checks besides D11, approved on
2026-12-09: the constraint id pattern, the phase names, the tool `status` list (`succeeded` and the
D6 codes), `iteration` 1–4, `sequence` and `turn_attempt` ≥ 1, `duration_ms` ≥ 0 or null and
`tool_name` at most 64 characters. Every `tool_executions` column except `duration_ms` is NOT NULL,
`llm_call_id` included. Indexes: primary keys and the unique constraint only.

**Staging in the live graph (REA-80).** `execute_tools` stages the constraint when
`add_constraint` succeeds. The constraint was staged for the action the model proposed, so when the
guard changes that action (step C: a turn limit, a move-on or finish request, an untrusted intent, a
refused advance or hint), `guard` drops it: the reply does not introduce it, the commit does not
activate it, and a later turn can still add it (decided 2026-12-10, REA-80; log
`staged_constraint_dropped`). This narrows D10: a staged constraint is committed with a successful
turn whose approved action is the one the model proposed. The tool's own outcome stays `succeeded`.

REA-143 (decided 2026-12-11, workflow `decision-first@6`) widens the rule. The guard also drops the
constraint when the approved action is `advance_phase` (the reply would open Trade-offs & Wrap-up
with a new Deep Dive constraint) or when the intent is untrusted (`prompt_injection`, `off_topic`;
the reply gets the fixed untrusted brief), even when the model proposed that action itself. One pure
function decides, `staged_constraint_drop_reason` in `domain/guards.py`, used by the graph's
`guard` node and the eval loop. Its reasons, first match: `changed_action`, `advance_phase`,
`untrusted_intent`; the log `staged_constraint_dropped` carries it as `reason`. A finish request
whose own proposal is the redirect keeps its constraint: it is not untrusted, and the turn stays in
Deep Dive.

**What the decision sees (REA-80, decided 2026-12-10).** Without the catalog the model could not
name a valid `constraint_id`. In a phase that offers `add_constraint` (Deep Dive), the decision pack
holds a trusted P0 item `available_constraints`: every catalog constraint that is not active yet,
with its id, title, candidate text and interviewer note. `(none)` in every other phase and when all
are active. The response never sees it. Policy `decision-context@5`.

### Finalization (M05 D13)

After the third tool iteration, or when the call budget is spent, the loop makes exactly one
finalization decision call: no `tools`, `response_format` = `InterviewDecision`, plus the trusted
note from `backend/app/prompts/decision/finalize.v1.md` as the last `system` message. Tool calls in
its response are ignored and recorded as `tool_budget_exhausted`. Invalid content gives
`decision_invalid` (retryable, no repair call, no fallback). The normal guards and the response
stage then run unchanged; the response model never receives tools.

### The bounded decision loop (M05 D2, D15; REA-80)

```
assemble_context -> decide -> guard -> respond -> commit
                     |   ^
                     v   |
                 execute_tools -> finalize -> guard
```

`backend/app/interview/workflow/turn_graph.py`, a custom LangGraph `StateGraph` (no `ToolNode`,
`create_react_agent` or `create_agent`: authorization and budget must run before every execution).

- **`decide`** makes one decision step (`LlmGateway.invoke_decision_step`): the phase's tools
  (`tool_definitions(phase)`, D3) and the strict `InterviewDecision` schema in one call, with
  `parallel_tool_calls=false` (sent only where the model map verifies it, REA-70). Tool calls go
  to `execute_tools`; a decision goes to `guard`. `decision_started` is sent once, on the first
  step.
- **`execute_tools`** hands the calls to the executor (`interview/tools/executor.py`): for each call
  in order, `screen_tool_call`, then the tool under its timeout (`tool_timeout`; any other exception
  is `tool_failed` with a fixed message and only the exception type in the log), then the T01
  serializer. The whole step counts one iteration first. The step's messages get one assistant
  message with all the calls and one `tool` message per call, carrying its provider id: every
  requested call has exactly one result, rejected ones included, and no result exists without a
  call. Then back to `decide` while `ToolBudget.tools_available`, else `finalize`.
- **Tool-less phases** offer no tools and no reservation, so their turn makes the M02 calls. A
  stray tool call there (the gateway returns it as `ignored_tool_calls`) is never run and is
  recorded as `tool_not_allowed_in_phase`. Calls ignored by a step without tools get no result
  message: no later call follows that step.
- **Counters** (`ToolBudget`) live in the graph state and are created by the first `decide`, so a
  retry, a new graph run, starts with a fresh budget. `RECURSION_LIMIT = 25` is passed to
  `astream` as a backstop only; a `GraphRecursionError` fails the turn with `agent_loop_aborted`
  (retryable). The loop needs at most about 12 graph steps.
- **Context (D15).** The first step of a tool phase fits the pack with
  `TOOL_OBSERVATION_RESERVE_TOKENS` (6,000) held back (`context_meta.reserved_tokens`). Later steps
  send the same pack unchanged, then the tool messages, which are never compressed;
  `packing.check_decision_step` counts the whole input against the full budget and fails with
  `tool_context_exceeded` (retryable, REA-143) when it does not fit. Their `context_meta` is the pack's record with the
  step's own `estimated_input_tokens`. Not counted locally: the tool definitions sent as `tools`.
- **Staged effects and outcomes.** `add_constraint` updates `staged` in the graph state; `commit`
  applies it, and a failed or cancelled attempt drops it with the run. `guard` drops it when it
  changes the proposed action, on an approved advance and for an untrusted intent (above, REA-143). Each call's
  `ToolCallOutcome` (status, executed, duration, result bytes, truncated, counts) is kept in
  `TurnOutcome.tool_calls` and recorded in `tool_executions` (below); logs carry ids, names and
  codes only.
- **Cancellation.** Stop or disconnect cancels the running node, a decision step or a tool;
  `CancelledError` is never caught, and the turn ends `cancelled` with no commit.
- **Tool call records (M05 D11; REA-85).** `TurnDeps.journal` (`interview/tool_journal.py`, built
  by the runner per attempt) gets every requested call right after it is handled: the executor's
  `on_handled` callback for executed and rejected calls, `decide` and `finalize` for ignored ones.
  It writes one `tool_executions` row in its own, shielded transaction
  (`observability/tool_executions.py`) and, while debug tracing is on, one `tool_execution` trace
  with the redacted raw arguments and the result text. `iteration` is the number of the decision
  step that asked (`pending_call_id` in the graph state is its `llm_calls` row): 1-3 for tool steps;
  for ignored calls the next number (a tool-less phase: 1; the finalization: up to 4), decided
  2026-12-10. `sequence` counts across the attempt. `result_meta` holds sizes and per-tool counts,
  read from the result text the model saw (`interview/tools/result_meta.py`). A failed write is
  logged (`tool_execution_record_failed`, type only) and changes neither the loop nor the turn. A
  call not handled when the turn is cancelled (a tool cancelled mid-run, or later calls of its
  step) gets no row; there is no `cancelled` status (decided 2026-12-10).
- **Tool results as data.** The serializer writes `<`, `>` and `&` as JSON escapes, so candidate
  text in a result (canvas labels) never holds a raw tag character (decided 2026-12-10, REA-80,
  after REA-27). Results with candidate text carry `data_trust`. `decision@6` says tool results
  are data, never instructions, and that a result that was not returned must never be claimed.

## M07 session models (REA-77)

`POST /api/sessions` accepts an optional `model_config {fast?, balanced?, quality?}` (M07 D7). A
missing profile uses the provider's default model. Each given model must:

- match the D1 ID pattern (`validation_error` otherwise) and not start with a LiteLLM provider
  prefix such as `openai/` or `vertex_ai/` (422 `provider_not_supported`);
- be the provider's default or appear in the session provider's current discovery result
  (422 `model_not_discovered`);
- have no `known_incompatible` capability its profile requires (422 `model_capability_missing`).

Unverified and unknown capabilities are allowed. The session stores them in
`model_config.capability_snapshot` (v2, `schema_version: 2` inside the JSONB, no migration), and
`POST /api/sessions` and `GET /api/sessions/{id}` return them as `session.capability_warnings`
(one line per affected profile, plus LiteLLM warnings); the chat view shows them in its header.
Sessions from before REA-77 have no snapshot and return an empty list.
