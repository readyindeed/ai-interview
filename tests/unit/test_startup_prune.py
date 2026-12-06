"""The lifespan's debug-trace pruning is best effort (M03 D11), like the sweep.

Unit tests replace the real prune (see ``tests/unit/conftest.py``), so no test
here touches a database; ``tests/integration/test_debug_traces.py`` runs the real
one. Without the replacement every app a unit test builds would try to reach the
sentinel database host ``db`` and wait for the 2 s startup budget (REA-131).
"""

import asyncio
import logging
import socket
from datetime import datetime
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

import app.factory
from app.config import Settings
from app.factory import create_app
from app.readiness import ReadinessResult
from tests.conftest import SENTINEL_SECRET, serve


async def _ready() -> ReadinessResult:
    return ReadinessResult(ready=True)


async def test_unit_app_startup_resolves_no_host_name(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The outbound guard does not see DNS lookups, so this checks them directly.

    A startup task that reaches for the database looks up the sentinel host
    first. The spy fails the lookup at once instead of waiting for the resolver.
    """
    looked_up: list[Any] = []

    def spy(host: Any, *args: Any, **kwargs: Any) -> Any:
        looked_up.append(host)
        raise socket.gaierror(socket.EAI_NONAME, "lookup blocked by the test")

    monkeypatch.setattr(socket, "getaddrinfo", spy)
    async with serve(create_app(settings, readiness_check=_ready)) as client:
        assert (await client.get("/api/health")).status_code == 200
    assert looked_up == []


async def test_prune_runs_once_at_startup(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[object] = []

    async def prune(sessionmaker: async_sessionmaker[AsyncSession], *, now: datetime) -> int:
        calls.append(sessionmaker)
        return 3

    monkeypatch.setattr(app.factory, "prune_debug_traces", prune)
    application = create_app(settings, readiness_check=_ready)
    async with serve(application) as client:
        assert (await client.get("/api/health")).status_code == 200
        assert calls == [application.state.sessionmaker]


async def test_failed_prune_is_logged_and_startup_continues(
    settings: Settings, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    async def prune(sessionmaker: async_sessionmaker[AsyncSession], *, now: datetime) -> int:
        raise OSError(f"connection refused for {SENTINEL_SECRET}")

    monkeypatch.setattr(app.factory, "prune_debug_traces", prune)
    caplog.set_level(logging.WARNING)
    async with serve(create_app(settings, readiness_check=_ready)) as client:
        assert (await client.get("/api/health")).status_code == 200
    assert "debug_traces_prune_failed" in caplog.text
    assert SENTINEL_SECRET not in caplog.text


async def test_hanging_prune_times_out(
    settings: Settings, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    async def prune(sessionmaker: async_sessionmaker[AsyncSession], *, now: datetime) -> int:
        await asyncio.sleep(60)
        return 0

    monkeypatch.setattr(app.factory, "prune_debug_traces", prune)
    monkeypatch.setattr(app.factory, "STARTUP_SWEEP_TIMEOUT_SECONDS", 0.05)
    caplog.set_level(logging.WARNING)
    async with asyncio.timeout(5):
        async with serve(create_app(settings, readiness_check=_ready)) as client:
            assert (await client.get("/api/health")).status_code == 200
    assert "debug_traces_prune_failed" in caplog.text
