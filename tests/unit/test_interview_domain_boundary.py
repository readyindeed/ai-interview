"""``app.interview.domain`` is pure Python and Pydantic (M02 D8; module spec §1).

No framework, provider, database, web or clock code: the domain rules must stay
testable without any of them. Allowed imports are a few standard library
modules, Pydantic and the content models it validates against. ``datetime`` is
allowed for the types only: time is always passed in, never read.

Limit: a static scan of ``import`` statements, as in ``test_llm_boundary``.
"""

import ast
from pathlib import Path

import pytest

import app.interview.domain as domain

DOMAIN_ROOT = Path(domain.__file__).parent
ALLOWED_ROOTS = frozenset(
    {"collections", "dataclasses", "datetime", "enum", "types", "typing", "pydantic"}
)
ALLOWED_APP_MODULES = ("app.interview.domain", "app.content.schemas", "app.content.projection")


def _imports(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0, f"{path.name}: use absolute imports"
            names.append(node.module or "")
    return names


@pytest.mark.parametrize("path", sorted(DOMAIN_ROOT.glob("*.py")), ids=lambda p: p.name)
def test_domain_imports_only_pure_modules(path: Path) -> None:
    for name in _imports(path):
        if name.startswith("app."):
            assert name.startswith(ALLOWED_APP_MODULES), f"{path.name} imports {name}"
        else:
            assert name.split(".")[0] in ALLOWED_ROOTS, f"{path.name} imports {name}"


CLOCK_CALLS = frozenset({"now", "utcnow", "today", "time", "monotonic", "perf_counter"})


@pytest.mark.parametrize("path", sorted(DOMAIN_ROOT.glob("*.py")), ids=lambda p: p.name)
def test_domain_never_reads_the_clock(path: Path) -> None:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            assert node.func.attr not in CLOCK_CALLS, f"{path.name}:{node.lineno} reads the clock"


def test_the_scan_sees_the_domain_modules() -> None:
    assert {p.name for p in DOMAIN_ROOT.glob("*.py")} >= {
        "phases.py",
        "decision.py",
        "guards.py",
        "state.py",
    }
