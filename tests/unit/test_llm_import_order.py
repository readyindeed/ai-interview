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

The hook checks the environment again **after** LiteLLM's code has run
(REA-112): importing LiteLLM must not undo D10, for example by loading a
``.env`` file that brings ``LANGSMITH_API_KEY`` back.

Since M02 (REA-19) the same gate covers the LangChain family: ``langchain_core``,
``langgraph`` and ``langsmith`` read the LangSmith variables, so they too load
only after the offline environment is complete.
"""

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

from app.llm.offline import CACHE_DIR_VARIABLE, MUST_BE_UNSET, OFFLINE_ENV

REPO_ROOT = Path(__file__).resolve().parents[2]

GATE = r"""
import importlib.abc, importlib.machinery, json, os, sys

GUARDED = {"litellm", "langchain_core", "langgraph", "langsmith"}
started = set()  # roots whose first module has begun to execute
REQUIRED = json.loads(sys.argv[1])
CACHE = sys.argv[2]
FORBIDDEN = json.loads(sys.argv[3])
violations = []


def problems():
    found = [k for k, v in REQUIRED.items() if os.environ.get(k) != v]
    if not os.environ.get(CACHE):
        found.append(CACHE)
    found.extend(k for k in FORBIDDEN if k in os.environ)
    return found


class CheckedLoader(importlib.abc.Loader):
    # Checks when the module is executed, not when it is only located:
    # importlib.util.find_spec("litellm") (used by app.llm.offline) runs no code.
    def __init__(self, inner):
        self.inner = inner

    def create_module(self, spec):
        return self.inner.create_module(spec)

    def exec_module(self, module):
        name = module.__name__
        started.add(name.partition(".")[0])
        before = problems()
        if before:
            violations.append({"module": name, "when": "before", "problems": before})
            raise ImportError(f"{name} imported before the offline environment: {before}")
        self.inner.exec_module(module)
        after = problems()
        if after:
            violations.append({"module": name, "when": "after", "problems": after})
            raise ImportError(f"importing {name} changed the offline environment: {after}")


class OfflineGate(importlib.abc.MetaPathFinder):
    def find_spec(self, name, path=None, target=None):
        # The first module of each package that runs code: ``langgraph`` is a
        # namespace package, so for it that is a submodule such as ``langgraph.graph``.
        root = name.partition(".")[0]
        if root not in GUARDED or root in started:
            return None
        spec = importlib.machinery.PathFinder.find_spec(name, path, target)
        if spec is not None and spec.loader is not None:
            spec.loader = CheckedLoader(spec.loader)
        return spec


sys.meta_path.insert(0, OfflineGate())
try:
    exec(sys.argv[4])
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


Violation = dict[str, Any]


def _run(
    code: str, required: dict[str, str] = OFFLINE_ENV
) -> tuple[subprocess.CompletedProcess[str], list[Violation]]:
    arguments = [json.dumps(required), CACHE_DIR_VARIABLE, json.dumps(MUST_BE_UNSET), code]
    result = subprocess.run(  # noqa: S603  # our own interpreter and code
        [sys.executable, "-c", GATE, *arguments],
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
    assert violations and violations[0]["when"] == "before"
    assert violations[0]["module"] == "litellm"
    assert CACHE_DIR_VARIABLE in violations[0]["problems"]


def test_the_gate_also_refuses_langchain_before_the_offline_environment() -> None:
    """REA-19: LangChain and LangGraph read the LangSmith variables too."""
    for module in ("langchain_core", "langgraph.graph", "langsmith"):
        result, violations = _run(f"import {module}")
        assert result.returncode != 0, module
        assert violations and violations[0]["when"] == "before", module
        assert violations[0]["module"].partition(".")[0] in {
            "langchain_core",
            "langgraph",
            "langsmith",
        }


# Passes the "before" check (the gate is told LITELLM_MODE is not required), then
# lets LiteLLM's own .env load bring LANGSMITH_API_KEY back from a fixture file.
DOTENV_RESTORES_A_KEY = """
import dotenv.main

from app.llm.offline import configure_offline_env

dotenv.main.find_dotenv = lambda *args, **kwargs: {fixture!r}
configure_offline_env()
os.environ.pop("LITELLM_MODE", None)
import litellm
"""


def test_the_gate_refuses_an_import_that_changes_the_environment(tmp_path: Path) -> None:
    """The after-import check works: a variable LiteLLM brings back is caught."""
    fixture = tmp_path / ".env"
    fixture.write_text("LANGSMITH_API_KEY=gate-self-test\n", encoding="utf-8")
    required = {k: v for k, v in OFFLINE_ENV.items() if k != "LITELLM_MODE"}
    result, violations = _run(DOTENV_RESTORES_A_KEY.format(fixture=str(fixture)), required)
    assert result.returncode != 0
    assert violations == [{"module": "litellm", "when": "after", "problems": ["LANGSMITH_API_KEY"]}]


def test_collecting_every_test_imports_litellm_only_after_the_offline_environment() -> None:
    result, violations = _run(COLLECT)
    assert violations == [], violations
    assert result.returncode == 0, result.stdout[-3000:] + result.stderr[-3000:]
