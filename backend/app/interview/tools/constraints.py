"""``add_constraint``: stage one predefined scenario constraint (M05 D9, D10; REA-63).

The tool reads only what the turn already holds, so it needs no database:

* ``catalog``: the session snapshot's constraints (``TurnProjection.constraints``);
  a version 2 snapshot has none;
* ``active_ids``: the constraints active in the session, read once when the turn
  attempt started (``TurnContext.active_constraint_ids``);
* ``staged``: what this turn attempt has staged so far.

Checks, after the executor's ``duplicate_tool_call`` (``screen_tool_call``), in
the D9 order:

1. not in the catalog -> ``unknown_constraint``;
2. already active in the session -> ``duplicate_constraint``;
3. a constraint already staged in this turn -> ``constraint_limit_reached``
   (at most one per turn).

On success it returns ``{status: "staged", constraint_id, title,
interviewer_note}`` and the staged effects with the id added. Nothing is
written: the turn's commit inserts the row with the assistant message, and a
failed or cancelled turn drops the staged effects (``app.interview.turn_commit``).

The function is pure and synchronous. The T07 executor runs it under its
300 ms ``asyncio.timeout`` (D12); a lookup in a short tuple never comes near it.
"""

from collections.abc import Collection, Sequence

from app.content.schemas import ScenarioConstraint
from app.interview.tools.contracts import (
    MAX_STAGED_CONSTRAINTS,
    StagedEffects,
    ToolErrorCode,
    ToolFailure,
    ToolResult,
    ToolSuccess,
)
from app.interview.tools.specs import AddConstraintArguments

STAGED = "staged"

# Fixed texts: a rejection says that nothing was staged, and never echoes the id.
MESSAGES = {
    ToolErrorCode.UNKNOWN_CONSTRAINT: (
        "Not executed: this scenario has no constraint with this id."
    ),
    ToolErrorCode.DUPLICATE_CONSTRAINT: (
        "Not executed: this constraint is already active in the interview."
    ),
    ToolErrorCode.CONSTRAINT_LIMIT_REACHED: (
        "Not executed: a constraint was already added in this turn; at most one per turn."
    ),
}


def stage_constraint(
    arguments: AddConstraintArguments,
    *,
    catalog: Sequence[ScenarioConstraint],
    active_ids: Collection[str],
    staged: StagedEffects,
) -> tuple[ToolResult, StagedEffects]:
    """The tool result and the staged effects after this call (unchanged on a rejection)."""
    constraint_id = arguments.constraint_id
    constraint = next((c for c in catalog if c.id == constraint_id), None)
    if constraint is None:
        return _rejected(ToolErrorCode.UNKNOWN_CONSTRAINT), staged
    if constraint_id in active_ids:
        return _rejected(ToolErrorCode.DUPLICATE_CONSTRAINT), staged
    if len(staged.constraint_ids) >= MAX_STAGED_CONSTRAINTS:
        return _rejected(ToolErrorCode.CONSTRAINT_LIMIT_REACHED), staged
    result = ToolSuccess(
        result={
            "status": STAGED,
            "constraint_id": constraint.id,
            "title": constraint.title,
            "interviewer_note": constraint.interviewer_note,
        }
    )
    return result, StagedEffects(constraint_ids=(*staged.constraint_ids, constraint.id))


def _rejected(code: ToolErrorCode) -> ToolFailure:
    return ToolFailure.of(code, MESSAGES[code])
