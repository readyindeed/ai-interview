"""The psycopg pool and saver from M06 D13, and the event loop they need."""

import asyncio
import sys
from collections.abc import AsyncIterator, Coroutine
from contextlib import asynccontextmanager
from typing import Any

from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool


def run[T](main: Coroutine[Any, Any, T]) -> T:
    """``asyncio.run`` on a loop psycopg accepts.

    psycopg's async mode refuses Windows' default ProactorEventLoop.
    """
    loop_factory = asyncio.SelectorEventLoop if sys.platform == "win32" else None
    return asyncio.run(main, loop_factory=loop_factory)


def libpq_dsn(database_url: str) -> str:
    """``APP_DATABASE_URL`` without the SQLAlchemy driver name. Never log it."""
    return database_url.replace("postgresql+asyncpg://", "postgresql://", 1)


@asynccontextmanager
async def open_saver(
    database_url: str,
    *,
    max_size: int = 4,
    autocommit: bool = True,
    prepare_threshold: int | None = 0,
) -> AsyncIterator[tuple[AsyncConnectionPool[Any], AsyncPostgresSaver]]:
    """Open and close the pool the way an app lifespan would. Does not call setup()."""
    pool: AsyncConnectionPool[Any] = AsyncConnectionPool(
        libpq_dsn(database_url),
        min_size=1,
        max_size=max_size,
        open=False,
        kwargs={
            "autocommit": autocommit,
            "prepare_threshold": prepare_threshold,
            "row_factory": dict_row,
        },
    )
    await pool.open(wait=True, timeout=10)
    try:
        yield pool, AsyncPostgresSaver(pool)
    finally:
        await pool.close()
