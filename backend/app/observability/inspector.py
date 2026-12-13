"""The Execution Inspector's read side (M07 D9, A7; REA-93).

Three read-only views over what the workflow recorded, each scoped by its path
ID only (no cross-session join):

* ``session_tree``: one session's turns, each with its ``llm_calls`` and their
  ``tool_executions``; its phase summaries; its report jobs, each with its calls
  grouped by job attempt. Report calls are found by ``llm_calls.report_job_id``
  (M06 A11) and grouped by ``parent_execution_id``, which is per job attempt
  (A7). A call that belongs to none of these is listed under ``other_calls``, so
  every row of the session appears once. One query per table, scoped by the
  session: no N+1.
* ``execution_detail``: one ``llm_calls`` row with its tool executions, its
  ``context_meta`` (where the context compression events are), its debug traces
  (``debug_traces.llm_call_id``) and, for the decision call that produced it,
  the turn's committed decision.
* ``report_job_detail``: one report job's state, timings, calls and usage.

**Unknown is ``None``.** Every token count, cost and timing is passed on as
stored: ``None`` means unknown and the UI shows "unknown", never 0.

**What never leaves.** ``llm_calls.params`` is not returned, nor message
content, keys or ``report_jobs.error_message``: only error *codes*, never a
provider's error text. Everything shown is sanitized again on the way out,
although traces were redacted when they were written (a second line of
defence; the M03 writer is unchanged):

* JSON documents (trace payloads, tool result metadata, ``context_meta``, the
  committed decision) go through ``redact_payload``, which drops
  ``reasoning``/``thinking`` and authorization keys, cuts ``<think>`` blocks and
  masks every string; then every mapping **key** is masked with ``redact_text``
  too, because a key can hold a loaded or ``sk-``-shaped secret.
* Display strings that come from outside the app's code (the reported and
  requested model, tool names, error codes, pricing source) go through
  ``redact_text``.

**Session scope.** Each view loads its children with the owner's
``session_id`` as well as the linking ID (call, job, turn). A foreign ID stored
in a row of another session cannot pull that session's rows into a response.

**The committed decision.** ``turns.decision`` is the decision the turn
committed, not a per-call output. It is attached to a call only when the turn
completed and the call is that turn's last succeeded ``decision`` call: the one
whose answer became the decision. An earlier attempt, a failed call or a tool
step never carries it.
"""

import uuid
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime
from decimal import Decimal
from typing import Any

from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.context.summaries import PhaseSummaryRow
from app.interview.models import InterviewSession, Turn
from app.observability.debug_traces import Sessionmaker, redact_payload, redact_text
from app.observability.llm_calls import (
    UsageTotals,
    report_job_usage_totals,
    session_usage_totals,
)
from app.observability.models import DebugTrace, LlmCall, ToolExecution
from app.reports.models import ReportJob

REPORT_TRACES_NOTE = "Report calls write no debug traces (M06 A24)."


class NotFoundError(LookupError):
    """The path ID names no row."""


# --- Response models ----------------------------------------------------------------


class ToolNode(BaseModel):
    id: uuid.UUID
    llm_call_id: uuid.UUID
    turn_attempt: int
    iteration: int
    sequence: int
    tool_name: str
    phase: str
    status: str
    duration_ms: int | None
    result_meta: dict[str, Any]
    created_at: datetime


class CallNode(BaseModel):
    id: uuid.UUID
    session_id: uuid.UUID | None
    turn_id: uuid.UUID | None
    report_job_id: uuid.UUID | None
    parent_execution_id: uuid.UUID | None
    task: str
    profile: str
    provider: str
    adapter: str
    model_requested: str
    model_reported: str | None
    prompt_id: str
    prompt_version: str
    prompt_sha256: str | None
    attempt: int
    status: str
    error_code: str | None
    input_tokens: int | None
    output_tokens: int | None
    cached_input_tokens: int | None
    reasoning_tokens: int | None
    total_tokens: int | None
    estimated_cost_usd: float | None
    pricing_source: str | None
    ttft_ms: float | None
    latency_ms: float | None
    started_at: datetime
    finished_at: datetime
    tool_executions: list[ToolNode]


class TurnNode(BaseModel):
    id: uuid.UUID
    seq: int
    status: str
    attempt_count: int
    phase_at_start: str | None
    error_code: str | None
    workflow_version: str
    created_at: datetime
    finished_at: datetime | None
    # The decision this turn committed (``turns.decision``); ``None`` until it completes.
    committed_decision: dict[str, Any] | None
    calls: list[CallNode]


class PhaseSummaryNode(BaseModel):
    id: uuid.UUID
    phase: str
    prompt_version: str
    llm_call_id: uuid.UUID | None
    created_at: datetime


class JobAttemptNode(BaseModel):
    # ``None`` groups calls written without a parent execution.
    parent_execution_id: uuid.UUID | None
    calls: list[CallNode]


class ReportJobNode(BaseModel):
    id: uuid.UUID
    status: str
    strategy: str
    attempt: int
    provider: str
    quality_model: str
    workflow_version: str
    error_code: str | None
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    interrupted_at: datetime | None
    call_count: int
    attempts: list[JobAttemptNode]


class SessionInfo(BaseModel):
    id: uuid.UUID
    scenario_id: str
    provider: str
    status: str
    current_phase: str
    created_at: datetime


class SessionTree(BaseModel):
    session: SessionInfo
    call_count: int
    usage_totals: UsageTotals
    turns: list[TurnNode]
    phase_summaries: list[PhaseSummaryNode]
    report_jobs: list[ReportJobNode]
    other_calls: list[CallNode]


class TraceNode(BaseModel):
    id: uuid.UUID
    created_at: datetime
    kind: str
    execution_id: uuid.UUID
    payload: dict[str, Any]
    payload_bytes: int
    truncated: bool
    redaction_version: str


class ExecutionDetail(BaseModel):
    call: CallNode
    context_meta: dict[str, Any] | None
    # Set only on the call whose answer the turn committed (module docstring).
    committed_turn_decision: dict[str, Any] | None
    traces: list[TraceNode]
    # Why ``traces`` is empty for a report call; ``None`` otherwise.
    traces_note: str | None


class ReportJobDetail(BaseModel):
    job: ReportJobNode
    usage_totals: UsageTotals


# --- Mapping ------------------------------------------------------------------------


def _keys_masked(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {redact_text(str(k)): _keys_masked(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_keys_masked(v) for v in value]
    return value


def _document(value: Mapping[str, Any]) -> dict[str, Any]:
    """A stored JSON document as it may be shown (module docstring)."""
    masked: dict[str, Any] = _keys_masked(redact_payload(value))
    return masked


def _redacted(value: Mapping[str, Any] | None) -> dict[str, Any] | None:
    return None if value is None else _document(value)


def _text(value: str | None) -> str | None:
    return None if value is None else redact_text(value)


def _cost(value: Decimal | None) -> float | None:
    return None if value is None else float(value)


def _tool_node(row: ToolExecution) -> ToolNode:
    return ToolNode(
        id=row.id,
        llm_call_id=row.llm_call_id,
        turn_attempt=row.turn_attempt,
        iteration=row.iteration,
        sequence=row.sequence,
        tool_name=redact_text(row.tool_name),
        phase=row.phase,
        status=row.status,
        duration_ms=row.duration_ms,
        result_meta=_document(row.result_meta),
        created_at=row.created_at,
    )


def _call_node(row: LlmCall, tools: Sequence[ToolExecution]) -> CallNode:
    return CallNode(
        id=row.id,
        session_id=row.session_id,
        turn_id=row.turn_id,
        report_job_id=row.report_job_id,
        parent_execution_id=row.parent_execution_id,
        task=row.task,
        profile=row.profile,
        provider=row.provider,
        adapter=row.adapter,
        model_requested=redact_text(row.model_requested),
        model_reported=_text(row.model_reported),
        prompt_id=row.prompt_id,
        prompt_version=row.prompt_version,
        prompt_sha256=row.prompt_sha256,
        attempt=row.attempt,
        status=row.status,
        error_code=_text(row.error_code),
        input_tokens=row.input_tokens,
        output_tokens=row.output_tokens,
        cached_input_tokens=row.cached_input_tokens,
        reasoning_tokens=row.reasoning_tokens,
        total_tokens=row.total_tokens,
        estimated_cost_usd=_cost(row.estimated_cost_usd),
        pricing_source=_text(row.pricing_source),
        ttft_ms=row.ttft_ms,
        latency_ms=row.latency_ms,
        started_at=row.started_at,
        finished_at=row.finished_at,
        tool_executions=[_tool_node(t) for t in tools],
    )


def _committed_decision(turn: Turn) -> dict[str, Any] | None:
    if turn.status != "completed" or turn.decision is None:
        return None
    return _document(turn.decision)


def _deciding_call_id(turn: Turn, calls: Iterable[LlmCall]) -> uuid.UUID | None:
    """The turn's last succeeded ``decision`` call, if the turn committed a decision."""
    if _committed_decision(turn) is None:
        return None
    succeeded = [c for c in calls if c.task == "decision" and c.status == "succeeded"]
    if not succeeded:
        return None
    return max(succeeded, key=lambda c: (c.started_at, c.attempt)).id


def _job_node(job: ReportJob, calls: Sequence[CallNode]) -> ReportJobNode:
    groups: dict[uuid.UUID | None, list[CallNode]] = {}
    for call in calls:  # already in start order, so groups are too
        groups.setdefault(call.parent_execution_id, []).append(call)
    return ReportJobNode(
        id=job.id,
        status=job.status,
        strategy=job.strategy,
        attempt=job.attempt,
        provider=job.provider,
        quality_model=job.quality_model,
        workflow_version=job.workflow_version,
        error_code=_text(job.error_code),
        created_at=job.created_at,
        started_at=job.started_at,
        finished_at=job.finished_at,
        interrupted_at=job.interrupted_at,
        call_count=len(calls),
        attempts=[JobAttemptNode(parent_execution_id=k, calls=v) for k, v in groups.items()],
    )


_CALL_ORDER = (LlmCall.started_at, LlmCall.id)


async def _tools_by_call(
    db: AsyncSession, session_id: uuid.UUID | None, call_ids: Sequence[uuid.UUID] | None = None
) -> dict[uuid.UUID, list[ToolExecution]]:
    """The session's tool executions by call; only ``call_ids`` when given."""
    if session_id is None:
        return {}
    query = (
        select(ToolExecution)
        .where(ToolExecution.session_id == session_id)
        .order_by(ToolExecution.turn_attempt, ToolExecution.iteration, ToolExecution.sequence)
    )
    if call_ids is not None:
        query = query.where(ToolExecution.llm_call_id.in_(call_ids))
    found: dict[uuid.UUID, list[ToolExecution]] = defaultdict(list)
    for row in (await db.execute(query)).scalars():
        found[row.llm_call_id].append(row)
    return found


# --- The three views ----------------------------------------------------------------


async def session_tree(sessionmaker: Sessionmaker, session_id: uuid.UUID) -> SessionTree:
    async with sessionmaker() as db:
        session = await db.get(InterviewSession, session_id)
        if session is None:
            raise NotFoundError(session_id)
        turns = (
            (await db.execute(select(Turn).where(Turn.session_id == session_id).order_by(Turn.seq)))
            .scalars()
            .all()
        )
        calls = (
            (
                await db.execute(
                    select(LlmCall).where(LlmCall.session_id == session_id).order_by(*_CALL_ORDER)
                )
            )
            .scalars()
            .all()
        )
        tools = await _tools_by_call(db, session_id)
        summaries = (
            (
                await db.execute(
                    select(PhaseSummaryRow)
                    .where(PhaseSummaryRow.session_id == session_id)
                    .order_by(PhaseSummaryRow.created_at, PhaseSummaryRow.id)
                )
            )
            .scalars()
            .all()
        )
        jobs = (
            (
                await db.execute(
                    select(ReportJob)
                    .where(ReportJob.session_id == session_id)
                    .order_by(ReportJob.created_at, ReportJob.id)
                )
            )
            .scalars()
            .all()
        )
    totals = await session_usage_totals(sessionmaker, session_id)

    turn_ids = {t.id for t in turns}
    job_ids = {j.id for j in jobs}
    by_turn: dict[uuid.UUID, list[CallNode]] = defaultdict(list)
    by_job: dict[uuid.UUID, list[CallNode]] = defaultdict(list)
    other: list[CallNode] = []
    for call in calls:
        node = _call_node(call, tools.get(call.id, []))
        if call.report_job_id is not None and call.report_job_id in job_ids:
            by_job[call.report_job_id].append(node)
        elif call.turn_id is not None and call.turn_id in turn_ids:
            by_turn[call.turn_id].append(node)
        else:
            other.append(node)

    return SessionTree(
        session=SessionInfo(
            id=session.id,
            scenario_id=session.scenario_id,
            provider=session.provider,
            status=session.status,
            current_phase=session.current_phase,
            created_at=session.created_at,
        ),
        call_count=len(calls),
        usage_totals=totals,
        turns=[
            TurnNode(
                id=t.id,
                seq=t.seq,
                status=t.status,
                attempt_count=t.attempt_count,
                phase_at_start=t.phase_at_start,
                error_code=_text(t.error_code),
                workflow_version=t.workflow_version,
                created_at=t.created_at,
                finished_at=t.finished_at,
                committed_decision=_committed_decision(t),
                calls=by_turn.get(t.id, []),
            )
            for t in turns
        ],
        phase_summaries=[
            PhaseSummaryNode(
                id=s.id,
                phase=s.phase,
                prompt_version=s.prompt_version,
                llm_call_id=s.llm_call_id,
                created_at=s.created_at,
            )
            for s in summaries
        ],
        report_jobs=[_job_node(j, by_job.get(j.id, [])) for j in jobs],
        other_calls=other,
    )


async def execution_detail(sessionmaker: Sessionmaker, call_id: uuid.UUID) -> ExecutionDetail:
    async with sessionmaker() as db:
        call = await db.get(LlmCall, call_id)
        if call is None:
            raise NotFoundError(call_id)
        owner = call.session_id
        tools = await _tools_by_call(db, owner, [call.id])
        traces: Sequence[DebugTrace] = []
        if owner is not None:
            traces = (
                (
                    await db.execute(
                        select(DebugTrace)
                        .where(DebugTrace.llm_call_id == call.id, DebugTrace.session_id == owner)
                        .order_by(DebugTrace.created_at, DebugTrace.id)
                    )
                )
                .scalars()
                .all()
            )
        decision: dict[str, Any] | None = None
        if (
            call.task == "decision"
            and call.status == "succeeded"
            and call.turn_id is not None
            and owner is not None
        ):
            turn = await db.get(Turn, call.turn_id)
            if turn is not None and turn.session_id == owner:
                turn_calls = (
                    (
                        await db.execute(
                            select(LlmCall).where(
                                LlmCall.turn_id == turn.id,
                                LlmCall.session_id == owner,
                                LlmCall.task == "decision",
                            )
                        )
                    )
                    .scalars()
                    .all()
                )
                if _deciding_call_id(turn, turn_calls) == call.id:
                    decision = _committed_decision(turn)
    is_report = call.report_job_id is not None
    return ExecutionDetail(
        call=_call_node(call, tools.get(call.id, [])),
        context_meta=_redacted(call.context_meta),
        committed_turn_decision=decision,
        traces=[
            TraceNode(
                id=t.id,
                created_at=t.created_at,
                kind=t.kind,
                execution_id=t.execution_id,
                payload=_document(t.payload),
                payload_bytes=t.payload_bytes,
                truncated=t.truncated,
                redaction_version=t.redaction_version,
            )
            for t in traces
        ],
        traces_note=REPORT_TRACES_NOTE if is_report and not traces else None,
    )


async def report_job_detail(sessionmaker: Sessionmaker, job_id: uuid.UUID) -> ReportJobDetail:
    async with sessionmaker() as db:
        job = await db.get(ReportJob, job_id)
        if job is None:
            raise NotFoundError(job_id)
        calls = (
            (
                await db.execute(
                    select(LlmCall)
                    .where(LlmCall.report_job_id == job_id, LlmCall.session_id == job.session_id)
                    .order_by(*_CALL_ORDER)
                )
            )
            .scalars()
            .all()
        )
        tools = await _tools_by_call(db, job.session_id, [c.id for c in calls])
    totals = await report_job_usage_totals(sessionmaker, job_id, session_id=job.session_id)
    nodes = [_call_node(c, tools.get(c.id, [])) for c in calls]
    return ReportJobDetail(job=_job_node(job, nodes), usage_totals=totals)
