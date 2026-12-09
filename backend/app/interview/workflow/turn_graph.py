"""The per-turn graph of the decision-first interviewer (M02 D8).

::

    assemble_context -> decide -> guard -> respond -> commit -> END
                                       \\-> fail (raises)

* ``assemble_context``: the ``ContextAssembler`` port. Since M03 (REA-31) it
  also makes the summary of a phase that just completed, before the decision
  (``app.interview.workflow.packing``, D5).
* ``decide``: the decision pack fitted to its budget (M03 D4, D8, D10), then one
  structured call, task ``decision`` (profile Fast), parsed into
  ``InterviewDecision``. The model **proposes**. The coverage evidence the guard
  accepts is the candidate messages of that pack as sent (A5).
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
attempt staged: the constraint ``add_constraint`` added (T07's executor sets
it). ``respond`` passes it to the response pack, so the reply introduces the
constraint; ``commit`` passes it to the commit. A run that fails or is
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
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import aclosing
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any, Literal, Protocol, TypedDict

import structlog
from langgraph.config import get_stream_writer
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.runtime import Runtime

from app.context.limits import TASK_MAX_OUTPUT_TOKENS
from app.interview.context_policy import NOTHING_STAGED
from app.interview.domain.decision import InterviewDecision, TurnDecisionRecord
from app.interview.domain.guards import GuardResult, guard
from app.interview.events import EventSequencer, TurnEvent, UsageUpdated
from app.interview.tools.contracts import StagedEffects
from app.interview.turn_commit import CommittedTurn
from app.interview.workflow.context import ContextAssembler, TurnContext
from app.interview.workflow.packing import log_ids, prepare_decision, prepare_response
from app.llm.contracts import Correlation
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


class TurnState(TypedDict, total=False):
    context: TurnContext
    decision: InterviewDecision
    guarded: GuardResult
    # Set by ``decide`` or ``guard``; ``fail`` raises it.
    failure: LlmError
    reply: str
    # M05 D10: what this attempt staged; absent means nothing.
    staged: StagedEffects


async def _assemble_context(state: TurnState, runtime: Runtime[TurnDeps]) -> TurnState:
    deps = runtime.context
    turn_id = deps.correlation.turn_id
    if turn_id is None:
        raise ValueError("a turn graph run needs the turn id in its correlation")
    return {"context": await deps.assembler.assemble(turn_id=turn_id, now=deps.now)}


async def _decide(state: TurnState, runtime: Runtime[TurnDeps]) -> TurnState:
    deps = runtime.context
    get_stream_writer()(deps.events.decision_started())
    context = state["context"]
    try:
        prepared = await prepare_decision(
            deps.gateway,
            context,
            log_context=log_ids(deps.correlation, deps.attempt),
            trace=deps.trace,
        )
        request = deps.gateway.build_request(
            task="decision",
            messages=prepared.messages,
            prompt_ref=prepared.prompt_ref,
            correlation=deps.correlation,
            max_output_tokens=DECISION_MAX_OUTPUT_TOKENS,
            context_meta=prepared.context_meta,
        )
        # M01 D16 stays the gateway's last safety net (A3).
        await deps.gateway.check_context_fit(request)
        decision = await deps.gateway.invoke_structured(request, InterviewDecision)
    except LlmError as error:
        return {"failure": error}
    # A5: the guard accepts as evidence only what this decision saw.
    seen = replace(context, evidence_message_ids=prepared.evidence_message_ids)
    return {"decision": decision, "context": seen}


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
    graph.add_node("guard", _timed("guard", _guard))
    graph.add_node("respond", _timed("respond", _respond))
    graph.add_node("fail", _timed("fail", _fail))
    graph.add_node("commit", _timed("commit", _commit))
    graph.add_edge(START, "assemble_context")
    graph.add_edge("assemble_context", "decide")
    graph.add_edge("decide", "guard")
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
        stream: Any = TURN_GRAPH.astream({}, context=deps, stream_mode="custom")
        try:
            async with aclosing(stream) as events:
                async for event in events:
                    await queue.put(("event", event))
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
