"""Importing the app and building it makes no outbound connection (D13).

This runs in a fresh interpreter so the guard is installed *before* any ``app``
module is imported; in this pytest process they were imported long ago.
"""

import os
import subprocess
import sys
from pathlib import Path

from tests.conftest import SENTINEL_DATABASE_URL

REPO_ROOT = Path(__file__).resolve().parents[2]

_SCRIPT = """
import asyncio
import importlib
import pkgutil
import sys

from tests.outbound_guard import OutboundGuard

guard = OutboundGuard()
guard.install()

import app

for module in pkgutil.walk_packages(app.__path__, "app."):
    importlib.import_module(module.name)  # app.main also builds the app from APP_*

import httpx

from app.config import Settings
from app.factory import create_app


async def main():
    application = create_app(Settings())
    async with application.router.lifespan_context(application):
        transport = httpx.ASGITransport(app=application)
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8000") as c:
            assert (await c.get("/api/health")).status_code == 200


try:
    {extra}
except Exception:
    pass  # the guard records the attempt even when the caller swallows it
asyncio.run(main())
if guard.blocked:
    print("BLOCKED", guard.blocked)
    sys.exit(3)
print("NO OUTBOUND")
"""


def _run(extra: str = "pass") -> subprocess.CompletedProcess[str]:
    environment = {name: value for name, value in os.environ.items() if not name.startswith("APP_")}
    environment["APP_DATABASE_URL"] = SENTINEL_DATABASE_URL  # host "db": never resolved here
    environment["PYTHONPATH"] = str(REPO_ROOT)
    return subprocess.run(  # noqa: S603  # fixed arguments, test only
        [sys.executable, "-c", _SCRIPT.format(extra=extra)],
        cwd=REPO_ROOT,
        env=environment,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


def test_importing_and_creating_the_app_makes_no_outbound_connection() -> None:
    result = _run()
    assert result.returncode == 0, result.stdout + result.stderr
    assert "NO OUTBOUND" in result.stdout


def test_the_import_check_would_catch_an_outbound_connection() -> None:
    """Control: the same script with one outbound attempt must fail."""
    result = _run('import socket; socket.socket().connect(("example.com", 80))')
    assert result.returncode == 3, result.stdout + result.stderr
    assert "('example.com', 80)" in result.stdout
