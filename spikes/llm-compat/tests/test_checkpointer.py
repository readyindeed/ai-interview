"""Check 5: ``AsyncPostgresSaver`` (psycopg 3) next to an asyncpg SQLAlchemy engine.

Needs the disposable test database from T03 (``scripts/test-db.sh start``) and
``APP_TEST_DATABASE_URL``. Like the app's integration tests, it fails, never
skips, when the URL is missing. The checks run in their own database,
``llm_compat_spike``, which is created and dropped here, so no checkpoint table
ever lands in ``app_test``.

``LANGGRAPH_STRICT_MSGPACK=true`` is set by the conftest (D10 recommendation).
"""

import operator
import os
from collections.abc import AsyncIterator, Callable
from typing import Annotated, Any, TypedDict

import asyncpg
import pytest
from app.llm.contracts import ChatMessage
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.checkpoint.serde import _msgpack
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from langgraph.graph import END, START, StateGraph
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool
from sqlalchemy import make_url, text
from sqlalchemy.ext.asyncio import create_async_engine

SPIKE_DB = "llm_compat_spike"
EXPECTED_TABLES = {"checkpoint_migrations", "checkpoints", "checkpoint_blobs", "checkpoint_writes"}


class TurnState(TypedDict):
    trail: Annotated[list[str], operator.add]
    messages: list[ChatMessage]


class LooseState(TypedDict):
    """Same data, but the schema does not name ChatMessage."""

    trail: Annotated[list[str], operator.add]
    messages: list[Any]


async def decide(state: TurnState) -> dict[str, object]:
    return {"trail": ["decide"]}


async def respond(state: TurnState) -> dict[str, object]:
    reply = ChatMessage(role="assistant", content="Let us size the system.")
    return {"trail": ["respond"], "messages": [*state["messages"], reply]}


async def loose_decide(state: LooseState) -> dict[str, object]:
    return {"trail": ["decide"]}


async def loose_respond(state: LooseState) -> dict[str, object]:
    return {"trail": ["respond"], "messages": [*state["messages"], "reply"]}


def _graph(saver: AsyncPostgresSaver, schema: type = TurnState):  # type: ignore[no-untyped-def]
    # The serde allowlist is derived from the graph schema *and* from each node's
    # input annotation, so the loose graph needs nodes annotated with LooseState.
    loose = schema is LooseState
    graph = StateGraph(schema)
    graph.add_node("decide", loose_decide if loose else decide)
    graph.add_node("respond", loose_respond if loose else respond)
    graph.add_edge(START, "decide")
    graph.add_edge("decide", "respond")
    graph.add_edge("respond", END)
    # Stop before "respond", so a second saver instance has to resume the run.
    return graph.compile(checkpointer=saver, interrupt_before=["respond"])


@pytest.fixture
async def spike_db() -> AsyncIterator[str]:
    """A fresh database for one test; yields its libpq URL (postgresql://...)."""
    raw = os.environ.get("APP_TEST_DATABASE_URL")
    if not raw:
        pytest.fail(
            "APP_TEST_DATABASE_URL is not set. Start the test DB with "
            "`scripts/test-db.sh start` (repo root) and export the URL it prints.",
            pytrace=False,
        )
    admin = make_url(raw)
    if admin.database != "app_test":
        pytest.fail(f"refusing to use database {admin.database!r}; expected 'app_test'")
    admin_dsn = admin.set(drivername="postgresql").render_as_string(hide_password=False)
    conn = await asyncpg.connect(admin_dsn)
    try:
        await conn.execute(f'DROP DATABASE IF EXISTS "{SPIKE_DB}" WITH (FORCE)')
        await conn.execute(f'CREATE DATABASE "{SPIKE_DB}"')
        yield admin.set(drivername="postgresql", database=SPIKE_DB).render_as_string(
            hide_password=False
        )
    finally:
        await conn.execute(f'DROP DATABASE IF EXISTS "{SPIKE_DB}" WITH (FORCE)')
        await conn.close()


def _pool(dsn: str) -> AsyncConnectionPool:
    return AsyncConnectionPool(
        dsn,
        min_size=1,
        max_size=2,
        open=False,
        kwargs={"autocommit": True, "row_factory": dict_row},
    )


async def _tables(dsn: str) -> set[str]:
    conn = await asyncpg.connect(dsn)
    try:
        rows = await conn.fetch(
            "SELECT tablename FROM pg_tables WHERE schemaname = 'public' ORDER BY tablename"
        )
        return {row["tablename"] for row in rows}
    finally:
        await conn.close()


def test_strict_msgpack_is_on() -> None:
    assert _msgpack.STRICT_MSGPACK_ENABLED is True


async def test_setup_creates_its_tables(spike_db: str) -> None:
    assert await _tables(spike_db) == set()
    async with _pool(spike_db) as pool:
        await AsyncPostgresSaver(pool).setup()
    tables = await _tables(spike_db)
    print(f"EVIDENCE AsyncPostgresSaver.setup() tables: {sorted(tables)}")
    assert tables == EXPECTED_TABLES


async def test_setup_is_idempotent(spike_db: str) -> None:
    async with _pool(spike_db) as pool:
        await AsyncPostgresSaver(pool).setup()
        await AsyncPostgresSaver(pool).setup()
    assert await _tables(spike_db) == EXPECTED_TABLES


async def _run_then_resume(
    dsn: str,
    serde_factory: Callable[[], JsonPlusSerializer | None],
    schema: type = TurnState,
) -> TurnState:
    config = {"configurable": {"thread_id": "spike-thread-1"}}
    first_input: TurnState = {
        "trail": [],
        "messages": [ChatMessage(role="user", content="Design a URL shortener.")],
    }
    async with _pool(dsn) as pool:
        saver = AsyncPostgresSaver(pool, serde=serde_factory())
        await saver.setup()
        graph = _graph(saver, schema)
        await graph.ainvoke(first_input, config)  # type: ignore[arg-type]
        paused = await graph.aget_state(config)  # type: ignore[arg-type]
        assert paused.next == ("respond",)

    # A new pool, saver and graph: only PostgreSQL connects the two halves.
    async with _pool(dsn) as pool:
        graph = _graph(AsyncPostgresSaver(pool, serde=serde_factory()), schema)
        final: TurnState = await graph.ainvoke(None, config)  # type: ignore[arg-type]
        assert (await graph.aget_state(config)).next == ()  # type: ignore[arg-type]
    return final


async def test_checkpointed_run_resumes_from_a_new_saver(spike_db: str) -> None:
    allowed = [("app.llm.contracts", "ChatMessage")]
    final = await _run_then_resume(
        spike_db, lambda: JsonPlusSerializer(allowed_msgpack_modules=allowed)
    )
    assert final["trail"] == ["decide", "respond"]
    assert final["messages"] == [
        ChatMessage(role="user", content="Design a URL shortener."),
        ChatMessage(role="assistant", content="Let us size the system."),
    ]


async def test_strict_msgpack_allows_types_named_in_the_state_schema(spike_db: str) -> None:
    """No explicit allowlist: ``StateGraph.compile()`` derives one from the schemas."""
    final = await _run_then_resume(spike_db, lambda: None)
    assert final["messages"][0] == ChatMessage(role="user", content="Design a URL shortener.")


async def test_strict_msgpack_blocks_types_the_schema_does_not_name(
    spike_db: str, caplog: pytest.LogCaptureFixture
) -> None:
    final = await _run_then_resume(spike_db, lambda: None, schema=LooseState)
    restored = final["messages"][0]
    print(f"EVIDENCE strict msgpack, list[Any]: restored {type(restored).__name__}: {restored!r}")
    print(f"EVIDENCE strict msgpack log: {[r.getMessage()[:200] for r in caplog.records]}")
    assert not isinstance(restored, ChatMessage)


async def test_asyncpg_engine_and_psycopg_pool_share_a_process(spike_db: str) -> None:
    asyncpg_url = make_url(spike_db).set(drivername="postgresql+asyncpg")
    engine = create_async_engine(asyncpg_url)
    try:
        async with _pool(spike_db) as pool:
            await AsyncPostgresSaver(pool).setup()
            async with engine.connect() as conn:
                assert (await conn.execute(text("SELECT 1"))).scalar_one() == 1
                count = await conn.execute(text("SELECT count(*) FROM checkpoint_migrations"))
                assert count.scalar_one() > 0  # sees what the psycopg side created
            async with pool.connection() as pg:
                row = await (await pg.execute("SELECT 1 AS one")).fetchone()
                assert row == {"one": 1}
    finally:
        await engine.dispose()
