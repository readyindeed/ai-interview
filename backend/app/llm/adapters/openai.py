"""The OpenAI adapter, on LiteLLM (M01 D9, D11).

The key comes from ``key_provider`` on every call (M01-T03 supplies the
in-memory credential store); ``OPENAI_API_KEY`` is never read. The base URL is
fixed to OpenAI's, so an ``OPENAI_API_BASE`` variable cannot redirect requests.
``reasoning_effort`` is not sent (D11: its support is unverified).
"""

from collections.abc import AsyncGenerator, Callable
from contextlib import aclosing
from typing import Any

from app.llm.adapters.litellm_common import (
    capability_status,
    complete_decision_step,
    complete_structured,
    count_message_tokens,
    fits_context,
    model_capabilities,
    model_pricing,
    model_window,
    stream_completion,
    structured_output_support,
)
from app.llm.contracts import (
    AdapterStreamEvent,
    CapabilityStatus,
    ChatMessage,
    DecisionStepResult,
    LlmRequest,
    ModelCapabilities,
    ModelPricing,
    ModelWindow,
    StructuredOutput,
    StructuredResult,
    StructuredSupport,
    TokenCount,
)
from app.llm.errors import AdapterError, ProviderMismatchError

OPENAI_PROVIDER = "openai"
OPENAI_API_BASE = "https://api.openai.com/v1"


class OpenAIAdapter:
    def __init__(self, *, key_provider: Callable[[], str | None]) -> None:
        self._key_provider = key_provider

    @property
    def provider(self) -> str:
        return OPENAI_PROVIDER

    @property
    def name(self) -> str:
        return "litellm"

    @staticmethod
    def litellm_model(model: str) -> str:
        return f"{OPENAI_PROVIDER}/{model}"

    @staticmethod
    def call_options(request: LlmRequest) -> dict[str, Any]:
        """No OpenAI-specific LiteLLM arguments (``BasetenAdapter`` has some)."""
        return {}

    def capability_status(self, model: str) -> CapabilityStatus:
        return capability_status(self.litellm_model(model))

    def structured_output_support(self, model: str) -> StructuredSupport:
        return structured_output_support(self.litellm_model(model))

    async def complete_structured(
        self, request: LlmRequest, output: StructuredOutput
    ) -> StructuredResult:
        """The M02 decision call (D9): strict JSON schema, not streamed, no tools."""
        if request.provider != OPENAI_PROVIDER:
            raise ProviderMismatchError(expected=OPENAI_PROVIDER, actual=request.provider)
        return await complete_structured(
            model=self.litellm_model(request.model),
            request=request,
            output=output,
            api_key=self._require_key(),
            api_base=OPENAI_API_BASE,
            options=self.call_options(request),
        )

    def model_capabilities(self, model: str) -> ModelCapabilities:
        return model_capabilities(self.litellm_model(model))

    async def complete_decision_step(
        self, request: LlmRequest, output: StructuredOutput
    ) -> DecisionStepResult:
        """The M05 decision step (D4): the strict schema plus the request's tools."""
        if request.provider != OPENAI_PROVIDER:
            raise ProviderMismatchError(expected=OPENAI_PROVIDER, actual=request.provider)
        return await complete_decision_step(
            model=self.litellm_model(request.model),
            request=request,
            output=output,
            api_key=self._require_key(),
            api_base=OPENAI_API_BASE,
            options=self.call_options(request),
        )

    def fits_context(self, request: LlmRequest) -> bool | None:
        return fits_context(self.litellm_model(request.model), request)

    def pricing(self, model: str) -> ModelPricing | None:
        return model_pricing(self.litellm_model(model))

    def count_tokens(self, model: str, messages: list[ChatMessage]) -> TokenCount:
        return count_message_tokens(self.litellm_model(model), messages, provider=OPENAI_PROVIDER)

    def model_window(self, model: str) -> ModelWindow:
        return model_window(self.litellm_model(model))

    def _require_key(self) -> str:
        """The key for this call; refused before any call when missing or blank (L3)."""
        key = self._key_provider()
        if key is None or not key.strip():
            raise AdapterError(
                "no API key is configured for this provider",
                code="provider_key_missing",
                before_call=True,
            )
        return key

    async def stream(self, request: LlmRequest) -> AsyncGenerator[AdapterStreamEvent]:
        if request.provider != OPENAI_PROVIDER:
            raise ProviderMismatchError(expected=OPENAI_PROVIDER, actual=request.provider)
        key = self._require_key()
        async with aclosing(
            stream_completion(
                model=self.litellm_model(request.model),
                request=request,
                api_key=key,
                api_base=OPENAI_API_BASE,
                options=self.call_options(request),
            )
        ) as events:
            async for event in events:
                yield event
