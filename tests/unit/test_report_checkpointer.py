"""The report checkpointer's pool and settings (M06 D13, A16, A20; REA-64). No database."""

import asyncio
import subprocess
import sys

import pytest
from psycopg.rows import dict_row
from pydantic import SecretStr

from app.config import Settings
from app.reports import checkpointer
from app.reports.checkpointer import build_pool, event_loop_factory, libpq_dsn
from tests.conftest import SENTINEL_DATABASE_URL, SENTINEL_SECRET


def test_the_dsn_is_the_app_url_without_the_driver_name() -> None:
    assert libpq_dsn(SecretStr("postgresql+asyncpg://u:p@db:5432/app")) == (
        "postgresql://u:p@db:5432/app"
    )


def test_a_url_with_another_driver_is_refused_without_quoting_it() -> None:
    with pytest.raises(ValueError, match="asyncpg") as raised:
        libpq_dsn(SecretStr(f"mysql://u:{SENTINEL_SECRET}@db/app"))
    assert SENTINEL_SECRET not in str(raised.value)


async def test_the_pool_has_the_d13_settings_and_is_not_opened(settings: Settings) -> None:
    pool = build_pool(settings)
    try:
        assert (pool.min_size, pool.max_size) == (1, 4)
        assert pool.kwargs == {"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row}
        assert pool.closed  # ``open=False``: the lifespan opens it
        assert SENTINEL_SECRET not in repr(pool)
    finally:
        await pool.close()


def test_the_pool_reads_the_app_database_url() -> None:
    assert SENTINEL_DATABASE_URL.replace("+asyncpg", "") == libpq_dsn(
        Settings(database_url=SENTINEL_DATABASE_URL).database_url  # type: ignore[arg-type]
    )


@pytest.mark.parametrize(
    ("platform", "expected"), [("win32", asyncio.SelectorEventLoop), ("linux", None)]
)
def test_windows_gets_a_selector_loop(
    monkeypatch: pytest.MonkeyPatch, platform: str, expected: object
) -> None:
    """A20: psycopg's async mode refuses the ProactorEventLoop."""
    monkeypatch.setattr(checkpointer.sys, "platform", platform)
    assert event_loop_factory() is expected


def test_strict_msgpack_is_on_once_the_app_is_imported() -> None:
    """REA-28: only the types named in the state come back from a checkpoint. LangGraph
    reads the switch when it is imported, so this runs in a fresh interpreter."""
    code = (
        "import os; os.environ.pop('LANGGRAPH_STRICT_MSGPACK', None)\n"
        "import app.factory\n"
        "from langgraph.checkpoint.serde import _msgpack\n"
        "assert _msgpack.STRICT_MSGPACK_ENABLED, 'strict msgpack is off'\n"
    )
    result = subprocess.run(  # noqa: S603 -- our own interpreter, fixed code
        [sys.executable, "-c", code], capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stderr
