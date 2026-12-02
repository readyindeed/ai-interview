"""The decision-first turn commit: one transaction, only on success (M02 D6, D7; REA-23).

The turn graph's ``commit`` node calls ``commit_turn`` once the reply has
streamed in full. Everything the turn changes is written in **one** short
transaction, so either all of it is part of the session or none of it is:

1. lock the session row, then the turn (``service.lock_running_turn``); refuse a
   turn that is no longer this attempt's (``turn_not_running``) or a session
   whose ``state_version`` moved since Tx1 (``state_conflict``);
2. apply the approved coverage updates and hint count to ``domain_state``
   (``DomainState.after_turn``) and count the turn in ``phase_turn_count``;
3. on an approved advance: write the ``phase_transitions`` row (exit reason,
   unmet required items, the phase's coverage at exit), move ``current_phase``
   and restart the phase counters and clock. Leaving ``tradeoffs_wrapup``
   completes the session in ``full``;
4. compare-and-set ``state_version`` (``service.compare_and_set_version``);
5. insert the assistant message, mark the turn ``completed`` and store the
   decision record (``turns.decision``);
6. read the ``SessionStateView`` inside the same transaction.

Any exception in these steps rolls the transaction back; the runner then marks
the turn ``failed``. The row lock exists only inside this transaction: nothing
is locked while the model streams (D7). Events are not sent from here: the
runner sends ``phase_changed`` and ``session_state`` after this function
returned, that is after the commit (D11).

**Time.** ``now`` comes from the caller's clock (approved 2026-12-02), as for the
lifecycle calls, so both measure phase time on the same clock and tests can fix it.
"""

import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from pydantic import ValidationError
from sqlalchemy import func, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.interview.domain.decision import (
    DECISION_SCHEMA_VERSION,
    ApprovedAction,
    TurnDecisionRecord,
    TurnExitReason,
)
from app.interview.domain.phases import Phase
from app.interview.domain.state import DomainState, SessionStateView
from app.interview.lifecycle import state_view
from app.interview.models import Message, PhaseTransition, Turn
from app.interview.service import (
    Sessionmaker,
    StoredDataError,
    compare_and_set_version,
    lock_running_turn,
)


@dataclass(frozen=True)
class PhaseChange:
    from_phase: Phase
    to_phase: Phase
    exit_reason: TurnExitReason
    unmet_count: int


@dataclass(frozen=True)
class CommittedTurn:
    """What the runner announces once the commit has returned."""

    assistant_message_id: uuid.UUID
    state_version: int
    phase_change: PhaseChange | None
    state: SessionStateView


async def commit_turn(
    sessionmaker: Sessionmaker,
    *,
    turn_id: uuid.UUID,
    attempt: int,
    expected_state_version: int,
    reply: str,
    record: TurnDecisionRecord,
    now: datetime,
) -> CommittedTurn:
    """Commits a completed decision-first turn (see the module docstring).

    Raises ``InterviewError`` with ``turn_not_running`` or ``state_conflict``;
    any other exception is a bug or a database failure. Nothing is written in
    either case.
    """
    approved = record.approved
    async with sessionmaker() as db, db.begin():
        session, turn = await lock_running_turn(
            db, turn_id=turn_id, attempt=attempt, expected_state_version=expected_state_version
        )
        phase = Phase(session.current_phase)
        if session.status != "active":
            # Tx1 refuses paused and completed sessions and every status change
            # bumps the version, so the check above already caught this.
            raise RuntimeError("a turn commit found a session that is not active")
        if approved.from_phase is not None and approved.from_phase is not phase:
            raise RuntimeError("the approved advance does not start at the current phase")

        try:
            domain_state = DomainState.model_validate(session.domain_state)
        except ValidationError:
            raise StoredDataError("interview_sessions.domain_state failed validation") from None
        after = domain_state.after_turn(phase, approved)
        values: dict[str, Any] = {
            "domain_state": after.model_dump(mode="json"),
            "phase_turn_count": session.phase_turn_count + 1,
        }

        change: PhaseChange | None = None
        if approved.action == "advance_phase":
            change = _advance(db, session.id, turn.id, phase, approved, after)
            values.update(_phase_values(change.to_phase, now))

        updated = await compare_and_set_version(db, session.id, expected_state_version, **values)
        assistant = Message(session_id=session.id, turn_id=turn.id, role="assistant", content=reply)
        db.add(assistant)
        await db.execute(
            update(Turn)
            .where(Turn.id == turn.id)
            .values(
                status="completed",
                decision=record.model_dump(mode="json"),
                decision_schema_version=DECISION_SCHEMA_VERSION,
                finished_at=func.now(),
                updated_at=func.now(),
            )
        )
        await db.flush()
        view = await state_view(db, updated, now)
    return CommittedTurn(
        assistant_message_id=assistant.id,
        state_version=updated.state_version,
        phase_change=change,
        state=view,
    )


def _advance(
    db: AsyncSession,
    session_id: uuid.UUID,
    turn_id: uuid.UUID,
    phase: Phase,
    approved: ApprovedAction,
    after: DomainState,
) -> PhaseChange:
    """Stages the ``phase_transitions`` row of an approved advance (D6, spec §9).

    The unmet items are the guard's: the required items of ``phase`` not ``met``
    after this turn's updates. The coverage snapshot is the phase's coverage at
    exit, this turn included.
    """
    if approved.to_phase is None or approved.exit_reason is None:
        raise RuntimeError("an approved advance has no target phase or exit reason")
    db.add(
        PhaseTransition(
            session_id=session_id,
            turn_id=turn_id,
            from_phase=phase.value,
            to_phase=approved.to_phase.value,
            exit_reason=approved.exit_reason,
            unmet_item_ids=list(approved.unmet_item_ids),
            coverage_snapshot=after.statuses(phase),
        )
    )
    return PhaseChange(
        from_phase=phase,
        to_phase=approved.to_phase,
        exit_reason=approved.exit_reason,
        unmet_count=len(approved.unmet_item_ids),
    )


def _phase_values(to_phase: Phase, now: datetime) -> dict[str, Any]:
    """The session columns of a phase change (spec §4): the counters restart.

    A move to another interview phase restarts its clock at ``now``. Leaving
    ``tradeoffs_wrapup`` completes the session in ``full`` (D2) and stops the
    clock: ``ck_sessions_lifecycle`` allows ``active_since`` only while the
    session is active (approved 2026-12-02, spec §4).
    """
    values: dict[str, Any] = {
        "current_phase": to_phase.value,
        "phase_turn_count": 0,
        "phase_started_at": now,
        "phase_active_ms": 0,
    }
    if to_phase is Phase.COMPLETED:
        values.update(
            status="completed", completion_kind="full", completed_at=now, active_since=None
        )
    else:
        values["active_since"] = now
    return values
