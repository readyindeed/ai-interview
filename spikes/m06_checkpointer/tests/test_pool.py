"""D13's pool next to an asyncpg engine, and the alternatives to its settings."""

import asyncio
import inspect
from typing import Any

import pytest
from langgraph.pregel import Pregel
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from spike.db import open_saver, run
from spike.graph import ALL, INITIAL, Probe, build_graph, run_config


async def complete(url: str, **pool_options: Any) -> dict[str, Any]:
    """Three full runs at once, with an asyncpg engine busy in the same process."""
    engine = create_async_engine(url)
    try:
        async with open_saver(url, **pool_options) as (pool, saver):
            await saver.setup()
            runs = [
                build_graph(Probe(), saver).ainvoke(INITIAL, run_config(f"t{n}"), durability="sync")
                for n in range(3)
            ]

            async def queries() -> int:
                async with engine.connect() as conn:
                    return sum([(await conn.execute(text("SELECT 1"))).scalar_one() for _ in "xxx"])

            *states, total = await asyncio.gather(*runs, queries())
            assert total == 3
            assert all(set(state["results"]) == set(ALL) for state in states)
            async with pool.connection() as conn:
                cursor = await conn.execute("SELECT count(*) AS n FROM pg_prepared_statements")
                row = await cursor.fetchone()
            return {**pool.get_stats(), "prepared_statements": row["n"]}
    finally:
        await engine.dispose()


def test_d13_pool_beside_asyncpg(database_url: str) -> None:
    stats = run(complete(database_url))
    print(f"EVIDENCE pool 1..4: {stats}")
    assert stats["pool_size"] <= 4
    assert stats.get("requests_errors", 0) == 0


@pytest.mark.parametrize("max_size", [1, 2])
def test_a_smaller_pool_also_completes(database_url: str, max_size: int) -> None:
    stats = run(complete(database_url, max_size=max_size))
    print(f"EVIDENCE pool 1..{max_size}: {stats}")
    assert stats["pool_size"] <= max_size


@pytest.mark.parametrize("prepare_threshold", [0, 5, None])
def test_prepare_threshold_is_not_required(
    database_url: str, prepare_threshold: int | None
) -> None:
    stats = run(complete(database_url, prepare_threshold=prepare_threshold))
    print(f"EVIDENCE prepare_threshold={prepare_threshold}: {stats}")
    assert (stats["prepared_statements"] == 0) == (prepare_threshold is None)


def test_autocommit_is_required_for_setup(database_url: str) -> None:
    async def scenario() -> str:
        async with open_saver(database_url, autocommit=False) as (_, saver):
            try:
                await saver.setup()
            except Exception as error:
                return type(error).__name__
        return "no error"

    result = run(scenario())
    print(f"EVIDENCE setup with autocommit=False: {result}")
    assert result == "ActiveSqlTransaction"  # CREATE INDEX CONCURRENTLY


def test_the_default_durability_is_async() -> None:
    source = inspect.getsource(Pregel)
    assert 'CONFIG_KEY_DURABILITY, "async"' in source
