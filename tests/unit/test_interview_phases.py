"""Phases, the one transition map and the phase limits (M02 D1, D5; module spec §2, §4)."""

from itertools import pairwise, product

import pytest

from app.content.schemas import INTERVIEW_PHASES, PhaseConfigs
from app.interview.domain.phases import (
    DEFAULT_LIMITS,
    INTERVIEW_PHASE_ORDER,
    NEXT_PHASE,
    IllegalTransitionError,
    Phase,
    PhaseLimits,
    content_phase,
    is_legal_transition,
    next_phase,
    phase_limits,
    require_legal_transition,
)
from tests.interview_domain_fixtures import snapshot

ORDER = [
    Phase.PROBLEM_INTRODUCTION,
    Phase.REQUIREMENTS_CLARIFICATION,
    Phase.CAPACITY_ESTIMATION,
    Phase.HIGH_LEVEL_DESIGN,
    Phase.DEEP_DIVE,
    Phase.TRADEOFFS_WRAPUP,
    Phase.COMPLETED,
]


def test_seven_phases_in_order() -> None:
    assert list(Phase) == ORDER
    assert [p.value for p in Phase][-1] == "completed"


def test_phase_agrees_with_the_content_phases() -> None:
    # Spec §2: Phase is the content's six interview phases plus `completed`.
    assert tuple(p.value for p in INTERVIEW_PHASE_ORDER) == INTERVIEW_PHASES
    assert [*INTERVIEW_PHASE_ORDER, Phase.COMPLETED] == ORDER


def test_next_phase_is_the_following_phase() -> None:
    assert dict(NEXT_PHASE) == dict(pairwise(ORDER))
    for current, following in pairwise(ORDER):
        assert next_phase(current) is following


def test_completed_has_no_next_phase() -> None:
    assert Phase.COMPLETED not in NEXT_PHASE
    with pytest.raises(IllegalTransitionError):
        next_phase(Phase.COMPLETED)


@pytest.mark.parametrize(("source", "target"), list(product(ORDER, ORDER)))
def test_every_pair_of_phases(source: Phase, target: Phase) -> None:
    """Exactly the six forward steps are legal: no skip, no backtrack, no stay,
    nothing out of `completed`."""
    legal = ORDER.index(target) == ORDER.index(source) + 1
    assert is_legal_transition(source, target) is legal
    if legal:
        require_legal_transition(source, target)
    else:
        with pytest.raises(IllegalTransitionError):
            require_legal_transition(source, target)


def test_content_phase_refuses_completed() -> None:
    assert content_phase(Phase.DEEP_DIVE) == "deep_dive"
    with pytest.raises(ValueError, match="completed"):
        content_phase(Phase.COMPLETED)


# --- Limits (D5) -------------------------------------------------------------------------


def test_default_limits() -> None:
    assert {p.value: (lim.max_turns, lim.soft_target_s) for p, lim in DEFAULT_LIMITS.items()} == {
        "problem_introduction": (3, 180),
        "requirements_clarification": (8, 480),
        "capacity_estimation": (6, 420),
        "high_level_design": (10, 720),
        "deep_dive": (12, 900),
        "tradeoffs_wrapup": (6, 300),
    }


def test_limits_default_when_the_scenario_sets_none() -> None:
    phases = snapshot().scenario.phases
    for phase in INTERVIEW_PHASE_ORDER:
        assert phase_limits(phases, phase) == DEFAULT_LIMITS[phase]


def test_scenario_overrides_each_limit_separately() -> None:
    phases = snapshot().scenario.phases
    data = phases.model_dump()
    data["deep_dive"]["max_turns"] = 4
    data["tradeoffs_wrapup"]["soft_target_s"] = 60
    overridden = PhaseConfigs.model_validate(data, strict=False)
    assert phase_limits(overridden, Phase.DEEP_DIVE) == PhaseLimits(max_turns=4, soft_target_s=900)
    assert phase_limits(overridden, Phase.TRADEOFFS_WRAPUP) == PhaseLimits(
        max_turns=6, soft_target_s=60
    )


def test_completed_has_no_limits() -> None:
    with pytest.raises(ValueError, match="completed"):
        phase_limits(snapshot().scenario.phases, Phase.COMPLETED)
