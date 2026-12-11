"""Importing the report graph leaves LangSmith off (M00 D10, M02 D8; REA-58)."""

import os
import subprocess
import sys

PROBE = """
import app.reports.graph
from langsmith import utils
print("PROBE", utils.tracing_is_enabled())
"""


def test_importing_the_report_graph_turns_langsmith_off() -> None:
    env = {k: v for k, v in os.environ.items() if not k.startswith(("APP_", "LANG"))}
    env.update(LANGSMITH_TRACING_V2="true", LANGSMITH_TRACING="true", LANGSMITH_API_KEY="fake")
    result = subprocess.run(  # noqa: S603  # our own interpreter and code
        [sys.executable, "-c", PROBE],
        env=env,
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )
    assert "PROBE False" in result.stdout, result.stdout[-2000:] + result.stderr[-2000:]
