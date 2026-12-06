"""The lazy summaries of completed phases (M03 D5, D6, D7, A4; REA-20).

``ensure_phase_summaries`` makes sure that every completed phase of a session
has its one summary. M03-T04 calls it at turn start, before the decision call;
it makes no call when every completed phase already has one.

**What is summarized (the interview's policy).** A phase is completed when the
session has a ``phase_transitions`` row out of it. Its input is the messages of
its **completed** turns (``turns.phase_at_start`` = the phase), in turn order:
a failed or cancelled turn's message never enters (A4), and a summary never
enters another summary. The earlier phases' structured facts do (D4), so a
later phase can see what was already established. ``SUMMARY_POLICY`` builds
the pack; ``LlmSummarizer`` (``app.context.summaries``) makes the call and
validates the facts against the candidate messages it sent.

**Transactions.** One short read, no transaction while the model runs, and the
row in its own transaction (``insert_phase_summary``). A row that appeared
meanwhile (another run of the same session) is kept and reused. The original
messages are only read.

**Provider.** The gateway must be the session's: a gateway for another provider
is refused before any call (never rerouted).
"""

import uuid
from dataclasses import dataclass

import structlog
from pydantic import ValidationError
from sqlalchemy import case, func, select

from app.content.projection import TurnProjection
from app.context.summaries import (
    LlmSummarizer,
    PhaseSummaryContent,
    PhaseSummaryRow,
    SummarySource,
    insert_phase_summary,
    stored_content,
    transcript_sha256,
)
from app.interview.context_policy import summary_pack
from app.interview.domain.phases import INTERVIEW_PHASE_ORDER, Phase
from app.interview.models import InterviewSession, Message, PhaseTransition, Turn
from app.interview.service import (
    PRE_M02_PHASE,
    Sessionmaker,
    StoredDataError,
    TranscriptEntry,
    load_snapshot,
)
from app.interview.workflow.context import PriorPhaseSummary
from app.interview.workflow.prompts import render_pack, summary_prompt_ref
from app.llm.contracts import Correlation
from app.llm.errors import ProviderMismatchError
from app.llm.gateway import LlmGateway
from app.observability.debug_traces import DebugTraceWriter
from app.observability.models import LlmCall

logger = structlog.stdlib.get_logger(__name__)


@dataclass(frozen=True)
class _Plan:
    provider: str
    completed: tuple[Phase, ...]
    stored: dict[Phase, PriorPhaseSummary]


async def ensure_phase_summaries(
    sessionmaker: Sessionmaker,
    gateway: LlmGateway,
    *,
    session_id: uuid.UUID,
    correlation: Correlation | None = None,
    trace: DebugTraceWriter | None = None,
) -> tuple[PriorPhaseSummary, ...]:
    """The summaries of every completed phase, in phase order, made where missing.

    Raises the summary call's ``LlmError`` (A6 codes) and stores nothing for
    that phase; summaries made before it in the same run stay stored.
    ``trace`` is the turn attempt's debug trace writer, ``None`` when off (D11).
    """
    correlation = correlation or Correlation(session_id=session_id)
    if correlation.session_id != session_id:
        raise ValueError("the correlation names another session")
    plan = await _read_plan(sessionmaker, session_id)
    if gateway.session_provider != plan.provider:
        raise ProviderMismatchError(expected=plan.provider, actual=gateway.session_provider)
    missing = [phase for phase in plan.completed if phase not in plan.stored]
    if not missing:
        return tuple(plan.stored[phase] for phase in plan.completed)

    # The summary sees the turn's view, never the reference design (M03 A17).
    scenario = TurnProjection.from_snapshot(await load_snapshot(sessionmaker, session_id))
    prompt_ref = summary_prompt_ref()
    summarizer = LlmSummarizer(
        gateway, render=render_pack, prompt_ref=prompt_ref, correlation=correlation, trace=trace
    )
    summaries = dict(plan.stored)
    for phase in plan.completed:
        if phase in summaries:
            continue
        messages = await _phase_messages(sessionmaker, session_id, phase)
        if not messages:
            # Only an early finish leaves a completed phase without a turn of it.
            logger.info("phase_summary_skipped", session_id=str(session_id), phase=phase.value)
            continue
        earlier = [summaries[p] for p in plan.completed if p in summaries and _before(p, phase)]
        pack = summary_pack(
            scenario=scenario,
            phase=phase,
            messages=messages,
            facts=[fact for summary in earlier for fact in summary.content.facts],
        )
        result = await summarizer.summarize(session_id=session_id, phase=phase.value, pack=pack)
        llm_call_id = await _summary_call_id(sessionmaker, correlation)
        row, created = await insert_phase_summary(
            sessionmaker,
            session_id=session_id,
            phase=phase.value,
            source=SummarySource(
                first_message_id=messages[0].message_id,
                last_message_id=messages[-1].message_id,
                transcript_sha256=transcript_sha256([(m.message_id, m.content) for m in messages]),
            ),
            content=result.content,
            prompt_version=prompt_ref.prompt_version,
            llm_call_id=llm_call_id,
        )
        summaries[phase] = PriorPhaseSummary(phase=phase, content=_content(row))
        if created:
            logger.info(
                "phase_summary_created",
                session_id=str(session_id),
                turn_id=_text(correlation.turn_id),
                phase=phase.value,
                phase_summary_id=str(row.id),
                llm_call_id=_text(llm_call_id),
                prompt_version=prompt_ref.prompt_version,
                facts_kept=result.facts_kept,
                facts_dropped=result.facts_dropped,
            )
        else:
            logger.info(
                "phase_summary_reused",
                session_id=str(session_id),
                phase=phase.value,
                phase_summary_id=str(row.id),
            )
    return tuple(summaries[phase] for phase in plan.completed if phase in summaries)


def _before(earlier: Phase, phase: Phase) -> bool:
    return INTERVIEW_PHASE_ORDER.index(earlier) < INTERVIEW_PHASE_ORDER.index(phase)


def _text(value: uuid.UUID | None) -> str | None:
    return None if value is None else str(value)


def _content(row: PhaseSummaryRow) -> PhaseSummaryContent:
    try:
        return stored_content(row)
    except ValidationError:
        raise StoredDataError("phase_summaries.content failed validation") from None


async def _read_plan(sessionmaker: Sessionmaker, session_id: uuid.UUID) -> _Plan:
    """The session's provider, its completed phases in order, and the stored summaries."""
    async with sessionmaker() as db, db.begin():
        provider = (
            await db.execute(
                select(InterviewSession.provider).where(InterviewSession.id == session_id)
            )
        ).scalar_one()
        exited = set(
            (
                await db.execute(
                    select(PhaseTransition.from_phase).where(
                        PhaseTransition.session_id == session_id
                    )
                )
            ).scalars()
        )
        rows = (
            await db.execute(
                select(PhaseSummaryRow).where(PhaseSummaryRow.session_id == session_id)
            )
        ).scalars()
        stored = {
            Phase(row.phase): PriorPhaseSummary(Phase(row.phase), _content(row)) for row in rows
        }
    completed = tuple(phase for phase in INTERVIEW_PHASE_ORDER if phase.value in exited)
    return _Plan(provider=provider, completed=completed, stored=stored)


async def _phase_messages(
    sessionmaker: Sessionmaker, session_id: uuid.UUID, phase: Phase
) -> list[TranscriptEntry]:
    """The messages of ``phase``'s completed turns, in turn order (A4)."""
    candidate_first = case((Message.role == "candidate", 0), else_=1)
    async with sessionmaker() as db, db.begin():
        rows = await db.execute(
            select(Message.id, Message.role, Message.content)
            .join(Turn, Message.turn_id == Turn.id)
            .where(
                Message.session_id == session_id,
                Turn.session_id == session_id,
                Turn.status == "completed",
                func.coalesce(Turn.phase_at_start, PRE_M02_PHASE) == phase.value,
            )
            .order_by(Turn.seq, candidate_first)
        )
        return [
            TranscriptEntry(
                message_id=message_id,
                role="candidate" if role == "candidate" else "assistant",
                content=content,
                phase=phase.value,
            )
            for message_id, role, content in rows
        ]


async def _summary_call_id(
    sessionmaker: Sessionmaker, correlation: Correlation
) -> uuid.UUID | None:
    """The ``llm_calls`` row of the summary call that just succeeded, if it was recorded.

    The gateway awaits its recorder before it returns, so the row is there
    unless recording failed (then the summary row keeps ``llm_call_id`` null).
    A session runs one turn at a time and its summaries one after the other, so
    the latest succeeded summary call for this correlation is this call's. Two
    runs for the same session at once (never from the turn API) could name the
    other run's call of the same phase; the row itself is still one per phase.
    """
    turn = (
        LlmCall.turn_id.is_(None)
        if correlation.turn_id is None
        else LlmCall.turn_id == correlation.turn_id
    )
    async with sessionmaker() as db:
        return (
            await db.execute(
                select(LlmCall.id)
                .where(
                    LlmCall.session_id == correlation.session_id,
                    turn,
                    LlmCall.task == "summary",
                    LlmCall.status == "succeeded",
                )
                .order_by(LlmCall.finished_at.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
