"""The checkpoint tables are created outside the app and outside Alembic (M06 D13, A16;
REA-64)."""

import os
import subprocess
import sys

from sqlalchemy import text

from app.config import Settings
from tests.integration.conftest import REPO_ROOT
from tests.integration.report_fixtures import Maker

CHECKPOINT_TABLES = [
    "checkpoint_blobs",
    "checkpoint_migrations",
    "checkpoint_writes",
    "checkpoints",
]


async def checkpoint_tables(maker: Maker) -> list[str]:
    async with maker() as db:
        found = await db.execute(
            text(
                "SELECT table_name FROM information_schema.tables "
                "WHERE table_schema = 'public' AND table_name LIKE 'checkpoint%' ORDER BY 1"
            )
        )
        return list(found.scalars())


async def applied_versions(maker: Maker) -> list[int]:
    async with maker() as db:
        found = await db.execute(text("SELECT v FROM checkpoint_migrations ORDER BY v"))
        return list(found.scalars())


async def test_the_test_database_is_prepared_like_migrate(sessionmaker: Maker) -> None:
    """The fixture runs the same two steps as the Compose ``migrate`` service."""
    assert await checkpoint_tables(sessionmaker) == CHECKPOINT_TABLES


def run_setup(settings: Settings) -> subprocess.CompletedProcess[str]:
    env = {
        **{k: v for k, v in os.environ.items() if not k.startswith("APP_")},
        "APP_DATABASE_URL": settings.database_url.get_secret_value(),
    }
    return subprocess.run(
        [sys.executable, "-m", "app.reports.setup_checkpointer"],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )


async def test_the_setup_command_runs_twice_and_changes_nothing(
    sessionmaker: Maker, test_settings: Settings
) -> None:
    before = await applied_versions(sessionmaker)
    for _ in range(2):
        result = run_setup(test_settings)
        assert result.returncode == 0, result.stderr
        assert "checkpointer_setup_done" in result.stdout + result.stderr
        password = test_settings.database_url.get_secret_value().split(":")[2].split("@")[0]
        assert password not in result.stdout + result.stderr
    assert await checkpoint_tables(sessionmaker) == CHECKPOINT_TABLES
    assert await applied_versions(sessionmaker) == before
