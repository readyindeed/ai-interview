import logging

import pytest
from fastapi import APIRouter, FastAPI

from app.config import Settings
from app.factory import create_app
from app.readiness import ReadinessResult
from tests.conftest import SENTINEL_SECRET, serve

INTERNAL_DETAIL = "boom: internal detail that must not leak"


def _event(record: logging.LogRecord) -> str | None:
    """The structlog event name of a captured record (its ``msg`` is the event dict)."""
    return record.msg.get("event") if isinstance(record.msg, dict) else None


async def _not_ready() -> ReadinessResult:
    return ReadinessResult(ready=False, reason="db_unreachable")


def _app(settings: Settings) -> FastAPI:
    """The production app with a fake readiness check: unit tests never reach a database."""
    return create_app(settings, readiness_check=_not_ready)


def _app_with_test_routes(settings: Settings) -> FastAPI:
    """The production app plus routes that exist only in tests."""
    app = _app(settings)
    router = APIRouter()

    @router.get("/test-only/fail")
    async def fail() -> None:
        raise RuntimeError(INTERNAL_DETAIL)

    @router.get("/test-only/items/{item_id}")
    async def item(item_id: int) -> dict[str, int]:
        return {"item_id": item_id}

    app.include_router(router, prefix="/api")
    return app


async def test_health_returns_ok(settings: Settings) -> None:
    async with serve(_app(settings)) as client:
        response = await client.get("/api/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


async def test_not_ready_returns_503_and_logs_only_the_reason(
    settings: Settings, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.WARNING)
    async with serve(_app(settings)) as client:
        response = await client.get("/api/ready")
    assert response.status_code == 503
    assert response.json() == {"status": "not_ready"}
    [record] = [r for r in caplog.records if _event(r) == "readiness_failed"]
    assert record.msg["reason"] == "db_unreachable"  # type: ignore[index]
    assert "db_unreachable" not in response.text  # the reason stays in the logs


async def test_ready_uses_injected_check(settings: Settings) -> None:
    async def always_ready() -> ReadinessResult:
        return ReadinessResult(ready=True)

    async with serve(create_app(settings, readiness_check=always_ready)) as client:
        response = await client.get("/api/ready")
    assert response.status_code == 200
    assert response.json() == {"status": "ready"}


@pytest.mark.parametrize("path", ["/api/does-not-exist", "/api/health/extra", "/api"])
async def test_unknown_api_path_returns_json_404(settings: Settings, path: str) -> None:
    async with serve(_app(settings)) as client:
        response = await client.get(path)
    assert response.status_code == 404
    assert response.headers["content-type"] == "application/json"
    assert response.json() == {"error": {"code": "not_found", "message": "Not Found"}}


async def test_wrong_method_returns_json_405(settings: Settings) -> None:
    async with serve(_app(settings)) as client:
        # Valid CSRF headers, so the request reaches the router (see test_security.py).
        response = await client.post(
            "/api/health", headers={"Origin": "http://127.0.0.1:8000", "X-App-Request": "1"}
        )
    assert response.status_code == 405
    assert response.json()["error"]["code"] == "method_not_allowed"


async def test_unhandled_exception_returns_generic_500(settings: Settings) -> None:
    async with serve(_app_with_test_routes(settings)) as client:
        response = await client.get("/api/test-only/fail")
    assert response.status_code == 500
    assert response.json() == {
        "error": {"code": "internal_error", "message": "Internal server error."}
    }
    assert "boom" not in response.text
    assert "Traceback" not in response.text


async def test_validation_error_does_not_echo_input(settings: Settings) -> None:
    async with serve(_app_with_test_routes(settings)) as client:
        response = await client.get("/api/test-only/items/not-a-number-XYZ")
    assert response.status_code == 422
    assert response.json() == {
        "error": {"code": "validation_error", "message": "Request validation failed."}
    }
    assert "XYZ" not in response.text


async def test_docs_and_schema_endpoints_are_disabled(settings: Settings) -> None:
    async with serve(_app(settings)) as client:
        for path in ("/docs", "/redoc", "/openapi.json"):
            assert (await client.get(path)).status_code == 404


async def test_lifespan_runs_startup_and_shutdown_once_each(
    settings: Settings, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger="app.factory")
    async with serve(_app(settings)) as client:
        await client.get("/api/health")
        await client.get("/api/ready")
        events = [_event(r) for r in caplog.records]
        assert events.count("app_startup") == 1
        assert "app_shutdown" not in events
    events = [_event(r) for r in caplog.records]
    assert events.count("app_startup") == 1
    assert events.count("app_shutdown") == 1


async def test_database_url_never_in_responses_or_logs(
    settings: Settings, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    bodies = []
    async with serve(_app_with_test_routes(settings)) as client:
        for path in ("/api/health", "/api/ready", "/api/nope", "/api/test-only/fail"):
            response = await client.get(path)
            bodies.append(response.text + str(response.headers))
    assert all(SENTINEL_SECRET not in body for body in bodies)
    assert SENTINEL_SECRET not in caplog.text
