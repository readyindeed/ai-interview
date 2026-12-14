"""The D8 budget formula and the token counter port (M03 D8, D9, A7).

``input_budget = min(task_cap, floor((W - R) * (1 - m)))`` with ``W`` from the
model map or ``APP_<PROVIDER>_MAX_INPUT_TOKENS``, ``R`` = min(the output limit
the call sends, the model's ``max_output_tokens``) and ``m`` per provider. The
expected numbers below are written out by hand, not recomputed with the formula.
"""

import asyncio
import threading

import pytest

from app.context import limits
from app.context.budget import Budget, GatewayTokenCounter, compute_budget
from app.context.limits import BudgetTask
from app.context.summaries import SUMMARY_MAX_OUTPUT_TOKENS
from app.interview.workflow import turn_graph
from app.llm.contracts import ChatMessage, ModelConfig, ModelWindow, TokenCount
from app.llm.errors import LlmError
from app.llm.fake import FakeLlmAdapter, FakeStructured
from app.llm.gateway import LlmGateway
from tests.unit import test_context_summaries as summaries_test
from tests.unit import test_workflow_turn_graph as graph_test

BIG = ModelWindow(max_input_tokens=1_000_000, max_output_tokens=100_000)
SMALL = ModelWindow(max_input_tokens=20_000, max_output_tokens=100_000)


# --- The constants (one module, A7) --------------------------------------------------------


def test_the_d8_constants() -> None:
    assert dict(limits.TASK_MAX_OUTPUT_TOKENS) == {
        "decision": 2048,
        "response": 1024,
        "summary": 2048,
        "report_criterion_eval": 2048,
        "report_single_pass_eval": 8192,
        "report_synthesis": 6144,
    }
    assert dict(limits.TASK_INPUT_CAPS) == {
        "decision": 40_000,
        "response": 40_000,
        "summary": 64_000,
        "report_criterion_eval": 160_000,
        "report_single_pass_eval": 160_000,
        "report_synthesis": 160_000,
    }
    assert dict(limits.SAFETY_MARGIN_PERCENT) == {
        "openai": 15,
        "baseten": 20,
        "anthropic": 20,
        "gemini": 20,
    }
    assert limits.KEEP_LAST_MESSAGES == 8
    assert limits.CONDENSED_SUMMARY_CHARS == 300
    assert limits.THREAD_COUNT_CHARS == 50_000


def test_the_calls_send_the_limits_the_budget_reserves() -> None:
    """A7: the budget and the call read the same constant."""
    assert limits.TASK_MAX_OUTPUT_TOKENS["decision"] == turn_graph.DECISION_MAX_OUTPUT_TOKENS
    assert limits.TASK_MAX_OUTPUT_TOKENS["response"] == turn_graph.RESPONSE_MAX_OUTPUT_TOKENS
    assert limits.TASK_MAX_OUTPUT_TOKENS["summary"] == SUMMARY_MAX_OUTPUT_TOKENS


async def test_r_equals_the_max_output_tokens_each_call_sends() -> None:
    harness = graph_test.Harness(graph_test.fake(FakeStructured.of(graph_test.decision())))
    await harness.run()
    ((decision_request, _),) = harness.adapter.structured_requests
    (response_request,) = harness.adapter.requests

    subject, fake = summaries_test.summarizer(
        FakeStructured(summaries_test.answer(summaries_test.fact(summaries_test._id(1))))
    )
    await subject.summarize(
        session_id=summaries_test.SESSION,
        phase=summaries_test.PHASE.value,
        pack=summaries_test.pack(),
    )
    ((summary_request, _),) = fake.structured_requests

    for request in (decision_request, response_request, summary_request):
        budget = compute_budget(
            task=request.task,  # type: ignore[arg-type]
            provider="openai",
            window=BIG,
            configured_max_input_tokens=None,
        )
        assert request.max_output_tokens == budget.R, request.task


# --- The formula -------------------------------------------------------------------------

# (task, provider, W=20_000 expected budget). With W = 1_000_000 every budget is the cap.
FORMULA = [
    ("decision", "openai", 15_259),  # (20000 - 2048) * 85 // 100 = 15259.2
    ("decision", "baseten", 14_361),  # (20000 - 2048) * 80 // 100
    ("decision", "anthropic", 14_361),
    ("decision", "gemini", 14_361),
    ("response", "openai", 16_129),  # (20000 - 1024) * 85 // 100 = 16129.6
    ("response", "baseten", 15_180),
    ("response", "anthropic", 15_180),
    ("response", "gemini", 15_180),
    ("summary", "openai", 15_259),  # (20000 - 2048) * 85 // 100 = 15259.2
    ("summary", "baseten", 14_361),  # (20000 - 2048) * 80 // 100 = 14361.6
    ("summary", "anthropic", 14_361),
    ("summary", "gemini", 14_361),
]
CAPS = {"decision": 40_000, "response": 40_000, "summary": 64_000}
OUTPUT = {"decision": 2048, "response": 1024, "summary": 2048}
MARGIN = {"openai": 0.15, "baseten": 0.20, "anthropic": 0.20, "gemini": 0.20}


@pytest.mark.parametrize(("task", "provider", "expected"), FORMULA)
def test_the_budget_of_each_task_and_provider(task: str, provider: str, expected: int) -> None:
    small = compute_budget(
        task=task,  # type: ignore[arg-type]
        provider=provider,
        window=SMALL,
        configured_max_input_tokens=None,
    )
    assert small == Budget(
        task=task,  # type: ignore[arg-type]
        provider=provider,
        W=20_000,
        R=OUTPUT[task],
        m=MARGIN[provider],
        input_budget=expected,
    )
    big = compute_budget(
        task=task,  # type: ignore[arg-type]
        provider=provider,
        window=BIG,
        configured_max_input_tokens=None,
    )
    assert big.input_budget == CAPS[task]


@pytest.mark.parametrize("task", ["decision", "summary"])
def test_r_is_the_models_max_output_when_it_is_smaller(task: BudgetTask) -> None:
    window = ModelWindow(max_input_tokens=20_000, max_output_tokens=512)
    budget = compute_budget(
        task=task,
        provider="openai",
        window=window,
        configured_max_input_tokens=None,
    )
    assert budget.R == 512
    assert budget.input_budget == 16_564  # (20000 - 512) * 85 // 100 = 16564.8


def test_r_is_the_task_limit_when_the_model_output_is_unknown() -> None:
    window = ModelWindow(max_input_tokens=20_000)
    budget = compute_budget(
        task="decision", provider="openai", window=window, configured_max_input_tokens=None
    )
    assert budget.R == 2048


def test_the_setting_gives_w_only_when_the_model_map_has_none() -> None:
    unknown = ModelWindow(max_output_tokens=4096)
    from_setting = compute_budget(
        task="decision", provider="baseten", window=unknown, configured_max_input_tokens=20_000
    )
    assert (from_setting.W, from_setting.input_budget) == (20_000, 14_361)
    # D8: LiteLLM first, then the setting.
    from_map = compute_budget(
        task="decision", provider="baseten", window=SMALL, configured_max_input_tokens=5_000
    )
    assert from_map.W == 20_000


def test_no_window_and_no_setting_is_context_window_unknown() -> None:
    with pytest.raises(LlmError) as raised:
        compute_budget(
            task="decision",
            provider="baseten",
            window=ModelWindow(),
            configured_max_input_tokens=None,
        )
    assert raised.value.code == "context_window_unknown"
    assert raised.value.retryable is False


def test_a_window_no_larger_than_the_reserve_leaves_no_input_budget() -> None:
    window = ModelWindow(max_input_tokens=1_000)
    budget = compute_budget(
        task="decision", provider="openai", window=window, configured_max_input_tokens=None
    )
    assert budget.input_budget == 0


@pytest.mark.parametrize(("task", "provider"), [("judge", "openai"), ("decision", "mistral")])
def test_an_unknown_task_or_provider_is_a_programming_error(task: str, provider: str) -> None:
    with pytest.raises(ValueError):
        compute_budget(
            task=task,  # type: ignore[arg-type]
            provider=provider,
            window=BIG,
            configured_max_input_tokens=None,
        )


# --- The token counter port over the gateway (D9) ---------------------------------------


class ThreadRecordingAdapter(FakeLlmAdapter):
    """Records on which thread each count ran."""

    def __init__(self) -> None:
        super().__init__("openai", script=[])
        self.threads: list[int] = []

    def count_tokens(self, model: str, messages: list[ChatMessage]) -> TokenCount:
        self.threads.append(threading.get_ident())
        return super().count_tokens(model, messages)


CONFIG = ModelConfig(fast="fast-model", balanced="balanced-model", quality="quality-model")


def _counter() -> tuple[GatewayTokenCounter, ThreadRecordingAdapter]:
    adapter = ThreadRecordingAdapter()
    return GatewayTokenCounter(LlmGateway("openai", adapter, model_config=CONFIG)), adapter


async def test_a_large_input_is_counted_off_the_event_loop() -> None:
    counter, adapter = _counter()
    loop_thread = threading.get_ident()
    large = [ChatMessage(role="user", content="x" * (limits.THREAD_COUNT_CHARS + 1))]
    estimate = await counter.count(model="fast-model", messages=large)
    assert adapter.threads and adapter.threads[0] != loop_thread
    assert estimate.tokens > 0
    assert estimate.estimator == "fake"


async def test_a_small_input_is_counted_inline() -> None:
    counter, adapter = _counter()
    small = [ChatMessage(role="user", content="x" * limits.THREAD_COUNT_CHARS)]
    await counter.count(model="fast-model", messages=small)
    assert adapter.threads == [threading.get_ident()]


async def test_the_large_count_does_not_block_other_tasks() -> None:
    """While a large input is counted, the event loop still runs other work.

    The count waits until a task on the event loop releases it. Counted on the
    loop, it could never be released: the wait would time out.
    """
    release = threading.Event()
    released_in_time: list[bool] = []

    class Slow(FakeLlmAdapter):
        def count_tokens(self, model: str, messages: list[ChatMessage]) -> TokenCount:
            released_in_time.append(release.wait(timeout=2))
            return super().count_tokens(model, messages)

    gateway = LlmGateway("openai", Slow("openai", script=[]), model_config=CONFIG)
    counter = GatewayTokenCounter(gateway)
    large = [ChatMessage(role="user", content="y" * (limits.THREAD_COUNT_CHARS + 1))]

    count = asyncio.create_task(counter.count(model="fast-model", messages=large))
    await asyncio.sleep(0)  # the count starts
    assert not count.done()
    release.set()  # runs on the loop while the count waits
    await count
    assert released_in_time == [True]
