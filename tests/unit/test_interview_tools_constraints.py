"""``add_constraint`` staging (M05 D9, D10; REA-63), keyless and without a database.

The tool reads only what the turn already holds: the session's snapshot catalog,
the constraint ids active at turn start and the turn's ``StagedEffects``. It
returns a result and the new staged effects; the commit writes them (T05) and
the T07 executor calls it. ``duplicate_tool_call`` comes before it, in
``screen_tool_call``.
"""

import ast
from pathlib import Path

import pytest

import app.interview.tools.constraints as constraints_module
from app.content.loader import CONTENT_DIR, load_scenario
from app.content.schemas import ScenarioConstraint
from app.interview.tools.constraints import MESSAGES, stage_constraint
from app.interview.tools.contracts import (
    StagedEffects,
    ToolErrorCode,
    ToolFailure,
    ToolSuccess,
)
from app.interview.tools.serialization import serialize_tool_result
from app.interview.tools.specs import AddConstraintArguments

CATALOG = load_scenario(CONTENT_DIR / "scenarios" / "url-shortener").meta.constraints
OUTAGE, SURGE = (
    next(c for c in CATALOG if c.id == "regional-outage"),
    next(c for c in CATALOG if c.id == "viral-traffic-surge"),
)
NOTHING = StagedEffects()


def _args(constraint_id: str) -> AddConstraintArguments:
    return AddConstraintArguments(constraint_id=constraint_id)


def _code(result: object) -> ToolErrorCode:
    assert isinstance(result, ToolFailure)
    return result.error.code


def test_a_known_inactive_constraint_is_staged() -> None:
    result, staged = stage_constraint(
        _args(OUTAGE.id), catalog=CATALOG, active_ids=frozenset(), staged=NOTHING
    )
    assert isinstance(result, ToolSuccess)
    assert result.result == {
        "status": "staged",
        "constraint_id": OUTAGE.id,
        "title": OUTAGE.title,
        "interviewer_note": OUTAGE.interviewer_note,
    }
    # Authored content, not the candidate's: no untrusted marker.
    assert result.contains_candidate_content is False
    assert staged == StagedEffects(constraint_ids=(OUTAGE.id,))
    assert serialize_tool_result(result).truncated is False


def test_an_unknown_constraint_is_rejected_and_nothing_is_staged() -> None:
    result, staged = stage_constraint(
        _args("no-such-constraint"), catalog=CATALOG, active_ids=frozenset(), staged=NOTHING
    )
    assert _code(result) is ToolErrorCode.UNKNOWN_CONSTRAINT
    assert staged == NOTHING


def test_an_empty_catalog_knows_no_constraint() -> None:
    """A version 2 snapshot reads as an empty catalog (approved 2026-12-09)."""
    result, staged = stage_constraint(
        _args(OUTAGE.id), catalog=(), active_ids=frozenset(), staged=NOTHING
    )
    assert _code(result) is ToolErrorCode.UNKNOWN_CONSTRAINT
    assert staged == NOTHING


def test_an_active_constraint_is_rejected_as_duplicate() -> None:
    result, staged = stage_constraint(
        _args(OUTAGE.id), catalog=CATALOG, active_ids=frozenset({OUTAGE.id}), staged=NOTHING
    )
    assert _code(result) is ToolErrorCode.DUPLICATE_CONSTRAINT
    assert staged == NOTHING


def test_a_second_constraint_in_the_turn_is_rejected() -> None:
    """D9: at most one constraint per turn."""
    _, staged = stage_constraint(
        _args(OUTAGE.id), catalog=CATALOG, active_ids=frozenset(), staged=NOTHING
    )
    result, after = stage_constraint(
        _args(SURGE.id), catalog=CATALOG, active_ids=frozenset(), staged=staged
    )
    assert _code(result) is ToolErrorCode.CONSTRAINT_LIMIT_REACHED
    assert after == staged == StagedEffects(constraint_ids=(OUTAGE.id,))


@pytest.mark.parametrize(
    ("constraint_id", "active", "already_staged", "expected"),
    [
        # Unknown comes before everything else, even when the turn is full.
        ("missing", frozenset({"missing"}), (OUTAGE.id,), ToolErrorCode.UNKNOWN_CONSTRAINT),
        # Already active comes before the per-turn limit.
        (SURGE.id, frozenset({SURGE.id}), (OUTAGE.id,), ToolErrorCode.DUPLICATE_CONSTRAINT),
        (SURGE.id, frozenset(), (OUTAGE.id,), ToolErrorCode.CONSTRAINT_LIMIT_REACHED),
    ],
)
def test_the_checks_run_in_the_d9_order(
    constraint_id: str,
    active: frozenset[str],
    already_staged: tuple[str, ...],
    expected: ToolErrorCode,
) -> None:
    result, _ = stage_constraint(
        _args(constraint_id),
        catalog=CATALOG,
        active_ids=active,
        staged=StagedEffects(constraint_ids=already_staged),
    )
    assert _code(result) is expected


def test_rejections_say_the_tool_did_not_run_and_echo_no_input() -> None:
    for code in (
        ToolErrorCode.UNKNOWN_CONSTRAINT,
        ToolErrorCode.DUPLICATE_CONSTRAINT,
        ToolErrorCode.CONSTRAINT_LIMIT_REACHED,
    ):
        assert MESSAGES[code].startswith("Not executed:")
    result, _ = stage_constraint(
        _args("secret-looking-id"), catalog=CATALOG, active_ids=frozenset(), staged=NOTHING
    )
    assert isinstance(result, ToolFailure)
    assert "secret-looking-id" not in result.error.message


def test_the_catalog_entry_type_is_the_content_model() -> None:
    assert all(isinstance(c, ScenarioConstraint) for c in CATALOG)


def test_the_tool_touches_no_database() -> None:
    """D9: staging is in memory. A static scan of the module's imports."""
    tree = ast.parse(Path(constraints_module.__file__).read_text(encoding="utf-8"))
    imported = [
        node.module or "" for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)
    ] + [
        alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.Import)
        for alias in node.names
    ]
    forbidden = ("sqlalchemy", "asyncpg", "app.persistence", "app.interview.service")
    assert not [name for name in imported if name.startswith(forbidden)]
