"""The Baseten adapter, on LiteLLM (M01 D9, D11; REA-76).

Baseten's Model API speaks the OpenAI wire format, so this adapter is the OpenAI
one with four differences. The streaming loop, the error mapping and the usage
rules are the shared ones in ``litellm_common``.

1. **Where.** The Model API base URL is fixed and passed on every call, and the
   model goes to LiteLLM as ``baseten/<model>``. A ``BASETEN_API_BASE`` or
   ``OPENAI_API_BASE`` variable cannot redirect requests, and an empty key is
   refused before the call: for ``baseten/`` LiteLLM would otherwise send
   ``OPENAI_API_KEY`` to Baseten (REA-39 finding L3).
2. **Retries off, really.** LiteLLM 1.111.0 drops ``max_retries=0`` for
   ``baseten/`` because the parameter is not in ``BasetenConfig``'s supported
   list; the OpenAI SDK then retries twice, so one gateway attempt would be 3
   billable HTTP requests (L1). ``allowed_openai_params=["max_retries"]`` keeps
   it. ``test_llm_baseten.py`` counts the requests, and fails if a LiteLLM
   upgrade makes the workaround unnecessary.
3. **The parallel-tool flag (REA-39 L4, REA-70).** LiteLLM refuses
   ``parallel_tool_calls`` for ``baseten/`` unless it is in
   ``allowed_openai_params``; it is added there only for a decision step that
   sends the flag.
4. **No reasoning for the baseline.** ``reasoning_effort="none"`` for the
   ``baseline_response`` task (D11 amendment, approved on 2026-11-30). The spike
   measured the first chunk at 305 ms instead of 1205 ms and 30 instead of 125
   output tokens, and reasoning can no longer use up the 1024-token budget.
   OpenAI calls are unchanged: D11 still sends no ``reasoning_effort`` there.

Reasoning that does arrive (``delta.reasoning_content``, L5) is never answer
text: the shared loop reads only ``delta.content``. Such a chunk is still a
provider chunk, so it keeps the gateway's first-chunk timer fresh (REA-34).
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
    Task,
    TokenCount,
)
from app.llm.errors import AdapterError, ProviderMismatchError

BASETEN_PROVIDER = "baseten"
BASETEN_API_BASE = "https://inference.baseten.co/v1"

# REA-39 L1: without this LiteLLM drops max_retries=0 for baseten/.
_ALLOWED_OPENAI_PARAMS = ("max_retries",)
# D11 amendment (2026-11-30): reasoning effort per task. A task missing here
# sends none, so the model's own default applies.
REASONING_EFFORT: dict[Task, str] = {"baseline_response": "none"}


class BasetenAdapter:
    def __init__(self, *, key_provider: Callable[[], str | None]) -> None:
        self._key_provider = key_provider

    @property
    def provider(self) -> str:
        return BASETEN_PROVIDER

    @property
    def name(self) -> str:
        return "litellm"

    @staticmethod
    def litellm_model(model: str) -> str:
        return f"{BASETEN_PROVIDER}/{model}"

    @staticmethod
    def call_options(request: LlmRequest) -> dict[str, Any]:
        """The LiteLLM arguments only Baseten calls get (see the module docstring)."""
        allowed = list(_ALLOWED_OPENAI_PARAMS)
        if request.tools and request.parallel_tool_calls is not None:
            # REA-39 L4: LiteLLM refuses the flag for baseten/ before sending
            # anything unless it is allowed. Sent only where the map verifies
            # it (REA-70), which no Baseten model does in litellm 1.111.0.
            allowed.append("parallel_tool_calls")
        options: dict[str, Any] = {"allowed_openai_params": allowed}
        effort = REASONING_EFFORT.get(request.task)
        if effort is not None:
            options["reasoning_effort"] = effort
        return options

    def capability_status(self, model: str) -> CapabilityStatus:
        return capability_status(self.litellm_model(model))

    def structured_output_support(self, model: str) -> StructuredSupport:
        return structured_output_support(self.litellm_model(model))

    async def complete_structured(
        self, request: LlmRequest, output: StructuredOutput
    ) -> StructuredResult:
        """The M02 decision call (D9): strict JSON schema, not streamed, no tools."""
        if request.provider != BASETEN_PROVIDER:
            raise ProviderMismatchError(expected=BASETEN_PROVIDER, actual=request.provider)
        return await complete_structured(
            model=self.litellm_model(request.model),
            request=request,
            output=output,
            api_key=self._require_key(),
            api_base=BASETEN_API_BASE,
            options=self.call_options(request),
        )

    def model_capabilities(self, model: str) -> ModelCapabilities:
        return model_capabilities(self.litellm_model(model))

    async def complete_decision_step(
        self, request: LlmRequest, output: StructuredOutput
    ) -> DecisionStepResult:
        """The M05 decision step (D4): the strict schema plus the request's tools."""
        if request.provider != BASETEN_PROVIDER:
            raise ProviderMismatchError(expected=BASETEN_PROVIDER, actual=request.provider)
        return await complete_decision_step(
            model=self.litellm_model(request.model),
            request=request,
            output=output,
            api_key=self._require_key(),
            api_base=BASETEN_API_BASE,
            options=self.call_options(request),
        )

    def fits_context(self, request: LlmRequest) -> bool | None:
        return fits_context(self.litellm_model(request.model), request)

    def pricing(self, model: str) -> ModelPricing | None:
        return model_pricing(self.litellm_model(model))

    def count_tokens(self, model: str, messages: list[ChatMessage]) -> TokenCount:
        return count_message_tokens(self.litellm_model(model), messages, provider=BASETEN_PROVIDER)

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
        if request.provider != BASETEN_PROVIDER:
            raise ProviderMismatchError(expected=BASETEN_PROVIDER, actual=request.provider)
        key = self._require_key()
        async with aclosing(
            stream_completion(
                model=self.litellm_model(request.model),
                request=request,
                api_key=key,
                api_base=BASETEN_API_BASE,
                options=self.call_options(request),
            )
        ) as events:
            async for event in events:
                yield event
