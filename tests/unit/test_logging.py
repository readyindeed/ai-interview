"""Structured logging, request correlation IDs and secret redaction (REA-10)."""

import asyncio
import io
import json
import logging
from typing import Any

import pytest
import structlog
from fastapi import APIRouter, FastAPI, Request

from app.config import Settings
from app.factory import create_app
from app.observability.logging import REDACTED, configure_logging, redact_secrets
from app.readiness import ReadinessResult
from tests.conftest import SENTINEL_DATABASE_URL, SENTINEL_SECRET, serve

logger = structlog.stdlib.get_logger(__name__)


async def _ready() -> ReadinessResult:
    return ReadinessResult(ready=True)


def _app(settings: Settings) -> FastAPI:
    app = create_app(settings, readiness_check=_ready)
    router = APIRouter()

    @router.get("/test-only/log/{marker}")
    async def log_marker(marker: str) -> dict[str, str]:
        logger.info("marker_before", marker=marker)
        await asyncio.sleep(0.01)  # let the other requests interleave
        logging.getLogger("app.test").info("stdlib line for %s", marker)
        logger.info("marker_after", marker=marker)
        return {"marker": marker}

    @router.get("/test-only/fail")
    async def fail() -> None:
        raise ConnectionError(f"cannot connect to {SENTINEL_DATABASE_URL}")

    @router.get("/test-only/secrets")
    async def secrets(request: Request) -> dict[str, str]:
        logger.info(
            "secret_probe",
            settings=request.app.state.settings.model_dump(),
            database_url=SENTINEL_DATABASE_URL,
            authorization=request.headers.get("authorization"),
            nested={"provider": {"api_key": SENTINEL_SECRET, "model": "fast"}},
            message=f"using {SENTINEL_DATABASE_URL}",
        )
        return {}

    app.include_router(router, prefix="/api")
    return app


def _configured(settings: Settings) -> tuple[FastAPI, io.StringIO]:
    """The app with its log output redirected to a buffer."""
    app = _app(settings)
    stream = io.StringIO()
    configure_logging(settings, stream=stream)
    return app, stream


def _lines(stream: io.StringIO) -> list[dict[str, Any]]:
    return [json.loads(line) for line in stream.getvalue().splitlines()]


def _request_lines(stream: io.StringIO) -> list[dict[str, Any]]:
    return [line for line in _lines(stream) if line["event"] == "http_request"]


# --- Request IDs --------------------------------------------------------------


async def test_valid_request_id_is_kept_and_echoed(settings: Settings) -> None:
    app, stream = _configured(settings)
    async with serve(app) as client:
        response = await client.get("/api/health", headers={"X-Request-ID": "abc-123-DEF"})
    assert response.headers["X-Request-ID"] == "abc-123-DEF"
    [line] = _request_lines(stream)
    assert line["request_id"] == "abc-123-DEF"


@pytest.mark.parametrize("incoming", ["a" * 65, "bad id", "bad_id", "x;y", ""])
async def test_invalid_request_id_is_replaced(settings: Settings, incoming: str) -> None:
    app, stream = _configured(settings)
    async with serve(app) as client:
        response = await client.get("/api/health", headers={"X-Request-ID": incoming})
    request_id = response.headers["X-Request-ID"]
    assert request_id != incoming
    assert len(request_id) == 32
    int(request_id, 16)  # uuid4().hex
    assert _request_lines(stream)[0]["request_id"] == request_id


async def test_missing_request_id_is_generated(settings: Settings) -> None:
    app, stream = _configured(settings)
    async with serve(app) as client:
        first = await client.get("/api/health")
        second = await client.get("/api/health")
    ids = [first.headers["X-Request-ID"], second.headers["X-Request-ID"]]
    assert len(set(ids)) == 2
    assert [line["request_id"] for line in _request_lines(stream)] == ids


async def test_every_line_of_a_request_carries_its_request_id(settings: Settings) -> None:
    app, stream = _configured(settings)
    async with serve(app) as client:
        await client.get("/api/test-only/log/one", headers={"X-Request-ID": "req-1"})
    lines = [line for line in _lines(stream) if line.get("request_id") or "marker" in line]
    events = [line["event"] for line in lines]
    assert events == ["marker_before", "stdlib line for one", "marker_after", "http_request"]
    assert {line["request_id"] for line in lines} == {"req-1"}


async def test_http_request_event_fields(settings: Settings) -> None:
    app, stream = _configured(settings)
    async with serve(app) as client:
        await client.get("/api/nope?token=abc", headers={"X-Request-ID": "r1"})
    [line] = _request_lines(stream)
    assert line["method"] == "GET"
    assert line["path"] == "/api/nope"  # never the query string
    assert line["status"] == 404
    assert isinstance(line["duration_ms"], float)
    assert line["level"] == "info"
    assert line["timestamp"].endswith("Z")
    assert "abc" not in stream.getvalue()


async def test_concurrent_requests_do_not_share_request_ids(settings: Settings) -> None:
    app, stream = _configured(settings)
    markers = [f"m{i}" for i in range(20)]
    async with serve(app) as client:
        responses = await asyncio.gather(
            *(
                client.get(f"/api/test-only/log/{m}", headers={"X-Request-ID": f"id-{m}"})
                for m in markers
            )
        )
    assert [r.headers["X-Request-ID"] for r in responses] == [f"id-{m}" for m in markers]
    marker_lines = [line for line in _lines(stream) if "marker" in line]
    assert len(marker_lines) == 40
    for line in marker_lines:
        assert line["request_id"] == f"id-{line['marker']}"
    for m in markers:
        stdlib = [line for line in _lines(stream) if line["event"] == f"stdlib line for {m}"]
        assert [line["request_id"] for line in stdlib] == [f"id-{m}"]
    assert structlog.contextvars.get_contextvars() == {}


async def test_unhandled_error_is_logged_once_with_request_id(settings: Settings) -> None:
    app, stream = _configured(settings)
    async with serve(app) as client:
        response = await client.get("/api/test-only/fail", headers={"X-Request-ID": "boom-1"})
    assert response.status_code == 500
    assert response.headers["X-Request-ID"] == "boom-1"
    assert response.json() == {
        "error": {"code": "internal_error", "message": "Internal server error."}
    }
    lines = _lines(stream)
    errors = [line for line in lines if "exception" in line]
    assert len(errors) == 1
    assert errors[0]["request_id"] == "boom-1"
    assert "ConnectionError" in errors[0]["exception"]
    [request_line] = _request_lines(stream)
    assert request_line["status"] == 500
    assert SENTINEL_SECRET not in stream.getvalue()


async def test_lifespan_and_websocket_scopes_pass_through(settings: Settings) -> None:
    app, stream = _configured(settings)
    async with serve(app):
        pass
    assert _request_lines(stream) == []
    assert structlog.contextvars.get_contextvars() == {}


# --- Redaction ------------------------------------------------------------------


async def test_sentinel_secret_never_reaches_log_output(settings: Settings) -> None:
    for env in ("production", "development"):
        env_settings = settings.model_copy(update={"env": env, "log_level": "DEBUG"})
        app, stream = _configured(env_settings)
        async with serve(app) as client:
            await client.get(
                "/api/test-only/secrets", headers={"Authorization": f"Bearer {SENTINEL_SECRET}"}
            )
            await client.get("/api/test-only/fail")
        output = stream.getvalue()
        assert "secret_probe" in output
        assert "ConnectionError" in output
        assert SENTINEL_SECRET not in output, env


def test_redaction_masks_keys_case_insensitively_and_nested() -> None:
    event = {
        "event": "x",
        "Authorization": "Bearer s",
        "set-cookie": "s",
        "X_API_KEY": "s",
        "apikey": "s",
        "user_password": "s",
        "client_secret": "s",
        "refresh_token": "s",
        "database_url": "s",
        "nested": {"deeper": {"Token": "s", "ok": 1}, "items": [{"password": "s"}]},
        "status": 200,
    }
    result = redact_secrets(None, "info", event)
    assert result["Authorization"] == REDACTED
    assert result["set-cookie"] == REDACTED
    assert result["X_API_KEY"] == REDACTED
    assert result["apikey"] == REDACTED
    assert result["user_password"] == REDACTED
    assert result["client_secret"] == REDACTED
    assert result["refresh_token"] == REDACTED
    assert result["database_url"] == REDACTED
    assert result["nested"] == {
        "deeper": {"Token": REDACTED, "ok": 1},
        "items": [{"password": REDACTED}],
    }
    assert result["status"] == 200


def test_redaction_masks_url_passwords_in_any_string() -> None:
    event = {
        "event": "connecting to postgresql+asyncpg://user:hunter2@db:5432/app now",
        "exception": "Traceback ...\nOSError: redis://:pw@cache:6379 and https://a:b@x.org/p",
        "plain": "https://example.org/path@v1",
        "other": ("http://u:p@h", 1),
    }
    result = redact_secrets(None, "info", event)
    assert result["event"] == "connecting to postgresql+asyncpg://user:***@db:5432/app now"
    assert "hunter2" not in result["event"]
    assert result["exception"].endswith("redis://:***@cache:6379 and https://a:***@x.org/p")
    assert result["plain"] == "https://example.org/path@v1"
    assert result["other"] == ["http://u:***@h", 1]


def test_redaction_masks_url_passwords_inside_object_reprs() -> None:
    class Holder:
        def __repr__(self) -> str:
            return "Holder(postgresql://u:pw@h/db)"

    result = redact_secrets(None, "info", {"event": "x", "holder": Holder()})
    assert result["holder"] == "Holder(postgresql://u:***@h/db)"


# --- Output format ----------------------------------------------------------------


def test_production_output_is_one_json_object_per_line(settings: Settings) -> None:
    stream = io.StringIO()
    configure_logging(settings, stream=stream)
    logging.getLogger("uvicorn.error").info("Started server process [%d]", 42)
    logging.getLogger("uvicorn").info("Uvicorn running on %s", "http://127.0.0.1:8000")
    logging.getLogger("sqlalchemy.engine").warning("pool warning")
    logging.getLogger("alembic.runtime.migration").warning("migration note")
    logger.info("app_event", count=3)
    try:
        raise ValueError("multi\nline")
    except ValueError:
        logger.exception("failure_event")

    lines = _lines(stream)  # every line parses on its own
    assert [line["event"] for line in lines] == [
        "Started server process [42]",
        "Uvicorn running on http://127.0.0.1:8000",
        "pool warning",
        "migration note",
        "app_event",
        "failure_event",
    ]
    for line in lines:
        assert {"event", "level", "timestamp", "logger"} <= line.keys()
    assert lines[0]["logger"] == "uvicorn.error"
    assert lines[4]["count"] == 3
    assert "ValueError: multi\nline" in lines[5]["exception"]


def test_uvicorn_access_log_is_silenced(settings: Settings) -> None:
    stream = io.StringIO()
    configure_logging(settings, stream=stream)
    logging.getLogger("uvicorn.access").info('127.0.0.1 - "GET /api/health?token=x" 200')
    assert stream.getvalue() == ""


def test_development_output_is_console_formatted(settings: Settings) -> None:
    stream = io.StringIO()
    configure_logging(settings.model_copy(update={"env": "development"}), stream=stream)
    logger.info("dev_event", answer=42)
    output = stream.getvalue()
    assert "dev_event" in output
    assert "answer" in output
    with pytest.raises(json.JSONDecodeError):
        json.loads(output)


def test_log_level_is_applied(settings: Settings) -> None:
    stream = io.StringIO()
    configure_logging(settings.model_copy(update={"log_level": "WARNING"}), stream=stream)
    logger.info("hidden_event")
    logger.warning("shown_event")
    assert [line["event"] for line in _lines(stream)] == ["shown_event"]


def test_reconfiguring_does_not_duplicate_handlers(settings: Settings) -> None:
    first = io.StringIO()
    second = io.StringIO()
    configure_logging(settings, stream=first)
    configure_logging(settings, stream=second)
    logger.info("once")
    assert first.getvalue() == ""
    assert len(_lines(second)) == 1
