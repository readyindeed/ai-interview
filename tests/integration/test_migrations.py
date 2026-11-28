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
from tests.integration.conftest import REPO_ROOT, alembic_config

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
        assert await _revision(engine) == ("0001_baseline",)

        caplog.clear()
        await asyncio.to_thread(command.upgrade, config, "head")
        assert await _revision(engine) == ("0001_baseline",)
        assert "Running upgrade" not in caplog.text  # the second run is a no-op

        await asyncio.to_thread(command.downgrade, config, "base")
        assert await _revision(engine) == ()

        await asyncio.to_thread(command.upgrade, config, "head")
        assert await _revision(engine) == ("0001_baseline",)
    finally:
        await asyncio.to_thread(command.upgrade, config, "head")


def test_alembic_cli_reads_the_url_from_app_settings(
    test_database_url: str, migrated_database: None
) -> None:
    """``alembic`` on the command line uses APP_DATABASE_URL, not alembic.ini."""
    environment = {name: value for name, value in os.environ.items() if not name.startswith("APP_")}
    environment["APP_DATABASE_URL"] = test_database_url
    outputs = []
    for arguments in (["upgrade", "head"], ["current"]):
        result = subprocess.run(  # noqa: S603  # fixed arguments, test only
            [sys.executable, "-m", "alembic", *arguments],
            cwd=REPO_ROOT,
            env=environment,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        assert result.returncode == 0, result.stderr
        outputs.append(result.stdout + result.stderr)
    assert "0001_baseline (head)" in outputs[-1]
    password = make_url(test_database_url).password
    assert password
    assert all(password not in output for output in outputs)
