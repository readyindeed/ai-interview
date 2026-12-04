"""The keyed run's gate and its measurement, with the app's fake adapter (REA-36).

No test here sends a request: the gate is checked before any adapter exists,
and the measurement runs through the real gateway with ``FakeLlmAdapter``.
"""

import io
import json
from pathlib import Path

import pytest
from app.llm.contracts import StreamEnd, Usage, UsageReport
from app.llm.fake import FakeLlmAdapter, FakeStream, FakeStructured

from spike import live_calibration
from spike.live_calibration import OutputLimits, main, measure
from spike.packs import CONVERSATION_FILE, load_pack_set
from spike.targets import Target

OPENAI = Target("openai", "gpt-5.4-mini")
# Never a real key: it must not reach the results file.
SECRET = "sk-test-0123456789abcdefghijklmnopqrstuv"  # noqa: S105


@pytest.fixture
def no_adapter(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*args: object, **kwargs: object) -> object:
        raise AssertionError("no adapter with a key may be built")

    monkeypatch.setattr(live_calibration, "paid_adapter", refuse)


def test_without_allow_paid_it_only_shows_the_plan(no_adapter: None) -> None:
    out = io.StringIO()
    assert main([], stdin=io.StringIO(""), stdout=out, environ={}) == 0
    plan = out.getvalue()
    assert "dry run" in plan
    assert "gpt-5.4-mini" in plan and "DeepSeek-V4.1-Flash-1017" in plan
    assert "9 calls" in plan
    assert "max_output_tokens=1" in plan


def test_the_dry_run_shows_the_apps_limits_when_asked(no_adapter: None) -> None:
    out = io.StringIO()
    main(["--output-limits", "app"], stdin=io.StringIO(""), stdout=out, environ={})
    assert "max_output_tokens=decision 1024, response 1024, summary 2048" in out.getvalue()


def test_a_paid_run_needs_the_key(no_adapter: None) -> None:
    out = io.StringIO()
    code = main(
        ["--allow-paid", "--providers", "openai"],
        stdin=io.StringIO("yes\n"),
        stdout=out,
        environ={},
    )
    assert code == 2
    assert "APP_OPENAI_API_KEY" in out.getvalue()


@pytest.mark.parametrize("answer", ["", "no\n", "y\n", "YES please\n"])
def test_a_paid_run_needs_an_exact_yes(no_adapter: None, answer: str) -> None:
    code = main(
        ["--allow-paid", "--providers", "openai"],
        stdin=io.StringIO(answer),
        stdout=io.StringIO(),
        environ={"APP_OPENAI_API_KEY": SECRET},
    )
    assert code == 1


def _truncated_structured(usage: Usage | None) -> FakeStructured:
    return FakeStructured("", usage=usage, finish_reason="length")


def _truncated_stream(usage: Usage | None) -> FakeStream:
    end = StreamEnd(finish_reason="length")
    if usage is None:
        return FakeStream((end,))
    return FakeStream((UsageReport(usage=usage), end))


async def test_measure_records_actual_usage_and_the_ratio() -> None:
    specs = load_pack_set()
    structured = [s for s in specs if s.task != "response"]
    streamed = [s for s in specs if s.task == "response"]
    # The provider reports usage for every call but the summary-long one.
    adapter = FakeLlmAdapter(
        "openai",
        structured=[
            _truncated_structured(
                None if s.id == "summary-long" else Usage(input_tokens=1000, output_tokens=1)
            )
            for s in structured
        ],
        script=[_truncated_stream(Usage(input_tokens=500, output_tokens=1)) for _ in streamed],
    )
    results = await measure(OPENAI, adapter, specs)
    by_id = {r.pack: r for r in results}
    assert list(by_id) == [s.id for s in specs]

    decision = by_id["decision-short"]
    assert decision.actual_input_tokens == 1000
    assert decision.error_code == "decision_truncated"
    assert decision.attempts == 1
    assert decision.error_ratio == pytest.approx(decision.estimated_input_tokens / 1000)

    response = by_id["response-short"]
    assert response.actual_input_tokens == 500
    assert response.error_code == "response_truncated"

    missing = by_id["summary-long"]
    assert missing.actual_input_tokens is None
    assert missing.error_ratio is None


async def test_usage_without_output_tokens_is_litellm_synthetic_not_actual() -> None:
    # LiteLLM 1.111.0 answers GPT-5's "max_tokens ... could not finish" 400 with a
    # made-up completion: its own local prompt count and completion_tokens=0.
    # A provider that answered always reports at least one output token here.
    specs = [s for s in load_pack_set() if s.id == "decision-short"]
    adapter = FakeLlmAdapter(
        "openai",
        script=[],
        structured=[_truncated_structured(Usage(input_tokens=2514, output_tokens=0))],
    )
    [result] = await measure(OPENAI, adapter, specs)
    assert result.actual_input_tokens is None
    assert result.error_ratio is None
    assert result.usage_note == "litellm_synthetic"


@pytest.mark.parametrize(
    ("limits", "expected"),
    [
        ("one", {"decision": 1, "response": 1, "summary": 1}),
        ("app", {"decision": 1024, "response": 1024, "summary": 2048}),
    ],
)
async def test_the_output_limit_is_one_or_the_apps_own(
    limits: OutputLimits, expected: dict[str, int]
) -> None:
    specs = load_pack_set()
    adapter = FakeLlmAdapter(
        "openai",
        structured=[
            _truncated_structured(Usage(input_tokens=10, output_tokens=1))
            for s in specs
            if s.task != "response"
        ],
        script=[
            _truncated_stream(Usage(input_tokens=10, output_tokens=1))
            for s in specs
            if s.task == "response"
        ],
    )
    results = await measure(OPENAI, adapter, specs, output_limits=limits)
    sent = {r.model: r.max_output_tokens for r in adapter.requests}
    sent_structured = [req.max_output_tokens for req, _ in adapter.structured_requests]
    assert {r.pack.split("-")[0]: r.max_output_tokens for r in results} == expected
    assert set(sent.values()) | set(sent_structured) == set(expected.values())


async def test_measured_results_hold_no_interview_text_or_key(tmp_path: Path) -> None:
    specs = load_pack_set()
    adapter = FakeLlmAdapter(
        "openai",
        structured=[
            _truncated_structured(Usage(input_tokens=10, output_tokens=1))
            for s in specs
            if s.task != "response"
        ],
        script=[
            _truncated_stream(Usage(input_tokens=10, output_tokens=1))
            for s in specs
            if s.task == "response"
        ],
    )
    results = await measure(OPENAI, adapter, specs)
    path = live_calibration.write_results(tmp_path, {OPENAI: results})
    text = path.read_text(encoding="utf-8")
    assert json.loads(text)["runs"][0]["model"] == "gpt-5.4-mini"
    conversation = json.loads(CONVERSATION_FILE.read_text(encoding="utf-8"))
    for phase in conversation["phases"].values():
        for exchange in phase["exchanges"]:
            assert exchange["candidate"] not in text
    assert SECRET not in text
