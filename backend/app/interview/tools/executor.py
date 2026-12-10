"""The tool executor of the bounded decision loop (M05 D1, D5, D6, D12; REA-80).

The turn graph's ``execute_tools`` node hands it the tool calls of one decision
step. Every requested call gets **exactly one** result text, in the order the
model asked, and nothing else does: a result is never invented, and a refused
call gets a result that says it did not run (D5). Providers also need one
result per tool-call id before the next call.

Per call, in order:

1. ``screen_tool_call`` (T01): take one call from the budget (none left ->
   ``tool_budget_exhausted``), ``authorize_tool`` (``unknown_tool``,
   ``tool_not_allowed_in_phase``), parse the arguments with the T01 model
   (``invalid_arguments``), refuse a repeat (``duplicate_tool_call``).
2. Run the tool inside ``asyncio.timeout`` (the spec's 200 / 500 / 300 ms, D12).
   Expiry -> ``tool_timeout``. Any other exception -> ``tool_failed`` with a
   fixed message; the exception type goes to the log, never its text (it could
   quote arguments). ``asyncio.CancelledError`` is not an ``Exception``: it
   propagates and the turn ends ``cancelled``.
3. Serialize with the T01 serializer (4096-byte cap).

The whole step counts one iteration (``ToolBudget.start_iteration``) before any
call is screened. The graph only calls this while the budget allows another
iteration; if it ever did not, every call would get ``tool_budget_exhausted``
and none would run.

**Timeouts cannot interrupt synchronous code.** ``asyncio.timeout`` cancels at
an ``await``. The V1 tools are pure functions that never await, so a runaway
computation would not be stopped; the T01 argument bounds and the M04 graph
limits keep each of them to milliseconds instead (D12). The timeout still
covers any tool that awaits, which is what the tests' slow fake tools do.

**Staged effects (D10).** ``add_constraint`` returns the staged effects after
its call; the executor carries them from call to call and returns the last.
A call that timed out or failed leaves them unchanged. Nothing is written here:
the turn's commit applies them.

**Outcomes.** ``ToolCallOutcome`` is the metadata of each call (status,
duration, result size and, for a success, the per-tool counts of
``app.interview.tools.result_meta``). The optional ``on_handled`` callback gets
each call right after it is handled, before the next one is screened, so the
graph can store its ``tool_executions`` row at once (T08, REA-85): a turn
cancelled later in the step keeps the rows of the calls already handled. The
callback must not raise; the executor writes nothing itself.

The tools are injected (``ToolFunction``), so a test can replace them with a
spy or a slow fake. ``DEFAULT_TOOLS`` are the three real ones.
"""

import asyncio
import time
from collections.abc import Awaitable, Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Final, Literal

import structlog

from app.content.schemas import ScenarioConstraint
from app.interview.domain.phases import Phase
from app.interview.tools.authorization import ScreenedCall, screen_tool_call
from app.interview.tools.budget import ToolBudget
from app.interview.tools.canvas_inspection import FrozenCanvas, inspect_canvas
from app.interview.tools.capacity import estimate_capacity
from app.interview.tools.constraints import stage_constraint
from app.interview.tools.contracts import (
    StagedEffects,
    ToolErrorCode,
    ToolFailure,
    ToolName,
    ToolResult,
)
from app.interview.tools.result_meta import result_counts
from app.interview.tools.serialization import serialize_tool_result
from app.interview.tools.specs import (
    AddConstraintArguments,
    EstimateCapacityArguments,
    InspectCanvasArguments,
    ToolArguments,
)

logger = structlog.stdlib.get_logger(__name__)

# D11: ``tool_executions.tool_name`` holds at most 64 characters.
MAX_TOOL_NAME_CHARS: Final = 64

# Fixed texts for what happened while a tool ran; never exception text.
TIMEOUT_MESSAGE: Final = "The tool did not finish in time; no result is available."
FAILED_MESSAGE: Final = "The tool failed; no result is available."


@dataclass(frozen=True)
class RequestedCall:
    """One call as the model asked for it: the provider's id, the name and the raw arguments."""

    id: str
    name: str
    arguments_raw: str


@dataclass(frozen=True)
class ToolInputs:
    """What the tools may read: the turn's frozen canvas and the constraint state at turn start."""

    canvas: FrozenCanvas | None
    constraint_catalog: Sequence[ScenarioConstraint]
    active_constraint_ids: Collection[str]


# A tool: the parsed arguments, the turn's inputs and the effects staged so far
# -> its result and the staged effects after it.
type ToolFunction = Callable[
    [ToolArguments, ToolInputs, StagedEffects], Awaitable[tuple[ToolResult, StagedEffects]]
]

type CallStatus = Literal["succeeded"] | ToolErrorCode


@dataclass(frozen=True)
class ToolCallOutcome:
    """The metadata of one requested call (``tool_executions``, T08)."""

    call_id: str
    tool_name: str  # at most ``MAX_TOOL_NAME_CHARS``
    status: CallStatus
    # Whether the tool function was called (screening passed).
    executed: bool
    # ``None`` when the tool did not run.
    duration_ms: float | None
    result_bytes: int
    truncated: bool
    # ``result_meta`` counts of a success (``result_counts``); empty otherwise.
    counts: Mapping[str, int] = field(default_factory=dict)


@dataclass(frozen=True)
class ExecutedCall:
    call: RequestedCall
    # The tool message text: the serialized result.
    text: str
    outcome: ToolCallOutcome


@dataclass(frozen=True)
class ExecutedStep:
    """The results of one decision step's calls, in the requested order."""

    calls: tuple[ExecutedCall, ...]
    staged: StagedEffects


async def _estimate_capacity(
    arguments: ToolArguments, inputs: ToolInputs, staged: StagedEffects
) -> tuple[ToolResult, StagedEffects]:
    if not isinstance(arguments, EstimateCapacityArguments):
        raise TypeError("the screened arguments do not match the tool")
    return estimate_capacity(arguments), staged


async def _inspect_canvas(
    arguments: ToolArguments, inputs: ToolInputs, staged: StagedEffects
) -> tuple[ToolResult, StagedEffects]:
    if not isinstance(arguments, InspectCanvasArguments):
        raise TypeError("the screened arguments do not match the tool")
    return inspect_canvas(arguments, inputs.canvas), staged


async def _add_constraint(
    arguments: ToolArguments, inputs: ToolInputs, staged: StagedEffects
) -> tuple[ToolResult, StagedEffects]:
    if not isinstance(arguments, AddConstraintArguments):
        raise TypeError("the screened arguments do not match the tool")
    return stage_constraint(
        arguments,
        catalog=inputs.constraint_catalog,
        active_ids=inputs.active_constraint_ids,
        staged=staged,
    )


DEFAULT_TOOLS: Final[Mapping[ToolName, ToolFunction]] = MappingProxyType(
    {
        ToolName.ESTIMATE_CAPACITY: _estimate_capacity,
        ToolName.INSPECT_CANVAS: _inspect_canvas,
        ToolName.ADD_CONSTRAINT: _add_constraint,
    }
)


async def execute_tool_calls(
    calls: Sequence[RequestedCall],
    *,
    phase: Phase,
    budget: ToolBudget,
    inputs: ToolInputs,
    staged: StagedEffects,
    tools: Mapping[ToolName, ToolFunction] = DEFAULT_TOOLS,
    on_handled: Callable[[ExecutedCall], Awaitable[None]] | None = None,
) -> ExecutedStep:
    """One result per call in ``calls``, in order; see the module docstring."""
    exhausted = not budget.start_iteration()
    executed: list[ExecutedCall] = []
    for call in calls:
        if exhausted:
            # Unreachable from the graph; nothing runs past the iteration limit.
            handled = _unexecuted(
                call,
                ToolFailure.of(
                    ToolErrorCode.TOOL_BUDGET_EXHAUSTED,
                    "Not executed: the tool call budget of this turn is used up.",
                ),
            )
        else:
            screened = screen_tool_call(phase, call.name, call.arguments_raw, budget)
            if isinstance(screened, ToolFailure):
                handled = _unexecuted(call, screened)
            else:
                handled, staged = await _run(call, screened, inputs, staged, tools)
        executed.append(handled)
        if on_handled is not None:
            await on_handled(handled)
    return ExecutedStep(calls=tuple(executed), staged=staged)


async def _run(
    call: RequestedCall,
    screened: ScreenedCall,
    inputs: ToolInputs,
    staged: StagedEffects,
    tools: Mapping[ToolName, ToolFunction],
) -> tuple[ExecutedCall, StagedEffects]:
    spec = screened.spec
    started = time.perf_counter()
    result: ToolResult
    try:
        async with asyncio.timeout(spec.timeout_ms / 1000):
            result, after = await tools[spec.name](screened.arguments, inputs, staged)
        staged = after
    except TimeoutError:
        result = ToolFailure.of(ToolErrorCode.TOOL_TIMEOUT, TIMEOUT_MESSAGE)
    except Exception as exc:
        # The type only: exception text can quote the arguments.
        logger.error("tool_failed", tool_name=spec.name.value, error_type=type(exc).__name__)
        result = ToolFailure.of(ToolErrorCode.TOOL_FAILED, FAILED_MESSAGE)
    duration_ms = round((time.perf_counter() - started) * 1000, 3)
    serialized = serialize_tool_result(result)
    status: CallStatus = "succeeded"
    if isinstance(result, ToolFailure):
        status = result.error.code
    elif not serialized.ok:
        # The serializer refused the result (too large, or not JSON).
        status = ToolErrorCode.TOOL_FAILED
    outcome = ToolCallOutcome(
        call_id=call.id,
        tool_name=spec.name.value,
        status=status,
        executed=True,
        duration_ms=duration_ms,
        result_bytes=serialized.byte_count,
        truncated=serialized.truncated,
        counts=result_counts(spec.name, serialized.text) if status == "succeeded" else {},
    )
    return ExecutedCall(call=call, text=serialized.text, outcome=outcome), staged


def _unexecuted(call: RequestedCall, failure: ToolFailure) -> ExecutedCall:
    serialized = serialize_tool_result(failure)
    outcome = ToolCallOutcome(
        call_id=call.id,
        tool_name=call.name[:MAX_TOOL_NAME_CHARS],
        status=failure.error.code,
        executed=False,
        duration_ms=None,
        result_bytes=serialized.byte_count,
        truncated=False,
    )
    return ExecutedCall(call=call, text=serialized.text, outcome=outcome)


def unexecuted_outcomes(
    calls: Sequence[RequestedCall], code: ToolErrorCode
) -> tuple[ToolCallOutcome, ...]:
    """Outcomes for calls that get no result message at all: stray calls of a
    step that offered no tools (a tool-less phase or the finalization, D3/D13).
    No later call follows such a step, so no result is owed; they are recorded."""
    return tuple(
        ToolCallOutcome(
            call_id=call.id,
            tool_name=call.name[:MAX_TOOL_NAME_CHARS],
            status=code,
            executed=False,
            duration_ms=None,
            result_bytes=0,
            truncated=False,
        )
        for call in calls
    )
