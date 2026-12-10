# Canvas module specification (M04)

**Status: M04 behavior as built, checked in M04-T11 (REA-96).** Written in M04-T01 (REA-22)
and updated as each task landed: the models and validators (§3–§5, REA-22), the tables,
repository and `freeze` (§6, REA-33), the REST routes (§7, REA-41), the editor (§7, REA-55),
autosave (§7, REA-60), the turn snapshot and evidence validator (§8, REA-68), the semantic
projection and its context policy (§8, REA-75), the keyless E2E specs (§9, REA-87) and the
grounding eval (§9, REA-94). The milestone review with the evidence for each acceptance criterion
is in [M04-canvas-integration.md](../milestones/M04-canvas-integration.md#milestone-review-rea-96).

The rules come from the
[M04 Technical Decisions](https://linear.app/ready-indeed/document/m04-technical-decisions-ede73472c828),
cited as D1–D16. Refinements approved on REA-22 (2026-12-06) are marked "REA-22" and recorded in a
comment on that issue. If this document and the decisions document disagree, the decisions document
wins, and the difference is a bug in this document.

**Approval status.** D11 (semantic projection format) was approved by the user on 2026-11-27.
D12 (context policy: which phases see the canvas, and the 2,000-token target) was approved by the
user on 2026-12-06 (decisions document). T08 measured local token counts (§8). REA-133
(2026-12-09) kept the 2,000-token target as a soft target and accepts going over it, after two live
runs measured the eval's canvas items at 48 to 621 tokens.

## 1. Ownership and boundaries (D2, ARCHITECTURE §6)

* The candidate is the only writer of the canvas. No AI code path calls a canvas write function.
  The AI may propose constraints in interview state; it never changes the graph.
  `tests/unit/test_canvas_write_boundary.py` (REA-135) enforces this with an allowlist of the
  modules that may reference a content write function (`save_draft`, `compare_and_set_draft`,
  `insert_revision`): the PUT route, the canvas service and the grounding eval seed.
* The AI reads a semantic projection of the graph (§8). It never sees positions, sizes, handles,
  the viewport or screenshots.
* Saving the canvas never triggers inference (D9).
* `app.canvas` never imports `app.interview`; `canvas/schemas.py` imports no web, database or LLM
  framework (`tests/unit/test_canvas_boundary.py`). The interview workflow owns the policy of when
  the canvas enters context (`interview/context_policy.py`, D12); `canvas` provides the mechanism.

| Concern | Module (D2) | Task |
|---|---|---|
| Graph and layout models, validation, canonical JSON | `backend/app/canvas/schemas.py` | T01 (built) |
| Drafts and revisions in PostgreSQL | `backend/app/canvas/repository.py` | T03 (built) |
| Save, freeze, get revision | `backend/app/canvas/service.py` | T03 (`freeze`), T04 (`save_draft`, reads), T07 (`get_turn_revision`) (built) |
| REST routes | `backend/app/canvas/api.py` | T04 (built) |
| Semantic projection | `backend/app/canvas/projection.py` | T08 (built) |
| Graph analyses for `inspect_canvas` (summary, disconnected nodes and components, cycles, paths, dependencies) | `backend/app/canvas/analysis.py` | M05-T04, REA-56 (built; interview module spec §16) |
| Evidence validator | `backend/app/canvas/evidence.py` | T07 (built) |
| Context policy | `backend/app/interview/context_policy.py` | T08 (built) |
| Editor, API client, ID allocator, icons | `frontend/src/canvas/` | T05 (built) |
| Autosave hook | `frontend/src/canvas/autosave.ts`, `useCanvasAutosave.ts` | T06 (built) |
| CSP and compatibility spike | `spikes/m04-react-flow-csp/` ([README](../../../spikes/m04-react-flow-csp/README.md)) | T02 (passed 2026-12-06) |

The editor uses React Flow: `@xyflow/react` **13.0.3**, pinned exactly in `frontend/package.json`
(D1). The 12.12.1 fallback was not needed. App code never imports `zustand` directly; an ESLint
`no-restricted-imports` rule enforces it (D1). The React Flow attribution stays visible; in
13.0.3 its link is `https://reactflow.dev?utm_source=attribution`, a plain link that loads nothing
(T02 spike finding 1; D1 names only `https://reactflow.dev`).

## 2. Two models, stored apart (D5, D6, D7)

A canvas is two JSON documents with one shared schema version:

* `semantic_graph` (`SemanticGraphV1`): what the AI may read.
* `layout` (`CanvasLayoutV1`): what only the UI uses. It is stored in its own JSONB column and never
  reaches a model.

`CanvasLayoutV1` has no `schema_version` field of its own; the stored row's `schema_version` covers
both (REA-22). JSONB is validated through these models on every write and every read (D7).

All models are strict, frozen and forbid unknown fields: `"1"` is not a number, `true` is not 1, and
an unknown key is an error. Floats accept integers.

## 3. `SemanticGraphV1` (D3, D4, D5)

```json
{
  "schema_version": 1,
  "nodes": [
    {"id": "n1", "type": "client", "label": "Browser"},
    {"id": "n2", "type": "database", "label": "Users DB",
     "description": "Primary store.\nReplicated.", "attributes": {"engine": "postgres"}}
  ],
  "edges": [
    {"id": "e1", "source": "n1", "target": "n2", "kind": "data_flow", "label": "reads"}
  ]
}
```

**IDs (D3).** Nodes match `^n[1-9][0-9]{0,3}$`, edges `^e[1-9][0-9]{0,3}$` (ASCII digits only).
IDs are unique within their kind. The frontend assigns max+1 over the IDs present. IDs are stable
across saves and revisions, and later tool arguments reuse the same patterns.

**Node types (D4):** `client`, `cdn`, `load_balancer`, `api_gateway`, `service`, `worker`, `cache`,
`database`, `object_storage`, `message_queue`, `search_index`, `external_service`, `other`.

**Edge kinds (D4):** `sync_request`, `async_message`, `data_flow`, `replication`.

| Field | Rule |
|---|---|
| `node.label` | Required, 1–60 characters, single line |
| `node.description` | Optional, 1–280 characters, may contain `\n` |
| `node.attributes` | Optional map, at most 8 entries; keys `^[a-z][a-z0-9_]{0,31}$`; values strings of 1–100 characters, single line (REA-22) |
| `edge.label` | Optional, 1–60 characters, single line |

**Text rules (D5, refined on REA-22).**

* Every text value is normalised to NFC first; length limits count characters after NFC.
* No whitespace stripping. An optional text field is either omitted (or `null`) or at least one
  character: the client omits an empty field instead of sending `""`.
* Control characters (Unicode category `Cc`, including tab, NUL and DEL) are rejected:
  `control_character`.
* Line breaks (`\n`, `\r`, U+2028, U+2029) are rejected in single-line fields:
  `newline_not_allowed`. In a description only `\n` is allowed.
* Lone surrogates (category `Cs`, for example from a JSON `\ud800` escape) are rejected:
  `invalid_character` (REA-22). UTF-8 cannot encode them, so canonical JSON and PostgreSQL would
  fail later. An escaped surrogate pair parses to one valid character.
* Format characters (`Cf`, for example the zero-width joiner in emoji) are allowed.

**Graph rules (D5).** Edges are directed. No self-loops. No two edges with the same
`(source, target, kind)`; the opposite direction or another kind is a different edge. Every
`source` and `target` must be an existing node. At most 100 nodes and 200 edges (unverified whether
enough; re-validate with the T10 cases).

**Order (REA-22).** After validation, nodes and edges are sorted by the number in their ID (n2
before n10), so equal graphs dump to equal JSON and hash equally (§6).

## 4. `CanvasLayoutV1` (D6)

```json
{
  "nodes": {"n1": {"x": 0, "y": -10.5}, "n2": {"x": 240, "y": 80, "w": 160, "h": 60}},
  "edges": {"e1": {"source_handle": "right", "target_handle": "left"}}
}
```

* `nodes` and `edges` are both required (they may be empty).
* Node entry: `x`, `y` required; `w`, `h` optional. Finite numbers only; |x| and |y| ≤ 1e6;
  `w` and `h` > 0 and ≤ 1e4.
* Edge entry: `source_handle` and `target_handle` optional, matching `^[A-Za-z0-9_-]{1,32}$`
  (REA-22; only the editor would generate them). The T05 editor gives every node one unnamed
  target handle (left) and one unnamed source handle (right), so it writes no handle entries and
  ignores any it loads (REA-55).
* Layout keys must be a subset of the graph's IDs (nodes for `nodes`, edges for `edges`). A missing
  entry is allowed: the editor auto-places it.
* The viewport is never persisted. The editor calls `fitView` on load.

## 5. Validation errors (D8, D14)

`validate_canvas(semantic_graph, layout)` returns both models or raises `CanvasValidationError`.
Its `details` is a list of `{path, code}` pairs; the API returns them as `error.details` of a 422
`invalid_canvas_graph` (D8).

* Paths start at the request body: `semantic_graph.edges[3].target`, `layout.nodes.n7.x`.
* A path part that could be candidate text (an unknown field name or a map key that fails its
  pattern) is shown as `*`, for example `semantic_graph.nodes[0].attributes.*`.
* Neither paths, codes, the exception message nor a logged traceback contain a label, description,
  attribute value or any other submitted text. The codes are built from Pydantic's error type and
  location, never its message, and the Pydantic error is not attached to the exception.
* Fields are checked first; graph rules run only when all fields are valid, and the layout key check
  only when both parts are valid. Field errors of the graph and the layout are reported together.
* Direct `SemanticGraphV1.model_validate` (for example on a JSONB read) applies the same rules; a
  graph rule then raises `CanvasValidationError` with paths relative to the graph (`edges[0]`).

| Code | When |
|---|---|
| `unknown_field` | A key the model does not define |
| `missing_field` | A required key is absent |
| `invalid_type` | Wrong JSON type (string for a number, number for a string, non-object body, …) |
| `unsupported_schema_version` | `schema_version` is not exactly the integer 1 |
| `invalid_id` | A node/edge ID, edge reference or layout key does not match its ID pattern |
| `duplicate_id` | A node or edge ID appears twice |
| `invalid_node_type` / `invalid_edge_kind` | Not in the D4 list |
| `too_short` / `too_long` | Text outside its length limits |
| `invalid_attribute_key` | Attribute key does not match its pattern |
| `too_many_attributes` | More than 8 attributes |
| `control_character` | A `Cc` character in text |
| `newline_not_allowed` | A line break where it is not allowed |
| `invalid_character` | A lone surrogate in text |
| `self_loop` | `source` equals `target` |
| `duplicate_edge` | Same `(source, target, kind)` as an earlier edge |
| `unknown_node_ref` | `source` or `target` names no node |
| `too_many_nodes` / `too_many_edges` | Over 100 nodes / 200 edges (graph or layout) |
| `non_finite_number` | NaN or infinity |
| `out_of_range` | A coordinate or size outside its bounds |
| `unknown_layout_key` | A layout key names no node or edge of the graph |
| `invalid_value` | Any other failure (for example a bad handle) |

The PUT body adds its own codes (REA-41): `invalid_json` at path `""` (not UTF-8, not JSON, `NaN` or
`Infinity`, or nested too deeply for the parser; where that limit lies depends on the platform, since
CPython 3.14 bounds recursion by the C stack), `invalid_type` at `""` (not an object), `missing_field` at the
field name, `unknown_field` at `*` (the name could be candidate text), and
`unsupported_schema_version` at `schema_version`.

The list is not capped; the 256 KiB request body limit (D8) bounds it.

## 6. Drafts, revisions and the content hash (D7)

Migration `0006_canvas` (REA-33):

* `canvas_drafts`: the mutable working copy, one row per session (`session_id` PK, `ON DELETE
  CASCADE`), with a `version` (bigint) that starts at 0. It is the canvas's own optimistic lock,
  separate from the session's `state_version`. No row means an empty graph at version 0; a GET does
  not create it.
* `canvas_revisions`: immutable snapshots, numbered per session (`UNIQUE(session_id, revision_no)`),
  with `reason` `turn_submission` or `report_request`. The trigger `trg_canvas_revisions_immutable`
  (function `canvas_revisions_immutable()`) raises on every `UPDATE`. `DELETE` is not blocked by
  the trigger; a revision a turn references is protected by the `RESTRICT` foreign key (REA-33).
  `session_id` is a plain foreign key, so a session with revisions is not deleted (as with turns).
* CHECK constraints (approved on REA-33): `content_hash` is 64 lowercase hex characters,
  `revision_no >= 1`, and `version`, `source_draft_version`, `node_count`, `edge_count` are
  `>= 0`.
* No separate `(session_id, revision_no DESC)` index (approved on REA-33): the unique constraint's
  btree serves the latest-revision lookup by scanning backwards.
* `content_hash` is the sha256 hex of `canonical_json({"schema_version": v, "semantic_graph": g,
  "layout": l})`. Canonical JSON: sorted keys, separators `,` and `:`, `ensure_ascii=False`, NaN and
  infinity rejected, UTF-8 (REA-22). Pass `model_dump(mode="json")` of validated models.
* Dedup: if the latest revision of the session has the same hash, it is reused instead of inserted.
* `turns.canvas_revision_id` is a nullable FK (RESTRICT). Turns before M04 have none; every later turn
  has one, even for an empty graph. The `Turn` ORM mapping has the column as a plain UUID; the
  foreign key lives in the migration (REA-68).

**Repository (`canvas/repository.py`).** Every function takes the caller's `AsyncSession` and never
begins or commits a transaction.

| Function | Behaviour |
|---|---|
| `get_draft(db, session_id)` | The draft, or the empty graph at version 0 (`updated_at=None`) without writing |
| `ensure_draft(db, session_id)` | Inserts the empty version-0 row if missing (`ON CONFLICT DO NOTHING`); for saves and freezes only |
| `compare_and_set_draft(db, session_id, expected_version, graph, layout)` | One `UPDATE … WHERE version = expected`; returns the new version, or a `StaleCanvasWrite(current_version)` value and changes nothing. `CanvasDraftMissing` if the row does not exist (call `ensure_draft` first) |
| `lock_draft_for_freeze(db, session_id)` | `SELECT … FOR UPDATE` on the draft row |
| `insert_revision(db, …)` | Stores a revision; hash and counts are computed from the validated canvas |
| `latest_revision(db, session_id)` | Highest `revision_no`, or `None` |
| `get_revision(db, session_id, revision_id)` | Filters by session: another session's revision is `None` |

Writes validate graph and layout together with `validate_canvas` (a `CanvasValidationError` is a
client error, 422). Reads validate the same way and check the row's `schema_version`; a failure
raises `StoredCanvasError` (a server fault), whose message names only the table. Two writers with
the same expected version: PostgreSQL makes the second `UPDATE` wait for the first one's row lock,
then re-checks its `WHERE` against the committed row, so exactly one wins.

**`freeze(db, session_id, reason)` (`canvas/service.py`).** Inside the caller's transaction:
`ensure_draft`, lock the draft row, compute `content_hash`, and reuse the latest revision if its
hash matches (whatever its reason), otherwise insert `revision_no = latest + 1`. Returns
`FreezeResult(revision_id, revision_no, reused)`. Only the latest revision is compared, so changing
the canvas and changing it back makes a new revision. `freeze` does not log; the caller logs
`canvas_revision_frozen` after its commit, with the turn ID it knows (REA-33).

## 7. REST contract (D8, D9, D10; REA-41)

Routes in `canvas/api.py`, all under `/api`. M00 D7 applies (`OriginMiddleware`: allowed `Origin`,
`X-App-Request: 1`, JSON content type for the PUT). No route imports `app.llm`.

* `GET /api/sessions/{id}/canvas` → `200 {version, schema_version, semantic_graph, layout}` with a
  strong `ETag: "<version>"`. A session without a draft row reads as the empty graph at version 0,
  and nothing is written (M00 D6). A completed session still reads.
* `PUT /api/sessions/{id}/canvas` with `If-Match: "<version>"` and body
  `{schema_version, semantic_graph, layout}` replaces the draft with one compare-and-set →
  `200 {version}` and the new `ETag`. The first PUT with `If-Match: "0"` creates the row.
* `GET /api/sessions/{id}/canvas/revisions/{revision_id}` → `{id, revision_no, reason, created_at,
  semantic_graph, layout}`.
* Responses leave unset optional fields out (no `null`), so a GET returns what the PUT stored and the
  loaded document is a valid PUT body.

**ETags.** The value includes the quotes and is compared as an exact string: only `"<digits>"`
without a leading zero names a version. `*`, weak ETags (`W/"3"`), lists and anything else never
match, so they get the same 412 as a stale version.

**PUT error order (approved on REA-41).** The first that applies:

| Status | Code | When |
|---|---|---|
| 413 | `payload_too_large` | Body over 256 KiB (262,144 bytes). A larger `Content-Length` is refused unread; otherwise the bytes are counted while read |
| 428 | `precondition_required` | No `If-Match` |
| 422 | `invalid_canvas_graph` | Body or canvas invalid; `error.details: [{path, code}]` (§5) |
| 404 | `not_found` | Unknown session |
| 409 | `session_completed` | The session is completed; editing is locked |
| 412 | `stale_canvas_write` | `If-Match` is not the current version; the response carries the current `ETag` |

Cheap checks come first, so no row is locked for a body that cannot be stored. A revision GET answers
`404 not_found` for an unknown session, an unknown revision and another session's revision alike.

**Error body (extends M00 D6).** `{"error": {"code", "message", "details"?}}`: `details` appears only
on `invalid_canvas_graph`; every other error body is unchanged. Details never echo submitted text.

**Transaction and locks (D8).** `canvas.service.save_draft`, in one transaction: the session row
`FOR SHARE` (unknown → 404, completed → 409; paused sessions and sessions with a running turn are
editable), then, for `If-Match: "0"` only, insert the missing version-0 row, then one
compare-and-set. A mismatch therefore never leaves a row behind. Turn start takes the session row
`FOR UPDATE`, then the draft `FOR UPDATE`; finish also locks the session row `FOR UPDATE`, so a save
never lands after the session became completed. `canvas` reads `interview_sessions` through a
two-column Core `table()` and does not import `interview`.

**Logging (D14).** After the commit: `canvas_saved` with `session_id`, `version`, `node_count`,
`edge_count` and `bytes` (body size). Never labels, descriptions, attributes or the body.

**Editor (T05, REA-55).** `frontend/src/canvas/`: `CanvasEditor` (React Flow, no network
calls), `Palette` (one button per D4 type; a new node lands at the viewport centre and is
selected), `Inspector` (node label, description, up to 8 attributes; edge kind and label),
`icons/` (hand-written SVG, no icon package), `ids.ts` (D3), `model.ts` (React Flow ↔
`{semantic_graph, layout}`; never the viewport or React Flow's own fields such as `selected`,
`dragging` or `measured`), `validation.ts` (client-side mirror of D5; the server stays the
authority) and `api.ts` (`getCanvas`, `putCanvas` with `If-Match`). `CanvasPanel` shows the
editor, the save status and the banners; loading and saving belong to the autosave hook (below). A
new connection is a `sync_request` edge; self-loops and duplicate `(source, target, kind)`
connections are refused, and a duplicate made by changing the kind in the Inspector blocks saving.
Labels render as React text only. The canvas sits next to the chat and is read-only unless the
session is active or paused: no palette, no save status, no Inspector inputs, no keyboard delete, and the node handles stay
(React Flow anchors edges to them) but are hidden and not connectable. The editor applies a graph
only from `GET /canvas`. Never render a `<style>` element in the editor (T02 spike); the browser
test `frontend/e2e/canvas-csp.spec.ts` asserts zero CSP violations against the production stack.

**Autosave (D9, T06, REA-60).** `frontend/src/canvas/autosave.ts` holds the rules in a plain
class, `CanvasSaver` (tested with fake timers); `useCanvasAutosave.ts` connects it to React and the
browser. The hook is called in `App`, so the canvas panel and the chat's composer share it.

* **Timing.** 1000 ms trailing debounce, 5000 ms max wait counted from the first unsaved edit. The
  editor reports a node position only when the drag stops, so a drag is one save.
* **Single flight.** At most one request at a time. Edits made meanwhile wait and go out in one
  follow-up PUT with the version the previous PUT returned. A newer edit never aborts a request in
  flight; unmounting does (`AbortController`).
* **Status.** Saved, Saving, Unsaved, Retrying, Conflict, Invalid.
* **Errors.** Network failure, timeout, garbled answer or 5xx: retry after 2, 4, 8, 16 s, then every
  30 s (Retrying), with no attempt limit (decided on REA-132): the server is local, a retry costs
  one small PUT and no inference, and the canvas saves by itself once the app is back. Retrying
  stays on screen until then; Send still tries at once (flush). 412: pause; the banner offers
  "Load latest" (GET, a fresh editor on the server draft) and "Overwrite" (PUT the local canvas
  with the version from the 412's `ETag`). 422: keep the local canvas, map each `error.details`
  path to the node or edge ID of the sent document, mark that element and show the fixed message for its code in the Inspector; nothing is sent until the
  next edit. 413 and other refusals: a message, nothing sent until the next edit. 409
  `session_completed`: the editor turns read-only and autosave stops. Client-side problems
  (`validation.ts`) are Invalid too: nothing is sent while they exist.
* **Own write after a lost answer** (approved on REA-60). A PUT that timed out may still have been
  written; the next PUT then gets 412 for our own write. After a lost answer or a `keepalive` save,
  a 412 first reads the draft. If it equals (key order ignored) a document whose write was
  uncertain, its version is adopted silently; otherwise it is a conflict.
* **Flush before a turn (D10).** The composer calls `flush()`: it saves now (skipping the debounce,
  and while Retrying, skipping the backoff wait) and resolves the saved version, which the turn
  sends as `canvas_version`. It rejects with a `FlushError` in conflict, while Invalid, after
  completion, when the canvas is not loaded, or when the attempt fails; the message is then not
  sent and the reason is shown. While the canvas is loading, failed to load, in conflict or
  Invalid, Send is disabled with the reason. A message sent again after an unknown outcome is
  flushed again. A retry of a stored turn does not flush: the turn keeps its frozen revision.
* **`canvas_out_of_sync` on submit.** One flush and one resubmit with the same `client_turn_id`.
  If the resubmit is out of sync too, the chat shows the error and the canvas opens the conflict
  banner with the version from the 409's `ETag` (approved on REA-60).
* **Leaving the page.** On `pagehide`, and when the hook's saver is disposed (session change,
  unmount), unsaved work is sent with `fetch(..., {keepalive: true})` if the UTF-8 body is at most
  60 KiB. Best effort; nobody reads the answer. With a PUT in flight, the keepalive carries the
  same pre-flight version (documented on REA-132, not fixed):
  * the keepalive lands first: the PUT gets 412, the draft is read, and the keepalive is
    recognised as our own write (see above). Nothing is lost.
  * the PUT lands first: the keepalive gets 412. If the saver is gone (the page closed, or the
    session changed), the edits made while that PUT was in flight are lost. If the saver keeps
    running, its pending save sends them with the version the PUT returned.
* **Privacy and scope.** Canvas content stays in memory: no `localStorage`, `sessionStorage` or
  IndexedDB (a Vitest spy test). The hook calls only the `/canvas` routes; saving never triggers
  inference. No offline storage and no live sync between tabs.

## 8. Turn snapshot, projection, context and evidence (D10–D13)

**Turn snapshot (D10, REA-68).** The turn body is `{client_turn_id, content, canvas_version?}`;
`canvas_version` is an integer ≥ 0 (otherwise `422 validation_error`). Inside Tx1
(`interview.service.begin_turn`), after the session, idempotency and running-turn checks:

1. With `canvas_version`: `ensure_draft`, lock the draft row `FOR UPDATE` (D8 order: the session row
   is already locked `FOR UPDATE`), and compare. A mismatch is `409 canvas_out_of_sync` with
   `ETag: "<current version>"`, before any stream starts; Tx1 rolls back, so no turn, message,
   revision or draft row is left behind.
2. `freeze(reason="turn_submission")` (dedup applies) and `turns.canvas_revision_id` set, even for
   the empty graph. A failing freeze rolls back the whole turn start.
3. After the commit, `canvas_revision_frozen` is logged (§9).

Error order for a new turn: session codes, then the duplicate codes of the same `client_turn_id`
(`idempotency_conflict`, `turn_in_progress`, `turn_already_completed`, `turn_retry_required`), then
another running turn (`turn_in_progress`), then `canvas_out_of_sync`. A resubmission gets the same
answer whatever the canvas, and it never freezes.

A retry (`begin_retry`) never freezes: the turn keeps `canvas_revision_id`, so it runs on the canvas
of its first attempt whatever was saved since, and nothing is logged. A turn from before M04 keeps
no revision on retry (REA-68). Saves during a running turn change only the draft: no lock is held
between Tx1 and Tx2. `GET /api/sessions/{id}` shows `canvas_revision_id` on each turn (null before
M04).

`canvas.service.get_turn_revision(db, turn_id)` returns the turn's frozen `CanvasRevision` (validated
graph, layout and metadata), or `None` for an unknown turn or one without a revision. It never reads
the draft. It reads `turns` through a two-column Core `table()`, so `canvas` still does not import
`interview`. A report request freezes with `reason=report_request` through the same `freeze`; no
route calls it in M04.

**Semantic projection (D11, approved; `canvas/projection.py`, REA-75).** Deterministic text sorted by
the number in each ID (`n2` before `n10`): one summary line (node count, edge count, disconnected
node IDs), then node lines, then edge lines, inside the wrapper:

```text
<candidate_canvas revision_no="3" projection_version="1" untrusted="true">
summary: 3 nodes, 1 edge, disconnected: n3
n1 [client] "Browser"
n2 [database] "Users DB" {engine:"postgres", replicas:"2"} desc:"Primary store."
n3 [cache] "Redis"
e1 n1->n2 [sync_request] "reads"
</candidate_canvas>
```

* `render_canvas_context(graph, revision_no, detail_level)` returns a `ContextItem`: id and source
  `candidate_canvas`, P1, `untrusted=true`. It takes the semantic graph only, so the layout cannot
  reach it. No coordinates, sizes, handles, viewport or screenshots.
* `disconnected` lists the nodes no edge touches, or `none`. Paths, cycles and dependencies belong to
  the `inspect_canvas` tool (`canvas/analysis.py`, REA-56; interview module spec §16). Counts use the singular for one (`1 edge`).
* Attributes are sorted by key and written `{key:"value", ...}` (keys are safe identifiers, D5).
  The description follows as `desc:"..."` (approved for REA-75); its line breaks become the JSON
  escape `\n`, so every node is one line.
* Detail levels: `full`, `no_descriptions`, `labels_only` (no descriptions and no attributes). IDs,
  types, labels and edges are in every level.
* `render_canvas_counts(graph, revision_no)` is the counts-only view: the same wrapper around
  `summary: N nodes, M edges`.
* Golden files: `tests/fixtures/canvas_projection/` (UTF-8, LF). A format change is a golden diff and
  a `projection_version` bump.

**Which escaping applies to which input (REA-27, REA-75).**

| Input | Helper | Result |
|---|---|---|
| Candidate messages, response brief, phase summaries, structured facts | `app.context.untrusted.escape_untrusted_text` | `&` and `<` as `&amp;` and `&lt;` |
| Canvas labels, attribute values, descriptions | `app.canvas.projection` (JSON string) | `<`, `>`, `&` as `\u003c`, `\u003e`, `\u0026` |

`render_pack` inserts the projection without escaping it again (that would break the wrapper), after
checking that no line between the wrapper's tags holds a `<` or an `&`. Both ways keep any text from
closing its element. The shared rules (`rules.v4`) say what each notation stands for.

**Context policy (D12, approved on 2026-12-06).** In `interview/context_policy.py` (REA-75).

* Full projection in High-Level Design, Deep Dive and Trade-offs & Wrap-up (`FULL_CANVAS_PHASES`);
  the counts-only view in the earlier phases; never in the summary task. Priority P1, untrusted,
  in the decision and the response (`decision-context@3`, `response-context@3`).
* The response follows the phase it speaks for (approved for REA-75, as M03 A10): the reply that
  opens High-Level Design after an advance sees the full projection, though that turn's decision saw
  the counts.
* A turn without a revision (from before M04, REA-68) gets the trusted text
  `(no canvas for this turn)`.
* The projection always comes from the turn's frozen revision: `load_turn_inputs` reads
  `get_turn_revision(turn_id)` and passes only its graph and number on (`TurnCanvas`). A retry reads
  the same revision.
* **Target 2,000 tokens** (`CANVAS_TOKEN_TARGET` in `context/limits.py`, soft; kept on REA-133). Before each
  call, `interview/workflow/packing.py` counts the projection alone, as one system message, with the
  call's model and the existing local counter. Over the target it tries `no_descriptions`, then
  `labels_only`, which is sent whatever its size. A smaller level is recorded in the call's
  `context_meta.events` as `{type: "canvas_projection_degraded", item_id, from, to, tokens_before,
  tokens_after, target}` and logged as `canvas_projection_degraded` (levels and counts only). The
  canvas is P1, so the D10 compression never shortens it: when the whole context still does not fit,
  `context_budget_exceeded` applies. Nothing is cut mid-graph.
* **Measured sizes (REA-75, local tokenizer, no provider call).** A 10-node design is about 600
  tokens at `full`; a 50-node design already degrades (about 2,800–3,000 at `full`, about
  2,000–2,150 at `no_descriptions`); at 100 nodes even `labels_only` is about 2,900–3,100 tokens and
  is sent over the target. The table is in the
  [M04 learning notes](../milestones/M04-canvas-integration.md#learning-notes).
* Prompts: `shared/rules.v4.md` adds one paragraph (canvas text is candidate data, the model cannot
  edit it); `decision.v4.md` and `response.v4.md` add a "The candidate's canvas" section with the
  `{candidate_canvas}` slot. Versions `shared@4`, `decision@4`, `response@4`.

**Evidence (D13, `canvas/evidence.py`, REA-68).** `CanvasEvidenceRef`
`{kind: "canvas_revision", revision_id, node_ids?, edge_ids?}` (`extra="forbid"`, IDs match the D3
patterns; a malformed reference fails Pydantic parsing). `check_canvas_evidence(ref, session_id,
revision)` is pure; `validate_canvas_evidence(db, session_id, ref)` loads the revision with
`get_revision` (filtered by session) and runs it. Checked in order, the first failure raises
`CanvasEvidenceError(code, ids)`:

| Code | When |
|---|---|
| `revision_not_in_session` | Unknown revision, or another session's (not told apart) |
| `unknown_node_id` | A listed node ID is not in the revision; `ids` lists every one |
| `unknown_edge_id` | A listed edge ID is not in the revision; `ids` lists every one |

A failure is never silently dropped. The message holds the code and IDs only, never candidate
text.

## 9. Logging, security and evaluation (D14–D16)

* Logs (D14): `canvas_saved` (`session_id`, `version`, `node_count`, `edge_count`, `bytes`) and
  `canvas_revision_frozen` (`session_id`, `turn_id` or null, `revision_id`, `revision_no`,
  `reused`). Never labels, descriptions, attributes or request bodies. The projection reaches debug
  traces only when opt-in tracing is on.
* CSP (D15): the M00 CSP stays unchanged, including `style-src 'self'`, if the T02 spike passes; if it
  fails, stop and report. `'unsafe-inline'` is never allowed.
* Eval (D16): `evals/datasets/component/canvas_grounding/{dev,heldout}/cases.jsonl`, experiment
  `evals/experiments/m04_canvas_grounding.yaml`, judge `evals/judges/canvas_grounding.v2.md`, summary
  `docs/development/experiments/M04-canvas-grounding.md`. Paid runs need explicit approval per run.
  Built in REA-94; approved live runs on the dev and held-out cases on REA-133 (judge uncalibrated).
* Keyless E2E (REA-87): `frontend/e2e/canvas-*.spec.ts` run on the Compose E2E stack
  (`scripts/e2e-smoke.sh`, fake adapter, no key). `canvas-autosave` (5-node reload with positions,
  drag-stop save, 20 autosaves without a turn), `canvas-conflict` (two tabs, Load latest and
  Overwrite), `canvas-turn-snapshot` (edits while turn 3 of the E2E script streams),
  `canvas-retry` (the retry keeps the first attempt's revision), `canvas-completed` (read-only,
  PUT 409 `session_completed`) and `canvas-csp` (add, drag, connect, zoom, edit, delete). The
  fixture in `frontend/e2e/support/guard.ts` fails any of them on a `securitypolicyviolation`,
  a request to another origin, a page error or an unexpected console error. After the browser
  run, the script checks that the logs hold `canvas_saved` and `canvas_revision_frozen` but not
  the per-run sentinel label (which must be stored in a canvas), and that no session without a
  turn has an `llm_calls` row. The in-process twin of that last check is
  `test_twenty_saves_make_no_llm_call`.

## 10. Open questions

* Whether 100 nodes / 200 edges and the D5 text limits are enough for real designs. The T10 cases
  (at most 24 nodes) cannot answer it; it stays open (`M04-canvas-grounding.md`).
* Out of scope until decided: groups or zones (for example regions) and "revert to an earlier
  revision".
