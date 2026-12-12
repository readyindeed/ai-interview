"""Session lifecycle: pause, resume, finish and the state view (M02 D2, D5, D7, D12).

The lifecycle (``active | paused | completed``) is separate from the phase.
Each change runs in one short transaction:

1. ``SELECT ... FOR UPDATE`` on the session row, so it serialises with turn
   start, turn commit and other lifecycle calls;
2. the checks below, in the order of module spec §11: ``session_not_found``,
   ``session_outdated``, ``session_completed``, ``session_paused``,
   ``turn_in_progress``, ``state_conflict``;
3. a compare-and-set on ``state_version``: the update matches only the
   expected version and increments it. Zero rows is ``state_conflict``.

**Time.** Only active time counts (D5). ``phase_active_ms`` holds the current
phase's active time up to the last pause; ``active_since`` is set exactly while
the session is active. The caller passes ``now``, so tests control the clock.

**Early finish** is the one phase change outside ``NEXT_PHASE``: any interview
phase -> ``completed``, with ``exit_reason = early_finish``, written only here
(module spec §2). It records the unmet required items of the phase where the
interview stopped. Finishing makes no LLM call and creates no report: reports
are requested separately (M06).
"""

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import ValidationError
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.content.projection import ScenarioSnapshot
from app.interview.domain.phases import Phase, content_phase
from app.interview.domain.state import (
    DomainState,
    SessionStateView,
    active_ms,
    build_state_view,
    unmet_required_ids,
)
from app.interview.models import InterviewSession, PhaseTransition, Turn
from app.interview.service import (
    InterviewError,
    Sessionmaker,
    StoredDataError,
    require_current_snapshot,
)


async def get_state(
    sessionmaker: Sessionmaker, session_id: uuid.UUID, *, now: datetime
) -> SessionStateView:
    """The session's state at ``now``.

    The row and its transitions are read in one transaction under a shared row
    lock: every writer holds ``FOR UPDATE`` on the row while it changes either,
    so the view never mixes a state from before a change with transitions from
    after it.
    """
    async with sessionmaker() as db, db.begin():
        row = await _session(db, session_id, lock="share")
        return await state_view(db, row, now)


async def pause(
    sessionmaker: Sessionmaker,
    *,
    session_id: uuid.UUID,
    expected_state_version: int,
    now: datetime,
) -> SessionStateView:
    """``active`` -> ``paused``. Banks the running interval in ``phase_active_ms``."""
    async with sessionmaker() as db, db.begin():
        row = await _session(db, session_id, lock="update")
        _refuse_completed(row)
        if row.status == "paused":
            raise InterviewError("session_paused")
        await _refuse_running_turn(db, session_id)
        row = await _compare_and_set(
            db,
            row,
            expected_state_version,
            status="paused",
            phase_active_ms=active_ms(row.phase_active_ms, row.active_since, now),
            active_since=None,
        )
        return await state_view(db, row, now)


async def resume(
    sessionmaker: Sessionmaker,
    *,
    session_id: uuid.UUID,
    expected_state_version: int,
    now: datetime,
) -> SessionStateView:
    """``paused`` -> ``active``. The clock runs again from ``now``."""
    async with sessionmaker() as db, db.begin():
        row = await _session(db, session_id, lock="update")
        _refuse_completed(row)
        # Q7/P13: resuming a session that is not paused means the client's
        # view is stale; the fix is the same as for a stale version.
        if row.status != "paused":
            raise InterviewError("state_conflict")
        await _refuse_running_turn(db, session_id)
        row = await _compare_and_set(
            db, row, expected_state_version, status="active", active_since=now
        )
        return await state_view(db, row, now)


async def finish(
    sessionmaker: Sessionmaker,
    *,
    session_id: uuid.UUID,
    expected_state_version: int,
    now: datetime,
) -> SessionStateView:
    """``active | paused`` -> ``completed`` with ``completion_kind = early_finish``.

    Writes one ``phase_transitions`` row from the current phase, with that
    phase's unmet required items, its coverage and its active time (REA-144).
    Phases never reached get no row. The phase counters are reset, as on every
    phase change.
    """
    async with sessionmaker() as db, db.begin():
        row = await _session(db, session_id, lock="update")
        _refuse_completed(row)
        await _refuse_running_turn(db, session_id)
        phase = Phase(row.current_phase)
        statuses = _domain_state(row).statuses(phase)
        config = _snapshot(row).scenario.phases.for_phase(content_phase(phase))
        # Read before the reset below; paused time is not in it (D5).
        ended_ms = active_ms(row.phase_active_ms, row.active_since, now)
        row = await _compare_and_set(
            db,
            row,
            expected_state_version,
            status="completed",
            completion_kind="early_finish",
            completed_at=now,
            current_phase=Phase.COMPLETED.value,
            phase_started_at=now,
            phase_turn_count=0,
            phase_active_ms=0,
            active_since=None,
        )
        db.add(
            PhaseTransition(
                session_id=session_id,
                turn_id=None,
                from_phase=phase.value,
                to_phase=Phase.COMPLETED.value,
                exit_reason="early_finish",
                unmet_item_ids=unmet_required_ids(config, statuses),
                coverage_snapshot=statuses,
                active_ms=ended_ms,
            )
        )
        await db.flush()
        return await state_view(db, row, now)


# --- Helpers ----------------------------------------------------------------------------


async def _session(
    db: AsyncSession, session_id: uuid.UUID, *, lock: Literal["share", "update"]
) -> InterviewSession:
    query = select(InterviewSession).where(InterviewSession.id == session_id)
    query = query.with_for_update(read=lock == "share")
    row = (await db.execute(query)).scalar_one_or_none()
    if row is None:
        raise InterviewError("session_not_found")
    # P3: a version 1 snapshot has no checklists; the session only stays readable.
    require_current_snapshot(row)
    return row


def _refuse_completed(row: InterviewSession) -> None:
    if row.status == "completed":
        raise InterviewError("session_completed")


async def _refuse_running_turn(db: AsyncSession, session_id: uuid.UUID) -> None:
    running = await db.execute(
        select(Turn.id).where(Turn.session_id == session_id, Turn.status == "running").limit(1)
    )
    if running.first() is not None:
        raise InterviewError("turn_in_progress")


async def _compare_and_set(
    db: AsyncSession, row: InterviewSession, expected_state_version: int, **values: Any
) -> InterviewSession:
    """D7: writes ``values`` only if the session is still at the expected
    version, and increments it. Under the row lock a mismatch is already
    visible on ``row``; the ``WHERE`` keeps the rule in the statement itself."""
    if row.state_version != expected_state_version:
        raise InterviewError("state_conflict")
    updated = (
        await db.execute(
            update(InterviewSession)
            .where(
                InterviewSession.id == row.id,
                InterviewSession.state_version == expected_state_version,
            )
            .values(
                **values,
                state_version=InterviewSession.state_version + 1,
                updated_at=func.now(),
            )
            .returning(InterviewSession)
            .execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()
    if updated is None:
        raise InterviewError("state_conflict")
    return updated


def _snapshot(row: InterviewSession) -> ScenarioSnapshot:
    try:
        return ScenarioSnapshot.model_validate(row.scenario_snapshot)
    except ValidationError:
        raise StoredDataError("interview_sessions.scenario_snapshot failed validation") from None


def _domain_state(row: InterviewSession) -> DomainState:
    try:
        return DomainState.model_validate(row.domain_state)
    except ValidationError:
        raise StoredDataError("interview_sessions.domain_state failed validation") from None


async def state_view(db: AsyncSession, row: InterviewSession, now: datetime) -> SessionStateView:
    """The ``SessionStateView`` of ``row`` at ``now``, read inside the caller's
    transaction, so it sees that transaction's own transition rows. Also used by
    the turn commit (``turn_commit``)."""
    rows = await db.execute(
        select(PhaseTransition.from_phase, PhaseTransition.exit_reason).where(
            PhaseTransition.session_id == row.id
        )
    )
    try:
        return build_state_view(
            status=row.status,
            completion_kind=row.completion_kind,
            current_phase=Phase(row.current_phase),
            phase_turn_count=row.phase_turn_count,
            phase_active_ms=row.phase_active_ms,
            active_since=row.active_since,
            state_version=row.state_version,
            exit_reasons={Phase(from_phase): reason for from_phase, reason in rows},
            phases=_snapshot(row).scenario.phases,
            now=now,
        )
    except ValidationError:
        raise StoredDataError("interview_sessions state failed validation") from None
