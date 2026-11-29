"""LiteLLM is never imported before the offline environment is set (M00 D10).

LiteLLM fetches its model cost map from GitHub at import time unless the D10
variables are already set. That fetch does not go through Python's socket
module, so the ``no_outbound`` guard cannot see it. These tests therefore check
the **import order** instead of the network: in a fresh process, an import hook
refuses the first ``import litellm`` unless the offline environment is complete,
and records it. The check runs when the module would execute, so locating the
package (``importlib.util.find_spec``) is allowed, and a refused import never
runs LiteLLM's code, so nothing is fetched. A dead proxy (``127.0.0.1:9``) is
set as well, as a second safeguard.
"""

import json
import os
import subprocess
import sys
from pathlib import Path

from app.llm.offline import CACHE_DIR_VARIABLE, MUST_BE_UNSET, OFFLINE_ENV

REPO_ROOT = Path(__file__).resolve().parents[2]

GATE = r"""
import importlib.abc, importlib.machinery, json, os, sys

REQUIRED = json.loads(sys.argv[1])
CACHE = sys.argv[2]
violations = []


def missing_settings():
    missing = [k for k, v in REQUIRED.items() if os.environ.get(k) != v]
    if not os.environ.get(CACHE):
        missing.append(CACHE)
    return missing


class CheckedLoader(importlib.abc.Loader):
    # Checks when the module is executed, not when it is only located:
    # importlib.util.find_spec("litellm") (used by app.llm.offline) runs no code.
    def __init__(self, inner):
        self.inner = inner

    def create_module(self, spec):
        return self.inner.create_module(spec)

    def exec_module(self, module):
        missing = missing_settings()
        if missing:
            violations.append(missing)
            raise ImportError(f"litellm imported before the offline environment: {missing}")
        self.inner.exec_module(module)


class OfflineGate(importlib.abc.MetaPathFinder):
    def find_spec(self, name, path=None, target=None):
        if name != "litellm":
            return None
        spec = importlib.machinery.PathFinder.find_spec(name, path, target)
        if spec is not None and spec.loader is not None:
            spec.loader = CheckedLoader(spec.loader)
        return spec


sys.meta_path.insert(0, OfflineGate())
try:
    exec(sys.argv[3])
finally:
    print("GATE-VIOLATIONS " + json.dumps(violations))
"""

COLLECT = """
import pytest
code = pytest.main(["--collect-only", "-q", "-p", "no:cacheprovider", "tests"])
sys.exit(int(code))
"""


def _clean_env() -> dict[str, str]:
    """This process's environment without anything the offline setup would provide."""
    removed = {*OFFLINE_ENV, *MUST_BE_UNSET, CACHE_DIR_VARIABLE, "TIKTOKEN_CACHE_DIR"}
    env = {k: v for k, v in os.environ.items() if k not in removed and not k.startswith("APP_")}
    dead_proxy = "http://127.0.0.1:9"
    env.update(
        HTTP_PROXY=dead_proxy,
        HTTPS_PROXY=dead_proxy,
        ALL_PROXY=dead_proxy,
        NO_PROXY="127.0.0.1,localhost",
    )
    return env


def _run(code: str) -> tuple[subprocess.CompletedProcess[str], list[list[str]]]:
    result = subprocess.run(  # noqa: S603  # our own interpreter and code
        [sys.executable, "-c", GATE, json.dumps(OFFLINE_ENV), CACHE_DIR_VARIABLE, code],
        cwd=REPO_ROOT,
        env=_clean_env(),
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )
    lines = [line for line in result.stdout.splitlines() if line.startswith("GATE-VIOLATIONS ")]
    assert lines, result.stdout[-2000:] + result.stderr[-2000:]
    return result, json.loads(lines[-1].removeprefix("GATE-VIOLATIONS "))


def test_the_gate_refuses_an_import_without_the_offline_environment() -> None:
    """The check itself works: a bare ``import litellm`` is caught (and never runs)."""
    result, violations = _run("import litellm")
    assert result.returncode != 0
    assert violations and CACHE_DIR_VARIABLE in violations[0]


def test_collecting_every_test_imports_litellm_only_after_the_offline_environment() -> None:
    result, violations = _run(COLLECT)
    assert violations == [], violations
    assert result.returncode == 0, result.stdout[-3000:] + result.stderr[-3000:]
