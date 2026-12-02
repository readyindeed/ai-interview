"""LangSmith stays off once the M02 workflow is loaded (M00 D10, D14; REA-19).

langchain-core brings ``langsmith``. Its tracing switch is read from the
environment, and the first name it finds wins: ``LANGSMITH_TRACING_V2`` comes
before the ``LANGCHAIN_TRACING_V2`` that D10 sets to ``false``. So importing
``app.interview.workflow`` applies D10 (which also removes the LangSmith keys)
and then turns tracing off in code, which wins over every variable.

Runs in a fresh interpreter with every tracing variable set to ``true`` and
fake keys present.
"""

import json
import os
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]

PROBE = """
import json, os
import app.interview.workflow  # applies D10, then turns LangSmith off
from langsmith import utils as ls_utils
from langchain_core.tracers.context import _tracing_v2_is_enabled
print("PROBE " + json.dumps({
    "langsmith": ls_utils.tracing_is_enabled(),
    "langchain": _tracing_v2_is_enabled(),
    "keys": sorted(k for k in ("LANGSMITH_API_KEY", "LANGCHAIN_API_KEY") if k in os.environ),
}))
"""


def test_importing_the_workflow_turns_langsmith_off_whatever_the_environment() -> None:
    env = {k: v for k, v in os.environ.items() if not k.startswith(("APP_", "LANG"))}
    env.update(
        LANGSMITH_TRACING_V2="true",
        LANGSMITH_TRACING="true",
        LANGCHAIN_TRACING_V2="true",
        LANGCHAIN_TRACING="true",
        LANGSMITH_API_KEY="lsv2-fake-key-for-the-test",
        LANGCHAIN_API_KEY="lsv2-fake-key-for-the-test",
        HTTP_PROXY="http://127.0.0.1:9",
        HTTPS_PROXY="http://127.0.0.1:9",
        NO_PROXY="127.0.0.1,localhost",
    )
    result = subprocess.run(  # noqa: S603  # our own interpreter and code
        [sys.executable, "-c", PROBE],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )
    lines = [line for line in result.stdout.splitlines() if line.startswith("PROBE ")]
    assert result.returncode == 0 and lines, result.stdout[-2000:] + result.stderr[-2000:]
    assert json.loads(lines[-1].removeprefix("PROBE ")) == {
        "langsmith": False,
        "langchain": False,
        "keys": [],
    }
