"""The Compose file's report parts (M06 A16, D14; REA-64). A static read of compose.yaml;
``scripts/compose-smoke.sh`` runs it."""

from pathlib import Path
from typing import Any

import yaml

from app.reports.runner import SHUTDOWN_GRACE_SECONDS

COMPOSE = Path(__file__).resolve().parents[2] / "compose.yaml"


def services() -> dict[str, Any]:
    loaded: dict[str, Any] = yaml.safe_load(COMPOSE.read_text(encoding="utf-8"))
    return loaded["services"]


def test_migrate_runs_the_migrations_then_the_checkpointer_setup() -> None:
    command = services()["migrate"]["command"]
    assert command[:2] == ["sh", "-c"]
    assert command[2] == "alembic upgrade head && python -m app.reports.setup_checkpointer"


def test_the_app_gets_more_time_to_stop_than_its_jobs() -> None:
    """Docker's default (10 s) equals the runner's grace: the app would be killed
    before it marks its jobs interrupted."""
    grace = services()["app"]["stop_grace_period"]
    assert grace.endswith("s")
    assert float(grace.removesuffix("s")) >= SHUTDOWN_GRACE_SECONDS + 5
