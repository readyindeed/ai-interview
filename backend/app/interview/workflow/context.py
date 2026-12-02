"""What one decision-first turn knows before its calls: the ``ContextAssembler`` port (M02 D8).

The turn graph asks a ``ContextAssembler`` for a ``TurnContext`` and never
reads the database itself. **Context provides the mechanism; the workflow
selects the information policy** (architecture): ``TurnContext`` holds the
turn's facts, and ``prompts`` decides what each call may see of them.

M02 uses ``FullTranscriptAssembler``: the whole D6 history, unsummarised. M03
replaces it (summaries, token budgets) behind the same port.
"""

import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from app.content.projection import ScenarioSnapshot
from app.interview import service
from app.interview.domain.guards import GuardState
from app.interview.domain.phases import Phase, PhaseLimits, phase_limits
from app.interview.domain.state import DomainState, active_ms
from app.interview.service import Sessionmaker, TranscriptEntry, TurnInputs


@dataclass(frozen=True)
class TurnContext:
    session_id: uuid.UUID
    turn_id: uuid.UUID
    candidate_message_id: uuid.UUID
    snapshot: ScenarioSnapshot
    phase: Phase
    phase_turn_count: int
    limits: PhaseLimits
    # D5: only informs the decision; nothing closes because time passed.
    over_soft_target: bool
    domain_state: DomainState
    transcript: tuple[TranscriptEntry, ...]
    evidence_message_ids: frozenset[str]

    def guard_state(self) -> GuardState:
        return GuardState(
            current_phase=self.phase,
            phase_turn_count=self.phase_turn_count,
            domain_state=self.domain_state,
            candidate_message_ids=self.evidence_message_ids,
        )

    def phase_messages(self) -> tuple[TranscriptEntry, ...]:
        """The transcript messages of the current phase, in order."""
        return tuple(entry for entry in self.transcript if entry.phase == self.phase)


class ContextAssembler(Protocol):
    async def assemble(self, *, turn_id: uuid.UUID, now: datetime) -> TurnContext:
        """The context of a running turn at ``now``."""
        ...


def build_turn_context(inputs: TurnInputs, *, now: datetime) -> TurnContext:
    """``inputs`` as a ``TurnContext``. Raises ``ValueError`` for a completed
    session, which takes no turns (it has no phase limits)."""
    phase = Phase(inputs.current_phase)
    limits = phase_limits(inputs.snapshot.scenario.phases, phase)
    elapsed_s = active_ms(inputs.phase_active_ms, inputs.active_since, now) // 1000
    return TurnContext(
        session_id=inputs.session_id,
        turn_id=inputs.turn_id,
        candidate_message_id=inputs.candidate_message_id,
        snapshot=inputs.snapshot,
        phase=phase,
        phase_turn_count=inputs.phase_turn_count,
        limits=limits,
        over_soft_target=elapsed_s > limits.soft_target_s,
        domain_state=inputs.domain_state,
        transcript=tuple(inputs.transcript),
        evidence_message_ids=inputs.evidence_message_ids,
    )


class FullTranscriptAssembler:
    """M02: the full transcript (D8), read in one transaction."""

    def __init__(self, sessionmaker: Sessionmaker) -> None:
        self._sessionmaker = sessionmaker

    async def assemble(self, *, turn_id: uuid.UUID, now: datetime) -> TurnContext:
        inputs = await service.load_turn_inputs(self._sessionmaker, turn_id=turn_id)
        return build_turn_context(inputs, now=now)
