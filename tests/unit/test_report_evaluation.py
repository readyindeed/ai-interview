"""Evaluating criteria with one structured call each (M06 D10-D12, A7, A8; REA-47). Keyless."""

import json
import uuid
from typing import Any

import pytest

from app.context import limits
from app.context.budget import compute_budget
from app.context.limits import BudgetTask
from app.interview.domain.phases import DEFAULT_LIMITS
from app.llm.adapters import litellm_common
from app.llm.contracts import (
    AttemptRecord,
    ChatMessage,
    Correlation,
    FinishReason,
    ModelConfig,
    ModelWindow,
)
from app.llm.errors import LlmError
from app.llm.fake import FAKE_MODEL_WINDOW, FakeLlmAdapter, FakeStructured
from app.llm.gateway import LlmGateway
from app.reports.errors import ReportRunError
from app.reports.evaluation import evaluate_criterion, evaluate_single_pass, report_correlation
from app.reports.evidence import ReportInput
from app.reports.prompts import criterion_prompt, single_pass_prompt
from tests.report_eval_fixtures import (
    CRITERIA,
    INTRO,
    JOB_ID,
    REVISIONS,
    SESSION_ID,
    TURNS,
    TurnSpec,
    report_input,
    revision,
)
from tests.unit.test_context_worst_case import REPLY_CHARS, prose

EXECUTION_ID = uuid.UUID(int=3)
CORRELATION = report_correlation(
    session_id=SESSION_ID, job_id=JOB_ID, parent_execution_id=EXECUTION_ID
)
CRITERION = "capacity"


def message(alias: str) -> dict[str, Any]:
    return {"kind": "message", "alias": alias}


def canvas(alias: str, nodes: Any = None, edges: Any = None) -> dict[str, Any]:
    return {"kind": "canvas_revision", "alias": alias, "node_ids": nodes, "edge_ids": edges}


def result(**changes: Any) -> dict[str, Any]:
    return {
        "criterion_id": CRITERION,
        "rationale": "Estimates the write rate.",
        "status": "scored",
        "score": 3,
        "evidence_refs": [message("M3")],
        **changes,
    }


class Harness:
    def __init__(
        self,
        answer: Any,
        *,
        finish_reason: FinishReason = "stop",
        refused: bool = False,
        window: ModelWindow = FAKE_MODEL_WINDOW,
    ) -> None:
        content = answer if isinstance(answer, str) else json.dumps(answer)
        self.adapter = FakeLlmAdapter(
            "openai",
            script=[],
            structured=[FakeStructured(content, finish_reason=finish_reason, refused=refused)],
            window=window,
        )
        self.records: list[AttemptRecord] = []
        self.gateway = LlmGateway(
            "openai",
            self.adapter,
            model_config=ModelConfig(fast="fast", balanced="balanced", quality="quality"),
            recorder=self._record,
        )

    async def _record(self, record: AttemptRecord) -> None:
        self.records.append(record)

    async def criterion(self, given: ReportInput | None = None) -> Any:
        evaluation = await evaluate_criterion(
            self.gateway, given or report_input(), CRITERION, correlation=CORRELATION
        )
        # M06 D6 (REA-58): each result names the call that gave it.
        assert evaluation.llm_call_id == self.records[-1].call_id
        return evaluation.result

    async def single_pass(self, given: ReportInput | None = None) -> Any:
        evaluations = await evaluate_single_pass(
            self.gateway, given or report_input(), correlation=CORRELATION
        )
        assert {e.llm_call_id for e in evaluations} == {self.records[-1].call_id}
        return [e.result for e in evaluations]

    @property
    def calls(self) -> int:
        return len(self.adapter.structured_requests)


# --- valid results ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "answer",
    [
        result(),
        result(score=0),
        result(evidence_refs=[message("M4"), canvas("R2", ["n1", "n2"], ["e1"])]),
        result(evidence_refs=[canvas("R3")]),
        result(status="not_addressed", score=None, evidence_refs=[]),
        result(status="insufficient_evidence", score=None, evidence_refs=[]),
    ],
)
async def test_a_valid_result_is_returned_as_answered(answer: dict[str, Any]) -> None:
    harness = Harness(answer)
    got = await harness.criterion()
    assert got.model_dump(mode="json") == answer
    assert harness.calls == 1


async def test_the_call_uses_the_quality_model_and_the_report_task() -> None:
    harness = Harness(result())
    await harness.criterion()
    [(request, output)] = harness.adapter.structured_requests
    assert (request.task, request.profile, request.model) == (
        "report_criterion_eval",
        "quality",
        "quality",
    )
    assert request.max_output_tokens == 2048
    assert request.tools == []
    assert output.name == "CriterionResult"
    assert request.messages == criterion_prompt(report_input(), CRITERION)[0]
    assert request.correlation == Correlation(
        session_id=SESSION_ID, report_job_id=JOB_ID, parent_execution_id=EXECUTION_ID
    )
    assert request.correlation.turn_id is None


async def test_the_context_record_names_what_was_sent_and_what_was_not() -> None:
    harness = Harness(result())
    await harness.criterion()
    [record] = harness.records
    meta = record.context_meta
    assert meta is not None
    assert (meta["policy_version"], meta["R"]) == ("report_evaluation@1", 2048)
    assert 0 < meta["estimated_input_tokens"] <= meta["input_budget"]
    assert [(i["item_id"], i["action"]) for i in meta["items"]] == [
        ("transcript", "kept"),
        ("R2", "kept"),
        ("R3", "kept"),
        ("R1", "dropped"),
    ]
    assert all(i["tokens"] > 0 for i in meta["items"])


# --- answers that match the schema but not the job --------------------------------------------


BAD_REFS = [
    pytest.param(message("M99"), id="unknown-alias"),
    pytest.param(message("R2"), id="canvas-as-message"),
    pytest.param(canvas("M1"), id="message-as-canvas"),
    pytest.param(canvas("R1"), id="canvas-not-sent"),
    pytest.param(canvas("R9"), id="unknown-canvas"),
    pytest.param(canvas("R2", ["n3"]), id="node-of-another-revision"),
    pytest.param(canvas("R2", ["not a node id"]), id="malformed-node"),
    pytest.param(canvas("R2", None, ["e2"]), id="edge-of-another-revision"),
    pytest.param(canvas("R2", None, ["not an edge id"]), id="malformed-edge"),
]


@pytest.mark.parametrize("bad", BAD_REFS)
async def test_a_bad_reference_fails_the_result(bad: dict[str, Any]) -> None:
    """Never dropped: one bad reference next to a good one is enough."""
    harness = Harness(result(evidence_refs=[message("M1"), bad]))
    with pytest.raises(ReportRunError) as raised:
        await harness.criterion()
    assert (raised.value.code, raised.value.retryable) == ("criterion_output_invalid", True)
    assert harness.calls == 1


async def test_an_alias_of_another_session_fails_the_result() -> None:
    """``M8`` exists in the longer session, not in the one that is judged."""
    answer = result(evidence_refs=[message("M8")])
    await Harness(answer).criterion(report_input())
    harness = Harness(answer)
    with pytest.raises(ReportRunError, match="criterion_output_invalid"):
        await harness.criterion(report_input(TURNS[:2], REVISIONS[-1:]))
    assert harness.calls == 1


async def test_another_criterion_fails_the_result() -> None:
    harness = Harness(result(criterion_id="scaling"))
    with pytest.raises(ReportRunError, match="criterion_output_invalid"):
        await harness.criterion()
    assert harness.calls == 1


async def test_the_error_never_quotes_the_answer(
    caplog: pytest.LogCaptureFixture, capsys: pytest.CaptureFixture[str]
) -> None:
    harness = Harness(result(evidence_refs=[message("SECRET")]))
    with pytest.raises(ReportRunError) as raised:
        await harness.criterion()
    captured = capsys.readouterr()
    assert "SECRET" not in str(raised.value) + caplog.text + captured.out + captured.err


# --- failures inside the gateway keep their codes ---------------------------------------------


@pytest.mark.parametrize(
    ("answer", "extra", "code", "retryable"),
    [
        ("{not json", {}, "decision_invalid", True),
        (result(score=5), {}, "decision_invalid", True),
        (result(score=None), {}, "decision_invalid", True),
        (result(status="not_addressed"), {}, "decision_invalid", True),
        (result(evidence_refs=[]), {}, "decision_invalid", True),
        (json.dumps(result())[:40], {"finish_reason": "length"}, "decision_truncated", True),
        ("", {"refused": True}, "decision_refused", False),
        (result(), {"finish_reason": "content_filter"}, "content_policy", False),
    ],
)
async def test_a_gateway_failure_keeps_its_code(
    answer: Any, extra: dict[str, Any], code: str, retryable: bool
) -> None:
    harness = Harness(answer, **extra)
    with pytest.raises(LlmError) as raised:
        await harness.criterion()
    assert (raised.value.code, raised.value.retryable) == (code, retryable)
    assert harness.calls == 1
    [record] = harness.records
    assert record.error_code == code


# --- single pass ------------------------------------------------------------------------------


def results(*ids: str) -> dict[str, Any]:
    return {"results": [result(criterion_id=i) for i in ids]}


async def test_a_single_pass_returns_one_result_per_criterion_in_rubric_order() -> None:
    harness = Harness(results(*reversed(CRITERIA)))
    got = await harness.single_pass()
    assert [r.criterion_id for r in got] == CRITERIA
    assert harness.calls == 1
    [(request, output)] = harness.adapter.structured_requests
    assert (request.task, request.max_output_tokens) == ("report_single_pass_eval", 8192)
    assert output.name == "SinglePassOutput"
    assert request.messages == single_pass_prompt(report_input())[0]


@pytest.mark.parametrize(
    "ids",
    [
        CRITERIA[:-1],
        [],
        [*CRITERIA, CRITERIA[0]],
        [*CRITERIA[:-1], CRITERIA[0]],
        [*CRITERIA, "made-up"],
    ],
    ids=["missing", "none", "duplicate", "duplicate-for-missing", "extra"],
)
async def test_a_single_pass_needs_exactly_the_rubric_criteria(ids: list[str]) -> None:
    harness = Harness(results(*ids))
    with pytest.raises(ReportRunError, match="criterion_output_invalid"):
        await harness.single_pass()
    assert harness.calls == 1


async def test_a_single_pass_checks_every_reference() -> None:
    answer = results(*CRITERIA)
    answer["results"][-1]["evidence_refs"] = [message("M99")]
    with pytest.raises(ReportRunError, match="criterion_output_invalid"):
        await Harness(answer).single_pass()


# --- budget -----------------------------------------------------------------------------------


@pytest.mark.parametrize("method", ["criterion", "single_pass"])
async def test_an_oversized_transcript_makes_no_call(method: str) -> None:
    turns: tuple[TurnSpec, ...] = tuple((INTRO, prose(8000), prose(8000), None) for _ in range(40))
    harness = Harness(result(), window=ModelWindow(max_input_tokens=1_000_000))
    with pytest.raises(LlmError) as raised:
        await getattr(harness, method)(report_input(turns, REVISIONS[-1:]))
    assert raised.value.code == "context_budget_exceeded"
    assert harness.calls == 0
    assert harness.records == []


async def test_an_unknown_window_makes_no_call() -> None:
    harness = Harness(result(), window=ModelWindow())
    with pytest.raises(LlmError) as raised:
        await harness.criterion()
    assert raised.value.code == "context_window_unknown"
    assert harness.calls == 0


def test_the_report_limits() -> None:
    tasks: tuple[BudgetTask, ...] = (
        "report_criterion_eval",
        "report_single_pass_eval",
        "report_synthesis",
    )
    assert [limits.TASK_MAX_OUTPUT_TOKENS[t] for t in tasks] == [2048, 8192, 6144]
    assert [limits.TASK_INPUT_CAPS[t] for t in tasks] == [160_000] * 3


@pytest.mark.parametrize(
    ("provider", "model"),
    [
        ("openai", "openai/gpt-5.4-mini"),
        ("baseten", "baseten/deepseek-ai/DeepSeek-V4.1-Flash-1017"),
    ],
)
@pytest.mark.parametrize(
    ("task", "output_limit"),
    [
        ("report_criterion_eval", 2048),
        ("report_single_pass_eval", 8192),
        ("report_synthesis", 6144),  # A30 (REA-147), raised from 3,072
    ],
)
def test_the_output_reserve_leaves_the_input_cap(
    provider: str, model: str, task: BudgetTask, output_limit: int
) -> None:
    """The default Quality models reserve each report task's whole output limit, and the
    160,000 input cap still binds, not the window (LiteLLM's local model map)."""
    budget = compute_budget(
        task=task,
        provider=provider,
        window=litellm_common.model_window(model),
        configured_max_input_tokens=None,
    )
    assert (budget.R, budget.input_budget) == (output_limit, 160_000)


def worst_input() -> ReportInput:
    """Every turn every phase allows, each message at its limit, and a 25-node canvas
    at the end of every phase. (A 100-node canvas in all of them would not fit.)"""
    labels = [f"Regional API gateway service {n}" for n in range(25)]
    phases = list(DEFAULT_LIMITS)
    turns: tuple[TurnSpec, ...] = tuple(
        (phase.value, prose(8000), prose(REPLY_CHARS), number)
        for number, phase in enumerate(phases, start=1)
        for _ in range(DEFAULT_LIMITS[phase].max_turns)
    )
    return report_input(turns, tuple(revision(n, *labels) for n in range(1, len(phases) + 2)))


@pytest.mark.parametrize(
    ("provider", "model"),
    [
        ("openai", "openai/gpt-5.4-mini"),
        ("baseten", "baseten/deepseek-ai/DeepSeek-V4.1-Flash-1017"),
    ],
)
@pytest.mark.parametrize("task", ["report_criterion_eval", "report_single_pass_eval"])
def test_the_longest_interview_fits_the_cap(provider: str, model: str, task: BudgetTask) -> None:
    given = worst_input()
    messages: list[ChatMessage] = (
        single_pass_prompt(given)[0]
        if task == "report_single_pass_eval"
        else criterion_prompt(given, CRITERION)[0]
    )
    budget = compute_budget(
        task=task,
        provider=provider,
        window=litellm_common.model_window(model),
        configured_max_input_tokens=None,
    )
    assert budget.input_budget == 160_000  # the cap binds, not the window
    count = litellm_common.count_message_tokens(model, messages, provider=provider)
    assert 64_000 < count.tokens < 160_000
