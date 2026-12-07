"""``app.canvas`` stays a pure domain module (M04 D2; REA-22).

It never imports ``app.interview`` (the policy owner) or the LLM gateway, and
the schemas import no web, database or LLM framework. Limit: a static scan of ``import``
statements, as in ``test_context_boundary``; ``importlib`` calls are not seen.
"""

import ast
from pathlib import Path

import pytest

import app

CANVAS_ROOT = Path(app.__file__).parent / "canvas"
MODULES = sorted(CANVAS_ROOT.rglob("*.py"))
FRAMEWORKS = ("fastapi", "starlette", "sqlalchemy", "asyncpg", "langchain", "langgraph", "litellm")


def _imports(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                base = (
                    "app.canvas".rsplit(".", node.level - 1)[0] if node.level > 1 else "app.canvas"
                )
                names.append(f"{base}.{node.module}" if node.module else base)
            elif node.module:
                names.append(node.module)
    return names


def test_the_scan_is_not_vacuous() -> None:
    assert {p.name for p in MODULES} >= {"__init__.py", "schemas.py"}
    assert "pydantic" in _imports(CANVAS_ROOT / "schemas.py")


@pytest.mark.parametrize("path", MODULES, ids=lambda p: p.name)
def test_canvas_never_imports_interview(path: Path) -> None:
    assert [
        n for n in _imports(path) if n == "app.interview" or n.startswith("app.interview.")
    ] == []


def test_the_routes_are_scanned() -> None:
    assert "api.py" in {p.name for p in MODULES}


@pytest.mark.parametrize("path", MODULES, ids=lambda p: p.name)
def test_canvas_never_imports_the_llm_gateway(path: Path) -> None:
    """Saving the canvas never starts inference (D9; REA-41): no canvas module,
    the routes included, can reach the gateway."""
    imported = _imports(path)
    assert [n for n in imported if n == "app.llm" or n.startswith("app.llm.")] == []
    assert [n for n in imported if n.split(".")[0] in {"litellm", "langchain", "langgraph"}] == []


def test_the_schemas_import_no_framework() -> None:
    imported = _imports(CANVAS_ROOT / "schemas.py")
    assert [n for n in imported if n.split(".")[0] in FRAMEWORKS] == []
