"""The turn workflow never holds the reference design (M03 A17, REA-129).

The reference design and the rubric are report-only. The turn workflow gets a
``TurnProjection`` instead of the full ``ScenarioSnapshot``, so mypy refuses any
turn code that reaches ``reference_design_markdown``. These tests pin the shape
of that projection and keep the full snapshot out of the turn path's types and
imports, so a later change cannot quietly hand it back.
"""

import ast
import typing
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.content.loader import CONTENT_DIR, Scenario, load_scenario
from app.content.projection import ScenarioSnapshot, TurnProjection
from app.interview import context_policy
from app.interview.domain import guards
from app.interview.service import TurnInputs
from app.interview.workflow.context import TurnContext
from tests.content_fixtures import SCENARIO_ID

BACKEND_APP = Path(__file__).resolve().parents[2] / "backend" / "app"


@pytest.fixture
def scenario() -> Scenario:
    return load_scenario(CONTENT_DIR / "scenarios" / SCENARIO_ID)


def test_turn_projection_has_only_what_the_turn_reads() -> None:
    assert set(TurnProjection.model_fields) == {
        "scenario_id",
        "scenario_version",
        "title",
        "phases",
        "problem_markdown",
        "knowledge_markdown",
        "hints",
        # M05 D9 (REA-63): the catalog add_constraint stages from.
        "constraints",
    }


def test_turn_projection_copies_the_snapshot(scenario: Scenario) -> None:
    snapshot = ScenarioSnapshot.from_scenario(scenario)
    projection = TurnProjection.from_snapshot(snapshot)
    assert projection.scenario_id == scenario.meta.id
    assert projection.scenario_version == scenario.meta.version
    assert projection.title == scenario.meta.title
    assert projection.phases == scenario.meta.phases
    assert projection.problem_markdown == scenario.problem_markdown
    assert projection.knowledge_markdown == scenario.knowledge_markdown
    assert projection.constraints == scenario.meta.constraints
    assert projection.hints == scenario.hints


def test_turn_projection_never_contains_report_only_content(scenario: Scenario) -> None:
    projection = TurnProjection.from_snapshot(ScenarioSnapshot.from_scenario(scenario))
    serialized = [projection.model_dump_json(), repr(projection), str(projection.model_dump())]
    forbidden = [scenario.reference_canary, "# Reference design: URL shortener"]
    forbidden += [c.description for c in scenario.rubric.criteria]
    for text in serialized:
        for value in forbidden:
            assert value not in text


def test_turn_projection_cannot_be_built_from_a_snapshot_dict(scenario: Scenario) -> None:
    snapshot = ScenarioSnapshot.from_scenario(scenario)
    allowed = TurnProjection.from_snapshot(snapshot).model_dump()
    for extra in ("rubric", "reference_design_markdown"):
        data = {**allowed, extra: snapshot.model_dump()[extra]}
        with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
            TurnProjection.model_validate(data)


def _mentions_snapshot(hint: object) -> bool:
    if hint is ScenarioSnapshot:
        return True
    return any(_mentions_snapshot(arg) for arg in typing.get_args(hint))


@pytest.mark.parametrize(
    "target",
    [
        TurnInputs,
        TurnContext,
        guards.guard,
        context_policy.summary_pack,
        context_policy.decision_pack,
        context_policy.response_pack,
    ],
    ids=lambda target: target.__qualname__,
)
def test_turn_types_do_not_carry_the_full_snapshot(target: object) -> None:
    hints = typing.get_type_hints(target)
    assert not [name for name, hint in hints.items() if _mentions_snapshot(hint)]


def _turn_modules() -> list[Path]:
    workflow = sorted((BACKEND_APP / "interview" / "workflow").glob("*.py"))
    return [
        *workflow,
        BACKEND_APP / "interview" / "context_policy.py",
        BACKEND_APP / "interview" / "domain" / "guards.py",
    ]


@pytest.mark.parametrize("path", _turn_modules(), ids=lambda path: path.name)
def test_turn_modules_do_not_import_the_full_snapshot(path: Path) -> None:
    """Belt and braces for mypy: a new parameter typed ``ScenarioSnapshot``, or a
    ``load_snapshot`` call, would bring the reference design back."""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    imported = {
        alias.asname or alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom)
        for alias in node.names
    }
    attributes = {node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)}
    assert not {"ScenarioSnapshot", "load_snapshot"} & (imported | attributes)


def test_the_turn_module_list_finds_the_files() -> None:
    assert len(_turn_modules()) > 3
    assert all(path.is_file() for path in _turn_modules())
