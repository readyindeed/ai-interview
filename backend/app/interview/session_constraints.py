"""The ``session_constraints`` repository (M05 D10, D11; REA-63).

Two operations, each inside the caller's transaction:

* ``active_constraint_ids``: read once per turn attempt, at turn start
  (``service.load_turn_inputs``), in activation order. The tool and the decision
  context use this list; neither reads the table again.
* ``add_activation``: called by the turn commit (``turn_commit.commit_turn``) for
  each staged constraint, in the commit transaction. A second activation of the
  same constraint violates ``UNIQUE(session_id, constraint_id)``;
  ``is_duplicate_activation`` recognises that error so the commit can fail the
  turn with ``state_conflict``.

No other code writes the table. A constraint is never deactivated in V1.
"""

import uuid

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.interview.models import ONE_ACTIVATION_PER_CONSTRAINT, SessionConstraint


async def active_constraint_ids(db: AsyncSession, session_id: uuid.UUID) -> tuple[str, ...]:
    """The constraint ids active in ``session_id``, oldest activation first."""
    result = await db.execute(
        select(SessionConstraint.constraint_id)
        .where(SessionConstraint.session_id == session_id)
        .order_by(SessionConstraint.created_at, SessionConstraint.id)
    )
    return tuple(result.scalars())


async def add_activation(
    db: AsyncSession,
    *,
    session_id: uuid.UUID,
    turn_id: uuid.UUID,
    phase: str,
    constraint_id: str,
) -> None:
    """Inserts one activation and flushes it, so a duplicate fails here, by name.

    Raises ``IntegrityError``; ``is_duplicate_activation`` tells the unique
    violation apart from any other.
    """
    db.add(
        SessionConstraint(
            session_id=session_id,
            constraint_id=constraint_id,
            activated_turn_id=turn_id,
            phase=phase,
        )
    )
    await db.flush()


def is_duplicate_activation(exc: IntegrityError) -> bool:
    """True when ``exc`` comes from ``UNIQUE(session_id, constraint_id)``.

    asyncpg's exception (the DBAPI error's cause) names the violated constraint.
    """
    cause = getattr(exc.orig, "__cause__", None)
    return getattr(cause, "constraint_name", None) == ONE_ACTIVATION_PER_CONSTRAINT
