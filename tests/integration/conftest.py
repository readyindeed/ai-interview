"""Fixtures for integration tests against a real, disposable PostgreSQL.

Start the test database with ``scripts/test-db.sh start`` and export the URL it
prints as ``APP_TEST_DATABASE_URL``. Without it these tests fail; they never
skip silently.
"""

import os
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import make_url, text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.config import Settings
from app.persistence.database import build_engine

REPO_ROOT = Path(__file__).resolve().parents[2]
TEST_DATABASE_NAME = "app_test"
PROBE_TABLE = "_test_persistence_probe"

# Read at import time: the root conftest removes every APP_* variable before
# each test, so the fixtures below cannot read it from the environment later.
_TEST_DATABASE_URL = os.environ.get("APP_TEST_DATABASE_URL")


@pytest.fixture(scope="session", autouse=True)
def test_database_url() -> str:
    if not _TEST_DATABASE_URL:
        pytest.fail(
            "APP_TEST_DATABASE_URL is not set. Start the disposable test database with "
            "`scripts/test-db.sh start` and export the URL it prints.",
            pytrace=False,
        )
    database = make_url(_TEST_DATABASE_URL).database
    if database != TEST_DATABASE_NAME:
        # These tests downgrade migrations and create tables: never run them
        # against anything but the dedicated test database.
        pytest.fail(
            f"APP_TEST_DATABASE_URL must point at the {TEST_DATABASE_NAME!r} database, "
            f"not {database!r}.",
            pytrace=False,
        )
    return _TEST_DATABASE_URL


@pytest.fixture(scope="session")
def test_settings(test_database_url: str) -> Settings:
    return Settings(database_url=test_database_url)  # type: ignore[arg-type]


def alembic_config(settings: Settings) -> Config:
    """The repository's alembic.ini, pointed at the given settings."""
    config = Config(str(REPO_ROOT / "alembic.ini"))
    config.attributes["settings"] = settings
    config.attributes["configure_logger"] = False  # keep pytest's log capture intact
    return config


@pytest.fixture(scope="session")
def migrated_database(test_settings: Settings) -> Iterator[None]:
    """Bring the test database to the head revision once per test session."""
    command.upgrade(alembic_config(test_settings), "head")
    yield


@pytest.fixture
async def engine(test_settings: Settings, migrated_database: None) -> AsyncIterator[AsyncEngine]:
    engine = build_engine(test_settings)
    yield engine
    await engine.dispose()


@pytest.fixture
async def probe_table(engine: AsyncEngine) -> AsyncIterator[str]:
    """A throwaway table owned by this fixture, never by a migration."""
    async with engine.begin() as connection:
        await connection.execute(text(f"DROP TABLE IF EXISTS {PROBE_TABLE}"))
        await connection.execute(
            text(f"CREATE TABLE {PROBE_TABLE} (id integer PRIMARY KEY, value text NOT NULL)")
        )
    yield PROBE_TABLE
    async with engine.begin() as connection:
        await connection.execute(text(f"DROP TABLE IF EXISTS {PROBE_TABLE}"))


def settings_for(url: str) -> Settings:
    return Settings(database_url=url)  # type: ignore[arg-type]
