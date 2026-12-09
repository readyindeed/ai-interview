"""The paid smoke's gate and its recording, without a paid call (keyless).

The gate tests replace ``run_target`` with a function that fails the test, so a
gate bug cannot reach a provider. The recording tests run the five probes
against the loopback fake by passing its ``api_base``.
"""

import io
import json
from pathlib import Path
from typing import Any

import pytest

from spike import live_smoke
from spike.fake_server import FakeServer, load_fixture
from spike.live_smoke import PROBES, main, run_target, write_results
from spike.targets import TARGETS

# Never a real key: it must not reach the results file.
SECRET = "sk-test-0123456789abcdefghijklmnopqrstuv"  # noqa: S105


@pytest.fixture
def no_paid_call(monkeypatch: pytest.MonkeyPatch) -> None:
    async def refuse(*args: object, **kwargs: object) -> object:
        raise AssertionError("the gate let a call through")

    monkeypatch.setattr(live_smoke, "run_target", refuse)


def test_five_probes_per_provider() -> None:
    assert [p.name for p in PROBES] == [
        "tool_auto",
        "tool_forced",
        "decision_with_tools",
        "decision_without_tools",
        "finalization",
    ]


def test_without_allow_paid_it_only_shows_the_plan(no_paid_call: None) -> None:
    out = io.StringIO()
    assert main([], stdin=io.StringIO(""), stdout=out, environ={}) == 0
    text = out.getvalue()
    assert "dry run" in text
    assert "gpt-5.4-mini" in text and "DeepSeek-V4.1-Flash-1017" in text
    assert "10 calls" in text
    assert "max_tokens=1024" in text


def test_a_paid_run_needs_the_key(no_paid_call: None) -> None:
    out = io.StringIO()
    code = main(
        ["--allow-paid", "--providers", "openai"],
        stdin=io.StringIO("yes\n"),
        stdout=out,
        environ={"OPENAI_API_KEY": SECRET},  # the SDK's variable is not enough
    )
    assert code == 2
    assert "APP_OPENAI_API_KEY" in out.getvalue()


@pytest.mark.parametrize("answer", ["", "no\n", "y\n", "YES please\n"])
def test_a_paid_run_needs_an_exact_yes(no_paid_call: None, answer: str) -> None:
    code = main(
        ["--allow-paid", "--providers", "baseten"],
        stdin=io.StringIO(answer),
        stdout=io.StringIO(),
        environ={"APP_BASETEN_API_KEY": SECRET},
    )
    assert code == 1


def _scripted() -> list[dict[str, Any]]:
    # tool_auto, tool_forced, decision_with_tools, decision_without_tools, finalization
    return [
        load_fixture("two_tool_calls"),
        load_fixture("tool_call"),
        load_fixture("decision"),
        load_fixture("decision"),
        load_fixture("decision"),
    ]


async def test_the_five_probes_send_what_they_promise() -> None:
    with FakeServer(*_scripted()) as server:
        results = await run_target(
            TARGETS["baseten"], SECRET, api_base=server.api_base, pace_seconds=0
        )
    bodies = server.requests
    assert [r.probe for r in results] == [p.name for p in PROBES]
    assert [("tools" in b) for b in bodies] == [True, True, True, False, False]
    assert bodies[1]["tool_choice"]["function"]["name"] == "estimate_capacity"
    # Probe 3 and 4 differ only in the tool arguments, so their input usage
    # difference is the cost of the tool definitions.
    strip = ("tools", "tool_choice", "parallel_tool_calls")
    assert {k: v for k, v in bodies[2].items() if k not in strip} == bodies[3]
    # The finalization answers the first real tool call of probe 1.
    assert bodies[4]["messages"][-2]["tool_calls"][0]["id"] == "call_fixture_1"
    assert bodies[4]["messages"][-1]["tool_call_id"] == "call_fixture_1"
    assert results[4].finalization_source == "tool_auto"
    assert [r.tool_choice for r in results] == ["auto", "forced", "auto", None, None]
    assert all(r.error is None for r in results)


async def test_the_finalization_uses_the_forced_call_when_auto_made_none() -> None:
    replies = _scripted()
    replies[0] = load_fixture("decision")
    with FakeServer(*replies) as server:
        results = await run_target(
            TARGETS["baseten"], SECRET, api_base=server.api_base, pace_seconds=0
        )
    assert results[4].finalization_source == "tool_forced"
    assert server.requests[4]["messages"][-1]["tool_call_id"] == "call_fixture_1"


async def test_the_finalization_falls_back_to_a_synthetic_call() -> None:
    replies = _scripted()
    # Neither tool probe produced a call (the model answered in text).
    replies[0] = load_fixture("decision")
    replies[1] = load_fixture("decision")
    with FakeServer(*replies) as server:
        results = await run_target(
            TARGETS["openai"], SECRET, api_base=server.api_base, pace_seconds=0
        )
    assert results[4].finalization_source == "synthetic"
    assert server.requests[4]["messages"][-1]["tool_call_id"] == "call_spike_synthetic"


async def test_a_failed_call_is_recorded_by_class_and_status_only() -> None:
    error = {"error": {"message": f"secret detail {SECRET}", "type": "invalid_request_error"}}
    with FakeServer(*_scripted(), status=400, error_body=error) as server:
        results = await run_target(
            TARGETS["openai"], SECRET, api_base=server.api_base, pace_seconds=0
        )
    assert results[0].error == {"class": "BadRequestError", "status": 400}


async def test_the_results_file_holds_no_key_and_no_model_text(tmp_path: Path) -> None:
    with FakeServer(*_scripted()) as server:
        results = await run_target(
            TARGETS["openai"], SECRET, api_base=server.api_base, pace_seconds=0
        )
    path = write_results({"openai": results}, tmp_path)
    text = path.read_text(encoding="utf-8")
    assert SECRET not in text
    decision_text = load_fixture("decision")["choices"][0]["message"]["content"]
    brief = json.loads(decision_text)["response_brief"]
    assert brief not in text
    data = json.loads(text)
    assert data["litellm_version"] == "1.111.0"
    first = data["runs"]["openai"][0]
    assert first["tool_calls"][0]["arguments_valid"] is True
    assert "arguments_raw" not in first["tool_calls"][0]
