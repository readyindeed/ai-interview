"""The report parts of the lifespan (M06 D13, D14; REA-64): the startup sweep is best
effort, the checkpointer pool never needs the database to start, and neither ever
logs the database password or a provider key. No database: the sentinel URL points
at a closed local port."""

import asyncio
import logging
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import pytest
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

import app.factory
from app.config import Settings
from app.factory import create_app
from app.readiness import ReadinessResult
from app.reports.checkpointer import open_checkpointer
from app.reports.runner import ReportRunner
from tests.conftest import SENTINEL_SECRET, serve

FAKE_KEY = "sk-SENTINEL-provider-key-5d1e"  # not a real key
# A closed loopback port: every connection is refused at once, nothing leaves the host.
CLOSED_PORT_URL = f"postgresql+asyncpg://user:{SENTINEL_SECRET}@127.0.0.1:9/app"
MUTATION = {"Origin": "http://127.0.0.1:8000", "X-App-Request": "1"}


async def _ready() -> ReadinessResult:
    return ReadinessResult(ready=True)


async def test_the_report_sweep_runs_at_startup_and_logs_each_job(
    settings: Settings, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    job = uuid.uuid4()
    calls: list[object] = []

    async def sweep(sessionmaker: async_sessionmaker[AsyncSession]) -> list[uuid.UUID]:
        calls.append(sessionmaker)
        return [job]

    monkeypatch.setattr(app.factory, "interrupt_jobs", sweep)
    caplog.set_level(logging.INFO)
    application = create_app(settings, readiness_check=_ready)
    async with serve(application):
        assert calls == [application.state.sessionmaker]
    assert "report_startup_sweep_done" in caplog.text
    assert str(job) in caplog.text


@pytest.mark.parametrize("hang", [False, True])
async def test_a_failed_report_sweep_is_logged_and_startup_continues(
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    hang: bool,
) -> None:
    async def sweep(sessionmaker: async_sessionmaker[AsyncSession]) -> list[uuid.UUID]:
        if hang:
            await asyncio.sleep(60)
        raise OSError(f"connection refused for {SENTINEL_SECRET}")

    monkeypatch.setattr(app.factory, "interrupt_jobs", sweep)
    monkeypatch.setattr(app.factory, "STARTUP_SWEEP_TIMEOUT_SECONDS", 0.05)
    caplog.set_level(logging.WARNING)
    async with asyncio.timeout(5):
        async with serve(create_app(settings, readiness_check=_ready)) as client:
            assert (await client.get("/api/health")).status_code == 200
    assert "report_startup_sweep_failed" in caplog.text
    assert SENTINEL_SECRET not in caplog.text


async def test_the_lifespan_opens_and_closes_the_checkpointer_and_the_runner(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    events: list[str] = []

    @asynccontextmanager
    async def checkpointer(given: Settings) -> AsyncIterator[InMemorySaver]:
        assert given is application.state.settings
        events.append("open")
        yield InMemorySaver()
        events.append("close")

    async def shutdown(self: ReportRunner) -> None:
        events.append("shutdown")

    monkeypatch.setattr(app.factory, "open_checkpointer", checkpointer)
    monkeypatch.setattr(ReportRunner, "shutdown", shutdown)
    application = create_app(settings, readiness_check=_ready)
    async with serve(application):
        assert isinstance(application.state.report_runner, ReportRunner)
        assert events == ["open"]
    assert events == ["open", "shutdown", "close"]  # jobs stop before the pool closes
    assert not hasattr(application.state, "report_runner")


async def test_the_pool_does_not_wait_for_the_database_nor_log_its_password(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """D13: the app starts while the database is down; the DSN is never logged."""
    caplog.set_level(logging.DEBUG)
    settings = Settings(database_url=CLOSED_PORT_URL)  # type: ignore[arg-type]
    async with asyncio.timeout(5):
        async with open_checkpointer(settings):
            await asyncio.sleep(0.5)  # the pool tries, and fails, in the background
    assert "error connecting" in caplog.text  # psycopg did log the failed attempt
    assert SENTINEL_SECRET not in caplog.text


async def test_no_report_route_logs_the_dsn_or_the_key(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """The real pool against a refused port, a key in memory, and the report routes."""
    monkeypatch.setattr(app.factory, "open_checkpointer", open_checkpointer)
    caplog.set_level(logging.DEBUG)
    settings = Settings(  # type: ignore[call-arg]
        database_url=CLOSED_PORT_URL, llm_adapter="litellm", openai_api_key=FAKE_KEY
    )
    async with asyncio.timeout(10), serve(create_app(settings, readiness_check=_ready)) as client:
        await asyncio.sleep(0.3)
        for path in (
            f"/api/sessions/{uuid.uuid4()}/report-jobs",
            f"/api/report-jobs/{uuid.uuid4()}/resume",
        ):
            response = await client.post(path, json={}, headers=MUTATION)
            assert response.status_code >= 400
    for secret in (SENTINEL_SECRET, FAKE_KEY):
        assert secret not in caplog.text


# --- the checkpoint sweep (REA-146) ------------------------------------------------------------


async def test_the_checkpoint_sweep_deletes_each_thread_with_the_runners_graph(
    settings: Settings, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    deleted: list[tuple[object, str]] = []

    async def threads(sessionmaker: async_sessionmaker[AsyncSession]) -> list[str]:
        assert sessionmaker is application.state.sessionmaker
        return ["report:a", "report:b"]

    async def delete(graph: object, thread_id: str) -> None:
        deleted.append((graph, thread_id))

    monkeypatch.setattr(app.factory, "threads_to_delete", threads)
    monkeypatch.setattr(app.factory, "delete_thread", delete)
    caplog.set_level(logging.INFO)
    application = create_app(settings, readiness_check=_ready)
    async with serve(application):
        graph = application.state.report_runner.graph
        assert deleted == [(graph, "report:a"), (graph, "report:b")]
    assert "report_checkpoint_sweep_done" in caplog.text


@pytest.mark.parametrize("hang", [False, True])
async def test_a_failed_checkpoint_sweep_is_logged_and_startup_continues(
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    hang: bool,
) -> None:
    async def threads(sessionmaker: async_sessionmaker[AsyncSession]) -> list[str]:
        if hang:
            await asyncio.sleep(60)
        raise OSError(f"connection refused for {SENTINEL_SECRET}")

    monkeypatch.setattr(app.factory, "threads_to_delete", threads)
    monkeypatch.setattr(app.factory, "STARTUP_SWEEP_TIMEOUT_SECONDS", 0.05)
    caplog.set_level(logging.WARNING)
    async with asyncio.timeout(5):
        async with serve(create_app(settings, readiness_check=_ready)) as client:
            assert (await client.get("/api/health")).status_code == 200
    assert "report_checkpoint_sweep_failed" in caplog.text
    assert SENTINEL_SECRET not in caplog.text
