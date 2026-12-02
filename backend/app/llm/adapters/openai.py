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
    fits_context,
    model_pricing,
    stream_completion,
)
from app.llm.contracts import AdapterStreamEvent, CapabilityStatus, LlmRequest, ModelPricing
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

    def fits_context(self, request: LlmRequest) -> bool | None:
        return fits_context(self.litellm_model(request.model), request)

    def pricing(self, model: str) -> ModelPricing | None:
        return model_pricing(self.litellm_model(model))

    async def stream(self, request: LlmRequest) -> AsyncGenerator[AdapterStreamEvent]:
        if request.provider != OPENAI_PROVIDER:
            raise ProviderMismatchError(expected=OPENAI_PROVIDER, actual=request.provider)
        key = self._key_provider()
        if key is None or not key.strip():
            raise AdapterError(
                "no API key is configured for this provider",
                code="provider_key_missing",
                before_call=True,
            )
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
