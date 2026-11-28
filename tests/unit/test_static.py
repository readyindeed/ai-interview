"""Serving the built frontend (D6): ``/assets``, real files, and the SPA fallback.

``/api/*`` always wins: an unknown API path is a JSON 404, never ``index.html``.
"""

import asyncio
import logging
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI

from app.config import Settings
from app.factory import create_app
from app.readiness import ReadinessResult
from tests.conftest import SENTINEL_DATABASE_URL, serve

INDEX_HTML = "<!doctype html><title>spa-index-marker</title>"
OUTSIDE_CONTENT = "outside-the-static-dir"


async def _ready() -> ReadinessResult:
    return ReadinessResult(ready=True)


def _settings(static_dir: Path | None, **overrides: Any) -> Settings:
    return Settings(
        database_url=SENTINEL_DATABASE_URL,  # type: ignore[arg-type]
        static_dir=static_dir,
        **overrides,
    )


@pytest.fixture
def static_dir(tmp_path: Path) -> Path:
    """A built frontend, plus a file next to it that must never be served."""
    root = tmp_path / "static"
    (root / "assets").mkdir(parents=True)
    (root / "index.html").write_text(INDEX_HTML)
    (root / "favicon.svg").write_text("<svg xmlns='http://www.w3.org/2000/svg'/>")
    (root / "assets" / "index-abc123.js").write_text("console.log('app')")
    (root / "assets" / "index-abc123.css").write_text("body{}")
    (root / "nested").mkdir()
    (tmp_path / "secret.txt").write_text(OUTSIDE_CONTENT)
    return root


def _app(settings: Settings) -> FastAPI:
    return create_app(settings, readiness_check=_ready)


@pytest.fixture
async def client(static_dir: Path) -> AsyncIterator[httpx.AsyncClient]:
    async with serve(_app(_settings(static_dir))) as c:
        yield c


def _assert_index(response: httpx.Response) -> None:
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert "spa-index-marker" in response.text


def _assert_json_404(response: httpx.Response) -> None:
    assert response.status_code == 404
    assert response.headers["content-type"] == "application/json"
    assert response.json() == {"error": {"code": "not_found", "message": "Not Found"}}


# --- Serving ----------------------------------------------------------------------


@pytest.mark.parametrize("path", ["/", "/interview", "/sessions/123/report", "/nested"])
async def test_non_api_paths_serve_index_html(client: httpx.AsyncClient, path: str) -> None:
    _assert_index(await client.get(path))


async def test_real_top_level_files_are_served(client: httpx.AsyncClient) -> None:
    response = await client.get("/favicon.svg")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("image/svg+xml")
    assert "<svg" in response.text


@pytest.mark.parametrize(
    ("path", "content_type"),
    [
        ("/assets/index-abc123.js", "text/javascript"),
        ("/assets/index-abc123.css", "text/css"),
    ],
)
async def test_assets_are_served(client: httpx.AsyncClient, path: str, content_type: str) -> None:
    response = await client.get(path)
    assert response.status_code == 200
    assert response.headers["content-type"].startswith(content_type)


async def test_missing_asset_is_a_json_404_not_index_html(client: httpx.AsyncClient) -> None:
    """A missing hashed bundle must fail loudly, not load HTML as JavaScript."""
    _assert_json_404(await client.get("/assets/index-old999.js"))


async def test_head_is_served_without_a_body(client: httpx.AsyncClient) -> None:
    response = await client.head("/")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert response.content == b""


async def test_static_responses_carry_the_security_headers(client: httpx.AsyncClient) -> None:
    for path in ("/", "/favicon.svg", "/assets/index-abc123.js", "/assets/missing.js"):
        response = await client.get(path)
        assert response.headers["x-content-type-options"] == "nosniff", path
        assert "frame-ancestors 'none'" in response.headers["content-security-policy"], path


# --- /api always wins ---------------------------------------------------------------


@pytest.mark.parametrize("path", ["/api", "/api/", "/api/nope", "/api/nope/deeper"])
async def test_unknown_api_paths_are_json_404(client: httpx.AsyncClient, path: str) -> None:
    _assert_json_404(await client.get(path))


async def test_unknown_api_post_is_a_json_404(client: httpx.AsyncClient) -> None:
    response = await client.post(
        "/api/nope",
        json={},
        headers={"Origin": "http://127.0.0.1:8000", "X-App-Request": "1"},
    )
    _assert_json_404(response)


async def test_api_routes_still_answer(client: httpx.AsyncClient) -> None:
    response = await client.get("/api/health")
    assert response.json() == {"status": "ok"}


async def test_non_get_requests_never_get_index_html(client: httpx.AsyncClient) -> None:
    response = await client.post(
        "/interview",
        json={},
        headers={"Origin": "http://127.0.0.1:8000", "X-App-Request": "1"},
    )
    _assert_json_404(response)


# --- Path traversal ------------------------------------------------------------------


async def _raw_get(app: FastAPI, raw_path: bytes) -> tuple[int, bytes]:
    """Send a path exactly as given: HTTP clients normalize ``..`` segments away."""
    messages: list[dict[str, Any]] = []
    path = raw_path.decode("latin-1")
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": path,
        "raw_path": raw_path,
        "query_string": b"",
        "headers": [(b"host", b"127.0.0.1:8000")],
        "server": ("127.0.0.1", 8000),
        "client": ("127.0.0.1", 50000),
        "root_path": "",
    }

    requested = False
    connected = asyncio.Event()  # never set: the client stays connected

    async def receive() -> dict[str, Any]:
        # FileResponse listens for a disconnect while it sends; answering at once
        # on every call would spin forever without yielding to the event loop.
        nonlocal requested
        if not requested:
            requested = True
            return {"type": "http.request", "body": b"", "more_body": False}
        await connected.wait()
        return {"type": "http.disconnect"}

    async def send(message: dict[str, Any]) -> None:
        messages.append(message)

    await asyncio.wait_for(app(scope, receive, send), timeout=5)
    body = b"".join(m.get("body", b"") for m in messages[1:])
    return messages[0]["status"], body


@pytest.mark.parametrize(
    "path",
    [
        b"/../secret.txt",
        b"/nested/../../secret.txt",
        b"/assets/../../secret.txt",
        b"/..\\secret.txt",
        b"//secret.txt",
    ],
)
async def test_path_traversal_never_leaves_the_static_dir(static_dir: Path, path: bytes) -> None:
    status, body = await _raw_get(_app(_settings(static_dir)), path)
    assert OUTSIDE_CONTENT.encode() not in body
    assert status in {200, 404}  # index.html or not found, never the file


async def test_symlink_out_of_the_static_dir_is_not_followed(static_dir: Path) -> None:
    link = static_dir / "linked.txt"
    try:
        link.symlink_to(static_dir.parent / "secret.txt")
    except OSError:
        pytest.skip("this system cannot create symlinks")
    async with serve(_app(_settings(static_dir))) as client:
        response = await client.get("/linked.txt")
    assert OUTSIDE_CONTENT not in response.text


# --- Configuration -------------------------------------------------------------------


async def test_without_static_dir_there_are_no_static_routes() -> None:
    async with serve(_app(_settings(None))) as client:
        _assert_json_404(await client.get("/"))
        _assert_json_404(await client.get("/interview"))
        assert (await client.get("/api/health")).status_code == 200


async def test_static_dir_without_index_html_is_ignored_with_a_warning(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.WARNING)
    async with serve(_app(_settings(tmp_path))) as client:
        _assert_json_404(await client.get("/"))
    events = [r.msg for r in caplog.records if isinstance(r.msg, dict)]
    assert any(e.get("event") == "static_dir_without_index" for e in events)


def test_static_dir_is_read_from_the_environment(
    monkeypatch: pytest.MonkeyPatch, static_dir: Path
) -> None:
    from app.config import get_settings

    monkeypatch.setenv("APP_DATABASE_URL", SENTINEL_DATABASE_URL)
    monkeypatch.setenv("APP_STATIC_DIR", str(static_dir))
    assert get_settings().static_dir == static_dir


def test_static_dir_defaults_to_none(settings: Settings) -> None:
    assert settings.static_dir is None
