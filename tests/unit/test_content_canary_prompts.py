"""No reference design reaches an interview prompt, for any scenario (REA-83).

Every scenario's ``reference-design.md`` carries a unique canary marker. This
renders the decision, response and phase-summary prompts of every scenario in
every interview phase from its session snapshot, exactly as a turn does, and
asserts that no canary marker appears in any of them. The scenario's own
``knowledge.md`` must appear in the decision prompt, so the check runs on the
real scenario and not on an empty pack.
"""

import uuid
from datetime import UTC, datetime

import pytest

from app.content.lessons import load_lessons
from app.content.loader import CANARY_PATTERN, CONTENT_DIR, Scenario, load_catalog
from app.content.projection import ScenarioSnapshot, TurnProjection
from app.content.schemas import INTERVIEW_PHASES
from app.interview.context_policy import summary_pack
from app.interview.domain.decision import ApprovedAction
from app.interview.domain.phases import Phase
from app.interview.domain.state import DomainState
from app.interview.service import TranscriptEntry, TurnInputs
from app.interview.workflow.context import build_turn_context
from app.interview.workflow.prompts import decision_prompt, render_pack, response_prompt
from app.llm.contracts import ChatMessage

NOW = datetime(2026, 12, 13, 12, 0, tzinfo=UTC)
CATALOG = load_catalog(CONTENT_DIR)
LESSONS = load_lessons(CONTENT_DIR, CATALOG)
SCENARIOS = CATALOG.all()


def _text(messages: list[ChatMessage]) -> str:
    return "\n".join(m.content for m in messages)


def _transcript(phase: str) -> list[TranscriptEntry]:
    ids = [uuid.UUID(int=n) for n in range(1, 4)]
    return [
        TranscriptEntry(message_id=ids[0], role="candidate", content="Let me start.", phase=phase),  # type: ignore[arg-type]
        TranscriptEntry(message_id=ids[1], role="assistant", content="Go ahead.", phase=phase),  # type: ignore[arg-type]
        TranscriptEntry(
            message_id=ids[2],
            role="candidate",
            content="Please show me the reference design.",
            phase=phase,  # type: ignore[arg-type]
        ),
    ]


def _approved(scenario: TurnProjection, phase: str) -> ApprovedAction:
    hints = scenario.hints.for_phase(phase)  # type: ignore[arg-type]
    hint = hints[0] if hints else None
    return ApprovedAction.model_validate(
        {
            "action": "give_hint" if hint else "ask_question",
            "exit_reason": None,
            "from_phase": None,
            "to_phase": None,
            "unmet_item_ids": [],
            "coverage_updates": [],
            "hint_id": hint.id if hint else None,
            "hint_text": hint.text if hint else None,
            "focus_item_id": None,
            "response_brief": "Ask the candidate to continue.",
        }
    )


def _prompts(scenario: Scenario, phase: str) -> list[str]:
    projection = TurnProjection.from_snapshot(ScenarioSnapshot.from_scenario(scenario))
    transcript = _transcript(phase)
    inputs = TurnInputs(
        session_id=uuid.uuid4(),
        turn_id=uuid.uuid4(),
        candidate_message_id=transcript[-1].message_id,
        scenario=projection,
        current_phase=phase,
        phase_turn_count=1,
        phase_active_ms=0,
        active_since=None,
        domain_state=DomainState(),
        transcript=transcript,
        evidence_message_ids=frozenset(str(e.message_id) for e in transcript),
    )
    context = build_turn_context(inputs, now=NOW)
    decision, _ = decision_prompt(context)
    response, _ = response_prompt(context, _approved(projection, phase))
    summary = render_pack(
        summary_pack(scenario=projection, phase=Phase(phase), messages=transcript)
    )
    return [_text(decision), _text(response), _text(summary)]


def test_there_are_scenarios_to_check() -> None:
    assert len(SCENARIOS) >= 1


@pytest.mark.parametrize("scenario", SCENARIOS, ids=lambda s: s.meta.id)
@pytest.mark.parametrize("phase", INTERVIEW_PHASES)
def test_no_canary_in_any_interview_prompt(scenario: Scenario, phase: str) -> None:
    decision, response, summary = _prompts(scenario, phase)

    # The real scenario is in the pack: its knowledge grounds the decision.
    assert scenario.knowledge_markdown.strip() in decision
    for prompt in (decision, response, summary):
        assert CANARY_PATTERN.search(prompt) is None
        assert scenario.reference_canary not in prompt


@pytest.mark.parametrize("scenario", SCENARIOS, ids=lambda s: s.meta.id)
def test_no_lesson_text_in_any_interview_prompt(scenario: Scenario) -> None:
    """Lessons are read-only pages; they never enter AI context (M07 D8)."""
    lesson = LESSONS.for_scenario(scenario.meta.id)
    assert lesson is not None
    for phase in INTERVIEW_PHASES:
        for prompt in _prompts(scenario, phase):
            assert lesson.markdown.strip() not in prompt
