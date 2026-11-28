"""``FakeLlmAdapter``: deterministic scripted replay, used only by tests.

The ``no_outbound`` guard is active for every test here (``tests/unit/conftest.py``).
"""

import pytest

from app.llm.contracts import ChatMessage, LlmRequest, LlmResult
from app.llm.errors import AdapterError, LlmError, ProviderMismatchError
from app.llm.fake import FakeLlmAdapter

# Recognisable request content: it must never appear in error messages.
PRIVATE_CONTENT = "SENTINEL-candidate-answer-91c2"


def _request(content: str = "hello", model: str = "fake-model") -> LlmRequest:
    return LlmRequest(
        provider="fake", model=model, messages=[ChatMessage(role="user", content=content)]
    )


def _result(text: str) -> LlmResult:
    return LlmResult(provider="fake", model="fake-model", text=text, finish_reason="stop")


def test_provider_is_always_fake() -> None:
    assert FakeLlmAdapter(script=[]).provider == "fake"
    assert FakeLlmAdapter(provider="fake", script=[]).provider == "fake"


@pytest.mark.parametrize("provider", ["openai", "baseten", "anthropic", "gemini", "", "FAKE"])
def test_cannot_pretend_to_be_another_provider(provider: str) -> None:
    with pytest.raises(ValueError, match="fake"):
        FakeLlmAdapter(provider=provider, script=[])


def test_provider_is_read_only() -> None:
    adapter = FakeLlmAdapter(script=[])
    with pytest.raises(AttributeError):
        adapter.provider = "openai"  # type: ignore[misc]


def test_scripted_results_must_also_be_fake() -> None:
    disguised = LlmResult(provider="openai", model="gpt", text="t", finish_reason="stop")
    with pytest.raises(ValueError, match="fake"):
        FakeLlmAdapter(script=[_result("ok"), disguised])


def test_script_steps_must_be_results_or_llm_errors() -> None:
    with pytest.raises(TypeError):
        FakeLlmAdapter(script=[RuntimeError("not an LlmError")])  # type: ignore[list-item]


async def test_rejects_a_request_for_another_provider_without_using_a_step() -> None:
    adapter = FakeLlmAdapter(script=[_result("ok")])
    misrouted = LlmRequest(
        provider="openai", model="gpt", messages=[ChatMessage(role="user", content="x")]
    )
    with pytest.raises(ProviderMismatchError):
        await adapter.invoke(misrouted)
    assert adapter.requests == (misrouted,)
    assert (await adapter.invoke(_request())).text == "ok"


async def test_replays_scripted_results_in_order() -> None:
    adapter = FakeLlmAdapter(script=[_result("first"), _result("second")])
    assert (await adapter.invoke(_request())).text == "first"
    assert (await adapter.invoke(_request())).text == "second"


@pytest.mark.parametrize("kind", ["transient", "permanent", "invalid_request"])
async def test_raises_scripted_errors_in_place(kind: str) -> None:
    scripted = LlmError("scripted failure", kind=kind)  # type: ignore[arg-type]
    adapter = FakeLlmAdapter(script=[scripted, _result("after the error")])

    with pytest.raises(LlmError) as raised:
        await adapter.invoke(_request())
    assert raised.value is scripted
    assert raised.value.kind == kind
    # The error consumed its step; the script continues with the next one.
    assert (await adapter.invoke(_request())).text == "after the error"


async def test_exhausted_script_raises_adapter_error_without_request_content() -> None:
    adapter = FakeLlmAdapter(script=[_result("only one")])
    await adapter.invoke(_request())

    with pytest.raises(AdapterError) as raised:
        await adapter.invoke(_request(content=PRIVATE_CONTENT, model=PRIVATE_CONTENT))
    assert raised.value.kind == "permanent"
    assert "exhausted" in str(raised.value)
    assert PRIVATE_CONTENT not in str(raised.value)
    assert PRIVATE_CONTENT not in repr(raised.value)


async def test_empty_script_is_exhausted_on_the_first_call() -> None:
    with pytest.raises(AdapterError):
        await FakeLlmAdapter(script=[]).invoke(_request())


async def test_records_every_request_in_order_including_failed_ones() -> None:
    adapter = FakeLlmAdapter(script=[_result("ok"), LlmError("boom", kind="transient")])
    first, second, third = _request("one"), _request("two"), _request("three")

    await adapter.invoke(first)
    with pytest.raises(LlmError):
        await adapter.invoke(second)
    with pytest.raises(AdapterError):
        await adapter.invoke(third)

    assert adapter.requests == (first, second, third)


async def test_recorded_requests_do_not_change_when_the_caller_mutates_its_list() -> None:
    messages = [ChatMessage(role="user", content="original")]
    request = LlmRequest(provider="fake", model="fake-model", messages=messages)
    adapter = FakeLlmAdapter(script=[_result("ok")])

    await adapter.invoke(request)
    messages.append(ChatMessage(role="user", content="added later"))
    request.messages.append(ChatMessage(role="user", content="added later"))

    assert [m.content for m in adapter.requests[0].messages] == ["original"]


async def test_script_is_copied_at_construction() -> None:
    script: list[LlmResult | LlmError] = [_result("ok")]
    adapter = FakeLlmAdapter(script=script)
    script.append(_result("sneaked in"))

    await adapter.invoke(_request())
    with pytest.raises(AdapterError):
        await adapter.invoke(_request())
