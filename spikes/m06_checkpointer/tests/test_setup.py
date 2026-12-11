"""setup(): a one-shot process, idempotent, and needed before any run."""

import asyncpg
import psycopg
import pytest
from conftest import RunModule

from spike.db import libpq_dsn, open_saver, run
from spike.graph import INITIAL, Probe, build_graph, run_config

TABLES = {"checkpoint_migrations", "checkpoints", "checkpoint_blobs", "checkpoint_writes"}


def schema(url: str) -> tuple[set[str], list[int]]:
    async def read() -> tuple[set[str], list[int]]:
        conn = await asyncpg.connect(libpq_dsn(url))
        try:
            tables = await conn.fetch("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
            versions = await conn.fetch("SELECT v FROM checkpoint_migrations ORDER BY v")
        finally:
            await conn.close()
        return {r["tablename"] for r in tables}, [r["v"] for r in versions]

    return run(read())


def test_setup_from_a_one_shot_process_is_idempotent(
    database_url: str, run_module: RunModule
) -> None:
    first = run_module("spike.setup_checkpointer")
    assert first.returncode == 0, first.stderr
    after_first = schema(database_url)
    second = run_module("spike.setup_checkpointer")
    assert second.returncode == 0, second.stderr
    after_second = schema(database_url)
    print(f"EVIDENCE setup tables={sorted(after_first[0])} versions={after_first[1]}")
    assert after_first[0] == TABLES
    assert after_second == after_first
    for done in (first, second):
        assert "app_test:" not in done.stdout + done.stderr  # the DSN is never printed


def test_a_run_without_setup_fails(database_url: str) -> None:
    async def scenario() -> None:
        async with open_saver(database_url) as (_, saver):
            graph = build_graph(Probe(), saver)
            with pytest.raises(psycopg.errors.UndefinedTable) as caught:
                await graph.ainvoke(INITIAL, run_config("t"), durability="sync")
            print(f"EVIDENCE no setup: {type(caught.value).__name__}")

    run(scenario())
