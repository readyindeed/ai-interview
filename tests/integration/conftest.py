"""Fixtures for integration tests against a real, disposable PostgreSQL.

Start the test database with ``scripts/test-db.sh start`` and export the URL it
prints as ``APP_TEST_DATABASE_URL``. Without it these tests fail; they never
skip silently.
"""

import asyncio
import os
import sys
from collections.abc import AsyncIterator, Callable, Iterator
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import make_url, text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.config import Settings
from app.persistence.database import build_engine, build_sessionmaker
from app.reports.checkpointer import event_loop_factory
from app.reports.setup_checkpointer import setup_checkpointer
from tests.integration.interview_fixtures import clear_interview_tables
from tests.outbound_guard import OutboundGuard, guarded

REPO_ROOT = Path(__file__).resolve().parents[2]
TEST_DATABASE_NAME = "app_test"
PROBE_TABLE = "_test_persistence_probe"

# Read at import time: the root conftest removes every APP_* variable before
# each test, so the fixtures below cannot read it from the environment later.
_TEST_DATABASE_URL = os.environ.get("APP_TEST_DATABASE_URL")


if sys.platform == "win32":
    # Defined on Windows only: pytest-asyncio requires a non-empty mapping from it.

    def pytest_asyncio_loop_factories(
        config: pytest.Config, item: pytest.Item
    ) -> dict[str, Callable[[], asyncio.AbstractEventLoop]]:
        """M06 A20: on a Windows host the tests run on a selector loop, which psycopg's
        async mode (the report checkpointer) needs. Elsewhere the default loop."""
        return {"selector": asyncio.SelectorEventLoop}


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


def database_destination(database_url: str) -> tuple[str, int]:
    """The ``(host, port)`` the outbound guard lets through for the test database."""
    url = make_url(database_url)
    return (url.host or "localhost", url.port or 5432)


@pytest.fixture
def outbound_allowlist(test_database_url: str) -> list[tuple[str, int]]:
    """D13: integration tests may also reach the test database, and nothing else."""
    return [database_destination(test_database_url)]


@pytest.fixture(autouse=True)
def _integration_tests_have_no_outbound(no_outbound: OutboundGuard) -> OutboundGuard:
    return no_outbound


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
def migrated_database(test_settings: Settings, test_database_url: str) -> Iterator[None]:
    """Prepare the test database once per test session, as the Compose ``migrate``
    service does (M06 A16): ``alembic upgrade head``, then the checkpoint tables.

    Session fixtures are set up before the per-test ``no_outbound`` guard, so this
    one installs the guard itself.
    """
    with guarded([database_destination(test_database_url)]):
        command.upgrade(alembic_config(test_settings), "head")
    asyncio.run(setup_checkpointer(test_settings), loop_factory=event_loop_factory())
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


@pytest.fixture
async def sessionmaker(engine: AsyncEngine) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    """A session factory on empty interview tables; emptied again afterwards."""
    await clear_interview_tables(engine)
    yield build_sessionmaker(engine)
    await clear_interview_tables(engine)
