"""The Alembic environment and the empty baseline revision."""

import asyncio
import logging
import os
import subprocess
import sys
import uuid
from typing import Any

import pytest
from alembic import command
from sqlalchemy import make_url, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine

from app.config import Settings
from app.persistence.readiness import current_heads
from tests.integration.conftest import (
    REPO_ROOT,
    alembic_config,
    database_destination,
    settings_for,
)
from tests.integration.interview_fixtures import clear_interview_tables
from tests.outbound_guard import GUARDED_MAIN, OutboundConnectionBlocked, guarded

# alembic's command functions run env.py, which calls asyncio.run(). That is not
# allowed inside a running event loop, so async tests call them in a thread.


async def _revision(engine: AsyncEngine) -> tuple[str, ...]:
    async with engine.connect() as connection:
        return await current_heads(connection)


async def test_upgrade_downgrade_round_trip(
    engine: AsyncEngine, test_settings: Settings, caplog: pytest.LogCaptureFixture
) -> None:
    config = alembic_config(test_settings)
    caplog.set_level(logging.INFO, logger="alembic")
    try:
        # Start from a database with no revision applied.
        await asyncio.to_thread(command.downgrade, config, "base")
        assert await _revision(engine) == ()

        await asyncio.to_thread(command.upgrade, config, "head")
        assert await _revision(engine) == ("0004_interview_state",)

        caplog.clear()
        await asyncio.to_thread(command.upgrade, config, "head")
        assert await _revision(engine) == ("0004_interview_state",)
        assert "Running upgrade" not in caplog.text  # the second run is a no-op

        await asyncio.to_thread(command.downgrade, config, "base")
        assert await _revision(engine) == ()

        await asyncio.to_thread(command.upgrade, config, "head")
        assert await _revision(engine) == ("0004_interview_state",)
    finally:
        await asyncio.to_thread(command.upgrade, config, "head")


async def _sql(engine: AsyncEngine, statement: str, **params: Any) -> list[Any]:
    async with engine.begin() as connection:
        result = await connection.execute(text(statement), params)
        return list(result.all()) if result.returns_rows else []


async def test_m01_sessions_are_upgraded_and_m01_check_is_restored(
    engine: AsyncEngine, test_settings: Settings
) -> None:
    """0004_interview_state (D6): an M01 session gets the first phase, a zero
    count and an empty state.v1 domain state. Downgrade restores M01's CHECK."""
    config = alembic_config(test_settings)
    session_id = uuid.uuid4()
    try:
        await clear_interview_tables(engine)
        await asyncio.to_thread(command.downgrade, config, "0003_llm_calls")
        await _sql(
            engine,
            "INSERT INTO interview_sessions (id, scenario_id, scenario_version,"
            " scenario_content_hash, scenario_snapshot, snapshot_schema_version, provider,"
            " model_config, app_version)"
            " VALUES (:id, 's', 1, 'h', '{}', 1, 'openai', '{}', '0')",
            id=session_id,
        )
        await asyncio.to_thread(command.upgrade, config, "head")
        [row] = await _sql(
            engine,
            "SELECT status, current_phase, phase_turn_count, phase_active_ms,"
            " active_since IS NOT NULL, completion_kind, domain_state, state_version"
            " FROM interview_sessions",
        )
        assert tuple(row) == (
            "active",
            "problem_introduction",
            0,
            0,
            True,
            None,
            {"schema_version": "state.v1", "coverage": {}, "hints_used": {}},
            1,
        )

        await _sql(
            engine,
            "UPDATE interview_sessions SET status = 'paused', active_since = NULL",
        )
        # A paused session has no M01 status: downgrade refuses and changes nothing.
        with pytest.raises(IntegrityError):
            await asyncio.to_thread(command.downgrade, config, "0003_llm_calls")
        assert await _revision(engine) == ("0004_interview_state",)

        await _sql(
            engine,
            "UPDATE interview_sessions SET status = 'active', active_since = now()",
        )
        await asyncio.to_thread(command.downgrade, config, "0003_llm_calls")
        with pytest.raises(IntegrityError):
            await _sql(engine, "UPDATE interview_sessions SET status = 'paused'")
    finally:
        await asyncio.to_thread(command.upgrade, config, "head")
        await clear_interview_tables(engine)


def _guarded_alembic(
    database_url: str, allowed: tuple[str, int], *arguments: str
) -> subprocess.CompletedProcess[str]:
    """``alembic`` in a fresh interpreter, with the outbound guard installed first.

    A subprocess does not inherit this process's socket patches.
    """
    environment = {name: value for name, value in os.environ.items() if not name.startswith("APP_")}
    environment["APP_DATABASE_URL"] = database_url
    environment["PYTHONPATH"] = str(REPO_ROOT)
    host, port = allowed
    return subprocess.run(  # noqa: S603  # fixed arguments, test only
        [sys.executable, "-c", GUARDED_MAIN, host, str(port), "alembic", *arguments],
        cwd=REPO_ROOT,
        env=environment,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


def test_alembic_cli_reads_the_url_from_app_settings(
    test_database_url: str, migrated_database: None
) -> None:
    """``alembic`` on the command line uses APP_DATABASE_URL, not alembic.ini."""
    destination = database_destination(test_database_url)
    outputs = []
    for arguments in (["upgrade", "head"], ["current"]):
        result = _guarded_alembic(test_database_url, destination, *arguments)
        assert result.returncode == 0, result.stderr
        outputs.append(result.stdout + result.stderr)
    assert "0004_interview_state (head)" in outputs[-1]
    password = make_url(test_database_url).password
    assert password
    assert all(password not in output for output in outputs)


def test_guarded_alembic_cli_catches_an_outbound_connection(test_database_url: str) -> None:
    """Control: the same bootstrap fails when alembic connects anywhere but the test DB."""
    foreign = make_url(test_database_url).set(host="192.0.2.1")  # TEST-NET-1, never routed
    result = _guarded_alembic(
        foreign.render_as_string(hide_password=False),
        database_destination(test_database_url),
        "current",
    )
    assert result.returncode == 3, result.stdout + result.stderr
    assert "BLOCKED" in result.stderr
    assert "192.0.2.1" in result.stderr


def test_in_process_migration_runs_under_the_guard(test_database_url: str) -> None:
    """Control for ``migrated_database``: guarded() also covers alembic's own event loop."""
    foreign = settings_for(
        make_url(test_database_url).set(host="192.0.2.1").render_as_string(hide_password=False)
    )
    with guarded([database_destination(test_database_url)]) as guard:
        with pytest.raises(OutboundConnectionBlocked):
            command.upgrade(alembic_config(foreign), "head")
        assert [address[0] for address in guard.blocked] == ["192.0.2.1"]
        guard.blocked.clear()
