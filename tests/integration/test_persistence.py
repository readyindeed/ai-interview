"""Transactions, sessions and connection lifecycle against real PostgreSQL."""

import asyncio

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from sqlalchemy.pool import NullPool

from app.config import Settings
from app.persistence.database import APPLICATION_NAME, build_engine, build_sessionmaker


async def _values_seen_by_a_new_connection(settings: Settings, table: str) -> list[str]:
    """Reads the table through a separate engine, so through a new connection."""
    other = build_engine(settings)
    try:
        async with other.connect() as connection:
            result = await connection.execute(text(f"SELECT value FROM {table} ORDER BY id"))  # noqa: S608
            return list(result.scalars())
    finally:
        await other.dispose()


async def test_committed_row_is_visible_from_a_new_connection(
    engine: AsyncEngine, probe_table: str, test_settings: Settings
) -> None:
    sessionmaker = build_sessionmaker(engine)
    async with sessionmaker() as session, session.begin():
        await session.execute(text(f"INSERT INTO {probe_table} VALUES (1, 'committed')"))  # noqa: S608

    assert await _values_seen_by_a_new_connection(test_settings, probe_table) == ["committed"]


async def test_rolled_back_row_is_not_visible(
    engine: AsyncEngine, probe_table: str, test_settings: Settings
) -> None:
    sessionmaker = build_sessionmaker(engine)
    async with sessionmaker() as session:
        transaction = await session.begin()
        await session.execute(text(f"INSERT INTO {probe_table} VALUES (1, 'rolled back')"))  # noqa: S608
        await transaction.rollback()

    assert await _values_seen_by_a_new_connection(test_settings, probe_table) == []


async def test_exception_inside_begin_rolls_back(
    engine: AsyncEngine, probe_table: str, test_settings: Settings
) -> None:
    sessionmaker = build_sessionmaker(engine)
    with pytest.raises(RuntimeError, match="fail inside the transaction"):
        async with sessionmaker() as session, session.begin():
            await session.execute(text(f"INSERT INTO {probe_table} VALUES (1, 'lost')"))  # noqa: S608
            raise RuntimeError("fail inside the transaction")

    assert await _values_seen_by_a_new_connection(test_settings, probe_table) == []


async def test_dispose_releases_the_app_connections(
    test_settings: Settings, migrated_database: None
) -> None:
    engine = build_engine(test_settings)
    # Watch from a connection that is not part of the app's pool.
    observer = create_async_engine(
        engine.url,
        poolclass=NullPool,
        connect_args={"server_settings": {"application_name": "ready-indeed-test-observer"}},
    )
    query = text(
        "SELECT count(*) FROM pg_stat_activity WHERE application_name = :name AND pid = ANY(:pids)"
    )

    async def app_connections(pids: list[int]) -> int:
        # A new transaction each time: pg_stat_activity is a snapshot that stays
        # fixed for the rest of the transaction that first reads it.
        async with observer.connect() as watch:
            result = await watch.execute(query, {"name": APPLICATION_NAME, "pids": pids})
            return int(result.scalar_one())

    try:
        # Check out two connections at once so the pool really holds two.
        async with engine.connect() as first, engine.connect() as second:
            pids = [
                (await first.execute(text("SELECT pg_backend_pid()"))).scalar_one(),
                (await second.execute(text("SELECT pg_backend_pid()"))).scalar_one(),
            ]
        assert await app_connections(pids) == 2  # idle in the pool

        await engine.dispose()

        # The server ends each backend process shortly after the client closes
        # the connection, so allow it a moment.
        for _ in range(40):  # up to about 2 seconds
            if await app_connections(pids) == 0:
                break
            await asyncio.sleep(0.05)
        assert await app_connections(pids) == 0
    finally:
        await engine.dispose()
        await observer.dispose()
