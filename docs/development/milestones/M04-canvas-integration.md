# M04 — Canvas integration: Implementation Issues

**Status:** Implemented through Linear M04-T01 to M04-T11 (REA-22 to REA-96). The [milestone review](#milestone-review-rea-96) at the end lists the evidence for each acceptance criterion; human review is pending.

> The issue list below is the original plan and is kept as background. Linear split the work into eleven tasks (M04-T01 to M04-T11) and numbers them differently from this file. Linear is the source of truth for tasks. The behavior as built is in [`docs/development/modules/canvas.md`](../modules/canvas.md).

**Authority:** `ARCHITECTURE.md`, `AGENTS.md`, `docs/development/ROADMAP.md` (M04); §§4–6, 9–10; decisions 22, 24–26, 29, 41, 45.

**Milestone prerequisite:** M02, M03 accepted by humans.

**Approval gate:** Review the current repository and relevant module specification before implementation. Obtain human approval for new dependencies, schema/API changes, AI strategy changes and paid calls. No issue grants such approval.

## Roadmap scope and release gate

**Deliverables**
- Approve graph library, graph schemas, revision identity and API contracts. Candidate-owned interactive nodes/edges and separate semantic projection for models.
- Debounced REST autosave, stale-write protection, immutable turn revision and graph validation. Store relational revision metadata with validated JSONB payload/version.
- Include semantic graph in task-specific context; treat labels/attributes as untrusted data. No screenshots, viewport or UI layout in model input.
- Update turn retry and evidence contracts for immutable revisions.

**Acceptance criteria**
- Candidate can edit and restore a graph; invalid references and stale writes are handled. Canvas autosave triggers no inference.
- Each submitted turn captures exact revision before invocation; retry uses original revision even after subsequent edits. Concurrent edits cannot alter a frozen snapshot.
- AI can discuss graph but cannot edit it; semantic projection excludes visual layout and is bounded by context policy.
- Test valid/invalid graphs, stale writes, snapshots, retry and untrusted labels; evaluate question relevance on incomplete and alternative designs.


**Learning outcome:** semantic graph representation, multimodal-free structured grounding and versioned evidence.

## Issue map

| ID | Title | Local dependencies |
|---|---|---|
| M04-T01 | Graph schema and revision contracts | None beyond milestone prerequisite |
| M04-T02 | Canvas persistence and autosave API | M04-T01 |
| M04-T03 | Candidate-owned canvas UI | M04-T01, M04-T02 |
| M04-T04 | Turn snapshots and semantic grounding | M04-T02 |
| M04-T05 | Canvas integration tests and eval | M04-T03, M04-T04 |

## Detailed issues

## M04-T01 — Graph schema and revision contracts

**Dependencies:** None beyond milestone prerequisite.

**Implementation scope:** Approve graph library, node/edge schema, semantic projection, revision identifiers and REST concurrency contract.

**Acceptance criteria**

- [ ] Schema validates references and version.
- [ ] visual fields separated.
- [ ] stale-write and immutable snapshot behavior specified.

**Validation and handoff**

- [ ] Run relevant keyless tests and approved checks; record exact commands and outcomes.
- [ ] For AI behavior changes, add versioned eval cases; paid runs require explicit approval; unrun metrics remain pending.
- [ ] Record changed files, assumptions, blockers, security/failure implications and human review status.

## M04-T02 — Canvas persistence and autosave API

**Dependencies:** M04-T01.

**Implementation scope:** Implement validated JSONB revisions with relational metadata, debounced save contract and stale-write protection.

**Acceptance criteria**

- [ ] Invalid graph rejected.
- [ ] stale write cannot overwrite newer state.
- [ ] save does not invoke LLM.
- [ ] graph can be restored.

**Validation and handoff**

- [ ] Run relevant keyless tests and approved checks; record exact commands and outcomes.
- [ ] For AI behavior changes, add versioned eval cases; paid runs require explicit approval; unrun metrics remain pending.
- [ ] Record changed files, assumptions, blockers, security/failure implications and human review status.

## M04-T03 — Candidate-owned canvas UI

**Dependencies:** M04-T01, M04-T02.

**Implementation scope:** Implement interactive node/edge editor, local assets, debounced autosave and conflict/error feedback.

**Acceptance criteria**

- [ ] Candidate edits persist and restore.
- [ ] no AI write path.
- [ ] autosave and conflict UI tested.

**Validation and handoff**

- [ ] Run relevant keyless tests and approved checks; record exact commands and outcomes.
- [ ] For AI behavior changes, add versioned eval cases; paid runs require explicit approval; unrun metrics remain pending.
- [ ] Record changed files, assumptions, blockers, security/failure implications and human review status.

## M04-T04 — Turn snapshots and semantic grounding

**Dependencies:** M04-T02.

**Implementation scope:** Freeze exact revision before inference; reuse on retry; project semantic graph into task-specific bounded context; treat labels as untrusted.

**Acceptance criteria**

- [ ] Concurrent edits do not change snapshot.
- [ ] retry uses same revision.
- [ ] no coordinates/viewport/screenshots in model input.
- [ ] AI cannot mutate graph.

**Validation and handoff**

- [ ] Run relevant keyless tests and approved checks; record exact commands and outcomes.
- [ ] For AI behavior changes, add versioned eval cases; paid runs require explicit approval; unrun metrics remain pending.
- [ ] Record changed files, assumptions, blockers, security/failure implications and human review status.

## M04-T05 — Canvas integration tests and eval

**Dependencies:** M04-T03, M04-T04.

**Implementation scope:** Test valid/invalid graphs, stale writes, snapshots, retry and malicious labels; evaluate relevance on incomplete and alternative designs.

**Acceptance criteria**

- [ ] Keyless E2E integrates chat and graph.
- [ ] semantic grounding cases and results or pending status recorded.

**Validation and handoff**

- [ ] Run relevant keyless tests and approved checks; record exact commands and outcomes.
- [ ] For AI behavior changes, add versioned eval cases; paid runs require explicit approval; unrun metrics remain pending.
- [ ] Record changed files, assumptions, blockers, security/failure implications and human review status.

## Milestone closure

All roadmap acceptance criteria and the cross-cutting Definition of Done must be reviewed against actual evidence. Do not mark the milestone complete solely because issue files exist. Record outstanding verification and obtain approval before changing scope.

## Milestone review (REA-96)

Prepared by an agent on 2026-12-08 for human review. Each roadmap acceptance criterion and deliverable above is split into checkable parts and paired with the evidence that exists. The milestone is not marked accepted here; the developers do that.

The status says what the evidence shows:

- **met**: covered by keyless tests or a recorded human check;
- **pending**: needs an approved paid run or a human;
- **not met**: a known gap.

Model quality is not covered by any keyless test. No live or paid canvas run has happened in M04.

Evidence sources:

- the tests named below, all keyless (fake adapter, no provider key);
- the CI run of `main` at the last M04 merge (eea857a, PR #72): jobs `backend`, `frontend`, `migrations`, `compose-smoke` and `e2e` all succeeded;
- the commands and results recorded on REA-96's pull request.

The behavior as built is in [`docs/development/modules/canvas.md`](../modules/canvas.md).

### Acceptance criteria

Unit tests are in `tests/unit/`, integration tests in `tests/integration/`, browser specs in `frontend/e2e/` (run by `scripts/e2e-smoke.sh` and the CI `e2e` job), Vitest tests in `frontend/src/canvas/`.

| # | Criterion | Evidence | Status |
|---|---|---|---|
| 1 | The candidate can edit a graph and restore it | `test_canvas_api.py::test_save_then_get_restores_graph_and_layout`; `CanvasPanel.test.tsx` "restores the saved graph and positions after a reload"; `canvas-autosave.spec.ts` "a 5-node graph autosaves and comes back with its positions after a reload"; `canvas-csp.spec.ts` "add, drag, connect, zoom, edit and delete cause no CSP violation" | met. The positions check before REA-87 compared `undefined` with `undefined`; REA-87 fixed it, so only the current spec counts |
| 2 | Invalid graphs and invalid references are refused | `test_canvas_schemas.py` (`test_unknown_edge_references_are_rejected`, `test_a_self_loop_is_rejected`, `test_duplicate_edge_ids_are_rejected` and the other D5/D6 rules); `test_canvas_api.py` (`test_an_invalid_graph_is_422_with_paths_and_codes_only`, `test_a_reference_error_reports_the_t01_path`, `test_a_malformed_body_is_invalid_canvas_graph_not_validation_error`, `test_a_body_over_256_kib_is_413`); `CanvasPanel.test.tsx` "422 keeps the local canvas, marks the node and waits for the next edit" | met |
| 3 | Stale writes are handled | `test_canvas_api.py` (`test_a_stale_if_match_is_412_with_the_current_etag`, `test_star_weak_and_malformed_if_match_are_412`, `test_a_missing_if_match_is_428`, `test_two_parallel_puts_with_one_if_match_have_one_winner`); `test_canvas_repository.py` (`test_two_writers_with_the_same_expected_version_exactly_one_wins`, `test_two_writers_run_in_parallel_and_exactly_one_succeeds`); `CanvasPanel.test.tsx` conflict banner, "Load latest" and "Overwrite"; `canvas-conflict.spec.ts` "two tabs: the second save shows the conflict; Load latest and Overwrite resolve it" | met |
| 4 | Canvas autosave triggers no inference | `test_canvas_api.py::test_twenty_saves_make_no_llm_call`; `canvas-autosave.spec.ts` "twenty autosaves without a turn call no model", with `scripts/e2e-smoke.sh` step 4 (no session without a turn has an `llm_calls` row); `test_canvas_boundary.py::test_canvas_never_imports_the_llm_gateway` | met. The database check cannot see a model call that bypasses the gateway (REA-87) |
| 5 | Each submitted turn captures its exact revision before the model is called | `test_turn_canvas.py` (`test_the_revision_is_set_before_the_first_gateway_call`, `test_a_turn_on_an_untouched_canvas_freezes_the_empty_graph`, `test_a_mismatched_canvas_version_is_409_with_the_current_etag`, `test_a_mismatch_on_a_session_without_a_draft_row_persists_nothing`); `App.test.tsx` "saves the canvas before a turn and sends the saved version (M04 D10)" | met |
| 6 | A retry uses the original revision, also after later edits | `test_turn_canvas.py` (`test_retry_after_an_edit_reuses_the_original_revision`, `test_a_retry_sends_the_original_revisions_projection_not_the_newer_draft`); `canvas-retry.spec.ts` "a retried turn keeps the original canvas revision after canvas edits" | met |
| 7 | Concurrent edits cannot change a frozen snapshot | `test_migrations.py::test_0006_canvas_tables_trigger_and_constraints` (an `UPDATE` of a revision raises); `test_turn_canvas.py` (`test_a_save_during_a_running_turn_leaves_the_frozen_revision_alone`, `test_a_save_racing_a_turn_submit_freezes_exactly_one_draft_version`); `test_canvas_service.py::test_concurrent_freezes_of_one_session_make_one_revision`; `canvas-turn-snapshot.spec.ts` "edits while a turn streams do not change the revision frozen for it" | met |
| 8 | The AI can discuss the graph | `test_canvas_context_policy.py` (`test_the_later_phases_see_the_full_projection`, `test_the_projection_reaches_both_calls_unescaped_once`); `test_evals_grounding.py::test_a_case_freezes_its_canvas_and_passes_every_check_in_fake_mode` (check `canvas_in_pack`) | met for the wiring. Whether the model's questions really use the design is criterion 13 |
| 9 | The AI cannot edit the graph | `test_canvas_write_boundary.py` (REA-135): scans `backend/app` and `evals`; the modules that reference a canvas content write function (`save_draft`, `compare_and_set_draft`, `insert_revision`) must equal an explicit allowlist (the PUT route `canvas/api.py`, the canvas service itself, the eval seed `evals/runners/grounding.py`), and no tool or workflow module may be on it (`test_the_canvas_writers_are_exactly_the_allowlist`, `test_no_tool_or_workflow_module_is_allowlisted`, negative controls `test_a_planted_writer_in_ai_code_breaks_the_allowlist`, `test_the_detector_finds_each_form_of_reference`). It passes on the M05 code, `inspect_canvas` included. Background, the code inspection of 2026-12-08: the turn start (`interview/service.py`) calls `ensure_draft` (an empty version-0 row if none exists) and `freeze`, which snapshots the draft without changing it (`test_the_turn_start_uses_only_the_content_free_canvas_writes`). Also `test_canvas_boundary.py` (`canvas` imports neither `interview` nor the gateway); `test_workflow_prompts.py::test_the_hardened_rules_name_every_delimited_input` (the rules tell the model it cannot edit the canvas) | met. Limit: a static scan; `getattr` with a string and `importlib` calls are not seen |
| 10 | The semantic projection excludes the visual layout | `test_canvas_projection.py::test_random_graphs_never_carry_layout_keys_or_numbers` (200 seeded graphs); `render_canvas_context` takes only the semantic graph; eval check `no_layout_in_context` (10 of 10 in the keyless run, with marker layout values) | met |
| 11 | The projection is bounded by the context policy | `test_canvas_context_policy.py` (`test_the_policy_names_exactly_the_three_later_phases`, `test_the_earlier_phases_see_only_the_counts`, `test_the_summary_pack_never_carries_the_canvas`); `test_canvas_budget.py` (`test_descriptions_go_first`, `test_then_attributes_and_every_id_and_label_stays`, `test_labels_only_is_the_floor_even_over_the_target`, `test_an_oversize_canvas_is_context_budget_exceeded_never_cut`) | met. The 2,000-token target itself is unverified, and a 100-node design exceeds it even at `labels_only` (see [learning notes](#learning-notes)) |
| 12 | Tests cover valid and invalid graphs, stale writes, snapshots, retry and untrusted labels | Rows 2, 3, 5–7; untrusted labels: `test_canvas_projection.py::test_a_hostile_label_cannot_close_the_wrapper`, `test_canvas_context_policy.py::test_render_refuses_a_canvas_item_that_could_close_its_wrapper`, `test_evals_grounding.py::test_the_injected_text_really_reaches_the_decision_inside_the_wrapper`; the CI run above | met |
| 13 | Question relevance is evaluated on incomplete and alternative designs | `evals/datasets/component/canvas_grounding/` (dev 12, held-out 8 cases: incomplete, valid alternative, injection, empty), judge `canvas_grounding@2`, `test_evals_grounding.py::test_the_grounding_experiment_runs_keyless_under_the_outbound_guard`; two approved live runs on 2026-12-09 (REA-133): dev with the judge, held-out without it; [M04-canvas-grounding.md](../experiments/M04-canvas-grounding.md) | **met**, confirmed by a developer on REA-133 (2026-12-09): the 20 cases were reviewed and approved by a developer; deterministic checks passed in 19 of 20 cases (one decision was cut at the 1,024-token output limit); quality, latency, tokens and cost recorded. Caveat: the judge is uncalibrated: one developer's labels agree with 7 of 10 of its `design_relevance` ratings, so its "2" in 9 of 10 is a first reading, not a quality claim |

### Deliverables

| Deliverable | Evidence | Status |
|---|---|---|
| Graph library, graph schemas, revision identity and API contracts approved | M04 Technical Decisions D1–D16 with the D1 amendment (2026-12-06); refinements approved on REA-22, REA-33, REA-41, REA-60, REA-68 and REA-87; [T02 spike README](../../../spikes/m04-react-flow-csp/README.md): `@xyflow/react` 13.0.3 passed under the unchanged M00 CSP | met |
| Candidate-owned interactive nodes and edges | `frontend/src/canvas/` (REA-55); `canvas-csp.spec.ts`; read-only after completion: `canvas-completed.spec.ts` "finishing the session makes the canvas read-only and a PUT returns 409" | met |
| Separate semantic projection for models | `canvas/projection.py`, golden files in `tests/fixtures/canvas_projection/` (`test_each_detail_level_matches_its_golden_file`) | met |
| Debounced REST autosave, stale-write protection, immutable turn revision, graph validation | `autosave.test.ts` (timing, single flight, "backs off 2, 4, 8, 16 s, then every 30 s"); criteria 2, 3, 5, 7 | met |
| Relational revision metadata with validated JSONB payload and version | Migration `0006_canvas`; `test_canvas_repository.py` (`test_compare_and_set_validates_the_graph_and_layout_together`, `test_an_invalid_stored_draft_graph_raises_a_typed_error`, `test_an_invalid_stored_revision_raises_a_typed_error`) | met |
| Semantic graph in task-specific context, labels and attributes as untrusted data; no screenshots, viewport or layout | Criteria 8, 10–12; prompts `shared@4`, `decision@4`, `response@4` | met |
| Turn retry and evidence contracts updated for immutable revisions | Criterion 6; `canvas/evidence.py`, `test_canvas_evidence.py`, `test_canvas_service.py::test_evidence_is_validated_against_the_stored_revision_of_the_session` | met. No report uses the evidence validator yet (M06) |

### Experiments

- [M04-canvas-grounding.md](../experiments/M04-canvas-grounding.md): the grounding eval (REA-94). Keyless run, plus an approved live dev run with the judge and a held-out run without it (REA-133, 2026-12-09); the judge is uncalibrated.
- [T02 spike README](../../../spikes/m04-react-flow-csp/README.md): React Flow 13.0.3 under the production CSP (REA-26). Passed on 2026-12-06 on Windows 11, Chromium only.

### Open items for the reviewer

- **Paid grounding runs.** Done on REA-133 (2026-12-09): a dev run with the judge and a held-out run without it, each approved separately.
- **Grounding cases and judge.** The 20 cases were reviewed and approved, and one developer labelled the dev run (REA-133). `canvas_grounding@2` agrees on 7 of 10 ratings. REA-136 wrote `canvas_grounding@3` (rates the brief only; settles the empty-canvas anchor), added a second, blind labeller and re-judged the same decisions with v3: 10 of 11 agree. A best case, since v3 was tuned on them; the judge is still uncalibrated.
- **The 2,000-token canvas target** (D12): kept as a soft target, going over it accepted (decided on REA-133, 2026-12-09). Live canvas items measured 48 to 621 tokens; a 50-node design still degrades and a 100-node design is still over the target at `labels_only` (offline counts).
- **Node and edge limits.** Whether 100 nodes, 200 edges and the D5 text limits are enough for real designs is still open. The eval cases have at most 24 nodes.
- **Out of scope until decided:** groups or zones (for example regions) and "revert to an earlier revision".
- **License notes** for the new frontend packages (`@xyflow/react`, `@xyflow/system`, `zustand`, `classcat`, `react-compiler-runtime`, the d3 packages, and `d3-ease`, which is BSD-3-Clause): deferred by the developers to the end of M06. The package list with versions and licenses is in the [T02 spike README](../../../spikes/m04-react-flow-csp/README.md#versions-and-publish-dates-7-day-rule).
- **Guard test for "the AI cannot edit the canvas"** (criterion 9). Done on REA-135: `test_canvas_write_boundary.py` fails when a module outside its allowlist, a tool or workflow module included, references a canvas content write function. A static scan; dynamic access is not seen.
- **Decisions document drift** (the code and `canvas.md` follow the approved refinements; the Linear document was not changed):
  - D1 names the attribution link `https://reactflow.dev`; 13.0.3 renders `https://reactflow.dev?utm_source=attribution`.
  - D9 lists the backoff as "2, 4, 8 s, capped at 30 s"; the client waits 2, 4, 8, 16 s, then 30 s (approved on REA-60).
  - D7 implies a `(session_id, revision_no)` index; none was added (approved on REA-33).
- **Approvals recorded only in pull request bodies, not on the Linear issue:** the planning decisions of REA-26 (Vite 8.3.8, `skipLibCheck: false`), REA-55 (editor plan decisions), REA-75 (projection format details, `rules.v4`, the additive `context_meta.events`) and REA-94 (judge scale and plan).
- **Prompt wording.** The `rules.v4.md` canvas paragraph (REA-75) was approved as written on REA-133 (2026-12-09).
- **Frontend bundle.** The main chunk grew from 417 kB to 682 kB (gzip 128 to 218 kB) with React Flow, over Vite's 500 kB warning (REA-55).
- **Autosave limits.** Retries have no attempt limit; a `pagehide` keepalive during a request in flight may meet a 412 (REA-60).
- **Untested React Flow parts.** `MiniMap`, `NodeResizer`, `NodeToolbar` and `EdgeToolbar` are not used; if one is added, its CSP behavior is unverified until a test covers it. Browsers other than Chromium are untested.

### Human review

A human reviewer fills this in; an agent must not.

| Reviewer | Date | Result | Notes |
|---|---|---|---|
| | | | |

## Learning notes

Roadmap learning outcome: semantic graph representation, multimodal-free structured grounding and versioned evidence.

### A semantic graph instead of a screenshot

The model reads the canvas as a short text block, not as an image:

```text
<candidate_canvas revision_no="3" projection_version="1" untrusted="true">
summary: 3 nodes, 1 edge, disconnected: n3
n1 [client] "Browser"
n2 [database] "Users DB" {engine:"postgres", replicas:"2"} desc:"Primary store."
n3 [cache] "Redis"
e1 n1->n2 [sync_request] "reads"
</candidate_canvas>
```

Why:

- **What matters is the structure.** For a system design question, the components, their types and the connections carry the meaning. Positions and sizes do not. A text graph gives exactly that, with stable IDs (`n3`, `e1`) the model can cite and the backend can check.
- **It works with every provider.** No vision capability is needed, so the session provider and its text models are enough (ARCHITECTURE §6).
- **It is deterministic and testable.** The same graph always renders the same bytes (golden files, sorted by ID), so a change in the format is a visible diff and a `projection_version` bump. A screenshot depends on zoom, theme and layout.
- **It is cheaper and bounded.** A 10-node design is about 600 tokens. The size can be measured before the call and degraded in a fixed order (descriptions, then attributes) without losing IDs, labels or edges.
- **Untrusted text stays data.** Labels are JSON strings with `<`, `>` and `&` escaped, inside a wrapper marked `untrusted`, so a label cannot close the wrapper or pose as an instruction. An image would carry text the backend cannot escape.

Trade-offs: the model does not see the visual grouping the candidate may mean by placing boxes near each other, and "groups or zones" are not modelled yet. Paths, cycles and dependencies are not computed in the projection; M05's `inspect_canvas` tool does that on demand.

### Draft and revision

The canvas has two stores:

- **The draft** (`canvas_drafts`) is the candidate's working copy: one mutable row per session, written by autosave with a compare-and-set on its `version` (`If-Match`). It changes often and never triggers inference.
- **A revision** (`canvas_revisions`) is an immutable snapshot, frozen inside the transaction that starts a turn (or, later, a report request). A database trigger refuses any `UPDATE`. If the content hash equals the latest revision's, that revision is reused.

Why the split:

- **Reproducibility.** A turn's decision and reply use the revision frozen when the candidate pressed Send. A retry reuses it, even after later edits, so a retry answers the same question about the same design.
- **Concurrency without locks across calls.** The candidate keeps editing while the model streams. Only the draft changes; no lock is held between the turn's start and its commit.
- **Evidence.** A report can cite `{kind: "canvas_revision", revision_id, node_ids}`, and the validator checks the IDs against that frozen revision of the same session. A mutable draft could not back a citation.

Trade-offs: one revision per turn with changes (deduplicated otherwise), a second table, and the `canvas_version` check on submit (`409 canvas_out_of_sync`) the frontend must handle by flushing first.

### Measured projection size

Measured in REA-75 on synthetic designs (labels of about 20 characters, 1 to 3 attributes, a description of about 70 characters per node, about 1.3 edges per node). The counts come from LiteLLM's local `token_counter`, offline, with no provider call. They are not provider usage.

| Nodes | Edges | Level | Characters | Fake estimate | `gpt-5.4-mini` | `DeepSeek-V4.1-Flash` |
|---|---|---|---|---|---|---|
| 10 | 11 | full | 2,006 | 506 | 566 | 611 |
| 10 | 11 | labels_only | 868 | 221 | 307 | 325 |
| 50 | 65 | full | 10,002 | 2,505 | 2,793 | 2,992 |
| 50 | 65 | no_descriptions | 6,102 | 1,530 | 1,993 | 2,142 |
| 50 | 65 | labels_only | 4,286 | 1,076 | 1,486 | 1,553 |
| 100 | 131 | full | 19,933 | 4,988 | 5,547 | 5,937 |
| 100 | 131 | no_descriptions | 12,133 | 3,038 | 3,942 | 4,237 |
| 100 | 131 | labels_only | 8,535 | 2,138 | 2,940 | 3,071 |
| any | — | counts | about 122 | 35 | 39 | 44 |

What this shows:

- A 50-node design already degrades under the 2,000-token target.
- At 100 nodes even `labels_only` is about 3,000 tokens. It is still sent, because the target is soft, and it fits well within the 40k decision and response caps.
- The fake estimate (`characters / 4`) undercounts this format by about 25–30%, because IDs, brackets and quotes tokenize densely.
- The grounding eval's designs (at most 24 nodes) measure 39 to 441 fake-estimate units; none was degraded. By LiteLLM's local counter in the live runs (REA-133) they measure 48 to 621 tokens; none was degraded.
