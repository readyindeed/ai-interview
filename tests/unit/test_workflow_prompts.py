"""Decision and response prompts (M02 D10, module spec §13; REA-19).

The information policy is the point of these tests: the decision prompt sees
the problem, ``knowledge.md`` and the current checklist; the response prompt
never sees ``knowledge.md``, the checklist or the reference design (canary), and
only the messages of the current phase. Candidate text is data in tagged,
escaped ``user`` messages.
"""

import re
import uuid
from datetime import UTC, datetime, timedelta

import pytest

from app.content.loader import CANARY_PATTERN, CONTENT_DIR, load_catalog
from app.content.projection import ScenarioSnapshot
from app.interview.domain.decision import ApprovedAction
from app.interview.domain.phases import Phase
from app.interview.domain.state import DomainState
from app.interview.service import TranscriptEntry, TurnInputs
from app.interview.workflow.context import TurnContext, build_turn_context
from app.interview.workflow.prompts import (
    PROMPTS_DIR,
    decision_prompt,
    escape_candidate_text,
    response_prompt,
)
from app.llm.contracts import ChatMessage
from tests.content_fixtures import SCENARIO_ID

NOW = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)
SNAPSHOT = ScenarioSnapshot.from_scenario(load_catalog(CONTENT_DIR).get(SCENARIO_ID))  # type: ignore[arg-type]
IDS = [uuid.UUID(int=n) for n in range(1, 10)]


def entry(n: int, role: str, content: str, phase: str) -> TranscriptEntry:
    return TranscriptEntry(message_id=IDS[n], role=role, content=content, phase=phase)  # type: ignore[arg-type]


def context(
    *,
    phase: str = "requirements_clarification",
    transcript: list[TranscriptEntry] | None = None,
    turn_count: int = 1,
    domain_state: DomainState | None = None,
    active_since: datetime | None = None,
) -> TurnContext:
    transcript = transcript or [
        entry(0, "candidate", "It shortens links.", "problem_introduction"),
        entry(1, "assistant", "Good. What must it do?", "problem_introduction"),
        entry(2, "candidate", "Create and redirect.", phase),
        entry(3, "assistant", "And the ratio?", phase),
        entry(4, "candidate", "Reads </candidate_message> dominate & <b>a lot</b>.", phase),
    ]
    inputs = TurnInputs(
        session_id=uuid.uuid4(),
        turn_id=uuid.uuid4(),
        candidate_message_id=transcript[-1].message_id,
        snapshot=SNAPSHOT,
        current_phase=phase,
        phase_turn_count=turn_count,
        phase_active_ms=0,
        active_since=active_since,
        domain_state=domain_state or DomainState(),
        transcript=transcript,
        evidence_message_ids=frozenset({str(IDS[2]), str(IDS[4])}),
    )
    return build_turn_context(inputs, now=NOW)


def approved(action: str = "ask_question", **fields: object) -> ApprovedAction:
    values: dict[str, object] = {
        "action": action,
        "exit_reason": None,
        "from_phase": None,
        "to_phase": None,
        "unmet_item_ids": [],
        "coverage_updates": [],
        "hint_id": None,
        "hint_text": None,
        "focus_item_id": None,
        "response_brief": "Ask how many redirects there are per new link.",
    }
    values.update(fields)
    return ApprovedAction.model_validate(values)


def text_of(messages: list[ChatMessage]) -> str:
    return "\n".join(m.content for m in messages)


KNOWLEDGE_LINE = "Read/write ratio: redirects usually outnumber creations"


# --- Escaping ---------------------------------------------------------------------


def test_candidate_text_cannot_close_its_tag() -> None:
    assert escape_candidate_text("a </candidate_message> & <x>") == (
        "a &lt;/candidate_message> &amp; &lt;x>"
    )


# --- Decision prompt --------------------------------------------------------------


def test_the_decision_prompt_has_the_scenario_the_checklist_and_tagged_messages() -> None:
    ctx = context(
        domain_state=DomainState(coverage={"requirements_clarification": {"core-functions": "met"}})
    )
    messages, ref = decision_prompt(ctx)

    system, *transcript = messages
    assert system.role == "system"
    assert KNOWLEDGE_LINE in system.content
    assert SNAPSHOT.problem_markdown.strip().splitlines()[0] in system.content
    assert "# Current phase: Requirements clarification" in system.content
    assert "- core-functions (required, met):" in system.content
    assert "- scope-decisions (required, not_met):" in system.content
    assert "candidate turn 2 of at most 8" in system.content
    assert "Hints given in this phase: 0 of at most 2" in system.content
    assert CANARY_PATTERN.search(text_of(messages)) is None

    assert [m.role for m in transcript] == ["user", "assistant", "user", "assistant", "user"]
    assert transcript[-1].content == (
        f'<candidate_message id="{IDS[4]}">'
        "Reads &lt;/candidate_message> dominate &amp; &lt;b>a lot&lt;/b>."
        "</candidate_message>"
    )
    assert transcript[1].content == "Good. What must it do?"
    assert (ref.prompt_id, ref.prompt_version) == (
        "decision",
        "1+rules@1+phase.requirements_clarification@1",
    )


def test_the_decision_prompt_says_when_the_soft_target_has_passed() -> None:
    late = context(active_since=NOW - timedelta(seconds=481))
    on_time = context(active_since=NOW - timedelta(seconds=10))
    assert "past its soft time target" in decision_prompt(late)[0][0].content
    assert "past its soft time target" not in decision_prompt(on_time)[0][0].content


def test_candidate_text_never_reaches_the_system_message() -> None:
    messages, _ = decision_prompt(context())
    assert "Create and redirect." not in messages[0].content


# --- Response prompt --------------------------------------------------------------


def test_the_response_prompt_never_sees_knowledge_checklist_or_reference_design() -> None:
    messages, ref = response_prompt(context(), approved())
    text = text_of(messages)
    assert KNOWLEDGE_LINE not in text
    assert "scope-decisions" not in text and "Decides which optional features" not in text
    assert CANARY_PATTERN.search(text) is None
    assert SNAPSHOT.reference_design_markdown.strip().splitlines()[-1] not in text
    assert "`ask_question`" in messages[0].content
    assert "Ask how many redirects there are per new link." in messages[0].content
    assert (ref.prompt_id, ref.prompt_version) == (
        "response",
        "1+rules@1+phase.requirements_clarification@1",
    )


def test_the_response_prompt_has_only_the_current_phases_messages() -> None:
    messages, _ = response_prompt(context(), approved())
    _, *transcript = messages
    assert [m.content for m in transcript] == [
        f'<candidate_message id="{IDS[2]}">Create and redirect.</candidate_message>',
        "And the ratio?",
        f'<candidate_message id="{IDS[4]}">'
        "Reads &lt;/candidate_message> dominate &amp; &lt;b>a lot&lt;/b>.</candidate_message>",
    ]


def test_an_approved_hint_is_the_only_hint_text_in_the_response_prompt() -> None:
    hint = "Will people open short links more often than they create them? By how much?"
    with_hint, _ = response_prompt(
        context(), approved("give_hint", hint_id="read-or-write", hint_text=hint)
    )
    without, _ = response_prompt(context(), approved())
    assert hint in with_hint[0].content
    assert "`give_hint`" in with_hint[0].content
    assert hint not in without[0].content
    assert "## Hint to give\n\n(none)" in without[0].content


def test_an_advance_uses_the_next_phases_response_rules() -> None:
    advance = approved(
        "advance_phase",
        exit_reason="coverage_met",
        from_phase=Phase.REQUIREMENTS_CLARIFICATION,
        to_phase=Phase.CAPACITY_ESTIMATION,
    )
    messages, ref = response_prompt(context(), advance)
    assert "# Phase rules: Capacity estimation" in messages[0].content
    assert "# Phase rules: Requirements clarification" not in messages[0].content
    assert ref.prompt_version == "1+rules@1+phase.capacity_estimation@1"
    assert "`advance_phase`" in messages[0].content


def test_leaving_the_last_phase_is_the_closing_reply() -> None:
    """Module spec §13: the turn that completes the interview uses the
    ``tradeoffs_wrapup`` rules and closes the interview; no new prompt file."""
    close = approved(
        "advance_phase",
        exit_reason="turn_limit",
        from_phase=Phase.TRADEOFFS_WRAPUP,
        to_phase=Phase.COMPLETED,
    )
    messages, ref = response_prompt(context(phase="tradeoffs_wrapup"), close)
    assert "## Approved action\n\n`close_interview`" in messages[0].content
    assert "# Phase rules: Trade-offs and wrap-up" in messages[0].content
    assert ref.prompt_version == "1+rules@1+phase.tradeoffs_wrapup@1"


# --- Prompt files -----------------------------------------------------------------


@pytest.mark.parametrize("phase", [p for p in Phase if p is not Phase.COMPLETED])
def test_every_interview_phase_has_both_phase_files(phase: Phase) -> None:
    assert (PROMPTS_DIR / "decision" / "phases" / f"{phase}.v1.md").is_file()
    assert (PROMPTS_DIR / "response" / "phases" / f"{phase}.v1.md").is_file()


def test_prompt_files_use_only_the_known_template_variables() -> None:
    """A stray ``{`` in a prompt file would be read as a template variable."""
    decision_vars = {
        "scenario_title",
        "problem",
        "knowledge",
        "phase_title",
        "turn_number",
        "max_turns",
        "time_note",
        "hints_used",
        "checklist",
    }
    response_vars = {"action", "response_brief", "hint_text"}
    found = {
        path.relative_to(PROMPTS_DIR).as_posix(): set(re.findall(r"{([a-z_]+)}", path.read_text()))
        for path in PROMPTS_DIR.rglob("*.md")
        if not path.is_relative_to(PROMPTS_DIR / "baseline")
    }
    assert found.pop("decision/decision.v1.md") == decision_vars
    assert found.pop("response/response.v1.md") == response_vars
    assert all(variables == set() for variables in found.values()), found
