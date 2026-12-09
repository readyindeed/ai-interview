"""What one decision-first turn knows before its calls: the ``ContextAssembler`` port (M02 D8).

The turn graph asks a ``ContextAssembler`` for a ``TurnContext`` and never
reads the database itself. **Context provides the mechanism; the workflow
selects the information policy** (architecture): ``TurnContext`` holds the
turn's facts, and ``prompts`` decides what each call may see of them.

M03 (REA-31) replaced the M02 full-transcript assembler behind the same port:
``app.interview.workflow.packing.SummarizedContextAssembler`` reads the turn's
inputs and makes the summaries of completed phases that still lack one
(``TurnContext.summaries``). Which of it each call sees, and within which
budget, is the information policy (``app.interview.context_policy``) and the
D10 compression, applied when each call is prepared.
"""

import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from app.content.projection import TurnProjection
from app.context.summaries import PhaseSummaryContent
from app.interview.domain.guards import GuardState
from app.interview.domain.phases import Phase, PhaseLimits, phase_limits
from app.interview.domain.state import DomainState, active_ms
from app.interview.service import TranscriptEntry, TurnCanvas, TurnInputs


@dataclass(frozen=True)
class PriorPhaseSummary:
    """The committed summary of a completed phase (``phase_summaries``, M03-T02)."""

    phase: Phase
    content: PhaseSummaryContent


@dataclass(frozen=True)
class TurnContext:
    session_id: uuid.UUID
    turn_id: uuid.UUID
    candidate_message_id: uuid.UUID
    # The scenario as the turn may see it: no rubric, no reference design (M03 A17).
    scenario: TurnProjection
    phase: Phase
    phase_turn_count: int
    limits: PhaseLimits
    # D5: only informs the decision; nothing closes because time passed.
    over_soft_target: bool
    domain_state: DomainState
    transcript: tuple[TranscriptEntry, ...]
    # Module spec §8: the candidate messages the decision sees. From M03 on the
    # turn graph sets them from the decision pack it sends (A5), so a message the
    # P2 compression elided is not evidence for that turn.
    evidence_message_ids: frozenset[str]
    # The summaries of the completed phases, in phase order (M03 D5).
    summaries: tuple[PriorPhaseSummary, ...] = ()
    # The frozen canvas revision of this turn (M04 D10); ``None`` before M04.
    canvas: TurnCanvas | None = None
    # M05 D10: the constraints active in the session at turn start, oldest first.
    active_constraint_ids: tuple[str, ...] = ()

    def guard_state(self) -> GuardState:
        return GuardState(
            current_phase=self.phase,
            phase_turn_count=self.phase_turn_count,
            domain_state=self.domain_state,
            candidate_message_ids=self.evidence_message_ids,
        )

    def phase_messages(self) -> tuple[TranscriptEntry, ...]:
        """The transcript messages of the current phase, in order.

        A message is in the current phase when its turn started in it, or when
        it is the reply that opened it (M03 A15, REA-125): the advancing turn's
        reply asks this phase's opening question, though its turn started in
        the phase before. Only the packs read this; the stored tag and the
        summary input of the phase before are unchanged.
        """
        return tuple(
            entry
            for entry in self.transcript
            if entry.phase == self.phase or entry.opens_phase == self.phase
        )


class ContextAssembler(Protocol):
    async def assemble(self, *, turn_id: uuid.UUID, now: datetime) -> TurnContext:
        """The context of a running turn at ``now``."""
        ...


def build_turn_context(inputs: TurnInputs, *, now: datetime) -> TurnContext:
    """``inputs`` as a ``TurnContext``. Raises ``ValueError`` for a completed
    session, which takes no turns (it has no phase limits)."""
    phase = Phase(inputs.current_phase)
    limits = phase_limits(inputs.scenario.phases, phase)
    elapsed_s = active_ms(inputs.phase_active_ms, inputs.active_since, now) // 1000
    return TurnContext(
        session_id=inputs.session_id,
        turn_id=inputs.turn_id,
        candidate_message_id=inputs.candidate_message_id,
        scenario=inputs.scenario,
        phase=phase,
        phase_turn_count=inputs.phase_turn_count,
        limits=limits,
        over_soft_target=elapsed_s > limits.soft_target_s,
        domain_state=inputs.domain_state,
        transcript=tuple(inputs.transcript),
        evidence_message_ids=inputs.evidence_message_ids,
        canvas=inputs.canvas,
        active_constraint_ids=inputs.active_constraint_ids,
    )
