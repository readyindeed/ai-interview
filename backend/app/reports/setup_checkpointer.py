"""Creates the checkpoint tables, once, before the app starts (M06 D13, A16; REA-64).

    APP_DATABASE_URL=<url> uv run alembic upgrade head
    APP_DATABASE_URL=<url> uv run python -m app.reports.setup_checkpointer

The Compose ``migrate`` service runs both. ``setup()`` is idempotent: a second run
changes nothing. The app itself never calls it.
"""

import asyncio
import sys

import structlog

from app.config import Settings, get_settings
from app.observability.logging import configure_logging, register_settings_secrets
from app.reports.checkpointer import build_pool, event_loop_factory

logger = structlog.stdlib.get_logger(__name__)

SETUP_TIMEOUT_SECONDS = 60.0


async def setup_checkpointer(settings: Settings) -> None:
    """Runs LangGraph's ``setup()`` on one connection."""
    # Imported here: the module import above already applied the offline environment.
    from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

    pool = build_pool(settings, max_size=1)
    try:
        await pool.open(wait=True, timeout=SETUP_TIMEOUT_SECONDS)
        await AsyncPostgresSaver(pool).setup()
    finally:
        await pool.close()


def main() -> int:
    settings = get_settings()
    configure_logging(settings)
    register_settings_secrets(settings)
    try:
        asyncio.run(setup_checkpointer(settings), loop_factory=event_loop_factory())
    except Exception as exc:
        # The type only: a driver message can quote connection details.
        logger.error("checkpointer_setup_failed", error_type=type(exc).__name__)
        return 1
    logger.info("checkpointer_setup_done")
    return 0


if __name__ == "__main__":
    sys.exit(main())
