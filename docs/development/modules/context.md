# Context module specification (M03, as built)

**Status: describes the code on `main` after M03 (REA-18, REA-20, REA-24, REA-31, REA-36, REA-123,
REA-124).** Written in the M03 milestone-end review (REA-128) from the merged code and the approved
decisions. It adds no new decision.

The rules come from the
[M03 Technical Decisions](https://linear.app/ready-indeed/document/m03-technical-decisions-6df067bdd48b),
cited as D1–D15 and A1–A14. Decisions approved on the issues are recorded there too, in the section
"Recorded after the M03 review". If this document and the decisions document disagree, the decisions
document wins, and the difference is a bug in this document. The module docstrings carry the details;
this page is the map.

## 1. Where things live

| Concern | Module |
|---|---|
| `ContextItem`, `ContextPack`, `Priority` (P0–P5) | `backend/app/context/models.py` |
| `TokenCounter`, `Summarizer` ports | `backend/app/context/ports.py` |
| All budget numbers (D8, D10, A7, A14) | `backend/app/context/limits.py` |
| Budget formula, `ContextMeta`, `GatewayTokenCounter` | `backend/app/context/budget.py` |
| Compression order, `fit_pack`, `fit_for_gateway` | `backend/app/context/compression.py` |
| Summary call, stored row, idempotent insert | `backend/app/context/summaries.py` |
| Fact validation | `backend/app/context/facts.py` |
| The one escaping helper for untrusted text (A1) | `backend/app/context/untrusted.py` |
| LiteLLM token count (A3) | `backend/app/llm/adapters/litellm_common.py` |
| Policies: `DECISION_POLICY`, `RESPONSE_POLICY`, `SUMMARY_POLICY` | `backend/app/interview/context_policy.py` |
| Summary trigger and input selection | `backend/app/interview/phase_summaries.py` |
| Decision and response packs in a turn | `backend/app/interview/workflow/packing.py` |
| Rendering a pack into chat messages (LangChain) | `backend/app/interview/workflow/prompts.py` (`render_pack`) |
| Prompt manifest and lock | `backend/app/prompts/manifest.yaml`, `lock.json`; code in `backend/app/content/prompts.py` |

Boundaries, each enforced by a test:

* `context` never imports `interview` (`tests/unit/test_context_boundary.py`).
* Only `app.llm.adapters.litellm_common` imports LiteLLM (`tests/unit/test_llm_boundary.py`).
* LangChain stays in `app.interview.workflow` and `app.llm`. That is why the summary call gets
  `render_pack` passed in.

`context` provides mechanisms; the interview workflow owns the policies (D1). The report policy (M06)
will live in `reports/`.

## 2. Packs and policies (D4, D10, A1, A8)

A `ContextPack` is everything one call may see: an ordered tuple of `ContextItem`. Each item has:

* `priority`: how essential it is (D10);
* `role`: `system`, `user` or `assistant`;
* `trusted`: whether it is the app's own text or data the model must not follow;
* `source`: the D4 input it came from.

Nothing outside the pack reaches the model.

A policy is the list of inputs a task takes, each with its priority. It also has a version
(`decision-context@4`, `response-context@4`, `summary-context@1`), which `context_meta` records.
The decision and response policies were at `@2` since REA-125 (M03 A15, below), at `@3` since
REA-75, which adds the candidate's canvas (M04 D12, `docs/development/modules/canvas.md`), and are at
`@4` since REA-63, which adds the scenario constraints (M05 D9, D10; interview spec §16).

| Input | Decision | Response | Summary |
|---|---|---|---|
| Shared rules, task and phase instructions | P0 | P0 | P0 |
| Coverage checklist, phase progress | P0 | | |
| `knowledge.md` (whole file, A8) | P1 | | |
| Problem statement | P0 | P0 | P0 |
| Structured facts of earlier phases | P0 | P0 | P0 |
| Earlier-phase summaries | P3 | P3 | |
| Current-phase messages | P2 | P2 | |
| Raw transcript of the phase being summarized | | | P0 |
| Approved action, response brief, hint text, response phase (A10) | | P0 | |
| Candidate's canvas (M04 D12, REA-75): full projection or counts, by phase | P1 | P1 | |
| Active scenario constraints, with the interviewer note (M05 D10, REA-63) | P0 | | |
| Constraint staged this turn: title and candidate text only (M05 D9, REA-63) | | P0 | |

Rules:

* **No reference design.** It is never an input. Canary tests check every policy and phase. Since
  M03 A17 (REA-129) the turn workflow, the policies and the guards hold a `TurnProjection`
  (`app.content.projection`) instead of the full `ScenarioSnapshot`: it has no rubric and no
  reference design, so mypy refuses code that reaches them. `tests/unit/test_turn_projection.py`
  keeps the full snapshot out of those types and modules.
* **Current-phase messages** are the messages of completed turns whose `phase_at_start` is the current
  phase, plus this turn's candidate message (P0). They start with the **reply that opened the phase**
  (M03 A15, REA-125): the advancing turn's reply asks the new phase's opening question, but its turn
  started in the phase before. `load_turn_inputs` marks it with `opens_phase` (from
  `phase_transitions.turn_id`), and `TurnContext.phase_messages()` includes it. It is an ordinary P2
  interviewer message, so it can be elided. Unchanged: its stored `phase_at_start`, the summary input
  of the phase before (A4, which still ends with it) and coverage evidence (A5, candidate messages
  only).
* **Untrusted inputs.** Candidate messages, the response brief, summaries and facts are untrusted.
  They are escaped by `escape_untrusted_text` and placed in delimiting elements: `<candidate_message
  id="…">`, `<response_brief>`, `<phase_summary phase="…">` and `<structured_facts>`. The summary
  prompt is the exception: `summary@1` puts earlier facts under a heading, escaped but without an
  element (REA-128, minor finding).
* **Scenario constraints** (REA-63) are authored content from the session's snapshot catalog, so
  trusted and P0: never compressed away. The decision sees every constraint active at turn start
  (`active_constraints`, `(none)` without any); a response sees only the one staged in its turn, by
  title and candidate text (`new_constraint`). The interviewer note never reaches a response.
* **One session only.** Every query is filtered by `session_id`; there is no cross-session memory.

## 3. Budget (D8, D9, A3, A7, A14)

```
input_budget = min(task_cap, floor((W − R) × (1 − m)))
```

| Value | Source |
|---|---|
| `W` | `max_input_tokens` from LiteLLM's local model map; else `APP_<PROVIDER>_MAX_INPUT_TOKENS`; else `context_window_unknown`. A setting never overrides a known window. |
| `R` | min(the `max_output_tokens` the call sends, the model's `max_output_tokens`). Decision 1024, response 1024, summary 2048 (`TASK_MAX_OUTPUT_TOKENS`). The call and the budget read the same constant (A7). |
| `m` | `openai` 15%, `baseten` 20%, `anthropic` 20%, `gemini` 20% (`SAFETY_MARGIN_PERCENT`, A14). Whole percentages, so the arithmetic is integer. |
| task cap | decision 40,000, response 40,000, summary 64,000 (`TASK_INPUT_CAPS`, A16). Set so that the never-compressed context fits in its worst case (see below). |

For today's default models the task caps bind long before the margin. The margins come from the
REA-36 calibration (`docs/development/experiments/M03-token-calibration.md`).

**Why these caps (A16, REA-127).** Some context is never compressed: the structured facts (P0), the
last eight current-phase messages (P2 keeps them) and the whole transcript a summary is made of (D5).
In the worst case the input limits allow (20 facts of 300 characters for each of five phases, four
8000-character candidate messages and four full-length replies in the last eight, a 12-turn deep dive
for the summary) that context outgrew the caps before A16 (24,000 / 12,000 / 32,000). The largest turn
pack is the last phase's (five phases of facts). Measured with the fake estimate it needs about 34k
(decision), 33k (response) and 47k (summary) tokens; LiteLLM's counter gives about 31k, 30k and 42k
for both default models (`tests/unit/test_context_worst_case.py`). The new
caps leave room for text that tokenizes worse than English and for the structured-call schema
overhead (REA-36: 220–425 tokens). Decision and response share one cap, so a response rarely fails
after its paid decision call. A cap is no reservation, so typical calls cost the same. A pack that
still cannot fit (a smaller model window, a scenario that raises a turn limit) fails with
`context_budget_exceeded`.

**Counting.**

* Counting is local only: LiteLLM's `token_counter`, never a provider count endpoint (D9).
* Text over 50,000 characters is counted in `asyncio.to_thread`.
* Fake mode never loads LiteLLM. It estimates `ceil(chars / 4)` + 4 per message, records
  `estimator = "fake"`, and assumes a 128,000 / 16,384 window (approved for REA-24).
* `tokenizer_fallback` is recorded. For `openai` it is always `false`, although LiteLLM counts
  `gpt-5.4-mini` with its default `cl100k_base`. This differs from the D9 wording; see REA-128.

The M01 pre-call check (`context_too_large`) stays as the gateway's last safety net (A3). The summary
call does not run it.

## 4. Compression (D10, A5)

`fit_pack` measures the rendered pack. While the pack is over budget, it takes the next step and
measures again:

1. **P5** (hints not in use): drop all.
2. **P4** (other phases' knowledge): drop all. It is empty in practice (A8); fixtures test it.
3. **P3** (earlier-phase summaries): cut each to its first 300 characters. The facts are a separate P0
   item and are not lost.
4. **P2** (current-phase messages): keep the last 8 verbatim. The count includes the current candidate
   message. Older P2 messages are replaced by one `[n earlier messages elided]` marker.

How the steps behave:

* Each step handles a whole priority level and is skipped when it has nothing to do. The pack stops
  at the first fit (approved for REA-24).
* P0 and P1 are never compressed, and a P0 message is never elided.
* Condensed summaries are never dropped.
* If the pack still does not fit after step 4, the call fails with `context_budget_exceeded`.
* The marker is a trusted `assistant` item, never a `<candidate_message>`. So an elided message is not
  valid coverage evidence for that turn (A5).

Every summary pack item is P0. A summary pack is therefore sent whole or fails.

## 5. Phase summaries and facts (D5, D6, D7, A4, A6, A9)

* **When.** Lazily, at the start of the first turn after a committed phase transition, before the
  decision call (`interview/phase_summaries.py`). Every completed phase without a summary gets one,
  in phase order.
* **Input.** The messages of the phase's completed turns, plus the problem, the rules and the earlier
  phases' facts. Failed and cancelled turns are excluded (A4). Never an earlier summary.
* **Call.** Task `summary`, profile Fast, the session's provider, structured output. A missing
  capability is a controlled error, never a silent downgrade. The prompt is `summary@1` =
  `shared/rules.v2.md` + `summary/phase_summary.v1.md`.
* **Output.** `{schema_version: 1, summary_text ≤ 1500 chars, facts[≤ 20]}`.
  * Each fact has a `kind`, a `statement` of at most 300 characters, a `value` (number, string or null;
    approved for REA-20) and `evidence_message_ids`.
  * Evidence must be candidate messages the call saw. Other ids are removed. A fact left with none is
    dropped and counted (`facts_dropped`).
  * Facts are context, never report evidence.
* **Storage.** One `phase_summaries` row per `(session_id, phase)`, in its own transaction, with no
  transaction open during the call. The insert is idempotent, and a retried turn reuses the row. The
  original messages are only read.
* **Errors (A6, approved for REA-20).**
  * `decision_invalid` becomes `phase_summary_invalid`.
  * Retryable provider and transport codes become `phase_summary_failed`.
  * Every other code passes through unchanged, including `decision_refused`, `content_policy`,
    `decision_truncated` and the non-retryable key and quota codes.
  * The gateway's own code stays in `llm_calls`.
  * There is no repair call and no fallback.
* **Fake mode.** A script book or the demo adapter plays a fixed demo summary with no facts. Strict
  scripts play summaries in order (approved for REA-31).

## 6. Prompts and versions (D2, A2)

* Every file under `backend/app/prompts/` is in `lock.json`: its sha256 (`\r\n` normalised) and the
  task version it belongs to.
* `manifest.yaml` maps each task to an integer version and its ordered parts. Current versions:
  `shared@4`, `decision@6`, `response@5`, `summary@1`, `baseline_response@1` (REA-75: the canvas
  rule and slot; REA-63: the constraint slots and the rule for introducing a constraint; REA-80:
  the tool-usage rules, the constraints one can add, and the tool descriptions and finalization
  note read by path).
* A changed file without a version bump fails the check. An invalid manifest stops startup with
  `prompt_manifest_invalid`.
* Commands: `uv run python -m app.content.prompts` checks; add `--write-lock` after a bump.
* Every `llm_calls` row records `prompt_id`, `prompt_version` (`<task>@<N>`) and `prompt_sha256`. The
  digest covers the joined, stripped template the call used, before variables are filled, so it
  differs per phase (approved for REA-18).
* The eval judge's prompt (`evals/judges/`) stays outside this root.
* The workflow version is `decision-first@6` (REA-80: the bounded tool loop; REA-143: the wider
  drop rule for a staged constraint).
* **Tool reservation (M05 D15, REA-80).** `fit_pack(..., reserved_tokens=N)` fits the pack into
  `input_budget - N`, with the same compression order, and records `reserved_tokens` in
  `context_meta` (left out when 0, so calls without tools keep the M03 shape). The first decision
  step of a tool phase reserves `TOOL_OBSERVATION_RESERVE_TOKENS` (6,000) for the tool messages of
  the later steps, which are checked on their real size. With the never-compressed worst case
  (about 34k fake, 31k LiteLLM, under the 40k cap) the margin is thin: that case fails with
  `context_budget_exceeded`, never by cutting essentials.

## 7. Telemetry (D13, A13)

* **`context_meta`.** Every summary, decision and response `llm_calls` row stores it. It holds
  `policy_version`, `W`, `R`, `m`, `input_budget`, `estimated_input_tokens`, `estimator`,
  `tokenizer_fallback`, and per item `{item_id, priority, tokens, action}`.
  * The item tokens are counted on raw content, so they do not add up to the total.
  * `estimate_error_ratio` is filled once actual usage is known, else null.
  * `events` (REA-75, M04 D12): what was done to an item before the D10 compression, today only
    `canvas_projection_degraded` (`from`, `to`, `tokens_before`, `tokens_after`, `target`). Empty
    by default, so older rows still validate; `schema_version` stays 1.
  * When LiteLLM made up the usage of a GPT-5 output-limit 400, usage, cost and model are unknown, and
    the ratio is null (A13).
* **Log events.** `context_assembled`, `context_compressed`, `canvas_projection_degraded`
  (`from_level`, `to_level`, `estimated_before`, `estimated_after`, `target`), `phase_summary_created` (`facts_kept`,
  `facts_dropped`) and `turn_node_finished` (node timings). They carry counts only, never content.
  Their keys avoid the word `token` (`estimated_input`, `fallback_encoding`), because the M00
  redaction masks such keys.
* **Correlation.** Calls carry the session, turn, request and attempt ids. The `execution_id` exists
  only on debug traces (REA-46).

## 8. Error codes (D14)

| Code | Retryable | User action | When |
|---|---|---|---|
| `context_budget_exceeded` | no | `none` | Essential context does not fit after compression |
| `context_window_unknown` | no | `none` | No window from LiteLLM or settings |
| `phase_summary_failed` | yes | `retry` | Retryable provider or transport failure of the summary call |
| `phase_summary_invalid` | yes | `retry` | Summary output failed its schema |

`prompt_manifest_invalid` is a startup failure, not a turn error. `context_budget_exceeded` has the
user action `none`, not `edit_input` (A16, REA-127): the overflow is usually earlier-phase data that no
edit of the message can shrink. Its text names every way out: shorten a long message, finish the
interview, or start a new session with a model that has a larger context.

## 9. Related

* Opt-in debug traces (D11, D12, REA-46/REA-50) live in `backend/app/observability/debug_traces.py`.
  They record `context_assembly` among other kinds, change no behaviour and add no calls.
* The retention experiment's full-history baseline (M03 A18, REA-126) is eval-only:
  `evals/runners/full_history.py` builds a decision pack on the same `decision@N` prompt with every
  completed phase's messages verbatim (P0, never compressed), `[]` facts and no summaries, under the
  unchanged D8 budget. A history that does not fit is reported as `context_budget_exceeded`. Its
  `context_meta.policy_version` is `decision-context-full-history@1`. The app never imports it.
