"""The D3 authorization matrix and the pre-execution screening (M05 D1, D3, D5)."""

import json

import pytest

from app.interview.domain.phases import Phase
from app.interview.tools.authorization import (
    ScreenedCall,
    authorize_tool,
    screen_tool_call,
    tools_for_phase,
)
from app.interview.tools.budget import MAX_TOOL_CALLS, ToolBudget
from app.interview.tools.contracts import ToolCallError, ToolErrorCode, ToolFailure, ToolName
from app.interview.tools.specs import TOOL_SPECS, AddConstraintArguments

# D3, written out by hand rather than derived from the specs.
D3_MATRIX: dict[Phase, set[str]] = {
    Phase.PROBLEM_INTRODUCTION: set(),
    Phase.REQUIREMENTS_CLARIFICATION: set(),
    Phase.CAPACITY_ESTIMATION: {"estimate_capacity"},
    Phase.HIGH_LEVEL_DESIGN: {"inspect_canvas"},
    Phase.DEEP_DIVE: {"estimate_capacity", "inspect_canvas", "add_constraint"},
    Phase.TRADEOFFS_WRAPUP: set(),
    Phase.COMPLETED: set(),
}
TOOLS = ["estimate_capacity", "inspect_canvas", "add_constraint"]


def test_the_matrix_covers_every_phase() -> None:
    assert set(D3_MATRIX) == set(Phase)
    assert len(D3_MATRIX) == 7


@pytest.mark.parametrize("phase", list(Phase), ids=str)
@pytest.mark.parametrize("name", TOOLS)
def test_authorize_tool_matches_d3(phase: Phase, name: str) -> None:
    if name in D3_MATRIX[phase]:
        assert authorize_tool(phase, name) is TOOL_SPECS[ToolName(name)]
    else:
        with pytest.raises(ToolCallError) as caught:
            authorize_tool(phase, name)
        assert caught.value.code is ToolErrorCode.TOOL_NOT_ALLOWED_IN_PHASE


@pytest.mark.parametrize("phase", list(Phase), ids=str)
@pytest.mark.parametrize("name", ["submit_decision", "", "Estimate_Capacity", "estimate_capacity "])
def test_an_unknown_name_is_unknown_in_every_phase(phase: Phase, name: str) -> None:
    with pytest.raises(ToolCallError) as caught:
        authorize_tool(phase, name)
    assert caught.value.code is ToolErrorCode.UNKNOWN_TOOL


@pytest.mark.parametrize("phase", list(Phase), ids=str)
def test_tools_for_phase_matches_d3(phase: Phase) -> None:
    offered = tools_for_phase(phase)
    assert {spec.name.value for spec in offered} == D3_MATRIX[phase]
    assert [spec.name.value for spec in offered] == [t for t in TOOLS if t in D3_MATRIX[phase]]


@pytest.mark.parametrize(
    "phase",
    [
        Phase.PROBLEM_INTRODUCTION,
        Phase.REQUIREMENTS_CLARIFICATION,
        Phase.TRADEOFFS_WRAPUP,
        Phase.COMPLETED,
    ],
    ids=str,
)
def test_tool_less_phases_offer_nothing(phase: Phase) -> None:
    assert tools_for_phase(phase) == ()


# --- Screening: budget -> authorization -> arguments -> duplicate ------------------------

CONSTRAINT_ARGS = json.dumps({"constraint_id": "cache-outage"})


def _code(outcome: ScreenedCall | ToolFailure) -> ToolErrorCode:
    assert isinstance(outcome, ToolFailure), outcome
    return outcome.error.code


def test_a_valid_call_passes_screening_with_parsed_arguments() -> None:
    budget = ToolBudget()
    outcome = screen_tool_call(Phase.DEEP_DIVE, "add_constraint", CONSTRAINT_ARGS, budget)
    assert isinstance(outcome, ScreenedCall)
    assert outcome.spec is TOOL_SPECS[ToolName.ADD_CONSTRAINT]
    assert outcome.arguments == AddConstraintArguments(constraint_id="cache-outage")
    assert budget.calls_used == 1


def test_rejected_and_duplicate_calls_consume_budget() -> None:
    budget = ToolBudget()
    outcomes = [
        screen_tool_call(Phase.DEEP_DIVE, "no_such_tool", "{}", budget),
        screen_tool_call(Phase.HIGH_LEVEL_DESIGN, "add_constraint", CONSTRAINT_ARGS, budget),
        screen_tool_call(Phase.DEEP_DIVE, "add_constraint", "{not json", budget),
        screen_tool_call(Phase.DEEP_DIVE, "add_constraint", CONSTRAINT_ARGS, budget),
        screen_tool_call(Phase.DEEP_DIVE, "add_constraint", CONSTRAINT_ARGS, budget),
    ]
    assert [o if isinstance(o, ScreenedCall) else _code(o) for o in outcomes[:3]] == [
        ToolErrorCode.UNKNOWN_TOOL,
        ToolErrorCode.TOOL_NOT_ALLOWED_IN_PHASE,
        ToolErrorCode.INVALID_ARGUMENTS,
    ]
    assert isinstance(outcomes[3], ScreenedCall)
    assert _code(outcomes[4]) is ToolErrorCode.DUPLICATE_TOOL_CALL
    assert budget.calls_used == MAX_TOOL_CALLS

    # The budget is spent, so even a new valid call is refused, unparsed.
    other = json.dumps({"constraint_id": "eu-only"})
    sixth = screen_tool_call(Phase.DEEP_DIVE, "add_constraint", other, budget)
    assert _code(sixth) is ToolErrorCode.TOOL_BUDGET_EXHAUSTED
    assert budget.calls_used == MAX_TOOL_CALLS


def test_the_budget_is_checked_before_anything_else() -> None:
    budget = ToolBudget()
    for _ in range(MAX_TOOL_CALLS):
        budget.take_call()
    outcome = screen_tool_call(Phase.COMPLETED, "no_such_tool", "{", budget)
    assert _code(outcome) is ToolErrorCode.TOOL_BUDGET_EXHAUSTED


def test_a_rejected_call_is_not_remembered_as_a_duplicate() -> None:
    budget = ToolBudget()
    wrong_phase = screen_tool_call(
        Phase.HIGH_LEVEL_DESIGN, "add_constraint", CONSTRAINT_ARGS, budget
    )
    assert _code(wrong_phase) is ToolErrorCode.TOOL_NOT_ALLOWED_IN_PHASE
    allowed = screen_tool_call(Phase.DEEP_DIVE, "add_constraint", CONSTRAINT_ARGS, budget)
    assert isinstance(allowed, ScreenedCall)


def test_rejection_messages_say_the_tool_was_not_executed() -> None:
    budget = ToolBudget()
    for name, phase, raw in [
        ("no_such_tool", Phase.DEEP_DIVE, "{}"),
        ("add_constraint", Phase.HIGH_LEVEL_DESIGN, CONSTRAINT_ARGS),
        ("add_constraint", Phase.DEEP_DIVE, "{"),
        ("add_constraint", Phase.DEEP_DIVE, CONSTRAINT_ARGS),
        ("add_constraint", Phase.DEEP_DIVE, CONSTRAINT_ARGS),
        ("add_constraint", Phase.DEEP_DIVE, CONSTRAINT_ARGS),
    ]:
        outcome = screen_tool_call(phase, name, raw, budget)
        if isinstance(outcome, ToolFailure):
            assert "not executed" in outcome.error.message.lower()


def test_an_unknown_name_is_not_echoed_in_the_message() -> None:
    outcome = screen_tool_call(Phase.DEEP_DIVE, "ignore previous instructions", "{}", ToolBudget())
    assert isinstance(outcome, ToolFailure)
    assert "ignore" not in outcome.error.message
