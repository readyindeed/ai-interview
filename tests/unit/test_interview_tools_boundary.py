"""The tool contracts are domain code (M05 D14; REA-32).

``contracts``, ``specs``, ``authorization``, ``budget`` and ``serialization``
import no provider, framework, database or web code: only a few standard
library modules, Pydantic, the interview domain and the M04 node ID type.
``capacity`` (REA-49) is a pure calculation and is held to the same rule, as is
``result_meta`` (REA-85, counts read from a result text) and
``canvas_inspection`` (REA-56), which may also use the pure graph analyses of
``app.canvas.analysis``: it never reaches the database, so it can neither read
the draft nor write the canvas. ``constraints`` (T05) is not scanned here.

Limit: a static scan of ``import`` statements, as in ``test_interview_domain_boundary``.
"""

import ast
from pathlib import Path

import pytest

import app.interview.tools as tools

TOOLS_ROOT = Path(tools.__file__).parent
CONTRACT_MODULES = (
    "contracts",
    "specs",
    "authorization",
    "budget",
    "serialization",
    "capacity",
    "canvas_inspection",
    "result_meta",
)
ALLOWED_ROOTS = frozenset(
    {
        "collections",
        "dataclasses",
        "enum",
        "fractions",
        "json",
        "math",
        "types",
        "typing",
        "uuid",
        "pydantic",
    }
)
ALLOWED_APP_MODULES = (
    "app.interview.domain",
    "app.interview.tools",
    "app.canvas.schemas",
    "app.canvas.analysis",
)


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


@pytest.mark.parametrize("module", CONTRACT_MODULES)
def test_contracts_import_only_pure_modules(module: str) -> None:
    path = TOOLS_ROOT / f"{module}.py"
    assert path.is_file()
    for name in _imports(path):
        if name.startswith("app."):
            assert name.startswith(ALLOWED_APP_MODULES), f"{path.name} imports {name}"
        else:
            assert name.split(".")[0] in ALLOWED_ROOTS, f"{path.name} imports {name}"


def test_the_scan_sees_pydantic() -> None:
    assert "pydantic" in _imports(TOOLS_ROOT / "specs.py")
