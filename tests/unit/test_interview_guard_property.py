"""Property-style test of the guard (module spec §8, "Property").

With any parseable decision and any reachable state, the guard names either no
transition or exactly ``current_phase -> NEXT_PHASE[current_phase]``. Random
decisions drive whole simulated sessions, so the states are reachable ones:
each turn's approved action is applied the way the turn commit will (T04).

``random.Random`` with fixed seeds keeps the run deterministic and needs no new
dependency.
"""

import random
from typing import Any, get_args

import pytest

from app.interview.domain.decision import Intent, ProposedAction
from app.interview.domain.guards import GuardState, guard
from app.interview.domain.phases import NEXT_PHASE, Phase, content_phase, phase_limits
from app.interview.domain.state import DomainState
from tests.interview_domain_fixtures import decision, snapshot, turn_scenario

INTENTS: tuple[str, ...] = get_args(Intent.__value__)
ACTIONS: tuple[str, ...] = get_args(ProposedAction.__value__)
STATUSES = ("met", "partial", "not_met")
ALL_ITEM_IDS = [
    item.id
    for phase in ("problem_introduction", "requirements_clarification", "deep_dive")
    for item in snapshot().scenario.phases.for_phase(phase).checklist  # type: ignore[arg-type]
]


def _random_decision(rng: random.Random, item_ids: list[str], message_ids: list[str]) -> Any:
    updates = [
        {
            "item_id": rng.choice([*item_ids, *ALL_ITEM_IDS, "made-up"]),
            "status": rng.choice(STATUSES),
            "evidence_message_ids": rng.sample(
                [*message_ids, "foreign", "x"], k=rng.randint(0, min(3, len(message_ids) + 2))
            ),
        }
        for _ in range(rng.randint(0, 5))
    ]
    return decision(
        intent=rng.choice(INTENTS),
        proposed_action=rng.choice(ACTIONS),
        coverage_updates=updates,
        focus_item_id=rng.choice([None, "made-up", *item_ids]),
        hint_level=rng.choice((0, 1, 2)),
    )


@pytest.mark.parametrize("seed", range(40))
def test_random_decisions_never_produce_an_illegal_phase(seed: int) -> None:
    rng = random.Random(seed)  # noqa: S311  # test data, not security
    snap = turn_scenario()
    phase = Phase.PROBLEM_INTRODUCTION
    turns = 0
    domain = DomainState()
    messages: list[str] = []
    for turn in range(200):
        if phase is Phase.COMPLETED:
            break
        messages.append(f"msg-{turn}")
        config = snap.phases.for_phase(content_phase(phase))
        item_ids = [item.id for item in config.checklist]
        state = GuardState(
            current_phase=phase,
            phase_turn_count=turns,
            domain_state=domain,
            candidate_message_ids=frozenset(messages),
        )
        result = guard(_random_decision(rng, item_ids, messages), state, snap)
        approved = result.approved

        if approved.action == "advance_phase":
            assert approved.from_phase is phase
            assert approved.to_phase is NEXT_PHASE[phase]
            assert approved.exit_reason is not None
        else:
            assert (approved.from_phase, approved.to_phase, approved.exit_reason) == (
                None,
                None,
                None,
            )
            assert turns + 1 < phase_limits(snap.phases, phase).max_turns
        assert approved.focus_item_id in {None, *item_ids}
        assert {u.item_id for u in approved.coverage_updates} <= set(item_ids)
        assert domain.hints_used_in(phase) <= 2

        before = domain.statuses(phase)
        domain = domain.after_turn(phase, approved)
        order = {"not_met": 0, "partial": 1, "met": 2}
        for item, status in before.items():
            assert order[domain.status(phase, item)] >= order[status]  # monotonic

        if approved.to_phase is not None:
            phase, turns, messages = approved.to_phase, 0, []
        else:
            turns += 1
    # The turn limits guarantee the end: at most 45 turns with the D5 defaults.
    assert phase is Phase.COMPLETED
