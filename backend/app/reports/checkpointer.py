"""The report workflow's PostgreSQL checkpointer (M06 D13, A16, A20; REA-64).

LangGraph's ``AsyncPostgresSaver`` needs psycopg, so it gets its own small psycopg
pool next to SQLAlchemy's asyncpg engine. Connection budget per app process:
SQLAlchemy ``pool_size=5`` plus ``max_overflow=5``, and this pool's 4: at most 14.

* The pool opens and closes in the app lifespan. It opens without waiting, so the
  app still starts while the database is down, as it does without the pool.
* ``setup()`` (the four checkpoint tables) runs only in the one-shot ``migrate``
  service (``python -m app.reports.setup_checkpointer``), never at app startup.
  Alembic never touches those tables.
* The DSN carries the database password: it is never logged, and errors here never
  quote it.
* psycopg's async mode refuses Windows' default ``ProactorEventLoop``; anything that
  opens this pool on a Windows host runs on a ``SelectorEventLoop`` (A20).
"""

# First: it applies the offline environment, which also turns LangGraph's strict
# msgpack mode on, before anything here imports LangGraph.
import app.interview.workflow  # noqa: F401, I001

import asyncio
import sys
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from typing import Any

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool
from pydantic import SecretStr

from app.config import Settings

POOL_MIN_SIZE = 1
POOL_MAX_SIZE = 4
# Waiting for a connection that never comes is a database outage: it fails the job's
# step with ``PoolTimeout`` instead of hanging.
POOL_TIMEOUT_SECONDS = 30.0

_ASYNCPG_SCHEME = "postgresql+asyncpg://"


def libpq_dsn(database_url: SecretStr) -> str:
    """``APP_DATABASE_URL`` without SQLAlchemy's driver name. Never log the result."""
    url = database_url.get_secret_value()
    if not url.startswith(_ASYNCPG_SCHEME):
        # Settings already refuses other drivers; the text must not quote the URL.
        raise ValueError("APP_DATABASE_URL must use the postgresql+asyncpg driver")
    return "postgresql://" + url.removeprefix(_ASYNCPG_SCHEME)


def build_pool(settings: Settings, *, max_size: int = POOL_MAX_SIZE) -> AsyncConnectionPool[Any]:
    """The checkpointer's pool, not opened yet (D13)."""
    return AsyncConnectionPool(
        libpq_dsn(settings.database_url),
        min_size=min(POOL_MIN_SIZE, max_size),
        max_size=max_size,
        open=False,
        timeout=POOL_TIMEOUT_SECONDS,
        name="report-checkpointer",
        kwargs={
            # Required: ``setup()`` runs ``CREATE INDEX CONCURRENTLY``.
            "autocommit": True,
            "prepare_threshold": 0,
            "row_factory": dict_row,
        },
    )


@asynccontextmanager
async def open_checkpointer(settings: Settings) -> AsyncIterator[BaseCheckpointSaver[Any]]:
    """The app's saver, for the lifespan. Opening does not wait for the database."""
    pool = build_pool(settings)
    await pool.open(wait=False)
    try:
        yield AsyncPostgresSaver(pool)
    finally:
        await pool.close()


def event_loop_factory() -> Callable[[], asyncio.AbstractEventLoop] | None:
    """The loop psycopg's async mode needs: a selector loop on Windows (A20)."""
    return asyncio.SelectorEventLoop if sys.platform == "win32" else None
