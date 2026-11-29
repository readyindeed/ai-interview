"""The Alembic environment and the empty baseline revision."""

import asyncio
import logging
import os
import subprocess
import sys

import pytest
from alembic import command
from sqlalchemy import make_url
from sqlalchemy.ext.asyncio import AsyncEngine

from app.config import Settings
from app.persistence.readiness import current_heads
from tests.integration.conftest import (
    REPO_ROOT,
    alembic_config,
    database_destination,
    settings_for,
)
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
        assert await _revision(engine) == ("0002_interview_core",)

        caplog.clear()
        await asyncio.to_thread(command.upgrade, config, "head")
        assert await _revision(engine) == ("0002_interview_core",)
        assert "Running upgrade" not in caplog.text  # the second run is a no-op

        await asyncio.to_thread(command.downgrade, config, "base")
        assert await _revision(engine) == ()

        await asyncio.to_thread(command.upgrade, config, "head")
        assert await _revision(engine) == ("0002_interview_core",)
    finally:
        await asyncio.to_thread(command.upgrade, config, "head")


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
    assert "0002_interview_core (head)" in outputs[-1]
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
