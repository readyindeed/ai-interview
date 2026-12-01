"""Interview phases, the one transition map and the phase limits (M02 D1, D5).

``NEXT_PHASE`` is the only source of legal transitions: each interview phase
moves to the next one, and ``completed`` moves nowhere. No skipping, no
backtracking. The one exception, early finish (any interview phase ->
``completed``), is written only by the lifecycle service (module spec §2).
"""

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from types import MappingProxyType
from typing import cast

from app.content.schemas import INTERVIEW_PHASES, InterviewPhase, PhaseConfigs


class Phase(StrEnum):
    PROBLEM_INTRODUCTION = "problem_introduction"
    REQUIREMENTS_CLARIFICATION = "requirements_clarification"
    CAPACITY_ESTIMATION = "capacity_estimation"
    HIGH_LEVEL_DESIGN = "high_level_design"
    DEEP_DIVE = "deep_dive"
    TRADEOFFS_WRAPUP = "tradeoffs_wrapup"
    COMPLETED = "completed"


# The six phases that have turns, in order. A test checks that they match the
# content's ``INTERVIEW_PHASES``.
INTERVIEW_PHASE_ORDER: tuple[Phase, ...] = tuple(p for p in Phase if p is not Phase.COMPLETED)

NEXT_PHASE: Mapping[Phase, Phase] = MappingProxyType(
    dict(zip(INTERVIEW_PHASE_ORDER, (*INTERVIEW_PHASE_ORDER[1:], Phase.COMPLETED), strict=True))
)


class IllegalTransitionError(ValueError):
    """A phase change that ``NEXT_PHASE`` does not allow."""


def next_phase(phase: Phase) -> Phase:
    try:
        return NEXT_PHASE[phase]
    except KeyError:
        raise IllegalTransitionError(f"{phase} has no next phase") from None


def is_legal_transition(from_phase: Phase, to_phase: Phase) -> bool:
    return NEXT_PHASE.get(from_phase) is to_phase


def require_legal_transition(from_phase: Phase, to_phase: Phase) -> None:
    if not is_legal_transition(from_phase, to_phase):
        raise IllegalTransitionError(f"illegal transition {from_phase} -> {to_phase}")


def content_phase(phase: Phase) -> InterviewPhase:
    """``phase`` as the content's phase id. ``completed`` has no content."""
    if phase.value not in INTERVIEW_PHASES:
        raise ValueError(f"{phase} is not an interview phase")
    return cast(InterviewPhase, str(phase))


@dataclass(frozen=True)
class PhaseLimits:
    max_turns: int
    soft_target_s: int


# D5. Decided, not measured: re-validate after the first real sessions.
DEFAULT_LIMITS: Mapping[Phase, PhaseLimits] = MappingProxyType(
    {
        Phase.PROBLEM_INTRODUCTION: PhaseLimits(max_turns=3, soft_target_s=180),
        Phase.REQUIREMENTS_CLARIFICATION: PhaseLimits(max_turns=8, soft_target_s=480),
        Phase.CAPACITY_ESTIMATION: PhaseLimits(max_turns=6, soft_target_s=420),
        Phase.HIGH_LEVEL_DESIGN: PhaseLimits(max_turns=10, soft_target_s=720),
        Phase.DEEP_DIVE: PhaseLimits(max_turns=12, soft_target_s=900),
        Phase.TRADEOFFS_WRAPUP: PhaseLimits(max_turns=6, soft_target_s=300),
    }
)


def phase_limits(phases: PhaseConfigs, phase: Phase) -> PhaseLimits:
    """The effective limits of ``phase``: the scenario's override, else the default.

    ``phases`` comes from the session's snapshot, so a content edit never
    changes a running session.
    """
    config = phases.for_phase(content_phase(phase))
    default = DEFAULT_LIMITS[phase]
    return PhaseLimits(
        max_turns=config.max_turns or default.max_turns,
        soft_target_s=config.soft_target_s or default.soft_target_s,
    )
