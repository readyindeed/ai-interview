"""Builders for the interview domain tests: a real scenario snapshot, the turn's
view of it (``TurnProjection``, which the guards take) and decisions.

The snapshot comes from the repository's ``url-shortener`` content, so the tests
use the same checklists and hints a real session would.
"""

from functools import cache
from typing import Any

from app.content.loader import CONTENT_DIR, load_scenario
from app.content.projection import ScenarioSnapshot, TurnProjection
from app.interview.domain.decision import InterviewDecision
from tests.content_fixtures import SCENARIO_ID


@cache
def snapshot() -> ScenarioSnapshot:
    return ScenarioSnapshot.from_scenario(load_scenario(CONTENT_DIR / "scenarios" / SCENARIO_ID))


@cache
def turn_scenario() -> TurnProjection:
    """The turn's view of ``snapshot()``: no rubric, no reference design."""
    return TurnProjection.from_snapshot(snapshot())


def turn_scenario_with(
    *, phases: dict[str, Any] | None = None, hints: list[Any] | None = None
) -> TurnProjection:
    """``turn_scenario()`` with ``scenario.phases`` entries or ``hints`` replaced."""
    data = snapshot().model_dump(mode="json")
    if phases is not None:
        data["scenario"]["phases"].update(phases)
    if hints is not None:
        data["hints"]["hints"] = hints
    return TurnProjection.from_snapshot(ScenarioSnapshot.model_validate(data, strict=False))


def decision(**overrides: Any) -> InterviewDecision:
    """A valid decision: an answer that asks the next question, no updates."""
    values: dict[str, Any] = {
        "intent": "answer",
        "proposed_action": "ask_question",
        "coverage_updates": [],
        "focus_item_id": None,
        "hint_level": 0,
        "assessment_note": "note",
        "response_brief": "brief",
    }
    values.update(overrides)
    return InterviewDecision.model_validate(values)


def update(item_id: str, status: str, *evidence: str) -> dict[str, Any]:
    return {"item_id": item_id, "status": status, "evidence_message_ids": list(evidence)}
