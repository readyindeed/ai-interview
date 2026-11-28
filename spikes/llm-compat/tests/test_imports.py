"""Check 1: the stack imports with no outbound connection (and why the env is needed)."""

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

from spike.offline_env import OFFLINE_ENV, without_offline_env
from spike.probe_imports import MODULES

SPIKE_ROOT = Path(__file__).resolve().parents[1]


def _probe(env: dict[str, str]) -> dict[str, Any]:
    completed = subprocess.run(  # our own interpreter and module
        [sys.executable, "-m", "spike.probe_imports"],
        cwd=SPIKE_ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    report: dict[str, Any] = json.loads(completed.stdout.strip().splitlines()[-1])
    report["returncode"] = completed.returncode
    print(f"EVIDENCE probe env={'offline' if 'LITELLM_OFFLINE_MODE' in env else 'none'}: {report}")
    return report


def test_first_import_with_offline_env_attempts_nothing() -> None:
    env = {**os.environ, **OFFLINE_ENV}
    report = _probe(env)
    assert report["error"] is None
    assert report["imported"] == list(MODULES)
    assert report["attempts"] == []


def test_first_import_without_offline_env_tries_to_reach_github() -> None:
    """Documents why D10 is mandatory. The guard refuses before any DNS query."""
    report = _probe(without_offline_env(dict(os.environ)))
    assert report["error"] is None, "the import itself must survive having no network"
    assert report["attempts"], "expected LiteLLM to try to download remote config"
    assert set(report["attempts"]) == {"resolve raw.githubusercontent.com"}


def test_in_process_import_is_clean() -> None:
    import langchain_litellm
    import langgraph
    import langgraph.checkpoint.postgres.aio
    import litellm

    assert all((litellm, langchain_litellm, langgraph, langgraph.checkpoint.postgres.aio))
