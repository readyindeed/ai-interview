"""``LlmGateway``: provider isolation, pass-through and dependency injection.

The ``no_outbound`` guard is active for every test here (``tests/unit/conftest.py``).
"""

import pytest

from app.llm.contracts import ChatMessage, LlmRequest, LlmResult
from app.llm.errors import LlmError, ProviderMismatchError
from app.llm.fake import FakeLlmAdapter
from app.llm.gateway import LlmGateway
from app.llm.ports import LlmAdapter


def _request(provider: str = "fake", model: str = "fake-model") -> LlmRequest:
    return LlmRequest(
        provider=provider, model=model, messages=[ChatMessage(role="user", content="hi")]
    )


def _result(text: str = "ok") -> LlmResult:
    return LlmResult(provider="fake", model="fake-model", text=text, finish_reason="stop")


class EchoAdapter:
    """A hand-written adapter that knows nothing about ``app.llm.fake``.

    It conforms to ``LlmAdapter`` structurally, without inheriting from it.
    """

    def __init__(self, provider: str) -> None:
        self._provider = provider
        self.calls = 0

    @property
    def provider(self) -> str:
        return self._provider

    async def invoke(self, request: LlmRequest) -> LlmResult:
        self.calls += 1
        return LlmResult(
            provider=self._provider,
            model=request.model,
            text=request.messages[-1].content.upper(),
            finish_reason="stop",
        )


async def answer(gateway: LlmGateway, question: str) -> str:
    """Stand-in for domain code: it depends on the gateway and contracts only."""
    request = LlmRequest(
        provider=gateway.session_provider,
        model="any-model",
        messages=[ChatMessage(role="user", content=question)],
    )
    return (await gateway.invoke(request)).text


async def test_returns_the_adapter_result() -> None:
    gateway = LlmGateway(session_provider="fake", adapter=FakeLlmAdapter(script=[_result("hi")]))
    result = await gateway.invoke(_request())
    assert result == _result("hi")


async def test_passes_the_request_through_unchanged() -> None:
    adapter = FakeLlmAdapter(script=[_result()])
    gateway = LlmGateway(session_provider="fake", adapter=adapter)
    request = _request(model="the-chosen-model")

    await gateway.invoke(request)

    assert adapter.requests == (request,)
    assert adapter.requests[0].provider == "fake"
    assert adapter.requests[0].model == "the-chosen-model"


def test_exposes_its_session_provider() -> None:
    gateway = LlmGateway(session_provider="fake", adapter=FakeLlmAdapter(script=[]))
    assert gateway.session_provider == "fake"


def test_rejects_an_adapter_for_another_provider() -> None:
    with pytest.raises(ProviderMismatchError) as raised:
        LlmGateway(session_provider="openai", adapter=FakeLlmAdapter(script=[]))
    assert raised.value.kind == "permanent"


async def test_rejects_a_request_for_another_provider_without_calling_the_adapter() -> None:
    adapter = FakeLlmAdapter(script=[_result()])
    gateway = LlmGateway(session_provider="fake", adapter=adapter)

    with pytest.raises(ProviderMismatchError) as raised:
        await gateway.invoke(_request(provider="openai"))

    assert raised.value.kind == "permanent"
    assert adapter.requests == ()  # nothing was sent, nothing was rerouted
    assert (await gateway.invoke(_request())).text == "ok"  # the script step is untouched


@pytest.mark.parametrize("kind", ["transient", "permanent", "invalid_request"])
async def test_does_not_retry_or_fall_back_on_errors(kind: str) -> None:
    scripted = LlmError("scripted failure", kind=kind)  # type: ignore[arg-type]
    adapter = FakeLlmAdapter(script=[scripted, _result("a retry would get this")])
    gateway = LlmGateway(session_provider="fake", adapter=adapter)

    with pytest.raises(LlmError) as raised:
        await gateway.invoke(_request())

    assert raised.value is scripted
    assert len(adapter.requests) == 1  # exactly one call: no retry


async def test_works_with_any_conforming_adapter() -> None:
    adapter = EchoAdapter(provider="echo")
    port: LlmAdapter = adapter  # structural typing: no inheritance, no fake import
    gateway = LlmGateway(session_provider="echo", adapter=port)

    assert await answer(gateway, "design a url shortener") == "DESIGN A URL SHORTENER"
    assert adapter.calls == 1


async def test_rejects_a_result_from_another_provider() -> None:
    class DisguisedAdapter(EchoAdapter):
        async def invoke(self, request: LlmRequest) -> LlmResult:
            result = await super().invoke(request)
            return result.model_copy(update={"provider": "openai"})

    gateway = LlmGateway(session_provider="echo", adapter=DisguisedAdapter(provider="echo"))
    with pytest.raises(ProviderMismatchError) as raised:
        await gateway.invoke(_request(provider="echo"))
    assert raised.value.kind == "permanent"


def test_isolation_applies_to_any_adapter() -> None:
    with pytest.raises(ProviderMismatchError):
        LlmGateway(session_provider="openai", adapter=EchoAdapter(provider="echo"))
