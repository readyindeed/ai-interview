"""The D3 phase matrix and the checks before a tool runs (M05 D1, D3, D5, D6).

| Tool | Allowed phases |
|---|---|
| ``estimate_capacity`` | ``capacity_estimation``, ``deep_dive`` |
| ``inspect_canvas`` | ``high_level_design``, ``deep_dive`` |
| ``add_constraint`` | ``deep_dive`` |

Every other phase, ``completed`` included, has no tools. A decision call gets
only ``tools_for_phase(phase)``; every requested call is checked again anyway.

``screen_tool_call`` is the pre-execution part of the T07 executor, in the
approved order (decided 2026-12-09, REA-32):

1. take one call from the budget; none left -> ``tool_budget_exhausted``;
2. ``authorize_tool`` -> ``unknown_tool`` or ``tool_not_allowed_in_phase``;
3. ``parse_arguments`` -> ``invalid_arguments``;
4. the duplicate key seen before in this attempt -> ``duplicate_tool_call``.

Step 1 comes first, so a rejected or duplicate call has consumed budget. It is
meant for calls in a tool-bearing decision step. A call in a step that offered
no tools (a tool-less phase, or the D13 finalization) is never screened: T07
records it as ``tool_not_allowed_in_phase`` or ``tool_budget_exhausted``.
"""

from dataclasses import dataclass

from app.interview.domain.phases import Phase
from app.interview.tools.budget import ToolBudget
from app.interview.tools.contracts import ToolCallError, ToolErrorCode, ToolFailure, ToolName
from app.interview.tools.specs import (
    TOOL_SPECS,
    ToolArguments,
    ToolSpec,
    duplicate_key,
    parse_arguments,
)

# Fixed texts: a rejection says honestly that nothing ran (D5). An unknown name
# is not echoed back.
MESSAGES = {
    ToolErrorCode.UNKNOWN_TOOL: "Not executed: there is no tool with this name.",
    ToolErrorCode.TOOL_NOT_ALLOWED_IN_PHASE: (
        "Not executed: this tool is not allowed in this phase."
    ),
    ToolErrorCode.TOOL_BUDGET_EXHAUSTED: (
        "Not executed: the tool call budget of this turn is used up."
    ),
    ToolErrorCode.DUPLICATE_TOOL_CALL: (
        "Not executed: the same call with the same arguments was already made in this turn."
    ),
}


def authorize_tool(phase: Phase, name: str) -> ToolSpec:
    """``name``'s spec if ``phase`` allows it; raises ``ToolCallError`` otherwise."""
    try:
        tool = ToolName(name)
    except ValueError:
        raise ToolCallError(
            ToolErrorCode.UNKNOWN_TOOL, MESSAGES[ToolErrorCode.UNKNOWN_TOOL]
        ) from None
    spec = TOOL_SPECS[tool]
    if phase not in spec.allowed_phases:
        code = ToolErrorCode.TOOL_NOT_ALLOWED_IN_PHASE
        raise ToolCallError(code, MESSAGES[code])
    return spec


def tools_for_phase(phase: Phase) -> tuple[ToolSpec, ...]:
    """The tools a decision call in ``phase`` is offered, in a stable order; may be empty."""
    return tuple(spec for spec in TOOL_SPECS.values() if phase in spec.allowed_phases)


@dataclass(frozen=True)
class ScreenedCall:
    """A call that passed every check and may run."""

    spec: ToolSpec
    arguments: ToolArguments


def screen_tool_call(
    phase: Phase, name: str, arguments_raw: str, budget: ToolBudget
) -> ScreenedCall | ToolFailure:
    """Check one requested call before it runs; the order is in the module docstring."""
    if not budget.take_call():
        code = ToolErrorCode.TOOL_BUDGET_EXHAUSTED
        return ToolFailure.of(code, MESSAGES[code])
    try:
        spec = authorize_tool(phase, name)
        arguments = parse_arguments(spec, arguments_raw)
    except ToolCallError as error:
        return error.to_result()
    if budget.is_repeat(duplicate_key(spec.name, arguments)):
        code = ToolErrorCode.DUPLICATE_TOOL_CALL
        return ToolFailure.of(code, MESSAGES[code])
    return ScreenedCall(spec=spec, arguments=arguments)
