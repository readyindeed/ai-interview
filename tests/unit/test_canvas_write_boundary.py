"""No AI code path can write the canvas (M04 D2, criterion 9; REA-135).

The candidate is the only writer of the canvas. This test turns that from a
code-inspection claim into a check: it scans every module of ``backend/app``
and ``evals`` and lists the modules that reference a canvas content write
function. The list must equal ``ALLOWED_WRITERS`` exactly, so a new writer (a
tool, the turn workflow, anything else) fails here and must be added to the
allowlist in a visible diff, and an entry that is no longer needed fails too.

Content write functions take a graph and store it:

* ``canvas.service.save_draft``: the PUT's write (M04 D8);
* ``canvas.repository.compare_and_set_draft``: the draft update behind it;
* ``canvas.repository.insert_revision``: stores a revision with the graph it is
  given. It does not change the draft, but an AI path calling it could store a
  graph the candidate never drew.

Not counted: ``ensure_draft`` (inserts the empty version-0 draft, the same
content as no row) and ``freeze`` (copies the current draft into a revision).
The turn start calls both; neither takes graph content.

A module references a write function when it imports one by name (also under
another name with ``as``), star-imports the canvas service or repository, or
reads an attribute with that name (``canvas_service.save_draft``). The attribute
rule matches any object, so it errs on the side of failing.

Limit: a static scan, as in ``test_canvas_boundary``. ``getattr`` with a string
and ``importlib`` calls are not seen. ``tests/`` is not scanned.
"""

import ast
from collections.abc import Iterable
from pathlib import Path

import pytest

import app

REPO_ROOT = Path(app.__file__).resolve().parents[2]
SCANNED_ROOTS = ("backend/app", "evals")

WRITE_FUNCTIONS = frozenset({"save_draft", "compare_and_set_draft", "insert_revision"})
CANVAS_WRITE_MODULES = frozenset({"app.canvas.service", "app.canvas.repository"})

# Path relative to the repository root (always with "/") -> the write functions it may use.
ALLOWED_WRITERS: dict[str, frozenset[str]] = {
    # The PUT route: the candidate's own edits (M04 D8).
    "backend/app/canvas/api.py": frozenset({"save_draft"}),
    # The canvas service itself: ``save_draft`` and ``freeze`` over the repository.
    "backend/app/canvas/service.py": frozenset({"compare_and_set_draft", "insert_revision"}),
    # The grounding eval seeds each case's canvas before its turn (M04 D16).
    "evals/runners/grounding.py": frozenset({"save_draft"}),
    # The report eval seeds each completed interview's canvas, phase by phase,
    # as the candidate's saves would have left it (M06 D16, A15; REA-79).
    "evals/runners/report.py": frozenset({"save_draft"}),
}

AI_PACKAGES = ("backend/app/interview/tools/", "backend/app/interview/workflow/")


def write_references(source: str) -> frozenset[str]:
    """The canvas write functions a module's source references ("*" for a star import)."""
    found: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.ImportFrom):
            for alias in node.names:
                if alias.name in WRITE_FUNCTIONS:
                    found.add(alias.name)
                elif alias.name == "*" and node.module in CANVAS_WRITE_MODULES:
                    found.add("*")
        elif isinstance(node, ast.Attribute) and node.attr in WRITE_FUNCTIONS:
            found.add(node.attr)
    return frozenset(found)


def scan(base: Path, roots: Iterable[str]) -> dict[str, frozenset[str]]:
    """Every module under ``roots`` that references a write function, keyed by its path."""
    writers: dict[str, frozenset[str]] = {}
    for root in roots:
        for path in sorted((base / root).rglob("*.py")):
            found = write_references(path.read_text(encoding="utf-8"))
            if found:
                writers[path.relative_to(base).as_posix()] = found
    return writers


def scanned_paths() -> set[str]:
    return {
        p.relative_to(REPO_ROOT).as_posix()
        for root in SCANNED_ROOTS
        for p in (REPO_ROOT / root).rglob("*.py")
    }


def test_the_canvas_writers_are_exactly_the_allowlist() -> None:
    assert scan(REPO_ROOT, SCANNED_ROOTS) == ALLOWED_WRITERS


def test_the_scan_covers_the_ai_code_and_the_known_writers() -> None:
    """Not vacuous: the tool and workflow modules, the turn start and both
    callers of ``save_draft`` are among the scanned files."""
    assert scanned_paths() >= {
        "backend/app/interview/tools/canvas_inspection.py",
        "backend/app/interview/tools/constraints.py",
        "backend/app/interview/workflow/turn_graph.py",
        "backend/app/interview/service.py",
        "backend/app/canvas/api.py",
        "evals/runners/grounding.py",
    }


def test_no_tool_or_workflow_module_is_allowlisted() -> None:
    assert [p for p in ALLOWED_WRITERS if p.startswith(AI_PACKAGES)] == []


def test_the_turn_start_uses_only_the_content_free_canvas_writes() -> None:
    """``interview/service.py`` freezes the draft but never stores graph content."""
    path = REPO_ROOT / "backend/app/interview/service.py"
    source = path.read_text(encoding="utf-8")
    assert "canvas_service.freeze" in source
    assert "ensure_draft" in source
    assert write_references(source) == frozenset()


# --- negative controls: the detector really sees each form of reference ----------------------


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("from app.canvas.service import save_draft", {"save_draft"}),
        ("from app.canvas.service import save_draft as store", {"save_draft"}),
        ("from app.canvas.repository import compare_and_set_draft", {"compare_and_set_draft"}),
        ("from app.canvas.repository import insert_revision, get_draft", {"insert_revision"}),
        ("from .service import save_draft", {"save_draft"}),
        ("from app.canvas.service import *", {"*"}),
        ("from app.canvas.repository import *", {"*"}),
        (
            "from app.canvas import service as canvas_service\n"
            "async def run(db, s, g, l):\n"
            "    await canvas_service.save_draft(db, s, 0, g, l)\n",
            {"save_draft"},
        ),
        (
            "import app.canvas.repository\napp.canvas.repository.insert_revision",
            {"insert_revision"},
        ),
    ],
)
def test_the_detector_finds_each_form_of_reference(source: str, expected: set[str]) -> None:
    assert write_references(source) == expected


@pytest.mark.parametrize(
    "source",
    [
        "from app.canvas.service import freeze, get_turn_revision, read_revision",
        "from app.canvas.repository import ensure_draft, get_draft, lock_draft_for_freeze",
        "from app.canvas.analysis import cycles, paths\nfrom app.canvas.schemas import NodeId",
        "from app.canvas import service as canvas_service\ncanvas_service.get_turn_revision",
    ],
)
def test_the_detector_ignores_reads_and_content_free_writes(source: str) -> None:
    assert write_references(source) == frozenset()


@pytest.mark.parametrize(
    "planted",
    [
        "backend/app/interview/tools/planted.py",
        "backend/app/interview/workflow/planted.py",
    ],
)
def test_a_planted_writer_in_ai_code_breaks_the_allowlist(tmp_path: Path, planted: str) -> None:
    """A copy of the real tree plus one tool or workflow module that imports a
    write function no longer matches the allowlist."""
    for allowed in ALLOWED_WRITERS:
        target = tmp_path / allowed
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text((REPO_ROOT / allowed).read_text(encoding="utf-8"), encoding="utf-8")
    assert scan(tmp_path, SCANNED_ROOTS) == ALLOWED_WRITERS

    module = tmp_path / planted
    module.parent.mkdir(parents=True, exist_ok=True)
    module.write_text("from app.canvas.service import save_draft\n", encoding="utf-8")

    writers = scan(tmp_path, SCANNED_ROOTS)
    assert writers != ALLOWED_WRITERS
    assert writers[planted] == {"save_draft"}
