"""Database readiness: PostgreSQL answers and the schema is at the latest revision.

Implements the ``ReadinessCheck`` port from ``app.readiness``. The reason for a
failure goes to the logs (see ``app.api.health``); the HTTP body stays
``{"status": "not_ready"}``.
"""

import asyncio
from pathlib import Path

import structlog
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import Connection, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from app.readiness import ReadinessResult

logger = structlog.stdlib.get_logger(__name__)

# backend/app/persistence/readiness.py -> backend/migrations
MIGRATIONS_DIR = Path(__file__).resolve().parents[2] / "migrations"

READINESS_TIMEOUT_SECONDS = 2.0


def read_script_head(migrations_dir: Path = MIGRATIONS_DIR) -> str:
    """The newest revision in the migration scripts. Read once, at startup."""
    head = ScriptDirectory(str(migrations_dir)).get_current_head()
    if head is None:
        raise RuntimeError(f"no Alembic revisions found in {migrations_dir}")
    return head


def _current_heads_sync(connection: Connection) -> tuple[str, ...]:
    # MigrationContext is synchronous; run_sync below gives it a sync view of the
    # async connection. get_current_heads() returns every row of the version
    # table. get_current_revision() would raise CommandError when there is more
    # than one, and readiness must answer 503 for that state, never 500.
    return tuple(MigrationContext.configure(connection).get_current_heads())


async def current_heads(connection: AsyncConnection) -> tuple[str, ...]:
    """The revisions recorded in Alembic's ``alembic_version`` table.

    ``()`` means no revision was ever applied. With a linear history, a
    migrated database has exactly one: the script head.
    """
    return await connection.run_sync(_current_heads_sync)


class DatabaseReadiness:
    """Ready only when ``SELECT 1`` succeeds and the database is at the script head:
    the version table holds exactly one revision, equal to the head. Any other
    state (none, an older one, several) is ``migration_pending``.

    Both steps share one time limit (2 s by default), so a hanging database
    cannot hold the readiness request open.
    """

    def __init__(
        self,
        engine: AsyncEngine,
        script_head: str,
        *,
        timeout: float = READINESS_TIMEOUT_SECONDS,
    ) -> None:
        self._engine = engine
        self._script_head = script_head
        self._timeout = timeout

    async def __call__(self) -> ReadinessResult:
        try:
            async with asyncio.timeout(self._timeout), self._engine.connect() as connection:
                await connection.execute(text("SELECT 1"))
                heads = await current_heads(connection)
        except TimeoutError:
            return ReadinessResult(ready=False, reason="db_timeout")
        except (SQLAlchemyError, OSError) as exc:
            # Only the exception type: driver messages can contain connection details.
            logger.debug("database_check_failed", error_type=type(exc).__name__)
            return ReadinessResult(ready=False, reason="db_unreachable")

        if heads != (self._script_head,):
            return ReadinessResult(ready=False, reason="migration_pending")
        return ReadinessResult(ready=True)
