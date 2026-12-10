"""The port that every LLM adapter implements.

A ``Protocol``, so an adapter conforms by shape, not by inheritance: domain code
and the gateway depend on this port, never on a concrete adapter or SDK.
"""

from collections.abc import AsyncGenerator
from typing import Protocol

from app.llm.contracts import (
    AdapterStreamEvent,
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


class LlmAdapter(Protocol):
    @property
    def provider(self) -> str:
        """The provider id this adapter answers for, such as ``openai``. Fixed for its lifetime."""
        ...

    @property
    def name(self) -> str:
        """Which implementation this is (``litellm`` or ``fake``), recorded with every call."""
        ...

    def stream(self, request: LlmRequest) -> AsyncGenerator[AdapterStreamEvent]:
        """Stream one call: ``TextDelta`` and ``UsageReport`` events, then ``StreamEnd``.

        Usage is yielded as soon as the provider sends it. Every provider chunk
        that produced no other event is yielded as ``ProviderChunk``, so the
        gateway's first-chunk and idle timeouts measure the provider's stream,
        not only its text.

        An async generator, so the caller can close it (``aclose``) and the
        adapter releases its HTTP stream at once. Failures are raised as
        ``LlmError`` with a D10 code. The adapter never retries; the gateway
        owns retries and timeouts.
        """
        ...

    async def complete_structured(
        self, request: LlmRequest, output: StructuredOutput
    ) -> StructuredResult:
        """One non-streamed call that must answer with ``output``'s strict JSON schema (M02 D9).

        Returns the answer's raw text and the usage the provider reported; it
        does not parse the text (the gateway does). Failures are ``LlmError``
        with a D10 code, a refusal before the call marked ``before_call``. Never
        a fallback to JSON mode or prompt-only JSON, and never retried here.
        """
        ...

    async def complete_decision_step(
        self, request: LlmRequest, output: StructuredOutput
    ) -> DecisionStepResult:
        """One non-streamed decision step (M05 D4, D14): ``output``'s strict schema
        plus ``request.tools``, when there are any, in the same call.

        Sends ``tools`` only when ``request.tools`` is not empty and
        ``parallel_tool_calls`` only when it is not ``None``; never
        ``tool_choice`` (the model decides). Returns the raw answer text and the
        normalized tool calls with their arguments unparsed. The rules of
        ``complete_structured`` apply: no retries, no fallback, ``LlmError``.
        """
        ...

    def model_capabilities(self, model: str) -> ModelCapabilities:
        """What ``model`` can do for a decision step, from a local table (M05 D14). No network."""
        ...

    def structured_output_support(self, model: str) -> StructuredSupport:
        """Whether ``model`` can answer with a strict JSON schema, from a local table.

        No network. ``unknown`` when the table does not know the model.
        """
        ...

    def fits_context(self, request: LlmRequest) -> bool | None:
        """Whether the request's messages plus ``max_output_tokens`` fit the model window.

        ``None`` when the window (or the token count) is unknown: then there is no
        pre-check and a provider error maps to ``context_too_large`` (M01 D16).
        Synchronous and CPU-bound; the gateway runs it in a thread.
        """
        ...

    def pricing(self, model: str) -> ModelPricing | None:
        """The model's prices from a local table, or ``None`` when it is unpriced (D13).

        Local only, no network. An unpriced model is never treated as free.
        """
        ...

    def count_tokens(self, model: str, messages: list[ChatMessage]) -> TokenCount:
        """The estimated input tokens of ``messages`` for ``model`` (M03 D9).

        Local only: never a provider count endpoint, which would send interview
        data out. Synchronous and CPU-bound; the caller decides whether it runs
        in a thread (``app.context.budget.GatewayTokenCounter``).
        """
        ...

    def model_window(self, model: str) -> ModelWindow:
        """``model``'s input and output limits from a local table (M03 D8); no network."""
        ...
