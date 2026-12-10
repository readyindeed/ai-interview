"""Shared tool contracts: names, error codes, results and staged effects (M05 D3, D5, D6, D9, D10).

A tool call ends in exactly one ``ToolResult``: ``ToolSuccess`` (``{ok: true,
result}``) or ``ToolFailure`` (``{ok: false, error: {code, message}}``). A
rejected call gets a ``ToolFailure`` that says the tool was not executed; a
result is never invented. Tool-level errors go back to the model as results and
never fail the turn by themselves (D6).
"""

from enum import StrEnum
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, JsonValue, StringConstraints


class ToolName(StrEnum):
    """The three V1 tools (D3). There is no fourth tool and no ``submit_decision``."""

    ESTIMATE_CAPACITY = "estimate_capacity"
    INSPECT_CANVAS = "inspect_canvas"
    ADD_CONSTRAINT = "add_constraint"


class ToolErrorCode(StrEnum):
    """D6, exactly. Also the ``tool_executions.status`` values besides ``succeeded`` (D11)."""

    UNKNOWN_TOOL = "unknown_tool"
    TOOL_NOT_ALLOWED_IN_PHASE = "tool_not_allowed_in_phase"
    INVALID_ARGUMENTS = "invalid_arguments"  # also unparseable JSON
    TOOL_TIMEOUT = "tool_timeout"
    TOOL_FAILED = "tool_failed"
    TOOL_BUDGET_EXHAUSTED = "tool_budget_exhausted"
    DUPLICATE_TOOL_CALL = "duplicate_tool_call"
    UNKNOWN_CONSTRAINT = "unknown_constraint"
    DUPLICATE_CONSTRAINT = "duplicate_constraint"
    CONSTRAINT_LIMIT_REACHED = "constraint_limit_reached"


# D9. ``[a-z0-9]``, never ``\w`` or ``\d``: those match non-ASCII characters too.
# A plain alias, so a schema inlines it instead of adding a ``$ref``.
ConstraintId = Annotated[str, StringConstraints(pattern=r"^[a-z0-9_-]{1,64}$")]

MAX_ERROR_MESSAGE_CHARS = 500
# D9: at most one constraint per turn.
MAX_STAGED_CONSTRAINTS = 1


class _Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ToolError(_Contract):
    code: ToolErrorCode
    # Fixed backend text, or field names from validation; never a tool's raw input.
    message: Annotated[str, Field(max_length=MAX_ERROR_MESSAGE_CHARS)]


class ToolSuccess(_Contract):
    ok: Literal[True] = True
    result: dict[str, JsonValue]
    # Set by a tool whose result holds candidate-authored text (canvas labels).
    # The serializer then adds ``data_trust: "untrusted_candidate_content"`` (D5).
    contains_candidate_content: bool = False
    # Set by a tool that left part of its result out to fit the byte cap itself
    # (``inspect_canvas``, REA-56). The serializer then adds ``truncated: true``.
    truncated: bool = False


class ToolFailure(_Contract):
    ok: Literal[False] = False
    error: ToolError

    @classmethod
    def of(cls, code: ToolErrorCode, message: str) -> Self:
        return cls(error=ToolError(code=code, message=message))


type ToolResult = ToolSuccess | ToolFailure


class ToolCallError(Exception):
    """A call refused before or during execution; ``to_result`` is what the model sees."""

    def __init__(self, code: ToolErrorCode, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message

    def to_result(self) -> ToolFailure:
        return ToolFailure.of(self.code, self.message)


class StagedEffects(_Contract):
    """What a turn attempt has staged; committed only with a successful turn (D10).

    Kept in the turn graph state and handed to the M02 atomic commit (T05, T07).
    """

    constraint_ids: Annotated[
        tuple[ConstraintId, ...], Field(max_length=MAX_STAGED_CONSTRAINTS)
    ] = ()
