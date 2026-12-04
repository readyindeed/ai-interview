"""``app.context`` provides mechanisms; it never imports ``app.interview`` (M03 D1; REA-18).

Workflows own the information policies (``app.interview.context_policy``), so
the dependency points one way only. Limit: a static scan of ``import``
statements, as in ``test_workflow_boundary``; it covers absolute and relative
imports, but not ``importlib`` calls.
"""

import ast
from pathlib import Path

import pytest

import app

CONTEXT_ROOT = Path(app.__file__).parent / "context"


def _app_imports(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    package = "app.context"
    names: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level:  # relative: resolve against app.context
                base = package.rsplit(".", node.level - 1)[0] if node.level > 1 else package
                names.append(f"{base}.{node.module}" if node.module else base)
            elif node.module:
                names.append(node.module)
    return names


MODULES = sorted(CONTEXT_ROOT.rglob("*.py"))


def test_the_scan_is_not_vacuous() -> None:
    assert {p.name for p in MODULES} >= {"models.py", "ports.py", "untrusted.py"}
    assert "app.context.models" in _app_imports(CONTEXT_ROOT / "ports.py")


@pytest.mark.parametrize("path", MODULES, ids=lambda p: p.name)
def test_context_never_imports_interview(path: Path) -> None:
    imported = _app_imports(path)
    assert [
        name for name in imported if name == "app.interview" or name.startswith("app.interview.")
    ] == []
