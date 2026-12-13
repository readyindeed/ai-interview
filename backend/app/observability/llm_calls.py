"""Persists the gateway's attempt records as ``llm_calls`` rows (M01 D5, D6, D13).

``record_llm_call`` is what the gateway's recorder calls for every attempt:
failed, cancelled, retried and successful. Each row is written in **its own
transaction**, never in the turn's, so it survives a failed or cancelled turn.
The gateway already shields the recorder from cancellation.

What is stored is metadata only: ids, versions, the non-sensitive call
parameters, usage, cost and timings. ``AttemptRecord`` carries no prompt,
message or key, so none can reach the row or the log line.

**Session totals** (D13) sum the known values of a session's rows and say
``incomplete: true`` if any row has an unknown input, output or cached count, or
an unknown cost. Unknown is never shown as zero: the sums are a lower bound
then, and the flag says so. A session without calls has zero totals, complete.

**Context record (M03 D13).** ``context_meta`` is the request's record of how
its context was built, stored as sent, plus ``estimate_error_ratio``: the
local estimate divided by the input tokens the provider reported for this
attempt. It is computed here because only the attempt knows its usage, and it is
``None`` when the usage is unknown (or zero): unknown is never a ratio of 0.

**Log line.** After the row commits, ``llm_call_finished`` is logged with the
same fields and ids, never content. Token counts go under ``usage`` with keys
``input``, ``output``, ... : the M00 redaction processor masks every key that
contains ``token`` (REA-10, decided on REA-74).
"""

import uuid
from collections.abc import Sequence
from decimal import Decimal
from typing import Any

import structlog
from pydantic import BaseModel, ConfigDict
from sqlalchemy import ColumnElement, and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.llm.contracts import AttemptRecord
from app.observability.models import LlmCall

logger = structlog.stdlib.get_logger(__name__)

type Sessionmaker = async_sessionmaker[AsyncSession]


class UsageTotals(BaseModel):
    """What a session or a report job used so far: sums of known values, and whether
    any were unknown."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    input_tokens: int
    output_tokens: int
    cached_input_tokens: int
    estimated_cost_usd: float
    incomplete: bool


def estimate_error_ratio(estimated: object, actual: int | None) -> float | None:
    """``estimated / actual`` input tokens; ``None`` when either is unknown or ``actual`` is 0."""
    if not isinstance(estimated, int) or isinstance(estimated, bool) or not actual:
        return None
    return estimated / actual


def _context_meta(record: AttemptRecord) -> dict[str, Any] | None:
    if record.context_meta is None:
        return None
    actual = record.usage.input_tokens if record.usage else None
    ratio = estimate_error_ratio(record.context_meta.get("estimated_input_tokens"), actual)
    return {**record.context_meta, "estimate_error_ratio": ratio}


def _row(record: AttemptRecord) -> LlmCall:
    usage = record.usage
    correlation = record.correlation
    return LlmCall(
        # The gateway's id for the attempt, so its debug traces can name this row (REA-46).
        id=record.call_id,
        session_id=correlation.session_id,
        turn_id=correlation.turn_id,
        report_job_id=correlation.report_job_id,
        parent_execution_id=correlation.parent_execution_id,
        request_id=correlation.request_id,
        task=record.task,
        profile=record.profile,
        provider=record.provider,
        adapter=record.adapter,
        model_requested=record.model_requested,
        model_reported=record.model_reported,
        prompt_id=record.prompt_ref.prompt_id,
        prompt_version=record.prompt_ref.prompt_version,
        prompt_sha256=record.prompt_ref.prompt_sha256,
        context_meta=_context_meta(record),
        params=record.params.model_dump(mode="json"),
        attempt=record.attempt,
        status=record.status,
        error_code=record.error_code,
        input_tokens=usage.input_tokens if usage else None,
        output_tokens=usage.output_tokens if usage else None,
        cached_input_tokens=usage.cached_input_tokens if usage else None,
        reasoning_tokens=usage.reasoning_tokens if usage else None,
        total_tokens=usage.total_tokens if usage else None,
        estimated_cost_usd=record.estimated_cost_usd,
        pricing_source=record.pricing_source,
        ttft_ms=record.ttft_ms,
        latency_ms=record.latency_ms,
        started_at=record.started_at,
        finished_at=record.finished_at,
    )


def _cost(value: Decimal | None) -> float | None:
    return None if value is None else float(value)


def _log_finished(row: LlmCall) -> None:
    logger.info(
        "llm_call_finished",
        llm_call_id=str(row.id),
        session_id=str(row.session_id) if row.session_id else None,
        turn_id=str(row.turn_id) if row.turn_id else None,
        report_job_id=str(row.report_job_id) if row.report_job_id else None,
        parent_execution_id=str(row.parent_execution_id) if row.parent_execution_id else None,
        request_id=row.request_id,
        task=row.task,
        profile=row.profile,
        provider=row.provider,
        adapter=row.adapter,
        model_requested=row.model_requested,
        model_reported=row.model_reported,
        prompt_id=row.prompt_id,
        prompt_version=row.prompt_version,
        prompt_sha256=row.prompt_sha256,
        attempt=row.attempt,
        status=row.status,
        error_code=row.error_code,
        usage={
            "input": row.input_tokens,
            "output": row.output_tokens,
            "cached_input": row.cached_input_tokens,
            "reasoning": row.reasoning_tokens,
            "total": row.total_tokens,
        },
        estimated_cost_usd=_cost(row.estimated_cost_usd),
        pricing_source=row.pricing_source,
        ttft_ms=row.ttft_ms,
        latency_ms=row.latency_ms,
    )


async def record_llm_call(sessionmaker: Sessionmaker, record: AttemptRecord) -> LlmCall:
    """Writes one attempt in its own transaction and logs it; returns the committed row."""
    row = _row(record)
    async with sessionmaker() as db, db.begin():
        db.add(row)
    _log_finished(row)
    return row


async def session_usage_totals(sessionmaker: Sessionmaker, session_id: uuid.UUID) -> UsageTotals:
    return await _usage_totals(sessionmaker, LlmCall.session_id == session_id)


async def report_job_usage_totals(
    sessionmaker: Sessionmaker, job_id: uuid.UUID, *, session_id: uuid.UUID | None = None
) -> UsageTotals:
    """The usage of one report job's calls, every attempt included (M06 D8).

    With ``session_id`` only the calls of that session count: the inspector
    (REA-93) scopes every read by the job's own session."""
    calls = LlmCall.report_job_id == job_id
    if session_id is not None:
        calls = and_(calls, LlmCall.session_id == session_id)
    return await _usage_totals(sessionmaker, calls)


async def sessions_usage_totals(
    sessionmaker: Sessionmaker, session_ids: Sequence[uuid.UUID]
) -> dict[uuid.UUID, UsageTotals]:
    """``session_usage_totals`` for several sessions in one query (the history list,
    REA-88). A session without calls gets zero totals, complete, as there."""
    totals = dict.fromkeys(session_ids, _NO_USAGE)
    if not session_ids:
        return totals
    query = (
        select(LlmCall.session_id, *_TOTAL_COLUMNS)
        .where(LlmCall.session_id.in_(session_ids))
        .group_by(LlmCall.session_id)
    )
    async with sessionmaker() as db:
        for session_id, *values in await db.execute(query):
            totals[session_id] = _totals(*values)
    return totals


_UNKNOWN = or_(
    LlmCall.input_tokens.is_(None),
    LlmCall.output_tokens.is_(None),
    LlmCall.cached_input_tokens.is_(None),
    LlmCall.estimated_cost_usd.is_(None),
)
_TOTAL_COLUMNS = (
    func.coalesce(func.sum(LlmCall.input_tokens), 0),
    func.coalesce(func.sum(LlmCall.output_tokens), 0),
    func.coalesce(func.sum(LlmCall.cached_input_tokens), 0),
    func.coalesce(func.sum(LlmCall.estimated_cost_usd), 0),
    func.coalesce(func.bool_or(_UNKNOWN), False),
)
_NO_USAGE = UsageTotals(
    input_tokens=0,
    output_tokens=0,
    cached_input_tokens=0,
    estimated_cost_usd=0.0,
    incomplete=False,
)


def _totals(
    input_tokens: int, output_tokens: int, cached: int, cost: Decimal | int, incomplete: bool
) -> UsageTotals:
    return UsageTotals(
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cached_input_tokens=cached,
        estimated_cost_usd=float(cost),
        incomplete=incomplete,
    )


async def _usage_totals(sessionmaker: Sessionmaker, calls: ColumnElement[bool]) -> UsageTotals:
    query = select(*_TOTAL_COLUMNS).where(calls)
    async with sessionmaker() as db:
        return _totals(*(await db.execute(query)).one())
