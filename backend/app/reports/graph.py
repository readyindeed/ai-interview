"""The report workflow (M06 D10, A8, A12, A18; REA-58).

::

    prepare -> evaluate_criterion (one per criterion) -> validate -> aggregate
            \\-> evaluate_single_pass ----------------/      |
                                                            v
                                            persist <- synthesize

**Fan-out.** ``prepare`` sends one ``evaluate_criterion`` task per rubric
criterion (``Send``) and LangGraph starts them all at once. A semaphore inside
the node lets ``MAX_PARALLEL_CRITERIA`` of them work; the others wait. It is not
LangGraph's ``max_concurrency``, which would also delay the checkpoint writes
(A18). The limit is per run.

**Fan-in.** Each task writes one entry of ``evaluations``; the reducer merges them
by criterion, so a criterion that runs again replaces its entry.

**Checkpoints.** With ``durability="sync"`` LangGraph stores the state after every
step, and each task's result as it finishes. After a failure or a cancellation,
``run_report(resume=True)`` runs only what had not finished. So **a node checks a
model's answer itself**, before it returns: an answer that a later node rejects
would already be stored as finished, and no resume would ask for it again.
``validate`` therefore only checks that the fan-out is complete.

**What the state holds.** Ids, validated results and scores. Not the interview:
a node that needs it loads it, which also hashes it again before every call (D5).

**Failures (A8).** One failing task ends the run with its own error; LangGraph
cancels the tasks still running. It also stores the error's ``repr`` in the
checkpoint, so only ``LlmError`` and ``ReportRunError`` leave a node: their texts
are fixed. Anything else becomes ``internal_error`` and only its type is logged.
No LangGraph ``RetryPolicy``: the gateway owns retries.

**Progress.** ``run_report`` follows the graph's updates and counts outside the
nodes, so a cancelled task can never lose a paid answer to a progress write.
"""

# First: it applies the offline environment and turns LangSmith off before anything
# here imports LangGraph.
import app.interview.workflow  # noqa: F401, I001

import asyncio
import functools
import uuid
from collections.abc import Awaitable, Callable
from contextlib import aclosing
from dataclasses import dataclass, field
from typing import Annotated, Any, Literal, Protocol, TypedDict

import structlog
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.runtime import Runtime
from langgraph.types import Send
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.llm.contracts import Correlation
from app.llm.errors import LlmError
from app.llm.gateway import LlmGateway
from app.reports.errors import ReportRunError
from app.reports.evaluation import (
    evaluate_criterion,
    evaluate_single_pass,
    report_correlation,
)
from app.reports.events import JobEvents
from app.reports.evidence import ReportInput, load_report_input
from app.reports.models import ReportJob
from app.reports.persistence import FinishedReport, save_progress, save_report
from app.reports.progress import ProgressTracker
from app.reports.schemas import CriterionEvaluation, JobProgress, StoredScores, SynthesisOutput
from app.reports.scoring import aggregate, stored_scores
from app.reports.synthesis import synthesize

logger = structlog.stdlib.get_logger(__name__)

MAX_PARALLEL_CRITERIA = 3

type Strategy = Literal["parallel", "single_pass"]


@dataclass(frozen=True)
class ReportDeps:
    """What one run needs from outside. It is passed to the nodes, never checkpointed."""

    gateway: LlmGateway
    # Loads and re-hashes the frozen evidence.
    load_input: Callable[[], Awaitable[ReportInput]]
    # Writes the report and completes the job, in one transaction.
    save: Callable[[FinishedReport], Awaitable[uuid.UUID]]
    progress: ProgressTracker
    correlation: Correlation
    strategy: Strategy = "parallel"
    slots: asyncio.Semaphore = field(
        default_factory=lambda: asyncio.Semaphore(MAX_PARALLEL_CRITERIA)
    )
    # The criteria that failed in this run, for the progress count.
    failed: list[str] = field(default_factory=list)


def _merge(
    old: dict[str, CriterionEvaluation], new: dict[str, CriterionEvaluation]
) -> dict[str, CriterionEvaluation]:
    return {**old, **new}


class ReportState(TypedDict, total=False):
    strategy: Strategy
    criterion_ids: list[str]  # in rubric order
    # The annotation names the model: LangGraph restores only types it can see here.
    evaluations: Annotated[dict[str, CriterionEvaluation], _merge]
    scores: dict[str, Any]  # ``StoredScores`` as JSON
    synthesis: SynthesisOutput
    report_id: str


class CriterionTask(TypedDict):
    """The payload of one ``Send``."""

    criterion_id: str


# --- nodes ------------------------------------------------------------------------------------


async def _prepare(state: ReportState, runtime: Runtime[ReportDeps]) -> ReportState:
    given = await runtime.context.load_input()  # fails before any paid call
    return {
        "strategy": runtime.context.strategy,
        "criterion_ids": [c.id for c in given.scenario.rubric.criteria],
    }


def _fan_out(state: ReportState) -> list[Send] | str:
    if state["strategy"] == "single_pass":
        return "evaluate_single_pass"
    return [
        Send("evaluate_criterion", CriterionTask(criterion_id=criterion_id))
        for criterion_id in state["criterion_ids"]
    ]


async def _evaluate_criterion(state: CriterionTask, runtime: Runtime[ReportDeps]) -> ReportState:
    deps, criterion_id = runtime.context, state["criterion_id"]
    async with deps.slots:  # before any work
        try:
            given = await deps.load_input()
            evaluation = await evaluate_criterion(
                deps.gateway, given, criterion_id, correlation=deps.correlation
            )
        except Exception:
            deps.failed.append(criterion_id)
            raise
    return {"evaluations": {criterion_id: evaluation}}


async def _evaluate_single_pass(state: ReportState, runtime: Runtime[ReportDeps]) -> ReportState:
    deps = runtime.context
    evaluations = await evaluate_single_pass(
        deps.gateway, await deps.load_input(), correlation=deps.correlation
    )
    return {"evaluations": {e.result.criterion_id: e for e in evaluations}}


async def _validate(state: ReportState, runtime: Runtime[ReportDeps]) -> ReportState:
    """Exactly one result per criterion, each under its own id."""
    evaluations = state["evaluations"]
    if sorted(evaluations) != sorted(state["criterion_ids"]) or any(
        e.result.criterion_id != criterion_id for criterion_id, e in evaluations.items()
    ):
        raise ValueError("the fan-out did not give one result per criterion")
    return {}


async def _aggregate(state: ReportState, runtime: Runtime[ReportDeps]) -> ReportState:
    given = await runtime.context.load_input()
    results = [e.result for e in _ordered(state)]
    scores = stored_scores(aggregate(given.scenario.rubric, results))
    return {"scores": scores.model_dump(mode="json")}


async def _synthesize(state: ReportState, runtime: Runtime[ReportDeps]) -> ReportState:
    deps = runtime.context
    output = await synthesize(
        deps.gateway,
        await deps.load_input(),
        [e.result for e in _ordered(state)],
        StoredScores.model_validate(state["scores"]),
        correlation=deps.correlation,
    )
    return {"synthesis": output}


async def _persist(state: ReportState, runtime: Runtime[ReportDeps]) -> ReportState:
    deps = runtime.context
    report_id = await deps.save(
        FinishedReport(
            given=await deps.load_input(),
            evaluations=_ordered(state),
            scores=StoredScores.model_validate(state["scores"]),
            synthesis=state["synthesis"],
        )
    )
    return {"report_id": str(report_id)}


def _ordered(state: ReportState) -> tuple[CriterionEvaluation, ...]:
    return tuple(state["evaluations"][criterion_id] for criterion_id in state["criterion_ids"])


# --- the graph --------------------------------------------------------------------------------


class _Node[S](Protocol):
    async def __call__(self, state: S, runtime: Runtime[ReportDeps]) -> ReportState: ...


def _safe[S](name: str, node: _Node[S]) -> _Node[S]:
    """``node``, letting only errors with a fixed text out (see the module docstring)."""

    @functools.wraps(node)
    async def safe(state: S, runtime: Runtime[ReportDeps]) -> ReportState:
        try:
            return await node(state, runtime)
        except LlmError, ReportRunError:
            raise
        except Exception as exc:
            logger.error(
                "report_node_failed",
                node=name,
                report_job_id=str(runtime.context.correlation.report_job_id),
                error_type=type(exc).__name__,
            )
            raise LlmError("unexpected error in the report run", code="internal_error") from None

    return safe


type ReportGraph = CompiledStateGraph[ReportState, ReportDeps, ReportState, ReportState]


def compile_report_graph(checkpointer: BaseCheckpointSaver[Any]) -> ReportGraph:
    graph = StateGraph(ReportState, context_schema=ReportDeps)
    graph.add_node("prepare", _safe("prepare", _prepare))
    graph.add_node("evaluate_criterion", _safe("evaluate_criterion", _evaluate_criterion))
    graph.add_node("evaluate_single_pass", _safe("evaluate_single_pass", _evaluate_single_pass))
    graph.add_node("validate", _safe("validate", _validate))
    graph.add_node("aggregate", _safe("aggregate", _aggregate))
    graph.add_node("synthesize", _safe("synthesize", _synthesize))
    graph.add_node("persist", _safe("persist", _persist))
    graph.add_edge(START, "prepare")
    graph.add_conditional_edges("prepare", _fan_out, ["evaluate_criterion", "evaluate_single_pass"])
    graph.add_edge("evaluate_criterion", "validate")
    graph.add_edge("evaluate_single_pass", "validate")
    graph.add_edge("validate", "aggregate")
    graph.add_edge("aggregate", "synthesize")
    graph.add_edge("synthesize", "persist")
    graph.add_edge("persist", END)
    return graph.compile(checkpointer=checkpointer)


# --- running it -------------------------------------------------------------------------------


def job_deps(
    sessionmaker: async_sessionmaker[AsyncSession],
    job: ReportJob,
    *,
    gateway: LlmGateway,
    events: JobEvents,
    parent_execution_id: uuid.UUID,
) -> ReportDeps:
    """The dependencies of one attempt of ``job``. Each database step opens its own
    session, so no connection is held while a model answers."""

    async def load() -> ReportInput:
        async with sessionmaker() as db:
            return await load_report_input(db, job)

    async def save(report: FinishedReport) -> uuid.UUID:
        return await save_report(sessionmaker, job.id, report)

    async def write(progress: JobProgress) -> None:
        await save_progress(sessionmaker, job.id, progress)

    return ReportDeps(
        gateway=gateway,
        load_input=load,
        save=save,
        progress=ProgressTracker(
            job.id,
            JobProgress.model_validate(job.progress).total,
            write=write,
            events=events,
        ),
        correlation=report_correlation(
            session_id=job.session_id, job_id=job.id, parent_execution_id=parent_execution_id
        ),
        strategy="single_pass" if job.strategy == "single_pass" else "parallel",
    )


async def run_report(
    graph: ReportGraph, deps: ReportDeps, *, thread_id: str, resume: bool = False
) -> uuid.UUID:
    """Runs one attempt of a job to its end and returns the report's id.

    Raises the failing node's ``LlmError`` or ``ReportRunError``; the job runner
    (T06) stores its code. ``resume`` continues from the thread's checkpoint, which
    must exist: without one LangGraph raises ``EmptyInputError``.
    """
    config = _config(thread_id)
    done = await finished_criteria(graph, thread_id) if resume else set()
    await deps.progress.begin(done)
    report_id: uuid.UUID | None = None
    stream: Any = graph.astream(
        None if resume else {}, config, context=deps, stream_mode="updates", durability="sync"
    )
    try:
        async with aclosing(stream) as updates:
            async for update in updates:  # {node: what it wrote}
                for written in update.values():
                    for criterion_id in (written or {}).get("evaluations", ()):
                        await deps.progress.finished(criterion_id)
                    if "report_id" in (written or {}):
                        report_id = uuid.UUID(written["report_id"])
    except Exception:
        for criterion_id in deps.failed:
            await deps.progress.failed(criterion_id)
        raise
    if report_id is None:
        raise RuntimeError("the report graph ended without a report")
    return report_id


async def finished_criteria(graph: ReportGraph, thread_id: str) -> set[str]:
    """The criteria whose results the thread's checkpoint holds."""
    # Also in the middle of a fan-out: the snapshot includes its finished tasks' writes.
    snapshot = await graph.aget_state(_config(thread_id))
    return set(snapshot.values.get("evaluations", ()))


async def has_checkpoint(graph: ReportGraph, thread_id: str) -> bool:
    """Whether the thread has a checkpoint to resume from. A job that never ran has
    none, and LangGraph would refuse to resume it (``EmptyInputError``)."""
    snapshot = await graph.aget_state(_config(thread_id))
    return snapshot.created_at is not None


async def delete_thread(graph: ReportGraph, thread_id: str) -> None:
    """Deletes the thread's checkpoints with the graph's own saver (REA-146).

    Only once the run has ended: with ``durability="sync"`` LangGraph writes a last
    checkpoint after ``persist``, so a delete inside a node would be undone.
    """
    saver = graph.checkpointer
    if not isinstance(saver, BaseCheckpointSaver):
        raise TypeError("the report graph has no checkpointer")
    await saver.adelete_thread(thread_id)


def _config(thread_id: str) -> RunnableConfig:
    return {"configurable": {"thread_id": thread_id}}
