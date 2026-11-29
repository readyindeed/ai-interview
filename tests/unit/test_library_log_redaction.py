"""Third-party loggers go through the one redaction step too (REA-51 review).

LiteLLM installs its own ``StreamHandler`` on its loggers when it is imported,
which happens lazily, after ``configure_logging``. A record logged there was
masked in our output (it also propagates to the root logger) but written
unmasked by LiteLLM's own handler. These tests check both outputs: ours and
whatever the library writes to stdout and stderr itself.
"""

import io
import json
import logging
import os
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

from app.config import Settings
from app.observability.logging import LIBRARY_LOGGERS, configure_logging, known_secrets
from tests.conftest import SENTINEL_DATABASE_URL

REPO_ROOT = Path(__file__).resolve().parents[2]
KEY = "SENTINEL-baseten-library-key-0123456789"

# A fresh process: logging is configured first, LiteLLM is imported afterwards
# (as the gateway does on the first real call), then each LiteLLM logger logs
# the registered key in a message and in an exception.
SCRIPT = r"""
import io, json, logging, sys

from app.config import Settings
from app.observability.logging import configure_logging, known_secrets

KEY = sys.argv[1]
ours = io.StringIO()
configure_logging(
    Settings(database_url="postgresql+asyncpg://u:p@db/app", baseten_api_key=KEY),
    stream=ours,
)
known_secrets.put("env:baseten", KEY)

import app.llm.adapters.litellm_common  # noqa: F401  # lazy import, after configure_logging

for name in ("LiteLLM", "LiteLLM Router", "LiteLLM Proxy"):
    log = logging.getLogger(name)
    log.error("provider rejected key %s", KEY)
    try:
        raise ValueError(f"bad key {KEY}")
    except ValueError:
        log.exception("call failed")
print("OURS=" + json.dumps(ours.getvalue()))
"""


def _offline_env() -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("APP_")}
    # tests/conftest.py already set the offline variables in this process; a
    # dead proxy guards against anything that would still try the network.
    env.update({"HTTPS_PROXY": "http://127.0.0.1:9", "HTTP_PROXY": "http://127.0.0.1:9"})
    return env


def test_litellm_records_are_masked_in_every_output_after_a_lazy_import() -> None:
    result = subprocess.run(  # noqa: S603  # our own interpreter and script
        [sys.executable, "-c", SCRIPT, KEY],
        cwd=REPO_ROOT,
        env=_offline_env(),
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert result.returncode == 0, result.stderr[-2000:]
    ours_line = next(line for line in result.stdout.splitlines() if line.startswith("OURS="))
    ours = json.loads(ours_line.removeprefix("OURS="))
    assert ours.count("provider rejected key") == 3, "every LiteLLM logger reaches our output"
    assert "ValueError" in ours, "with its traceback"
    assert KEY not in ours
    assert KEY not in result.stdout, "LiteLLM's own handler writes unmasked to stdout"
    assert KEY not in result.stderr, "LiteLLM's own handler writes unmasked to stderr"


@pytest.fixture
def _restore_library_loggers() -> Iterator[None]:
    saved = {
        name: (list(logging.getLogger(name).handlers), logging.getLogger(name).level)
        for name in LIBRARY_LOGGERS
    }
    known_secrets.clear()
    yield
    known_secrets.clear()
    for name, (handlers, level) in saved.items():
        logger = logging.getLogger(name)
        logger.handlers[:] = handlers
        logger.setLevel(level)


@pytest.mark.usefixtures("_restore_library_loggers")
def test_configure_logging_also_takes_over_handlers_installed_earlier() -> None:
    """LiteLLM may already be imported when logging is configured (tests, reloads)."""
    own = io.StringIO()
    logging.getLogger("LiteLLM").addHandler(logging.StreamHandler(own))
    ours = io.StringIO()
    configure_logging(
        Settings(database_url=SENTINEL_DATABASE_URL, baseten_api_key=KEY),  # type: ignore[arg-type]
        stream=ours,
    )
    known_secrets.put("env:baseten", KEY)
    logging.getLogger("LiteLLM").warning("key %s", KEY)
    assert own.getvalue() == "", "the library's own handler is removed"
    assert "key [REDACTED]" in ours.getvalue()


@pytest.mark.usefixtures("_restore_library_loggers")
def test_library_loggers_stay_at_warning() -> None:
    """LiteLLM debug and info lines can carry request payloads (interview text)."""
    configure_logging(Settings(database_url=SENTINEL_DATABASE_URL, log_level="DEBUG"))  # type: ignore[arg-type]
    for name in LIBRARY_LOGGERS:
        assert logging.getLogger(name).getEffectiveLevel() == logging.WARNING, name
