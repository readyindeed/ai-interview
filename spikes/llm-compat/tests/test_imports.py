"""Check 1: the stack imports with no outbound connection (and why the env is needed).

Each probe is a fresh interpreter (``spike.probe_imports``) behind three layers:

1. the socket guard, installed before the first import (Python sockets);
2. a recording proxy in ``HTTP(S)_PROXY`` (proxy-aware clients, including
   LiteLLM's Rust fetch, which runs in a background thread after import);
3. an OS-level outbound block (``spike.containment``): macOS ``sandbox-exec``, or
   a container started with ``--network none`` by ``run-contained-probes.sh``, so
   a client that ignores proxies cannot get out either.

The two probes without the offline env require that block and fail without it.
The offline probe uses it when available and runs anywhere.
"""

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from spike.containment import Containment, NotContainedError, detect
from spike.offline_env import OFFLINE_ENV, without_offline_env
from spike.probe_imports import MODULES
from spike.recorder import PROXY_VARIABLES, RecordingProxy

SPIKE_ROOT = Path(__file__).resolve().parents[1]
# Offline: how long to give a fetch that should never start.
OFFLINE_WAIT_SECONDS = "3"
# Without the env: poll LiteLLM's own record until the background fetch has a result.
FETCH_DEADLINE_SECONDS = "30"
GITHUB_TUNNEL = "CONNECT raw.githubusercontent.com:443"


def _require_containment() -> Containment:
    """The contrast probes let LiteLLM try the network; only an OS-level block contains that."""
    try:
        return detect()
    except NotContainedError as error:
        pytest.fail(str(error), pytrace=False)


def _optional_containment() -> Containment | None:
    try:
        return detect()
    except NotContainedError:
        return None


def _probe(
    base_env: dict[str, str],
    *probe_args: str,
    containment: Containment | None,
    use_proxy: bool = True,
) -> dict[str, Any]:
    with RecordingProxy() as proxy:
        env = {k: v for k, v in base_env.items() if k not in PROXY_VARIABLES}
        env.pop("NO_PROXY", None)
        env.pop("no_proxy", None)
        if use_proxy:
            env.update(proxy.proxy_env())
        command = [sys.executable, "-m", "spike.probe_imports", *probe_args]
        if containment is not None:
            command = [*containment.wrapper, *command]
        completed = subprocess.run(  # noqa: S603  # our own interpreter and module
            command,
            cwd=SPIKE_ROOT,
            env=env,
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
        hits = proxy.hits
    report: dict[str, Any] = json.loads(completed.stdout.strip().splitlines()[-1])
    report.update(
        returncode=completed.returncode,
        proxy_hits=hits,
        containment=containment.name if containment else None,
    )
    label = "offline" if "LITELLM_OFFLINE_MODE" in base_env else "none"
    print(f"EVIDENCE probe env={label} proxy={use_proxy}: {report}")
    return report


def test_first_import_with_offline_env_attempts_nothing() -> None:
    """Runs everywhere: with the offline env nothing should try, so nothing can leak."""
    report = _probe(
        {**os.environ, **OFFLINE_ENV},
        "--wait",
        OFFLINE_WAIT_SECONDS,
        containment=_optional_containment(),
    )
    assert report["error"] is None
    assert report["imported"] == list(MODULES)
    assert report["attempts"] == []
    assert report["proxy_hits"] == []
    assert report["cost_map_source"]["source"] == "local"
    assert report["cost_map_source"]["is_env_forced"] is True


def test_first_import_without_offline_env_tries_to_reach_github() -> None:
    """Documents why D10 is mandatory. Nothing gets out: the proxy refuses."""
    containment = _require_containment()
    env = without_offline_env(dict(os.environ))
    report = _probe(env, "--wait-for-fetch", FETCH_DEADLINE_SECONDS, containment=containment)
    assert report["error"] is None, "the import itself must survive having no network"
    assert report["proxy_hits"], "expected LiteLLM to try to download remote config"
    assert set(report["proxy_hits"]) == {GITHUB_TUNNEL}
    assert report["cost_map_source"]["is_env_forced"] is False


def test_the_fetch_is_invisible_to_the_socket_guard() -> None:
    """F8: no proxy, so a Python client would hit the socket guard. None does, yet
    LiteLLM records a failed remote fetch: it came from outside Python's socket module.
    """
    containment = _require_containment()
    env = without_offline_env(dict(os.environ))
    report = _probe(
        env, "--wait-for-fetch", FETCH_DEADLINE_SECONDS, containment=containment, use_proxy=False
    )
    assert report["error"] is None
    assert report["attempts"] == []
    assert report["proxy_hits"] == []
    source = report["cost_map_source"]
    assert source["is_env_forced"] is False
    assert source["fallback_reason"], "expected a failed remote fetch to be recorded"
    assert "raw.githubusercontent.com" in source["fallback_reason"]


def test_in_process_import_is_clean() -> None:
    import langchain_litellm
    import langgraph
    import langgraph.checkpoint.postgres.aio
    import litellm

    assert all((litellm, langchain_litellm, langgraph, langgraph.checkpoint.postgres.aio))
