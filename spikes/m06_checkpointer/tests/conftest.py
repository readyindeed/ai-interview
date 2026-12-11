"""A fresh database per test, and helpers to run spike modules as processes.

Tests are plain functions that call ``spike.db.run``: psycopg's async mode needs
a selector event loop on Windows, and an explicit runner is easier to read than
a pytest plugin setting.
"""

import os
import subprocess
import sys
from collections.abc import Callable, Iterator
from pathlib import Path

import asyncpg
import pytest
from sqlalchemy import make_url

from spike.db import run

SPIKE_DIR = Path(__file__).resolve().parents[1]
SPIKE_DB = "m06_checkpointer_spike"

type RunModule = Callable[..., subprocess.CompletedProcess[str]]


async def _admin(dsn: str, *statements: str) -> None:
    conn = await asyncpg.connect(dsn)
    try:
        for statement in statements:
            await conn.execute(statement)
    finally:
        await conn.close()


@pytest.fixture
def database_url() -> Iterator[str]:
    """The app-style URL (postgresql+asyncpg://) of a fresh database.

    Its own database, not app_test: the app's integration tests assert that no
    checkpoint table exists there.
    """
    raw = os.environ.get("APP_TEST_DATABASE_URL")
    if not raw:
        pytest.fail(
            "APP_TEST_DATABASE_URL is not set. Start the test DB with "
            "`scripts/test-db.sh start` (repo root) and export the URL it prints.",
            pytrace=False,
        )
    url = make_url(raw)
    if url.database != "app_test":
        pytest.fail(f"refusing to use database {url.database!r}; expected 'app_test'")
    admin_dsn = url.set(drivername="postgresql").render_as_string(hide_password=False)
    drop = f'DROP DATABASE IF EXISTS "{SPIKE_DB}" WITH (FORCE)'
    run(_admin(admin_dsn, drop, f'CREATE DATABASE "{SPIKE_DB}"'))
    yield url.set(database=SPIKE_DB).render_as_string(hide_password=False)
    run(_admin(admin_dsn, drop))


def spike_env(database_url: str, **extra: str) -> dict[str, str]:
    return {**os.environ, "APP_DATABASE_URL": database_url, "PYTHONUTF8": "1", **extra}


@pytest.fixture
def run_module(database_url: str) -> RunModule:
    """Run ``python -m <module> <args>`` in a separate process and return it."""

    def call(module: str, *args: str, **env: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(  # noqa: S603 (our own interpreter and module)
            [sys.executable, "-m", module, *args],
            cwd=SPIKE_DIR,
            env=spike_env(database_url, **env),
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=60,
        )

    return call
