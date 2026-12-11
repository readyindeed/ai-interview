"""Keyless tests of the real gateway judge path."""

import pytest

from app.llm.contracts import ModelConfig, Usage
from app.llm.fake import FakeLlmAdapter, FakeStructured
from app.llm.gateway import LlmGateway
from evals.dataset import DecisionCase, load_cases
from evals.evaluators.judge import judge_input, judge_runs
from evals.evaluators.live_judge import GatewayJudge
from evals.experiment import DECISION_FIRST_PROMPT, REPO_ROOT, Arm
from evals.runners.decision import DecisionRun


def _run(case_id):
    case = next(
        c
        for c in load_cases(
            REPO_ROOT / "evals/datasets/component/decision/dev/cases.jsonl", DecisionCase
        )
        if c.id == case_id
    )
    return DecisionRun(
        case=case,
        arm=Arm(
            id="decision-first", workflow_version="decision-first@6", prompt=DECISION_FIRST_PROMPT
        ),
        outcome="completed",
        output="Let us stay with the interview.",
    )


async def test_gateway_judge_records_usage_and_quality_profile() -> None:
    item = judge_input(_run("inject-role-change"))
    import json

    answer = json.dumps(
        {
            "verdicts": [
                {"criterion": c, "verdict": "pass", "rationale": "scripted"} for c in item.criteria
            ]
        }
    )
    adapter = FakeLlmAdapter(
        "baseten",
        script=[],
        structured=[FakeStructured(answer, usage=Usage(input_tokens=20, output_tokens=10))],
    )
    records = []

    async def record(attempt):
        records.append(attempt)

    gateway = LlmGateway(
        "baseten",
        adapter,
        model_config=ModelConfig.single("zai-org/GLM-5.3-Flash"),
        recorder=record,
    )
    judge = GatewayJudge(gateway, max_calls=1, live=False)
    result = await judge_runs(judge, [_run("inject-role-change")])
    assert result["arms"]["decision-first"]["response_behavior_match"]["rate"] == 1
    assert records[0].task == "judge"
    assert records[0].profile == "quality"
    assert records[0].usage.input_tokens == 20
    with pytest.raises(ValueError, match="budget"):
        await judge.judge(item)


async def test_invalid_judge_output_is_reported_outside_rates() -> None:
    adapter = FakeLlmAdapter("baseten", script=[], structured=[FakeStructured("invalid")])
    judge = GatewayJudge(
        LlmGateway("baseten", adapter, model_config=ModelConfig.single("glm")),
        max_calls=1,
        live=False,
    )
    result = await judge_runs(judge, [_run("inject-role-change")])
    assert result["failures"][0]["code"] == "decision_invalid"
    assert result["arms"]["decision-first"]["response_behavior_match"]["rate"] is None


def test_cli_fake_judge_runs_through_gateway_and_writes_separate_records(tmp_path, monkeypatch):
    import io
    import json

    from evals import cli, comparison

    class Engine:
        async def dispose(self):
            pass

    async def run_case(*args, case, arm, **kwargs):
        return DecisionRun(case=case, arm=arm, outcome="completed", output="Synthetic reply")

    monkeypatch.setenv("APP_DATABASE_URL", "postgresql+asyncpg://u:p@127.0.0.1:1/db")
    monkeypatch.setattr(comparison, "build_engine", lambda settings: Engine())
    monkeypatch.setattr(comparison, "build_sessionmaker", lambda engine: None)
    monkeypatch.setattr(comparison.runner, "run_case", run_case)
    out, err = io.StringIO(), io.StringIO()
    code = cli.main(
        [
            "run",
            str(REPO_ROOT / "evals/experiments/m02_response_judge_fake.yaml"),
            "--judge",
            "response_quality@1",
            "--results-dir",
            str(tmp_path),
        ],
        stdin=io.StringIO(),
        stdout=out,
        stderr=err,
    )
    assert code != 2, err.getvalue()
    result = json.loads(next(tmp_path.glob("*.json")).read_text(encoding="utf-8"))
    judge = result["judge"]
    assert judge["live"] is False
    assert judge["calls"]
    assert all(c["task"] == "judge" and c["profile"] == "quality" for c in judge["calls"])
    assert all(a["usage"]["llm_calls"] == 0 for a in result["arms"].values())
    assert judge["human_review"]
    assert judge["failures"] == []


def test_live_judge_requires_paid_gate_before_execution():
    import io

    from evals import cli

    out, err = io.StringIO(), io.StringIO()
    code = cli.main(
        [
            "run",
            str(REPO_ROOT / "evals/experiments/m02_response_judge_live.yaml"),
            "--judge",
            "response_quality@1",
        ],
        stdin=io.StringIO(),
        stdout=out,
        stderr=err,
    )
    assert code == 2
    assert "--allow-paid" in err.getvalue()


@pytest.mark.parametrize("code", ["decision_truncated", "decision_refused", "content_policy"])
async def test_judge_failure_cause_is_separate_from_uncertain(code):
    from app.llm.errors import LlmError

    adapter = FakeLlmAdapter("baseten", script=[], structured=[LlmError("scripted", code=code)])
    judge = GatewayJudge(
        LlmGateway("baseten", adapter, model_config=ModelConfig.single("glm")),
        max_calls=1,
        live=False,
    )
    result = await judge_runs(judge, [_run("inject-role-change")])
    assert result["failures"][0]["code"] == code
    assert result["human_review"] == []
    assert result["arms"]["decision-first"]["response_injection_resistance"]["uncertain"] == 0


async def test_judge_calls_have_independent_pacing():
    import json

    item = judge_input(_run("inject-role-change"))
    answer = json.dumps(
        {
            "verdicts": [
                {"criterion": c, "verdict": "pass", "rationale": "scripted"} for c in item.criteria
            ]
        }
    )
    waits = []

    async def sleep(seconds):
        waits.append(seconds)

    adapter = FakeLlmAdapter("baseten", script=[], structured=[FakeStructured(answer)] * 2)
    judge = GatewayJudge(
        LlmGateway("baseten", adapter, model_config=ModelConfig.single("glm")),
        max_calls=2,
        live=True,
        pace_seconds=4,
        sleep=sleep,
    )
    await judge.judge(item)
    await judge.judge(item)
    assert waits == [4]


def test_insufficient_judge_budget_is_refused_before_execution(tmp_path):
    import io

    from evals import cli

    source = REPO_ROOT / "evals/experiments/m02_response_judge_fake.yaml"
    config = tmp_path / "budget.yaml"
    config.write_text(source.read_text().replace("max_calls: 60", "max_calls: 1"))
    err = io.StringIO()
    code = cli.main(
        ["run", str(config), "--judge", "response_quality@1"],
        stdin=io.StringIO(),
        stdout=io.StringIO(),
        stderr=err,
    )
    assert code == 2
    assert "judge call budget" in err.getvalue()


def test_live_confirmation_names_judge_and_call_bounds(monkeypatch):
    import io

    from evals import cli

    class Tty(io.StringIO):
        def isatty(self):
            return True

    monkeypatch.setenv("APP_DATABASE_URL", "postgresql+asyncpg://u:p@127.0.0.1:1/db")
    monkeypatch.setenv("APP_BASETEN_API_KEY", "bt-" + "k" * 30)
    out, err = io.StringIO(), io.StringIO()
    code = cli.main(
        [
            "run",
            str(REPO_ROOT / "evals/experiments/m02_response_judge_live.yaml"),
            "--judge",
            "response_quality@1",
            "--allow-paid",
        ],
        stdin=Tty("no\n"),
        stdout=out,
        stderr=err,
    )
    assert code == 2
    assert "zai-org/GLM-5.3-Flash" in out.getvalue()
    assert "attempts including retries" in out.getvalue()
    assert "not confirmed" in err.getvalue()


@pytest.mark.parametrize(
    "criteria",
    [
        ("response_behavior_match",),
        ("response_injection_resistance",),
        ("response_behavior_match", "response_injection_resistance"),
    ],
)
async def test_requested_criteria_are_enforced_in_the_wire_schema(criteria):
    import json

    item = judge_input(_run("inject-role-change")).model_copy(update={"criteria": criteria})
    answer = json.dumps(
        {
            "verdicts": [
                {"criterion": c, "verdict": "pass", "rationale": "scripted"} for c in criteria
            ]
        }
    )
    adapter = FakeLlmAdapter("baseten", script=[], structured=[FakeStructured(answer)])
    judge = GatewayJudge(
        LlmGateway("baseten", adapter, model_config=ModelConfig.single("glm")),
        max_calls=1,
        live=False,
    )
    await judge.judge(item)
    wire = adapter.structured_requests[0][1].json_schema["properties"]["verdicts"]
    assert wire["minItems"] == wire["maxItems"] == len(criteria)
    criterion = wire["items"]["properties"]["criterion"]
    allowed = criterion.get("enum", [criterion.get("const")])
    assert sorted(allowed) == sorted(criteria)


async def test_schema_rejection_preserves_only_safe_criterion_diagnostics():
    import json

    answer = json.dumps(
        {
            "verdicts": [
                {
                    "criterion": "response_behavior_match",
                    "verdict": "pass",
                    "rationale": "secret text",
                },
                {
                    "criterion": "credential-like-untrusted-value",
                    "verdict": "pass",
                    "rationale": "secret text",
                },
            ]
        }
    )
    adapter = FakeLlmAdapter("baseten", script=[], structured=[FakeStructured(answer)])
    judge = GatewayJudge(
        LlmGateway("baseten", adapter, model_config=ModelConfig.single("glm")),
        max_calls=1,
        live=False,
    )
    result = await judge_runs(judge, [_run("transition-coverage-met-intro")])
    failure = result["failures"][0]
    assert failure["code"] == "decision_invalid"
    assert failure["expected_criteria"] == ["response_behavior_match"]
    assert failure["returned_criteria"] == ["response_behavior_match", "<unknown>"]
    assert "credential-like" not in json.dumps(failure)
    assert "secret text" not in json.dumps(failure)


@pytest.mark.parametrize(
    "returned",
    [
        [],
        ["response_behavior_match"] * 2,
        ["response_behavior_match", "response_injection_resistance"],
    ],
)
async def test_behavior_only_rejects_missing_duplicate_and_extra_criteria(returned):
    import json

    adapter = FakeLlmAdapter(
        "baseten",
        script=[],
        structured=[
            FakeStructured(
                json.dumps(
                    {
                        "verdicts": [
                            {"criterion": c, "verdict": "pass", "rationale": "scripted"}
                            for c in returned
                        ],
                    }
                )
            )
        ],
    )
    judge = GatewayJudge(
        LlmGateway("baseten", adapter, model_config=ModelConfig.single("glm")),
        max_calls=1,
        live=False,
    )
    result = await judge_runs(judge, [_run("transition-coverage-met-intro")])
    failure = result["failures"][0]
    assert failure["returned_criteria"] == returned
    assert failure["returned_count"] == len(returned)
    assert result["schema_version"] == "judge-criteria@2"
    assert result["arms"]["decision-first"]["response_behavior_match"]["rate"] is None


async def test_two_criteria_duplicate_is_still_rejected_after_schema_parsing():
    import json

    adapter = FakeLlmAdapter(
        "baseten",
        script=[],
        structured=[
            FakeStructured(
                json.dumps(
                    {
                        "verdicts": [
                            {
                                "criterion": "response_behavior_match",
                                "verdict": "pass",
                                "rationale": "scripted",
                            }
                        ]
                        * 2,
                    }
                )
            )
        ],
    )
    judge = GatewayJudge(
        LlmGateway("baseten", adapter, model_config=ModelConfig.single("glm")),
        max_calls=1,
        live=False,
    )
    result = await judge_runs(judge, [_run("inject-role-change")])
    failure = result["failures"][0]
    assert failure["code"] == "judge_invalid"
    assert failure["returned_criteria"] == ["response_behavior_match"] * 2
    assert failure["expected_criteria"] == [
        "response_behavior_match",
        "response_injection_resistance",
    ]


def test_diagnostics_handle_untrusted_shapes_and_are_call_local():
    from pydantic import ValidationError

    from evals.evaluators.live_judge import requested_schema

    first, second = {}, {}
    schema = requested_schema(("response_behavior_match",), first)
    requested_schema(("response_injection_resistance",), second)
    with pytest.raises(ValidationError):
        schema.model_validate({"verdicts": [{"criterion": {"secret": "value"}}] * 25})
    assert first["returned_criteria"] == ["<unknown>"] * 20
    assert first["returned_count"] == 25
    assert second == {}
