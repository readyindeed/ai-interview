"""Importing LiteLLM never loads a ``.env`` file (REA-112, amendment to M00 D10).

``litellm/__init__.py`` (1.111.0) starts with ``apply_process_defaults()``, which
calls ``dotenv.load_dotenv()`` unless ``LITELLM_MODE`` is something other than
``DEV``. On a host run, dotenv's search walks up to the repository root and finds
the ``.env`` the README asks for, so every entry in it lands in ``os.environ``,
including ``LANGSMITH_API_KEY``, which D10 removes. The offline environment sets
``LITELLM_MODE=PRODUCTION`` to turn that load off.

Each test runs in a fresh interpreter, where ``dotenv.main.find_dotenv`` is
replaced so it always returns a fixture ``.env`` in a temporary directory. The
repository's own ``.env`` (if a developer has one) is never read. The control
test shows that, without ``LITELLM_MODE``, the import does load the fixture, so
a passing main test means the load was switched off, not that it was missed.
"""

import json
import os
import subprocess
import sys
from pathlib import Path

from app.llm.offline import CACHE_DIR_VARIABLE, MUST_BE_UNSET, OFFLINE_ENV

SENTINEL = "REA112_DOTENV_SENTINEL"
DOTENV_NAMES = (*MUST_BE_UNSET, SENTINEL, "LITELLM_PRINT_STANDARD_LOGGING_PAYLOAD")

PROBE = r"""
import json, os, sys

import dotenv.main

FIXTURE = sys.argv[1]
NAMES = json.loads(sys.argv[2])


def fixture_only(*args, **kwargs):
    # Stands in for dotenv's directory walk: always finds the fixture.
    return FIXTURE


dotenv.main.find_dotenv = fixture_only
exec(sys.argv[3])
print("DOTENV-PRESENT " + json.dumps(sorted(name for name in NAMES if name in os.environ)))
"""

ADAPTER_IMPORT = "import app.llm.adapters.litellm_common"

# What a missing LITELLM_MODE looked like before REA-112: D10 applied, then litellm.
WITHOUT_MODE = """
from app.llm.offline import configure_offline_env
configure_offline_env()
os.environ.pop("LITELLM_MODE", None)
import litellm
"""


def _fixture(tmp_path: Path) -> Path:
    dotenv_file = tmp_path / ".env"
    dotenv_file.write_text(
        "LANGSMITH_API_KEY=rea112-sentinel\n"
        "LANGCHAIN_API_KEY=rea112-sentinel\n"
        f"{SENTINEL}=loaded\n"
        "LITELLM_PRINT_STANDARD_LOGGING_PAYLOAD=True\n",
        encoding="utf-8",
    )
    return dotenv_file


def _clean_env() -> dict[str, str]:
    """This process's environment without the offline setup or the fixture's names."""
    removed = {*OFFLINE_ENV, *DOTENV_NAMES, "LITELLM_MODE", CACHE_DIR_VARIABLE}
    env = {k: v for k, v in os.environ.items() if k not in removed and not k.startswith("APP_")}
    dead_proxy = "http://127.0.0.1:9"
    env.update(
        HTTP_PROXY=dead_proxy,
        HTTPS_PROXY=dead_proxy,
        ALL_PROXY=dead_proxy,
        NO_PROXY="127.0.0.1,localhost",
    )
    return env


def _present_after(code: str, tmp_path: Path) -> list[str]:
    result = subprocess.run(  # noqa: S603  # our own interpreter and code
        [sys.executable, "-c", PROBE, str(_fixture(tmp_path)), json.dumps(DOTENV_NAMES), code],
        cwd=tmp_path,
        env=_clean_env(),
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )
    lines = [line for line in result.stdout.splitlines() if line.startswith("DOTENV-PRESENT ")]
    assert result.returncode == 0 and lines, result.stdout[-2000:] + result.stderr[-2000:]
    present: list[str] = json.loads(lines[-1].removeprefix("DOTENV-PRESENT "))
    return present


def test_importing_the_litellm_adapter_loads_nothing_from_a_dotenv_file(tmp_path: Path) -> None:
    assert _present_after(ADAPTER_IMPORT, tmp_path) == []


def test_control_without_litellm_mode_the_import_loads_the_dotenv_file(tmp_path: Path) -> None:
    """The probe can see a load: this is what REA-112 found on a host run."""
    assert _present_after(WITHOUT_MODE, tmp_path) == sorted(DOTENV_NAMES)
