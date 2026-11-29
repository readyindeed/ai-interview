"""The lifespan's startup sweep is best effort (REA-59, user decision of 2026-11-29).

When the database cannot be reached, the sweep logs a warning and the app
still starts; readiness reports the database state. Unit tests replace the
real sweep (see ``tests/unit/conftest.py``), so no test here touches a database.
"""

import asyncio
import logging

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

import app.factory
from app.config import Settings
from app.factory import create_app
from app.readiness import ReadinessResult
from tests.conftest import SENTINEL_SECRET, serve


async def _ready() -> ReadinessResult:
    return ReadinessResult(ready=True)


async def test_sweep_runs_once_at_startup(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[object] = []

    async def sweep(sessionmaker: async_sessionmaker[AsyncSession]) -> int:
        calls.append(sessionmaker)
        return 2

    monkeypatch.setattr(app.factory, "sweep_running_turns", sweep)
    application = create_app(settings, readiness_check=_ready)
    async with serve(application) as client:
        assert (await client.get("/api/health")).status_code == 200
        assert calls == [application.state.sessionmaker]


async def test_failed_sweep_is_logged_and_startup_continues(
    settings: Settings, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    async def sweep(sessionmaker: async_sessionmaker[AsyncSession]) -> int:
        raise OSError(f"connection refused for {SENTINEL_SECRET}")

    monkeypatch.setattr(app.factory, "sweep_running_turns", sweep)
    caplog.set_level(logging.WARNING)
    async with serve(create_app(settings, readiness_check=_ready)) as client:
        assert (await client.get("/api/health")).status_code == 200
    assert "startup_sweep_failed" in caplog.text
    assert SENTINEL_SECRET not in caplog.text


async def test_hanging_sweep_times_out(
    settings: Settings, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    async def sweep(sessionmaker: async_sessionmaker[AsyncSession]) -> int:
        await asyncio.sleep(60)
        return 0

    monkeypatch.setattr(app.factory, "sweep_running_turns", sweep)
    monkeypatch.setattr(app.factory, "STARTUP_SWEEP_TIMEOUT_SECONDS", 0.05)
    caplog.set_level(logging.WARNING)
    async with asyncio.timeout(5):
        async with serve(create_app(settings, readiness_check=_ready)) as client:
            assert (await client.get("/api/health")).status_code == 200
    assert "startup_sweep_failed" in caplog.text
