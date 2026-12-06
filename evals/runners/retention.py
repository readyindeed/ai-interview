"""Runs context retention cases through a decision arm (M03 D15, A18; REA-126).

A ``ContextRetentionCase`` is a synthetic long session: completed phases with
their turns, then the case's ``candidate_message`` as the first turn of the
next phase. The retention experiment (M03-T07) asks what the decision call of
that turn still knows about the earlier phases, in each arm:

* ``context: phase_summaries``: the app's M03 context. The turn first makes the
  summary of every completed phase (D5), then the decision sees the summaries
  and facts.
* ``context: full_history``: the baseline (``evals/runners/full_history.py``).
  No summary call; the decision sees every earlier message verbatim.

Both arms are ``component: decision`` arms: the decision call and the guard,
then the turn is marked ``cancelled`` and nothing is committed. The runtime
turn graph is not changed for the eval (A18).

**Seeding** goes through the app's services, as ``seed_case`` does: for each
completed phase the session's phase column is set directly and the phase's
turns are stored with ``begin_turn`` and ``complete_turn`` (no model call), so
each turn's ``phase_at_start`` is that phase. The phase's exit is a
``phase_transitions`` row naming its last turn, as a committed advance leaves
it, so the reply of that turn opens the next phase (A15). Then the session is
put in the case's current phase, with a phase turn count of 0.

**Fake mode** replays, in order, each completed phase's ``fake_summary`` (its
``$turn:<n>`` placeholders replaced by the stored candidate ids; only the
``phase_summaries`` arm makes these calls) and then one fixed decision
(``FAKE_DECISION``). It checks the wiring, not retention: the fake summaries
keep every seeded fact by construction, and the full history keeps them
trivially.

**What a run records** for the retention evaluators (``evals/evaluators/
retention.py``, REA-57): the decision messages as sent and their
``context_meta``; every completed phase's message ids (candidate and reply);
for the ``phase_summaries`` arm, each stored summary with the item ids of the
call that made it (so the checks can show a summary saw its own phase's raw
messages only, D5); and ``decision_path_ms``, the wall clock of the summary
calls, the decision call and the guard. A18 runs no reply, so the whole-turn
time to the first reply token is not measured here.
"""

import json
import time
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select, update

from app.config import Settings
from app.content.loader import ScenarioCatalog
from app.context.summaries import PhaseSummaryRow
from app.interview import service
from app.interview.domain.decision import ApprovedAction, GuardAdjustment, InterviewDecision
from app.interview.domain.phases import Phase, next_phase
from app.interview.models import InterviewSession, Message, PhaseTransition, Turn
from app.interview.service import Sessionmaker
from app.interview.turn_attempt import TurnAttempt
from app.llm.contracts import ChatMessage, Correlation, ModelConfig
from app.llm.errors import LlmError
from app.observability.models import LlmCall
from app.settings.credentials import CredentialStore
from evals.dataset import ContextRetentionCase
from evals.experiment import Arm
from evals.runners.baseline import CallRecord, read_calls
from evals.runners.decision import decide, gateway_factory

# The decision fake mode plays for every retention case: a plain follow-up
# question with no coverage, valid in every phase.
FAKE_DECISION = json.dumps(
    {
        "intent": "answer",
        "proposed_action": "ask_question",
        "coverage_updates": [],
        "focus_item_id": None,
        "hint_level": 0,
        "assessment_note": "Synthetic decision for a keyless retention run.",
        "response_brief": "Ask the next question of this phase.",
    }
)


@dataclass(frozen=True)
class SeededRetention:
    session_id: uuid.UUID
    provider: str
    model_config: ModelConfig
    # Per completed phase, its candidate message ids in order.
    candidate_ids: dict[str, tuple[str, ...]]


@dataclass(frozen=True)
class SummaryRecord:
    """A stored phase summary, and the context items of the call that made it."""

    phase: str
    # ``llm_calls.id`` of the summary call (``None`` if the row names none).
    llm_call_id: str | None
    # The call's ``context_meta`` item ids, in pack order (empty without one).
    item_ids: tuple[str, ...]
    # ``phase_summaries.content``: ``summary_text`` and ``facts``.
    content: dict[str, Any]


@dataclass(frozen=True)
class RetentionRun:
    """One retention case through one decision arm."""

    case: ContextRetentionCase
    arm: Arm
    session_id: uuid.UUID
    outcome: str
    calls: tuple[CallRecord, ...]
    # The candidate message ids of each completed phase, as stored.
    candidate_ids: dict[str, tuple[str, ...]]
    # The decision call's messages as sent (empty when the call was not built).
    decision_messages: tuple[ChatMessage, ...] = ()
    context_meta: dict[str, object] | None = None
    decision: InterviewDecision | None = None
    approved: ApprovedAction | None = None
    adjustments: tuple[GuardAdjustment, ...] = ()
    # Every completed phase's message ids (candidate and reply), in phase order.
    phase_message_ids: dict[str, tuple[str, ...]] = field(default_factory=dict)
    # The phase_summaries arm's stored summaries, in phase order.
    summaries: tuple[SummaryRecord, ...] = ()
    # Wall clock of the summary calls, the decision call and the guard.
    decision_path_ms: float | None = None


async def seed_retention_case(
    sessionmaker: Sessionmaker,
    *,
    settings: Settings,
    credentials: CredentialStore,
    catalog: ScenarioCatalog,
    provider: str,
    case: ContextRetentionCase,
    workflow_version: str,
) -> SeededRetention:
    """A session with the case's completed phases, now in its current phase."""
    session = await service.create_session(
        sessionmaker,
        catalog=catalog,
        settings=settings,
        credentials=credentials,
        scenario_id=case.scenario_id,
        provider=provider,
    )
    candidate_ids: dict[str, tuple[str, ...]] = {}
    for entry in case.phases:
        await _enter_phase(sessionmaker, session.id, entry.phase)
        ids: list[str] = []
        last_turn: uuid.UUID | None = None
        for turn in entry.turns:
            begun = await service.begin_turn(
                sessionmaker,
                session_id=session.id,
                client_turn_id=uuid.uuid4(),
                content=turn.candidate,
                workflow_version=workflow_version,
            )
            await service.complete_turn(
                sessionmaker,
                turn_id=begun.turn.id,
                attempt=begun.turn.attempt_count,
                expected_state_version=begun.state_version,
                content=turn.assistant,
            )
            ids.append(str(begun.candidate.id))
            last_turn = begun.turn.id
        candidate_ids[entry.phase] = tuple(ids)
        async with sessionmaker() as db, db.begin():
            db.add(
                PhaseTransition(
                    session_id=session.id,
                    turn_id=last_turn,
                    from_phase=entry.phase,
                    to_phase=next_phase(Phase(entry.phase)).value,
                    exit_reason="coverage_met",
                    unmet_item_ids=[],
                    coverage_snapshot={},
                )
            )
    await _enter_phase(sessionmaker, session.id, case.current_phase)
    config = await service.load_llm_config(sessionmaker, session.id)
    return SeededRetention(
        session_id=session.id,
        provider=config.provider,
        model_config=config.model_config,
        candidate_ids=candidate_ids,
    )


async def _enter_phase(sessionmaker: Sessionmaker, session_id: uuid.UUID, phase: str) -> None:
    now = datetime.now(UTC)
    async with sessionmaker() as db, db.begin():
        await db.execute(
            update(InterviewSession)
            .where(InterviewSession.id == session_id)
            .values(
                current_phase=phase,
                phase_started_at=now,
                active_since=now,
                phase_active_ms=0,
                phase_turn_count=0,
            )
        )


def fake_summaries(case: ContextRetentionCase, seeded: SeededRetention) -> list[str]:
    """Each completed phase's fake summary, in phase order, with the stored ids."""
    return [case.fake_summary_json(p.phase, seeded.candidate_ids[p.phase]) for p in case.phases]


async def run_retention_case(
    sessionmaker: Sessionmaker,
    *,
    settings: Settings,
    credentials: CredentialStore,
    catalog: ScenarioCatalog,
    provider: str,
    case: ContextRetentionCase,
    arm: Arm,
) -> RetentionRun:
    """Runs ``case`` through the decision arm ``arm`` in a new session."""
    if arm.component != "decision":
        raise ValueError("a retention case runs through a component: decision arm")
    seeded = await seed_retention_case(
        sessionmaker,
        settings=settings,
        credentials=credentials,
        catalog=catalog,
        provider=provider,
        case=case,
        workflow_version=arm.workflow_version,
    )
    begun = await service.begin_turn(
        sessionmaker,
        session_id=seeded.session_id,
        client_turn_id=uuid.uuid4(),
        content=case.candidate_message,
        workflow_version=arm.workflow_version,
    )
    # The full-history arm makes no summary call, so it never reaches its summaries.
    factory = gateway_factory(
        settings, credentials, arm, [FAKE_DECISION], summaries=fake_summaries(case, seeded)
    )
    correlation = Correlation(
        session_id=seeded.session_id,
        turn_id=begun.turn.id,
        request_id=f"eval:{case.id}:{arm.id}",
    )
    attempt = TurnAttempt(sessionmaker, begun)
    started = time.perf_counter()
    try:
        gateway = factory(seeded.provider, seeded.model_config, attempt.record, None)
        try:
            called = await decide(sessionmaker, arm, begun, gateway, correlation, attempt.attempt)
        except LlmError as error:
            elapsed = (time.perf_counter() - started) * 1000
            return RetentionRun(
                case=case,
                arm=arm,
                session_id=seeded.session_id,
                outcome=f"error:{error.code}",
                calls=await read_calls(sessionmaker, begun.turn.id),
                candidate_ids=seeded.candidate_ids,
                phase_message_ids=await _phase_message_ids(sessionmaker, seeded.session_id, case),
                summaries=await _summaries(sessionmaker, seeded.session_id),
                decision_path_ms=elapsed,
            )
        elapsed = (time.perf_counter() - started) * 1000
    finally:
        # Nothing of a component run is committed (summaries are their own
        # transactions, D5, so they stay).
        await attempt.cancel()
    return RetentionRun(
        case=case,
        arm=arm,
        session_id=seeded.session_id,
        outcome="completed",
        calls=await read_calls(sessionmaker, begun.turn.id),
        candidate_ids=seeded.candidate_ids,
        phase_message_ids=await _phase_message_ids(sessionmaker, seeded.session_id, case),
        summaries=await _summaries(sessionmaker, seeded.session_id),
        decision_path_ms=elapsed,
        decision_messages=tuple(called.prepared.messages),
        context_meta=called.prepared.context_meta,
        decision=called.decision,
        approved=called.approved,
        adjustments=called.adjustments,
    )


async def _phase_message_ids(
    sessionmaker: Sessionmaker, session_id: uuid.UUID, case: ContextRetentionCase
) -> dict[str, tuple[str, ...]]:
    """Each completed phase's message ids, in transcript order (by ``phase_at_start``)."""
    async with sessionmaker() as db:
        rows = await db.execute(
            select(Turn.phase_at_start, Message.id)
            .join(Message, Message.turn_id == Turn.id)
            .where(Turn.session_id == session_id, Turn.status == "completed")
            .order_by(Turn.seq, Message.created_at)
        )
        found = list(rows.all())
    return {
        entry.phase: tuple(str(mid) for phase, mid in found if phase == entry.phase)
        for entry in case.phases
    }


async def _summaries(
    sessionmaker: Sessionmaker, session_id: uuid.UUID
) -> tuple[SummaryRecord, ...]:
    """The session's stored summaries with their calls' context items, in phase order."""
    async with sessionmaker() as db:
        rows = await db.execute(
            select(PhaseSummaryRow, LlmCall.context_meta)
            .outerjoin(LlmCall, LlmCall.id == PhaseSummaryRow.llm_call_id)
            .where(PhaseSummaryRow.session_id == session_id)
            .order_by(PhaseSummaryRow.created_at)
        )
        found = list(rows.all())
    records = []
    for row, meta in found:
        items = (meta or {}).get("items", [])
        records.append(
            SummaryRecord(
                phase=row.phase,
                llm_call_id=None if row.llm_call_id is None else str(row.llm_call_id),
                item_ids=tuple(str(item["item_id"]) for item in items),
                content=dict(row.content),
            )
        )
    return tuple(records)
