"""The baseline interviewer's context (M01 D16): prompt, projection and history."""

from app.content.loader import CANARY_PATTERN, CONTENT_DIR, load_catalog
from app.content.projection import InterviewProjection, ScenarioSnapshot
from app.content.prompts import default_registry
from app.interview import baseline
from app.interview.service import HistoryMessage
from tests.content_fixtures import SCENARIO_ID


def _projection() -> InterviewProjection:
    scenario = load_catalog(CONTENT_DIR).get(SCENARIO_ID)
    assert scenario is not None
    return InterviewProjection.from_snapshot(ScenarioSnapshot.from_scenario(scenario))


def test_versions_are_the_d16_values() -> None:
    # M03 A2 (REA-18): the manifest's task and version, plus the file's digest.
    ref = baseline.prompt_ref()
    assert (ref.prompt_id, ref.prompt_version) == ("baseline_response", "baseline_response@1")
    assert ref.prompt_sha256 == default_registry().source("baseline_response").sha256
    assert baseline.TASK == "baseline_response"
    assert baseline.MAX_OUTPUT_TOKENS == 1024
    assert baseline.WORKFLOW_VERSION == "baseline-single-pass@1"


def test_prompt_is_read_from_the_versioned_file() -> None:
    path = CONTENT_DIR.parent / "backend/app/prompts/baseline/interviewer.v1.md"
    assert baseline.PROMPT_PATH.resolve() == path.resolve()
    assert baseline.system_prompt() == path.read_text(encoding="utf-8")
    assert baseline.system_prompt().strip()


def test_messages_are_system_then_history_in_order() -> None:
    projection = _projection()
    history = [
        HistoryMessage(role="candidate", content="first question"),
        HistoryMessage(role="assistant", content="first answer"),
        HistoryMessage(role="candidate", content="second question"),
    ]
    messages = baseline.build_messages(projection, history)

    assert [m.role for m in messages] == ["system", "user", "assistant", "user"]
    system = messages[0].content
    assert system.startswith(baseline.system_prompt())
    assert projection.problem_markdown in system
    assert projection.knowledge_markdown in system
    assert [m.content for m in messages[1:]] == [h.content for h in history]


def test_candidate_text_never_reaches_the_system_message() -> None:
    canary = "CANDIDATE-TEXT-7d1e"
    messages = baseline.build_messages(
        _projection(), [HistoryMessage(role="candidate", content=canary)]
    )
    assert canary not in messages[0].content
    assert [m.role for m in messages if canary in m.content] == ["user"]


def test_context_never_holds_the_reference_design() -> None:
    messages = baseline.build_messages(
        _projection(), [HistoryMessage(role="candidate", content="hi")]
    )
    for message in messages:
        assert not CANARY_PATTERN.search(message.content)
