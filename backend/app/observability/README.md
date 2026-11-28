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

## Not yet

No execution or LLM-call metadata tables (M01), no debug tracing, prompt storage or inspector (M03/M07).
