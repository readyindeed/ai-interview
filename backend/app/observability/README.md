# Observability: logging (M00)

## What is logged

- `configure_logging(settings)` in `logging.py`, called by the app factory, sets up structlog and stdlib `logging` so every line has one format. Production (`APP_ENV=production`) writes one JSON object per line. Development (`APP_ENV=development`) writes readable console lines. `APP_LOG_LEVEL` sets the level.
- uvicorn, SQLAlchemy and Alembic logs go through the same formatter. SQLAlchemy, httpx and httpcore are limited to warnings, because SQL parameters and request URLs can carry data.
- Event names are snake_case: `app_startup`, `http_request`, `readiness_failed`, `unhandled_exception`.

## Request IDs

`RequestIdMiddleware` (`middleware.py`) is the outermost middleware. For each HTTP request it:

- keeps an incoming `X-Request-ID` that matches `^[A-Za-z0-9-]{1,64}$`, otherwise generates `uuid4().hex`
- binds `request_id` to structlog's context, so every log line of the request carries it, and resets the context afterwards
- sets the `X-Request-ID` response header
- emits one `http_request` event with `method`, `path` (no query string), `status` and `duration_ms`
- logs an unhandled exception as `unhandled_exception` with the traceback and the id, and answers with the generic 500 body

uvicorn's access log is disabled by `configure_logging`, because it prints query strings. `http_request` replaces it. Pass `--no-access-log` to uvicorn as well, so uvicorn does not format access lines at all.

## Redaction

`redact_secrets` runs on every line, after tracebacks are formatted and before rendering:

- Keys at any depth that match `SENSITIVE_KEY_PATTERN` (case-insensitive: `authorization`, `cookie`, `api_key`, `apikey`, `password`, `secret`, `token`, `database_url`) get the value `[REDACTED]`. Extend the pattern there, in one place.
- URL passwords in any string, including tracebacks and object reprs, become `scheme://user:***@host`.

Redaction is a safety net, not permission. Never log request or response bodies, full settings, whole header sets or query strings.

## Retention (D9)

Logs go to stdout only; there are no log files and no external sinks. With Docker Compose, the `json-file` driver with `max-size: 10m` and `max-file: 3` bounds what is kept (configured in M00-T09).

## LLM call metadata (M01, REA-74)

Every provider attempt (succeeded, failed, cancelled or retried) becomes one `llm_calls` row
(migration `0003_llm_calls`; `0005_context` adds `prompt_sha256` and `context_meta`; mapping in
`models.py`). `llm_calls.py` holds the recorder:

- `record_llm_call(sessionmaker, record)` writes the gateway's `AttemptRecord` in **its own
  transaction**, so the row survives a failed or cancelled turn, then logs `llm_call_finished`.
- The row holds ids (`session_id`, `turn_id`, `request_id`, `parent_execution_id`), versions
  (`prompt_id`, `prompt_version`, `prompt_sha256` from migration `0005_context`, provider, adapter,
  requested and reported model), `params`
  (only `max_output_tokens`, `stream` and the timeouts), usage, cost and timings. Never messages,
  prompt text or keys.
- Usage is what the provider reported; `NULL` is unknown, never 0. `estimated_cost_usd` is `NULL`
  for an unpriced model or incomplete usage, and `pricing_source` names the price table
  (`litellm-local@<version>`, or `fake-fixture` for fake-mode fixture prices).
- `session_usage_totals(sessionmaker, session_id)` sums the known `input_tokens`, `output_tokens`,
  `cached_input_tokens` and `estimated_cost_usd`, and sets `incomplete: true` when any row has one of
  them unknown. Served as `usage_totals` by `GET /api/sessions/{id}` and as
  `usage_updated.session_totals`.
- `context_meta` (M03 D13, REA-31) is how the call's context was built: the context policy version,
  `W`, `R`, `m`, the input budget, the local estimate and its estimator, and every pack item with
  its priority, tokens and action (`kept`, `dropped`, `condensed`, `elided`). Ids and numbers only,
  never text. The recorder adds `estimate_error_ratio` = estimated / reported input tokens for that
  attempt; it is `null` when the provider reported no input tokens (unknown, never 0). A call
  without a context pack (the M01 baseline) stores `NULL`.
- In `llm_call_finished`, token counts are logged as `usage={"input": ..., "output": ...,
  "cached_input": ..., "reasoning": ..., "total": ...}`: a key containing `token` would be masked
  by the redaction pattern.

## Tool execution metadata (M05 D11; REA-85)

Every tool call the decision model asks for becomes one `tool_executions` row (migration
`0007_agent_tools`; mapping `ToolExecution` in `models.py`): executed, rejected (unknown, wrong
phase, invalid arguments, duplicate, over budget) and ignored (a stray call in a step that offered
no tools). `tool_executions.py` holds the repository; `app.interview.tool_journal` builds the record.

- `record_tool_execution(sessionmaker, record)` writes the row in **its own transaction** right
  after the call is handled, so the rows of a failed or cancelled attempt survive, then logs
  `tool_executed` (ids, `tool_name`, `status`, `duration_ms`, `iteration`, `sequence`, `recorded`).
- Columns: `session_id`, `turn_id`, `turn_attempt` (a retry writes the next), `llm_call_id` (the
  decision step that asked), `iteration` (that step's number: 1-3, up to 4 for calls the
  finalization ignored), `sequence` (1, 2, ... across the attempt), `tool_name` (at most 64
  characters), `provider_tool_call_id`, `phase`, `status` (`succeeded` or a `ToolErrorCode`),
  `duration_ms` (`NULL` when the tool did not run) and `result_meta`.
- `result_meta` is `ToolResultMeta` (`schema_version` 1, `extra="forbid"`, integers only):
  `result_bytes` (the result text the model saw; 0 for an ignored call), `truncated` and per-tool
  counts (`fields_computed`, `missing_inputs`; `node_count`, `edge_count`, `cycles_returned`,
  `paths_returned`, `disconnected_nodes_returned`, `components_returned`, `dependencies_returned`,
  `labels_returned`; `constraints_staged`). Never an argument, label or result value.
- The journal shields the write from cancellation, and a failing write logs
  `tool_execution_record_failed` (error type only) without changing the loop or the turn. A call not
  yet handled when the turn is cancelled gets no row: there is no `cancelled` status.

## Debug traces (M03 D11, D12; REA-46)

Opt-in records of what the metadata above leaves out on purpose: rendered prompts, request payloads,
raw answers, context assembly and structured-output validation failures. They duplicate sensitive
local interview content. `debug_traces.py` holds the toggle, redaction, size cap, writer and pruning.

- **Toggle:** `DebugTracing` on `app.state`, in process memory, off at every start. A turn attempt
  reads it **once**, when it starts (`workflow/runner.py`), and passes one `DebugTraceWriter` (or
  `None`) to the gateway, the context assembler and the nodes. Switching it mid-turn changes only the
  next attempt. Eval runs are never traced. Tracing adds no LLM call and changes no behavior.
- **Kinds**, all with `session_id`, `turn_id` and a per-attempt `execution_id`:
  `context_assembly` and `prompt_rendered` once per call (decision, response, summary);
  `llm_request` and `llm_response` per provider attempt, with its `llm_call_id`; `validation_failure`
  for a structured answer that failed its schema; `tool_execution` (M05, REA-85, migration
  `0008_tool_execution_trace`) once per requested tool call, with its raw arguments and the result
  text the model saw (`null` for an ignored call), linked by the decision step's `llm_call_id`.
  `llm_calls.parent_execution_id` stays unset.
- **Redaction** (`redaction_version` `1`), before anything is stored and never logged: authorization
  keys dropped and `Authorization:`/`Bearer` values in text masked; `reasoning`/`thinking` keys and
  `<think>`/`<thinking>`/`<reasoning>` blocks removed; then the log processor (`redact_value`):
  sensitive key names, every loaded secret, `sk-` keys, URL passwords. Numbers and bools under a
  sensitive key name stay (token counts must remain readable); strings there are masked. NUL and lone
  surrogates are replaced, because JSONB cannot hold them.
- **Size cap:** a payload over 256 KiB (compact UTF-8 JSON) is stored as `{"truncated_json": "..."}`,
  the start of that JSON, with `truncated = true`; `payload_bytes` is the full redacted size.
- **Failure:** a failed write logs `debug_trace_write_failed` (kind and error type) and the turn goes on.
- **Retention:** rows older than 30 days are deleted once at startup (`debug_traces_pruned`, best
  effort like the turn sweep; `debug_traces_prune_failed` when the database does not answer).
- **Endpoints** (`debug_router.py`, M00 D6 errors, D7 CSRF on PUT and DELETE):
  `GET`/`PUT /api/settings/debug-tracing` (`{enabled}`), `GET /api/debug-traces?session_id=&turn_id=&limit=`
  (newest first, `limit` 1 to 200, default 50) and `DELETE /api/debug-traces[?session_id=]` (204,
  touches only `debug_traces`).

## Execution Inspector (M07 D9, A7; REA-93)

Read-only views over the rows above (`inspector.py`, routes in `inspector_router.py`):

- `GET /api/inspector/sessions/{id}/executions`: turns → `llm_calls` (with `tool_executions`),
  phase summaries, report jobs → calls by `llm_calls.report_job_id`, grouped per job attempt by
  `parent_execution_id`; calls that fit none of these are under `other_calls`. One query per table.
  Carries the exact `call_count` and the session's usage totals.
- `GET /api/inspector/executions/{id}`: one call with its tool executions, `context_meta`, its
  debug traces (`debug_traces.llm_call_id`) and, only for the turn's last succeeded `decision`
  call of a completed turn, the **committed turn decision** (`turns.decision`). Report calls have
  no traces (M06 A24) and say so in `traces_note`.
- `GET /api/inspector/report-jobs/{id}`: job state, timings, calls and usage totals.
- 404 `not_found` for unknown IDs. Every child query also matches the owner's `session_id`.
- Unknown numbers are `null` ("unknown" in the UI), never 0. Never returned: `params`, message
  content, keys, `report_jobs.error_message` (only error codes). JSON documents go through
  `redact_payload` again and then have their mapping keys masked; provider-sourced display strings
  (model names, tool names, error codes, pricing source) go through `redact_text`. The M03 writer is
  unchanged.
- The session list in the UI is the REA-88 `GET /api/sessions` list (usage totals, no call
  count); the exact call count is in the session detail.
