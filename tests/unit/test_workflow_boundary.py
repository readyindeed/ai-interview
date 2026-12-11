"""LangChain and LangGraph stay inside ``app.interview.workflow`` and ``app.llm`` (M02 D8),
and the report modules that render prompts, run the graph and hold its checkpointer
(M06 D10, D13, D15).

The domain rules (``app.interview.domain``) are checked more strictly by
``test_interview_domain_boundary``; this test covers the rest of the app, so a
framework object cannot leak into the service, the router or persistence.

Limit: a static scan of ``import`` statements, as in ``test_llm_boundary``.
"""

import ast
from pathlib import Path

import pytest

import app

APP_ROOT = Path(app.__file__).parent
FRAMEWORK_ROOTS = ("langchain", "langchain_core", "langgraph", "langsmith")
ALLOWED = (
    APP_ROOT / "interview" / "workflow",
    APP_ROOT / "llm",
    # Two files, not the package: scoring, evidence and the service stay free of them.
    APP_ROOT / "reports" / "prompts.py",
    APP_ROOT / "reports" / "graph.py",
    # The checkpointer's pool and its one-shot setup (M06 D13; REA-64).
    APP_ROOT / "reports" / "checkpointer.py",
    APP_ROOT / "reports" / "setup_checkpointer.py",
)


def _framework_imports(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            names.append(node.module)
    return [n for n in names if n.partition(".")[0] in FRAMEWORK_ROOTS]


@pytest.mark.parametrize(
    "path",
    sorted(p for p in APP_ROOT.rglob("*.py") if not any(p.is_relative_to(a) for a in ALLOWED)),
    ids=lambda p: str(p.relative_to(APP_ROOT)),
)
def test_no_langchain_or_langgraph_outside_the_workflow_and_llm(path: Path) -> None:
    assert _framework_imports(path) == []


def test_the_workflow_does_use_them() -> None:
    """The scan is not vacuous: the turn graph imports LangGraph."""
    assert _framework_imports(APP_ROOT / "interview" / "workflow" / "turn_graph.py")
