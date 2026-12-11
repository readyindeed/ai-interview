"""The per-turn graph of the decision-first interviewer (M02 D8; M05 D2).

::

    assemble_context -> decide -> guard -> respond -> commit -> END
                         |   ^        \\-> fail (raises)
                         v   |
                     execute_tools -> finalize -> guard

The tool loop (M05, REA-80) sits between ``decide`` and ``guard``:

* ``decide`` makes one decision step (``LlmGateway.invoke_decision_step``):
  the phase's tools (D3, ``tool_definitions``) and the ``InterviewDecision``
  schema in the same call. The answer is either tool calls or a decision. A
  tool-less phase offers no tools, so its turn is the M02 turn; a stray call
  there is recorded as ``tool_not_allowed_in_phase`` and never run.
* ``execute_tools`` runs the calls (``app.interview.tools.executor``): one
  result per call, in order, rejected ones included. The assistant message
  with the calls and one ``tool`` message per call are appended to the
  step's messages. ``add_constraint`` updates ``staged``.
* Then, while ``ToolBudget.tools_available`` (fewer than 3 iterations and 5
  calls used, D1), back to ``decide``; otherwise ``finalize``.
* ``finalize`` (D13) makes exactly one step with no tools and the trusted
  ``FINALIZE_NOTE`` as a last system message. Tool calls in its answer are
  ignored and recorded as ``tool_budget_exhausted``; content that does not
  parse is ``decision_invalid`` (no repair call). Then ``guard`` as usual.

**Tool call records (M05 D11; REA-85).** Every requested call, rejected and
ignored ones included, goes to ``TurnDeps.journal`` right after it is handled:
one ``tool_executions`` row in its own transaction, plus a ``tool_execution``
debug trace while tracing is on (``app.interview.tool_journal``). ``iteration``
is the number of the decision step that asked for the call (``pending_call_id``
is that step's ``llm_calls`` row): 1-3 for tool steps, and for calls a step
without tools ignored, the next number (a tool-less phase: 1; the
finalization: up to 4). A failing record never changes the loop or the turn.

So a turn attempt makes at most 4 decision steps and 1 response call. The
counters live in the graph state (``budget``); ``RECURSION_LIMIT`` (25) is a
backstop only: hitting it is a bug and fails the turn with
``agent_loop_aborted``. ``decision_started`` is sent once per turn, on the
first step; there is no per-iteration event (D2).

**Context (D15).** The first step of a phase with tools fits its pack with
``TOOL_OBSERVATION_RESERVE_TOKENS`` held back; later steps send the same pack
plus the tool messages, checked whole against the budget
(``packing.check_decision_step``).

* ``assemble_context``: the ``ContextAssembler`` port. Since M03 (REA-31) it
  also makes the summary of a phase that just completed, before the decision
  (``app.interview.workflow.packing``, D5).
* ``decide``: the decision pack fitted to its budget (M03 D4, D8, D10), then one
  decision step, task ``decision`` (profile Fast), parsed into
  ``InterviewDecision`` when it is not tool calls. The model **proposes**. The
  coverage evidence the guard accepts is the candidate messages of that pack
  as sent (A5).
* ``guard``: the deterministic guards (``app.interview.domain.guards``) turn the
  proposal into an ``ApprovedAction``. The backend **decides**.
* ``respond``: the response pack with the approved action, fitted to its
  budget, then one streamed call, task ``response`` (profile Balanced), with no
  ``tools`` argument: it can only say what was approved.
* ``commit``: hands the reply, the decision record (proposal, approved
  action, guard adjustments) and the staged effects to ``TurnDeps.commit``,
  which writes them and every state effect in one transaction
  (``app.interview.turn_commit``, REA-23). A failure here takes the same path as
  in any other node.
* ``fail``: where a failed decision or guard leaves the graph, before any
  response call. It re-raises the error; the runner reports it.

**Staged effects (M05 D10; REA-63).** ``TurnState.staged`` holds what the turn
attempt staged: the constraint ``add_constraint`` added (``execute_tools``
sets it). ``respond`` passes it to the response pack, so the reply introduces the
constraint; ``commit`` passes it to the commit. ``guard`` drops what was
staged when the guard changes the action the model proposed (REA-80, decided
2026-12-10), when the approved action is ``advance_phase`` or when the intent
is untrusted (REA-143, decided 2026-12-11): it was staged for the Deep Dive turn
the model proposed (``staged_constraint_drop_reason``). A run that fails or is
cancelled simply ends, and its state, staged effects included, goes with it.

**No checkpointer, temporary execution.** The graph is compiled once, without a
checkpointer, and every turn attempt is a fresh run. PostgreSQL holds the
domain state; nothing about a run survives it.

**Events.** Nodes send ``TurnEvent``s through LangGraph's stream writer
(``get_stream_writer``); the runner streams the graph with
``stream_mode="custom"``, which yields exactly what the nodes wrote. Terminal
events (``turn_completed``, ``error``) and the post-commit events
(``phase_changed``, ``session_state``) belong to the runner: it sends them only
after the graph, and so the commit transaction, has returned (D11).

**Telemetry (M03 D13).** Each call sends its ``context_meta``, which every
attempt row stores. Each node logs ``turn_node_finished`` with its duration, so
the latency a lazy summary adds to the first turn of a phase shows in the
``assemble_context`` node, not hidden in the decision's.

**Dependencies** come in as LangGraph's run context (``TurnDeps``): the gateway,
the assembler, the event sequencer, the commit function. Nodes have no other way
to reach the database or a provider, so tests can replace each edge.
"""

import asyncio
import functools
import time
import uuid
from collections.abc import AsyncGenerator, Awaitable, Callable, Mapping, Sequence
from contextlib import aclosing
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Any, Literal, Protocol, TypedDict

import structlog
from langgraph.config import get_stream_writer
from langgraph.errors import GraphRecursionError
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.runtime import Runtime

from app.context.limits import TASK_MAX_OUTPUT_TOKENS, TOOL_OBSERVATION_RESERVE_TOKENS
from app.interview.context_policy import NOTHING_STAGED
from app.interview.domain.decision import InterviewDecision, TurnDecisionRecord
from app.interview.domain.guards import GuardResult, guard, staged_constraint_drop_reason
from app.interview.domain.phases import Phase
from app.interview.events import EventSequencer, TurnEvent, UsageUpdated
from app.interview.tool_journal import ToolJournal
from app.interview.tools import executor
from app.interview.tools.budget import ToolBudget
from app.interview.tools.contracts import StagedEffects, ToolErrorCode, ToolName
from app.interview.tools.executor import (
    ExecutedCall,
    RequestedCall,
    ToolCallOutcome,
    ToolFunction,
    ToolInputs,
    unexecuted_outcomes,
)
from app.interview.turn_commit import CommittedTurn
from app.interview.workflow.context import ContextAssembler, TurnContext
from app.interview.workflow.packing import (
    PreparedCall,
    check_decision_step,
    log_ids,
    prepare_decision,
    prepare_response,
)
from app.interview.workflow.prompts import FINALIZE_NOTE, tool_definitions
from app.llm.contracts import (
    ChatMessage,
    Correlation,
    DecisionStep,
    NormalizedToolCall,
    ToolDefinition,
)
from app.llm.contracts import TextDelta as LlmTextDelta
from app.llm.errors import LlmError
from app.llm.gateway import LlmGateway
from app.observability.debug_traces import DebugTraceWriter

logger = structlog.stdlib.get_logger(__name__)

# M03 A7: the output limit each call sends is the output reserve of its context
# budget; both read ``app.context.limits``. 1024 for both calls (M02 D11).
DECISION_MAX_OUTPUT_TOKENS = TASK_MAX_OUTPUT_TOKENS["decision"]
RESPONSE_MAX_OUTPUT_TOKENS = TASK_MAX_OUTPUT_TOKENS["response"]
# The M02 name, still read by the eval harness and tests: the decision's limit.
MAX_OUTPUT_TOKENS = DECISION_MAX_OUTPUT_TOKENS
# M05 D2: LangGraph's step limit per run, set explicitly. The loop's own
# counters stop it far earlier (about 12 steps at most); reaching this is a bug.
RECURSION_LIMIT = 25


@dataclass
class TurnOutcome:
    """Filled by ``commit``; the runner announces it after the graph ends.

    ``decided`` is set by ``guard``: the model's proposal, the approved action
    and the adjustments, in memory only. ``commit`` stores that same record, so
    a failed turn still stores nothing (D6); the eval runner reads ``decided``
    to score the decision apart from the response (REA-45 review).
    """

    committed: CommittedTurn | None = None
    decided: TurnDecisionRecord | None = None
    # M05 (REA-80): every tool call the model asked for in this attempt, with
    # its status, in order; also when the turn failed. T08 stores them.
    tool_calls: list[ToolCallOutcome] = field(default_factory=list)


@dataclass(frozen=True)
class TurnDeps:
    gateway: LlmGateway
    assembler: ContextAssembler
    events: EventSequencer
    # The ``usage_updated`` events of the calls recorded so far (and forgets them).
    usage_events: Callable[[], list[UsageUpdated]]
    # Commits the reply, the decision record and the staged effects with every
    # state effect, in one transaction (``turn_commit.commit_turn``).
    commit: Callable[[str, TurnDecisionRecord, StagedEffects], Awaitable[CommittedTurn]]
    correlation: Correlation
    now: datetime
    outcome: TurnOutcome
    # The turn attempt, for the context log lines (D13).
    attempt: int = 1
    # M03 D11: this attempt's debug trace writer, or ``None`` when tracing was
    # off at its start. Nodes never read the toggle themselves.
    trace: DebugTraceWriter | None = None
    # M05: the tool functions; ``None`` means the real ones
    # (``executor.DEFAULT_TOOLS``). Tests pass spies or slow fakes.
    tools: Mapping[ToolName, ToolFunction] | None = None
    # M05 (REA-85): records every tool call of this attempt; ``None`` records
    # nothing (graph unit tests).
    journal: ToolJournal | None = None


class TurnState(TypedDict, total=False):
    context: TurnContext
    decision: InterviewDecision
    guarded: GuardResult
    # Set by ``decide`` or ``guard``; ``fail`` raises it.
    failure: LlmError
    reply: str
    # M05 D10: what this attempt staged; absent means nothing.
    staged: StagedEffects
    # M05 D1: this attempt's counters, created by the first ``decide``. A retry
    # is a new run, so it starts with a new budget.
    budget: ToolBudget
    # The first step's fitted pack; later steps send it again, unchanged.
    prepared: PreparedCall
    # What the loop added after the pack: the calls and their results.
    tool_messages: list[ChatMessage]
    # The tool calls of the last step, until ``execute_tools`` answers them.
    pending: tuple[NormalizedToolCall, ...]
    # The ``llm_calls`` row of the step that asked for ``pending`` (REA-85).
    pending_call_id: uuid.UUID


async def _assemble_context(state: TurnState, runtime: Runtime[TurnDeps]) -> TurnState:
    deps = runtime.context
    turn_id = deps.correlation.turn_id
    if turn_id is None:
        raise ValueError("a turn graph run needs the turn id in its correlation")
    return {"context": await deps.assembler.assemble(turn_id=turn_id, now=deps.now)}


async def _decide(state: TurnState, runtime: Runtime[TurnDeps]) -> TurnState:
    """One decision step with the phase's tools (none in a tool-less phase)."""
    deps = runtime.context
    context = state["context"]
    first = "prepared" not in state
    if first:
        get_stream_writer()(deps.events.decision_started())
    tools = tool_definitions(context.phase)
    try:
        if first:
            prepared = await prepare_decision(
                deps.gateway,
                context,
                log_context=log_ids(deps.correlation, deps.attempt),
                trace=deps.trace,
                reserved_tokens=TOOL_OBSERVATION_RESERVE_TOKENS if tools else 0,
            )
        else:
            prepared = state["prepared"]
        step = await _decision_step(deps, state, prepared, tools=tools)
    except LlmError as error:
        return {"failure": error}
    update: TurnState = {
        "prepared": prepared,
        "pending": step.tool_calls,
        "pending_call_id": step.llm_call_id,
    }
    budget = update["budget"] = ToolBudget() if first else state["budget"]
    if step.decision is None:
        return update
    if step.ignored_tool_calls:
        # D3: a tool-less phase offered none; the calls are never run.
        await _record(
            deps,
            context.phase,
            step,
            ToolErrorCode.TOOL_NOT_ALLOWED_IN_PHASE,
            iteration=budget.iterations_used + 1,
        )
    return {**update, **_decided(context, prepared, step.decision)}


async def _execute_tools(state: TurnState, runtime: Runtime[TurnDeps]) -> TurnState:
    """Answer every call of the last step (``app.interview.tools.executor``)."""
    deps = runtime.context
    context = state["context"]
    calls = state["pending"]
    budget = state["budget"]
    llm_call_id = state["pending_call_id"]

    async def on_handled(handled: ExecutedCall) -> None:
        if deps.journal is not None:
            await deps.journal.handled(
                handled.call,
                handled.outcome,
                handled.text,
                llm_call_id=llm_call_id,
                # The executor counted this step before screening its first call.
                iteration=budget.iterations_used,
                phase=context.phase,
            )

    executed = await executor.execute_tool_calls(
        [RequestedCall(id=c.id, name=c.name, arguments_raw=c.arguments_raw) for c in calls],
        phase=context.phase,
        budget=budget,
        inputs=ToolInputs(
            canvas=context.canvas,
            constraint_catalog=context.scenario.constraints,
            active_constraint_ids=context.active_constraint_ids,
        ),
        staged=state.get("staged", NOTHING_STAGED),
        tools=deps.tools if deps.tools is not None else executor.DEFAULT_TOOLS,
        on_handled=on_handled,
    )
    outcomes = [executed_call.outcome for executed_call in executed.calls]
    deps.outcome.tool_calls.extend(outcomes)
    # Ids, names and codes only: arguments and results can quote the conversation.
    logger.info(
        "tool_step_executed",
        **log_ids(deps.correlation, deps.attempt),
        iteration=budget.iterations_used,
        calls_used=budget.calls_used,
        statuses=[str(outcome.status) for outcome in outcomes],
    )
    added = [
        ChatMessage(role="assistant", content="", tool_calls=list(calls)),
        *(ChatMessage(role="tool", content=c.text, tool_call_id=c.call.id) for c in executed.calls),
    ]
    return {
        "tool_messages": [*state.get("tool_messages", []), *added],
        "staged": executed.staged,
        "pending": (),
    }


async def _finalize(state: TurnState, runtime: Runtime[TurnDeps]) -> TurnState:
    """D13: one step without tools and with the finalization note."""
    deps = runtime.context
    context = state["context"]
    prepared = state["prepared"]
    note = ChatMessage(role="system", content=FINALIZE_NOTE)
    try:
        step = await _decision_step(deps, state, prepared, tools=(), extra=[note])
    except LlmError as error:
        return {"failure": error}
    if step.decision is None:  # pragma: no cover - a step without tools always decides
        return {"failure": LlmError("the finalization made no decision", code="internal_error")}
    if step.ignored_tool_calls:
        await _record(
            deps,
            context.phase,
            step,
            ToolErrorCode.TOOL_BUDGET_EXHAUSTED,
            iteration=state["budget"].iterations_used + 1,
        )
    return _decided(context, prepared, step.decision)


async def _decision_step(
    deps: TurnDeps,
    state: TurnState,
    prepared: PreparedCall,
    *,
    tools: Sequence[ToolDefinition],
    extra: Sequence[ChatMessage] = (),
) -> DecisionStep[InterviewDecision]:
    """Send the pack, the loop's messages and ``extra`` as one decision step."""
    added = [*state.get("tool_messages", []), *extra]
    messages = [*prepared.messages, *added]
    context_meta = prepared.context_meta
    if added:
        context_meta = await check_decision_step(
            deps.gateway,
            prepared,
            messages,
            log_context=log_ids(deps.correlation, deps.attempt),
        )
    request = deps.gateway.build_request(
        task="decision",
        messages=messages,
        prompt_ref=prepared.prompt_ref,
        correlation=deps.correlation,
        max_output_tokens=DECISION_MAX_OUTPUT_TOKENS,
        context_meta=context_meta,
    )
    # M01 D16 stays the gateway's last safety net (A3).
    await deps.gateway.check_context_fit(request)
    # D4: ``parallel_tool_calls=false``; the gateway sends it only where verified.
    return await deps.gateway.invoke_decision_step(
        request, InterviewDecision, tools=tools, parallel_tool_calls=False
    )


def _decided(
    context: TurnContext, prepared: PreparedCall, decision: InterviewDecision
) -> TurnState:
    # A5: the guard accepts as evidence only what the decision saw: the pack.
    seen = replace(context, evidence_message_ids=prepared.evidence_message_ids)
    return {"decision": decision, "context": seen}


async def _record(
    deps: TurnDeps,
    phase: Phase,
    step: DecisionStep[InterviewDecision],
    code: ToolErrorCode,
    *,
    iteration: int,
) -> None:
    """Calls of a step that offered no tools: never run, never answered, recorded."""
    calls = step.ignored_tool_calls
    requested = [RequestedCall(id=c.id, name=c.name, arguments_raw=c.arguments_raw) for c in calls]
    outcomes = unexecuted_outcomes(requested, code)
    deps.outcome.tool_calls.extend(outcomes)
    logger.info(
        "tool_calls_ignored",
        **log_ids(deps.correlation, deps.attempt),
        count=len(calls),
        status=str(code),
    )
    if deps.journal is None:
        return
    for call, outcome in zip(requested, outcomes, strict=True):
        # No result message goes back for these calls: the trace's result is ``None``.
        await deps.journal.handled(
            call, outcome, None, llm_call_id=step.llm_call_id, iteration=iteration, phase=phase
        )


def _after_decide(state: TurnState) -> Literal["execute_tools", "guard"]:
    if "failure" not in state and state.get("pending"):
        return "execute_tools"
    return "guard"


def _after_tools(state: TurnState) -> Literal["decide", "finalize"]:
    return "decide" if state["budget"].tools_available else "finalize"


async def _guard(state: TurnState, runtime: Runtime[TurnDeps]) -> TurnState:
    if "failure" in state:
        return {}
    context = state["context"]
    try:
        guarded = guard(state["decision"], context.guard_state(), context.scenario)
    except ValueError:
        # Only a completed session, which takes no turns, gets here.
        logger.error("turn_guard_refused", turn_id=str(context.turn_id))
        return {"failure": LlmError("the guard refused the turn", code="internal_error")}
    runtime.context.outcome.decided = TurnDecisionRecord(
        decision=state["decision"],
        approved=guarded.approved,
        adjustments=list(guarded.adjustments),
    )
    staged = state.get("staged", NOTHING_STAGED)
    reason = staged_constraint_drop_reason(state["decision"], guarded.approved)
    if staged.constraint_ids and reason is not None:
        # REA-80, REA-143: the constraint was staged for the turn the model
        # proposed. The guard replaced the action, or the turn leaves the phase
        # or answers an untrusted message, so the reply must not introduce it
        # and the commit must not activate it.
        logger.info(
            "staged_constraint_dropped",
            **log_ids(runtime.context.correlation, runtime.context.attempt),
            constraint_ids=list(staged.constraint_ids),
            approved_action=guarded.approved.action,
            reason=reason,
        )
        return {"guarded": guarded, "staged": NOTHING_STAGED}
    return {"guarded": guarded}


def _route(state: TurnState) -> Literal["respond", "fail"]:
    return "fail" if "failure" in state else "respond"


async def _fail(state: TurnState, runtime: Runtime[TurnDeps]) -> TurnState:
    raise state["failure"]


async def _respond(state: TurnState, runtime: Runtime[TurnDeps]) -> TurnState:
    deps = runtime.context
    write = get_stream_writer()
    prepared = await prepare_response(
        deps.gateway,
        state["context"],
        state["guarded"].approved,
        log_context=log_ids(deps.correlation, deps.attempt),
        trace=deps.trace,
        staged=state.get("staged", NOTHING_STAGED),
    )
    request = deps.gateway.build_request(
        task="response",
        messages=prepared.messages,
        prompt_ref=prepared.prompt_ref,
        correlation=deps.correlation,
        max_output_tokens=RESPONSE_MAX_OUTPUT_TOKENS,
        context_meta=prepared.context_meta,
    )
    await deps.gateway.check_context_fit(request)
    write(deps.events.response_started())
    parts: list[str] = []
    async with aclosing(deps.gateway.stream(request)) as stream:
        async for event in stream:
            if isinstance(event, LlmTextDelta):
                parts.append(event.text)
                write(deps.events.message_delta(event.text))
    # P11: the usage of every call of the turn, after the response stream.
    for usage_event in deps.usage_events():
        write(usage_event)
    reply = "".join(parts)
    if not reply.strip():
        # Nothing to commit; the user can retry. Not a provider failure.
        logger.warning("turn_empty_reply", turn_id=str(deps.correlation.turn_id))
        raise LlmError("the response was empty", code="internal_error")
    return {"reply": reply}


async def _commit(state: TurnState, runtime: Runtime[TurnDeps]) -> TurnState:
    deps = runtime.context
    record = deps.outcome.decided
    if record is None:
        raise RuntimeError("commit reached without a guarded decision")
    staged = state.get("staged", NOTHING_STAGED)
    deps.outcome.committed = await deps.commit(state["reply"], record, staged)
    return {}


class Node(Protocol):
    """A node as LangGraph calls it: ``runtime`` by name, so not a plain ``Callable``."""

    async def __call__(self, state: TurnState, runtime: Runtime[TurnDeps]) -> TurnState: ...


def _timed(name: str, node: Node) -> Node:
    """``node``, logging ``turn_node_finished`` with its duration when it ends.

    ``outcome`` is ``ok``, ``failed`` (the node handed a failure on, as ``decide``
    does), ``error`` (it raised) or ``cancelled``. Ids and numbers only.
    """

    @functools.wraps(node)
    async def timed(state: TurnState, runtime: Runtime[TurnDeps]) -> TurnState:
        started = time.perf_counter()
        outcome = "error"
        try:
            result = await node(state, runtime)
            outcome = "failed" if "failure" in result else "ok"
            return result
        except asyncio.CancelledError:
            outcome = "cancelled"
            raise
        finally:
            deps = runtime.context
            logger.info(
                "turn_node_finished",
                **log_ids(deps.correlation, deps.attempt),
                node=name,
                outcome=outcome,
                duration_ms=round((time.perf_counter() - started) * 1000, 3),
            )

    return timed


def build_turn_graph() -> StateGraph[TurnState, TurnDeps, TurnState, TurnState]:
    graph = StateGraph(TurnState, context_schema=TurnDeps)
    graph.add_node("assemble_context", _timed("assemble_context", _assemble_context))
    graph.add_node("decide", _timed("decide", _decide))
    graph.add_node("execute_tools", _timed("execute_tools", _execute_tools))
    graph.add_node("finalize", _timed("finalize", _finalize))
    graph.add_node("guard", _timed("guard", _guard))
    graph.add_node("respond", _timed("respond", _respond))
    graph.add_node("fail", _timed("fail", _fail))
    graph.add_node("commit", _timed("commit", _commit))
    graph.add_edge(START, "assemble_context")
    graph.add_edge("assemble_context", "decide")
    graph.add_conditional_edges("decide", _after_decide, ["execute_tools", "guard"])
    graph.add_conditional_edges("execute_tools", _after_tools, ["decide", "finalize"])
    graph.add_edge("finalize", "guard")
    graph.add_conditional_edges("guard", _route, ["respond", "fail"])
    graph.add_edge("respond", "commit")
    graph.add_edge("commit", END)
    graph.add_edge("fail", END)
    return graph


# Compiled once, with no checkpointer: every turn attempt is a fresh, temporary run.
TURN_GRAPH: CompiledStateGraph[TurnState, TurnDeps, TurnState, TurnState] = (
    build_turn_graph().compile()
)


# Graph tasks still finishing their cancellation after their caller left. Holding
# them here keeps them from being garbage collected mid-cleanup.
_closing_graphs: set[asyncio.Task[None]] = set()


async def run_graph(deps: TurnDeps) -> AsyncGenerator[TurnEvent]:
    """Runs the graph for one turn attempt and yields the events its nodes wrote.

    Errors from the nodes propagate unchanged. Closing or cancelling this
    generator cancels the graph run; the running node gets the cancellation
    right away, and its call is recorded as ``cancelled`` shortly after (the
    record write is shielded, so the caller does not wait for it).

    **Why the graph runs in its own task.** Starlette cancels a response whose
    client went away through an anyio cancel scope, which cancels every later
    ``await`` in that task again. LangGraph's ``astream`` cleanup, the part that
    cancels the running node, awaits; run inline under such a scope it is cut
    short, and the node (with the provider's stream and its unrecorded attempt)
    keeps running until the event loop ends. So the graph is consumed by a plain
    asyncio task, and its events reach the caller through a queue. On close, that
    task gets one ordinary cancellation and LangGraph cleans up as designed.
    ``test_workflow_turn_graph`` reproduces the anyio case.

    When the task finishes, a done-callback adds ``gone`` behind everything it
    put (the queue is FIFO). So if the task ever stops without a result (a
    cancellation the caller did not cause), the caller gets a ``RuntimeError``
    instead of waiting forever.
    """
    queue: asyncio.Queue[tuple[Literal["event", "end", "error", "gone"], Any]] = asyncio.Queue()

    async def pump() -> None:
        stream: Any = TURN_GRAPH.astream(
            {}, context=deps, stream_mode="custom", config={"recursion_limit": RECURSION_LIMIT}
        )
        try:
            async with aclosing(stream) as events:
                async for event in events:
                    await queue.put(("event", event))
        except GraphRecursionError:
            # M05 D2: a backstop the counters should never let the loop reach.
            logger.error("agent_loop_aborted", turn_id=str(deps.correlation.turn_id))
            await queue.put(
                ("error", LlmError("the turn graph hit its step limit", code="agent_loop_aborted"))
            )
            return
        except Exception as error:
            await queue.put(("error", error))
            return
        await queue.put(("end", None))

    task = asyncio.create_task(pump(), name=f"turn-graph-{deps.correlation.turn_id}")
    task.add_done_callback(lambda _: queue.put_nowait(("gone", None)))
    try:
        while True:
            kind, value = await queue.get()
            if kind == "event":
                yield value
            elif kind == "error":
                raise value
            elif kind == "end":
                return
            else:
                raise RuntimeError("the turn graph task ended without a result")
    finally:
        if not task.done():
            task.cancel()
            _closing_graphs.add(task)
            task.add_done_callback(_closing_graphs.discard)
