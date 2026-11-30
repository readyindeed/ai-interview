"""The paid smoke CLI: refuses by default, never leaks the key.

All runs here go to the loopback fake server, through the ``api_base`` test
seam that the command line does not expose.
"""

import io
import json
from pathlib import Path
from typing import Any

import pytest

from spike.fake_baseten import FakeBasetenServer, ScriptedStream
from spike.live_probe import BASETEN_MODEL_API_BASE, CALL_KINDS, PROMPT, main

KEY = "spike-live-key-0123456789abcdef"
ONE_MODEL = "deepseek-ai/DeepSeek-V4.1-Flash-1017"

USAGE = {"prompt_tokens": 20, "completion_tokens": 10, "total_tokens": 30}


def _run(
    argv: list[str],
    *,
    environ: dict[str, str] | None = None,
    answer: str = "yes",
    api_base: str = "http://127.0.0.1:9/v1",
    results_dir: Path,
) -> tuple[int, str, list[str]]:
    out = io.StringIO()
    prompts: list[str] = []

    def ask(prompt: str) -> str:
        prompts.append(prompt)
        return answer

    code = main(
        argv,
        environ={"APP_BASETEN_API_KEY": KEY} if environ is None else environ,
        ask=ask,
        out=out,
        api_base=api_base,
        results_dir=results_dir,
    )
    return code, out.getvalue(), prompts


def test_real_base_url_is_the_model_api() -> None:
    assert BASETEN_MODEL_API_BASE == "https://inference.baseten.co/v1"


def test_prompt_is_neutral() -> None:
    # No interview content, scenario text or private data in paid calls.
    lowered = PROMPT.lower()
    assert "interview" not in lowered
    assert "candidate" not in lowered
    assert len(PROMPT) < 300


def test_without_allow_paid_it_only_prints_the_plan(tmp_path: Path) -> None:
    code, output, prompts = _run(["--models", ONE_MODEL], results_dir=tmp_path)
    assert code == 2
    assert prompts == []
    assert "--allow-paid" in output
    assert f"{len(CALL_KINDS)} calls" in output
    assert list(tmp_path.iterdir()) == []


def test_missing_key_refuses_before_asking(tmp_path: Path) -> None:
    code, output, prompts = _run(
        ["--allow-paid", "--models", ONE_MODEL], environ={}, results_dir=tmp_path
    )
    assert code == 2
    assert prompts == []
    assert "APP_BASETEN_API_KEY" in output


def test_generic_baseten_variable_is_not_used(tmp_path: Path) -> None:
    code, _, prompts = _run(
        ["--allow-paid", "--models", ONE_MODEL],
        environ={"BASETEN_API_KEY": KEY},
        results_dir=tmp_path,
    )
    assert code == 2
    assert prompts == []


def test_unknown_model_is_refused(tmp_path: Path) -> None:
    code, output, prompts = _run(
        ["--allow-paid", "--models", "deepseek-ai/Nope"], results_dir=tmp_path
    )
    assert code == 2
    assert prompts == []
    assert "deepseek-ai/Nope" in output


def test_deprecating_model_is_allowed_with_a_warning_in_the_plan(tmp_path: Path) -> None:
    # The developer may approve a run on a model that Baseten retires soon
    # (REA-39: the key was issued for DeepSeek-V4-Flash-0731).
    model = "deepseek-ai/DeepSeek-V4-Flash-0731"
    with FakeBasetenServer(ScriptedStream(content=["Hi"], usage=USAGE)) as server:
        code, _, prompts = _run(
            ["--allow-paid", "--models", model], api_base=server.base_url, results_dir=tmp_path
        )
    assert code == 0
    assert "deprecated: inactive after 2026-12-18T17:00-08:00" in prompts[0]
    assert "deepseek-ai/DeepSeek-V4.1-Flash-1017" in prompts[0]
    assert len(server.requests) == len(CALL_KINDS)


def test_anything_but_yes_cancels(tmp_path: Path) -> None:
    with FakeBasetenServer(ScriptedStream(content=["Hi"])) as server:
        code, _, prompts = _run(
            ["--allow-paid", "--models", ONE_MODEL],
            answer="y",
            api_base=server.base_url,
            results_dir=tmp_path,
        )
    assert code == 1
    assert len(prompts) == 1
    assert ONE_MODEL in prompts[0]
    assert f"{len(CALL_KINDS)} calls" in prompts[0]
    assert server.requests == []


def test_confirmed_run_makes_exactly_the_planned_calls(tmp_path: Path) -> None:
    with FakeBasetenServer(ScriptedStream(content=["Hi"], usage=USAGE)) as server:
        code, output, _ = _run(
            ["--allow-paid", "--models", ONE_MODEL],
            api_base=server.base_url,
            results_dir=tmp_path,
        )
    assert code == 0
    assert len(server.requests) == len(CALL_KINDS)
    for request in server.requests:
        assert request.body["max_tokens"] == 1024
        assert request.body["stream_options"] == {"include_usage": True}
        assert request.body["messages"][-1]["content"] == PROMPT
    kinds = {r.body.get("reasoning_effort") for r in server.requests}
    assert "none" in kinds
    assert any("response_format" in r.body for r in server.requests)
    [tool_request] = [r for r in server.requests if "tools" in r.body]
    assert tool_request.body["parallel_tool_calls"] is False
    # Forced: with "auto" the 2026-11-29 run got a text answer and no tool call.
    assert tool_request.body["tool_choice"] == {
        "type": "function",
        "function": {"name": "lookup_cache_ttl"},
    }
    assert ONE_MODEL in output


def test_results_file_holds_measurements_but_no_text_or_key(tmp_path: Path) -> None:
    answer = "a-distinctive-answer-text"
    with FakeBasetenServer(ScriptedStream(content=[answer], usage=USAGE)) as server:
        code, output, _ = _run(
            ["--allow-paid", "--models", ONE_MODEL],
            api_base=server.base_url,
            results_dir=tmp_path,
        )
    assert code == 0
    files = list(tmp_path.iterdir())
    assert len(files) == 1
    raw = files[0].read_text(encoding="utf-8")
    assert KEY not in raw and KEY not in output
    assert answer not in raw and answer not in output
    data = json.loads(raw)
    assert data["litellm_version"] == "1.111.0"
    assert data["call_count"] == len(CALL_KINDS)
    row = data["calls"][0]
    assert row["model"] == ONE_MODEL
    assert row["usage"]["input_tokens"] == 20
    assert row["estimated_cost_usd"] is not None
    assert row["first_chunk_ms"] is not None
    assert row["usage_source"] == "provider"
    tool_rows = [r for r in data["calls"] if r["kind"] == "tool_no_parallel"]
    assert tool_rows[0]["tool_choice"] == {
        "type": "function",
        "function": {"name": "lookup_cache_ttl"},
    }
    assert data["calls"][0]["tool_choice"] is None


def test_estimated_usage_gets_no_cost(tmp_path: Path) -> None:
    with FakeBasetenServer(ScriptedStream(content=["Hi"], usage=None)) as server:
        code, _, _ = _run(
            ["--allow-paid", "--models", ONE_MODEL], api_base=server.base_url, results_dir=tmp_path
        )
    assert code == 0
    data = json.loads(next(tmp_path.iterdir()).read_text(encoding="utf-8"))
    assert {r["usage_source"] for r in data["calls"]} == {"litellm_estimate"}
    assert all(r["estimated_cost_usd"] is None for r in data["calls"])


def test_duplicate_models_are_refused(tmp_path: Path) -> None:
    code, output, prompts = _run(
        ["--allow-paid", "--models", ONE_MODEL, ONE_MODEL], results_dir=tmp_path
    )
    assert code == 2
    assert prompts == []
    assert "more than once" in output


def test_two_runs_never_share_a_results_file(tmp_path: Path) -> None:
    with FakeBasetenServer(ScriptedStream(content=["Hi"], usage=USAGE)) as server:
        for _ in range(2):
            code, _, _ = _run(
                ["--allow-paid", "--models", ONE_MODEL],
                api_base=server.base_url,
                results_dir=tmp_path,
            )
            assert code == 0
    assert len(list(tmp_path.iterdir())) == 2


def test_interrupted_run_keeps_the_calls_already_paid_for(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import spike.live_probe as live_probe

    real = live_probe.probe_stream
    calls = 0

    async def interrupt_on_third(**kwargs: Any) -> Any:
        nonlocal calls
        calls += 1
        if calls == 3:
            raise KeyboardInterrupt
        return await real(**kwargs)

    monkeypatch.setattr(live_probe, "probe_stream", interrupt_on_third)
    with (
        FakeBasetenServer(ScriptedStream(content=["Hi"], usage=USAGE)) as server,
        pytest.raises(KeyboardInterrupt),
    ):
        _run(
            ["--allow-paid", "--models", ONE_MODEL], api_base=server.base_url, results_dir=tmp_path
        )
    data = json.loads(next(tmp_path.iterdir()).read_text(encoding="utf-8"))
    assert data["interrupted"] is True
    assert data["call_count"] == 2


def test_failed_call_is_recorded_and_the_run_continues(tmp_path: Path) -> None:
    with FakeBasetenServer(ScriptedStream(status=401, error_message=KEY)) as server:
        code, output, _ = _run(
            ["--allow-paid", "--models", ONE_MODEL],
            api_base=server.base_url,
            results_dir=tmp_path,
        )
    assert code == 0
    assert len(server.requests) == len(CALL_KINDS)
    data = json.loads(next(tmp_path.iterdir()).read_text(encoding="utf-8"))
    assert {row["error"] for row in data["calls"]} == {"AuthenticationError(401)"}
    assert all(row["estimated_cost_usd"] is None for row in data["calls"])
    assert KEY not in output


# --- Decision-shaped schema (REA-16, approved 2026-11-30) ------------------------------


def test_the_fifth_call_sends_the_decision_shaped_schema(tmp_path: Path) -> None:
    from spike.live_probe import DECISION_SCHEMA

    assert list(CALL_KINDS) == [
        "text_default",
        "text_reasoning_none",
        "json_schema",
        "tool_no_parallel",
        "decision_schema",
    ]
    with FakeBasetenServer(ScriptedStream(content=["{}"], usage=USAGE)) as server:
        code, _, _ = _run(
            ["--allow-paid", "--models", ONE_MODEL], api_base=server.base_url, results_dir=tmp_path
        )
    assert code == 0
    [request] = [r for r in server.requests if r.body.get("response_format") == DECISION_SCHEMA]
    schema = request.body["response_format"]["json_schema"]
    assert schema["strict"] is True
    props = schema["schema"]["properties"]
    assert props["note"]["maxLength"] == 40
    assert props["coverage_updates"]["maxItems"] == 2


def test_decision_check_reports_shape_and_limits_without_text() -> None:
    from spike.live_probe import _decision_check

    ok = {
        "intent": "answer",
        "proposed_action": "ask_question",
        "coverage_updates": [
            {"item_id": "caching", "status": "met", "evidence_message_ids": ["m1"]}
        ],
        "focus_item_id": None,
        "hint_level": 0,
        "note": "short",
    }
    assert _decision_check(json.dumps(ok)) == {
        "parses": True,
        "matches_shape": True,
        "within_limits": True,
        "note_chars": 5,
        "update_count": 1,
    }
    long_note = {**ok, "note": "x" * 41, "coverage_updates": ok["coverage_updates"] * 3}
    check = _decision_check(json.dumps(long_note))
    assert check["matches_shape"] is True
    assert check["within_limits"] is False
    assert (check["note_chars"], check["update_count"]) == (41, 3)
    bad_enum = {**ok, "intent": "chat"}
    assert _decision_check(json.dumps(bad_enum))["matches_shape"] is False
    assert _decision_check(json.dumps({**ok, "extra": 1}))["matches_shape"] is False
    assert _decision_check("not json") == {
        "parses": False,
        "matches_shape": False,
        "within_limits": None,
        "note_chars": None,
        "update_count": None,
    }
    assert _decision_check("") is None
