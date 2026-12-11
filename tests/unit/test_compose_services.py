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


DOCKERFILE = COMPOSE.parent / "Dockerfile"
COMPOSE_DEV = COMPOSE.parent / "compose.dev.yaml"


def _graceful_timeout(args: list[str]) -> float:
    """The value of ``--timeout-graceful-shutdown`` in a uvicorn command."""
    for index, arg in enumerate(args):
        if arg.startswith("--timeout-graceful-shutdown="):
            return float(arg.split("=", 1)[1])
        if arg == "--timeout-graceful-shutdown":
            return float(args[index + 1])
    raise AssertionError(f"no --timeout-graceful-shutdown in {args}")


def _dockerfile_cmd() -> list[str]:
    [line] = [
        line
        for line in DOCKERFILE.read_text(encoding="utf-8").splitlines()
        if line.startswith("CMD ")
    ]
    command: list[str] = yaml.safe_load(line.removeprefix("CMD "))
    return command


def test_open_streams_cannot_hold_the_shutdown_past_the_stop_grace() -> None:
    """REA-73: uvicorn waits for open HTTP streams before the lifespan shutdown, and a
    report progress stream can stay open as long as its job runs. Uvicorn cancels
    them after its graceful timeout, then the runner gets its own grace: both fit
    inside Compose's stop grace period, so jobs are marked before Docker kills."""
    stop_grace = float(services()["app"]["stop_grace_period"].removesuffix("s"))
    dev = yaml.safe_load(COMPOSE_DEV.read_text(encoding="utf-8"))["services"]["app"]["command"]
    for command in (_dockerfile_cmd(), dev):
        assert command[0] == "uvicorn"
        assert _graceful_timeout(command) + SHUTDOWN_GRACE_SECONDS < stop_grace
