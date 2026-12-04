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

## Not yet

No debug tracing, prompt storage or inspector (M03/M07).
