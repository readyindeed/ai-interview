"""Shared tool contracts: error codes, result shapes, staged effects (M05 D5, D6, D9, D10)."""

import pytest
from pydantic import ValidationError

from app.interview.tools.contracts import (
    MAX_STAGED_CONSTRAINTS,
    StagedEffects,
    ToolCallError,
    ToolErrorCode,
    ToolFailure,
    ToolName,
    ToolSuccess,
)

# D6, exactly as listed.
D6_CODES = {
    "unknown_tool",
    "tool_not_allowed_in_phase",
    "invalid_arguments",
    "tool_timeout",
    "tool_failed",
    "tool_budget_exhausted",
    "duplicate_tool_call",
    "unknown_constraint",
    "duplicate_constraint",
    "constraint_limit_reached",
}


def test_tool_error_code_is_exactly_the_d6_list() -> None:
    assert {code.value for code in ToolErrorCode} == D6_CODES
    assert len(list(ToolErrorCode)) == len(D6_CODES)


def test_there_are_exactly_three_v1_tools() -> None:
    assert {name.value for name in ToolName} == {
        "estimate_capacity",
        "inspect_canvas",
        "add_constraint",
    }


def test_success_and_failure_shapes() -> None:
    success = ToolSuccess(result={"value": 1})
    assert success.ok is True
    assert success.contains_candidate_content is False

    failure = ToolFailure.of(ToolErrorCode.UNKNOWN_TOOL, "not executed")
    assert failure.ok is False
    assert failure.error.code is ToolErrorCode.UNKNOWN_TOOL
    assert failure.error.message == "not executed"


def test_a_failure_message_is_bounded() -> None:
    with pytest.raises(ValidationError):
        ToolFailure.of(ToolErrorCode.TOOL_FAILED, "x" * 501)


def test_a_tool_call_error_becomes_a_failure_result() -> None:
    error = ToolCallError(ToolErrorCode.INVALID_ARGUMENTS, "bad")
    assert error.to_result() == ToolFailure.of(ToolErrorCode.INVALID_ARGUMENTS, "bad")


def test_staged_effects_start_empty_and_hold_at_most_one_constraint() -> None:
    assert MAX_STAGED_CONSTRAINTS == 1
    assert StagedEffects().constraint_ids == ()
    assert StagedEffects(constraint_ids=("cache-outage",)).constraint_ids == ("cache-outage",)
    with pytest.raises(ValidationError):
        StagedEffects(constraint_ids=("a", "b"))


@pytest.mark.parametrize("constraint_id", ["", "Upper", "has space", "x" * 65, "ü"])
def test_staged_effects_refuse_an_invalid_constraint_id(constraint_id: str) -> None:
    with pytest.raises(ValidationError):
        StagedEffects(constraint_ids=(constraint_id,))
