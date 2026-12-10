"""The shared LiteLLM streaming loop and exception mapping (M01 D9, D10, D13).

This is the only module that imports ``litellm``. It configures the D10 offline
environment first, because LiteLLM reads those variables at import time
(``tests/unit/test_llm_boundary.py`` keeps it the only one).

Every call is a streamed ``litellm.acompletion`` with:

* ``num_retries=0`` and ``max_retries=0``: LiteLLM and the provider SDK never
  retry, so the gateway's retry policy is the only one;
* an explicit ``api_key`` and ``api_base``: LiteLLM would otherwise read keys
  and base URLs from provider environment variables (an empty key falls back to
  ``OPENAI_API_KEY``), so an empty or blank key is refused before any call;
* ``stream_options={"include_usage": True}``: the provider sends token usage in
  the stream. It may arrive on any chunk, even one that still carries text. It
  is reported as soon as it arrives, before that chunk's text, so an attempt
  that fails or is cancelled afterwards still records it.

Every provider chunk that yields neither text nor new usage is passed on as
``ProviderChunk``: the gateway measures its first-chunk and idle timeouts on
the provider's chunks, not only on text.

**Usage and model as the provider reported them.** LiteLLM rewrites what it
streams out: when the provider sends no usage it adds a usage block from a local
token count, it fills fields the provider left out (``reasoning_tokens=0``), and
it replaces the provider's model name with the requested one. Nothing marks
these as estimates, and D13 forbids storing an estimate as actual usage. So
usage is read from the provider's own chunks (``CustomStreamWrapper.chunks``)
and the model from ``_provider_response_model``. Both are internal attributes of
litellm 1.111.0, guarded by tests; if one is missing the value is reported as
unknown, never invented.

**The output-limit 400 (REA-123).** LiteLLM also replaces GPT-5's 400 "could not
finish the message because max_tokens or model output limit was reached" with
a made-up ``length`` answer: for a non-streamed call with its local prompt count
as usage, for a stream as one chunk without usage, both with the requested
model name. A real answer at ``length`` always has at least one output token, so
``length`` with 0 output tokens, or a lone ``length`` end of a stream, is
reported with unknown usage and model (``llm_output_limit_synthesized`` log).

Exceptions are mapped to D10 codes with fixed messages. The provider's error
text is never copied: it can echo request content.
"""

import asyncio
import contextlib
import json
from collections.abc import AsyncGenerator, Mapping
from datetime import UTC, datetime
from decimal import Decimal
from email.utils import parsedate_to_datetime
from importlib import metadata
from typing import Any

import structlog

from app.llm.offline import ensure_offline_env

ensure_offline_env()

import litellm  # noqa: E402  # only after the offline environment is set
from litellm import exceptions as errors  # noqa: E402
from litellm.utils import select_tokenizer  # noqa: E402

from app.observability.logging import route_library_loggers  # noqa: E402

# The import just gave LiteLLM's loggers their own (unredacted) handler; send
# them through the app's redaction step instead.
route_library_loggers()

# REA-110: LiteLLM also writes banners with plain ``print()``, around the logs:
# ``Provider List`` when ``get_llm_provider`` cannot name a provider, and
# ``Give Feedback / Get Help`` for every provider error it maps. In litellm
# 1.111.0 this flag only turns those prints off; errors are raised and mapped
# exactly as before. The ``Provider List`` banner came on every Baseten call with
# ``reasoning_effort="none"``: LiteLLM's own reasoning-effort probe looks up the
# model without its ``baseten/`` prefix, then catches its own error and lets the
# call go on as a normal chat call (``test_llm_baseten.py`` keeps the evidence).
# Our inputs cannot avoid that lookup, so the prints are switched off.
litellm.suppress_debug_info = True

from app.llm.contracts import (  # noqa: E402
    AdapterStreamEvent,
    CapabilityStatus,
    ChatMessage,
    DecisionStepResult,
    FinishReason,
    LlmRequest,
    ModelCapabilities,
    ModelPricing,
    ModelWindow,
    NormalizedToolCall,
    ProviderChunk,
    StreamEnd,
    StructuredOutput,
    StructuredResult,
    StructuredSupport,
    TextDelta,
    TokenCount,
    ToolCapabilityStatus,
    ToolDefinition,
    Usage,
    UsageReport,
)
from app.llm.errors import AdapterError, ErrorCode  # noqa: E402

logger = structlog.get_logger(__name__)

# D13: where a cost estimate's prices come from. Pinned with the litellm version.
PRICING_SOURCE = f"litellm-local@{metadata.version('litellm')}"

_MESSAGES: dict[ErrorCode, str] = {
    "provider_key_missing": "no API key is configured for this provider",
    "provider_auth_failed": "the provider rejected the API key",
    "provider_permission_denied": "the API key may not use this model",
    "provider_quota_exhausted": "the provider account has no quota left",
    "model_not_found": "the provider does not know this model",
    "context_too_large": "the conversation is too long for this model",
    "content_policy": "the provider refused the content",
    "provider_bad_request": "the provider rejected the request",
    "provider_rate_limited": "the provider is rate limiting requests",
    "provider_unavailable": "the provider is not reachable or failed",
    "provider_timeout": "the provider did not answer in time",
    "stream_interrupted": "the provider stream was interrupted",
    "internal_error": "unexpected error in the LLM adapter",
}
_TRANSIENT: frozenset[ErrorCode] = frozenset(
    {"provider_rate_limited", "provider_unavailable", "provider_timeout"}
)
_FINISH_REASONS: dict[str, FinishReason] = {
    "stop": "stop",
    "length": "length",
    "content_filter": "content_filter",
}
# A decision step names a tool-call ending (REA-122 comment on REA-70); other
# calls offer no tools and keep mapping it to ``other``.
_STEP_FINISH_REASONS: dict[str, FinishReason] = {**_FINISH_REASONS, "tool_calls": "tool_calls"}


def _error(code: ErrorCode, retry_after: float | None = None) -> AdapterError:
    transient = code in _TRANSIENT
    return AdapterError(
        _MESSAGES[code],
        code=code,
        transient=transient,
        retry_after=retry_after if transient else None,
    )


def _get(obj: Any, name: str) -> Any:
    if obj is None:
        return None
    if isinstance(obj, Mapping):
        return obj.get(name)
    return getattr(obj, name, None)


def _is_quota_exhausted(exc: Exception) -> bool:
    """OpenAI reports an empty account as a 429 with error code ``insufficient_quota``."""
    body = _get(exc, "body")
    codes = {_get(body, "code"), _get(_get(body, "error"), "code")}
    return "insufficient_quota" in codes or "insufficient_quota" in str(_get(exc, "message"))


def _seconds_until(http_date: str, now: datetime) -> float | None:
    """Seconds from ``now`` until an HTTP date (RFC 9110), at least 0; None if unparsable."""
    try:
        moment = parsedate_to_datetime(http_date)
    except TypeError, ValueError:
        return None
    if moment.tzinfo is None:  # an HTTP date is always GMT
        moment = moment.replace(tzinfo=UTC)
    return max(0.0, (moment - now).total_seconds())


def _retry_after(exc: Exception, now: datetime) -> float | None:
    """Seconds from ``retry-after-ms``, or ``Retry-After`` as seconds or an HTTP date.

    The gateway caps the wait (20 s); this only reads what the provider asked for.
    """
    headers = _get(_get(exc, "response"), "headers")
    if headers is None:
        return None
    for name, scale in (("retry-after-ms", 0.001), ("retry-after", 1.0)):
        value = headers.get(name)
        if value is None:
            continue
        try:
            seconds = float(value) * scale
        except ValueError:
            return _seconds_until(value, now) if name == "retry-after" else None
        return seconds if seconds >= 0 else None
    return None


def map_exception(exc: Exception, *, now: datetime | None = None) -> AdapterError:
    """A LiteLLM exception as a D10 error. Subclasses are checked before their bases."""
    if isinstance(exc, errors.ContextWindowExceededError):
        return _error("context_too_large")
    if isinstance(exc, errors.ContentPolicyViolationError):
        return _error("content_policy")
    if isinstance(exc, errors.AuthenticationError):
        return _error("provider_auth_failed")
    if isinstance(exc, errors.PermissionDeniedError):
        return _error("provider_permission_denied")
    if isinstance(exc, errors.NotFoundError):
        return _error("model_not_found")
    if isinstance(exc, errors.RateLimitError):
        if _is_quota_exhausted(exc):
            return _error("provider_quota_exhausted")
        return _error("provider_rate_limited", _retry_after(exc, now or datetime.now(UTC)))
    if isinstance(exc, errors.Timeout):  # a subclass of APIConnectionError
        return _error("provider_timeout")
    if isinstance(
        exc,
        errors.APIConnectionError
        | errors.InternalServerError
        | errors.ServiceUnavailableError
        | errors.BadGatewayError,
    ):
        return _error("provider_unavailable")
    if isinstance(exc, errors.BadRequestError | errors.UnprocessableEntityError):
        return _error("provider_bad_request")
    if isinstance(exc, errors.APIError):
        status = _get(exc, "status_code")
        if isinstance(status, int) and status >= 500:
            return _error("provider_unavailable")
    return _error("internal_error")


def _usage(raw: Any) -> Usage:
    return Usage(
        input_tokens=_get(raw, "prompt_tokens"),
        output_tokens=_get(raw, "completion_tokens"),
        total_tokens=_get(raw, "total_tokens"),
        cached_input_tokens=_get(_get(raw, "prompt_tokens_details"), "cached_tokens"),
        reasoning_tokens=_get(_get(raw, "completion_tokens_details"), "reasoning_tokens"),
    )


class _ProviderUsage:
    """Follows the provider's own chunks as LiteLLM collects them, during the stream.

    ``CustomStreamWrapper.chunks`` grows as chunks arrive; only the new part is
    read on each step. Without that attribute usage stays unknown (None).
    """

    def __init__(self, stream: Any) -> None:
        self._stream = stream
        self._read = 0
        self.latest: Usage | None = None

    def update(self) -> bool:
        """Reads new provider chunks. True if they carried usage that differs from before."""
        raw_chunks = getattr(self._stream, "chunks", None)
        if not isinstance(raw_chunks, list):
            return False  # cannot tell: unknown rather than an estimate
        found: Usage | None = None
        for chunk in raw_chunks[self._read :]:
            raw = _get(chunk, "usage")
            if raw is not None:
                found = _usage(raw)
        self._read = len(raw_chunks)
        if found is None or found == self.latest:
            return False
        self.latest = found
        return True


def provider_model(stream: Any) -> str | None:
    """The model name in the provider's response, such as a dated snapshot name."""
    model = getattr(stream, "_provider_response_model", None)
    return model if isinstance(model, str) and model else None


async def stream_completion(
    *,
    model: str,
    request: LlmRequest,
    api_key: str,
    api_base: str,
    options: Mapping[str, Any] | None = None,
) -> AsyncGenerator[AdapterStreamEvent]:
    """One streamed call. ``options`` are adapter-specific LiteLLM arguments."""
    if not api_key.strip():
        raise AdapterError(
            _MESSAGES["provider_key_missing"], code="provider_key_missing", before_call=True
        )
    stream: Any = None
    try:
        stream = await litellm.acompletion(
            model=model,
            messages=wire_messages(request.messages),
            api_key=api_key,
            api_base=api_base,
            max_tokens=request.max_output_tokens,
            stream=True,
            stream_options={"include_usage": True},
            num_retries=0,
            max_retries=0,
            **dict(options or {}),
        )
        finish: str | None = None
        text_seen = False
        usage = _ProviderUsage(stream)
        async for chunk in stream:
            emitted = False
            # Usage first: if the caller stops at this chunk's text, it is already recorded.
            if usage.update() and usage.latest is not None:
                yield UsageReport(usage=usage.latest)
                emitted = True
            for choice in _get(chunk, "choices") or []:
                text = _get(_get(choice, "delta"), "content")
                if text:
                    yield TextDelta(text=text)
                    emitted = text_seen = True
                finish = _get(choice, "finish_reason") or finish
            if not emitted:
                yield ProviderChunk()
        if usage.update() and usage.latest is not None:  # a usage-only chunk at the very end
            yield UsageReport(usage=usage.latest)
        model_reported = provider_model(stream)
        # REA-123: a real stream that stops at the limit sends text or usage
        # (``include_usage``). A lone ``length`` end is LiteLLM's stand-in for
        # the provider's output-limit 400; its model name is the requested one.
        if finish == "length" and not text_seen and usage.latest is None:
            _log_output_limit_synthesized(model, stream=True)
            model_reported = None
        yield StreamEnd(
            finish_reason=_FINISH_REASONS.get(finish or "", "other"),
            model_reported=model_reported,
        )
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        raise map_exception(exc) from None
    finally:
        close = getattr(stream, "aclose", None)
        if close is not None:
            with contextlib.suppress(Exception):  # best effort; the outcome is already known
                await close()


async def complete_structured(
    *,
    model: str,
    request: LlmRequest,
    output: StructuredOutput,
    api_key: str,
    api_base: str,
    options: Mapping[str, Any] | None = None,
) -> StructuredResult:
    """One non-streamed call with a strict JSON schema (M02 D9). Returns the raw
    text, plus the finish reason and whether the model refused (REA-122).

    The same rules as ``stream_completion``: retries off, an explicit key and
    base, a blank key refused before the call, mapped errors with fixed messages.
    ``response_format`` is ``json_schema`` with ``strict: true``; there is no
    fallback to JSON mode. No ``tools`` argument is ever sent.

    **Usage as the provider reported it (D13).** For a non-streamed response
    LiteLLM 1.111.0 puts ``0/0/0`` usage in place of usage the provider did not
    send (a loopback guard test pins this). A request always has input, so an
    all-zero count is not a measurement and is reported as unknown. Neither is
    ``length`` with 0 output tokens (REA-123, see the module docstring). The model
    name the provider answered with is in ``_hidden_params``, an internal
    attribute (guarded the same way); without it the model is unknown.
    """
    response = await _complete_json(
        model=model,
        request=request,
        output=output,
        api_key=api_key,
        api_base=api_base,
        options=options,
        extra={},
    )
    return StructuredResult(**_read_answer(response, model, _FINISH_REASONS))


async def complete_decision_step(
    *,
    model: str,
    request: LlmRequest,
    output: StructuredOutput,
    api_key: str,
    api_base: str,
    options: Mapping[str, Any] | None = None,
) -> DecisionStepResult:
    """One non-streamed decision step (M05 D4, D14): ``complete_structured``
    plus the request's tools in the same call.

    * ``tools`` only when the request has some (none: tool-less phases and
      finalization send no ``tools`` key at all); each with ``strict: true``,
      as the T01 argument schemas are strict-mode schemas.
    * ``parallel_tool_calls`` only when the request sets it (the gateway sets it
      only for a model whose map verifies the flag, REA-70).
    * Never ``tool_choice``: the model decides (D4).

    The tool calls come back with their arguments as the raw string LiteLLM
    hands over; LiteLLM 1.111.0 neither parses nor repairs them (REA-40). A call
    without an id or a name cannot be answered and is counted as invalid.
    ``finish_reason = tool_calls`` is reported as such, not as ``other``.
    """
    extra: dict[str, Any] = {}
    if request.tools:
        extra["tools"] = [_wire_tool(tool) for tool in request.tools]
        if request.parallel_tool_calls is not None:
            extra["parallel_tool_calls"] = request.parallel_tool_calls
    response = await _complete_json(
        model=model,
        request=request,
        output=output,
        api_key=api_key,
        api_base=api_base,
        options=options,
        extra=extra,
    )
    answer = _read_answer(response, model, _STEP_FINISH_REASONS)
    choices = _get(response, "choices") or []
    message = _get(choices[0], "message") if choices else None
    calls, invalid = _tool_calls(_get(message, "tool_calls"))
    return DecisionStepResult(**answer, tool_calls=calls, invalid_tool_calls=invalid)


async def _complete_json(
    *,
    model: str,
    request: LlmRequest,
    output: StructuredOutput,
    api_key: str,
    api_base: str,
    options: Mapping[str, Any] | None,
    extra: Mapping[str, Any],
) -> Any:
    """The non-streamed LiteLLM call shared by structured calls and decision steps."""
    if not api_key.strip():
        raise AdapterError(
            _MESSAGES["provider_key_missing"], code="provider_key_missing", before_call=True
        )
    try:
        return await litellm.acompletion(
            model=model,
            messages=wire_messages(request.messages),
            api_key=api_key,
            api_base=api_base,
            max_tokens=request.max_output_tokens,
            stream=False,
            response_format={
                "type": "json_schema",
                "json_schema": {"name": output.name, "schema": output.json_schema, "strict": True},
            },
            num_retries=0,
            max_retries=0,
            **dict(options or {}),
            **dict(extra),
        )
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        raise map_exception(exc) from None


def _read_answer(
    response: Any, model: str, finish_reasons: Mapping[str, FinishReason]
) -> dict[str, Any]:
    """The fields of a ``StructuredResult`` from a non-streamed response."""
    choices = _get(response, "choices") or []
    choice = choices[0] if choices else None
    message = _get(choice, "message")
    content = _get(message, "content")
    # REA-122: why the answer ended. LiteLLM 1.111.0 keeps OpenAI's
    # ``message.refusal`` and the provider's ``finish_reason`` on a non-streamed
    # response (a loopback test pins both). The refusal text is never kept.
    refusal = _get(message, "refusal")
    finish = _get(choice, "finish_reason")
    usage = _reported_usage(_get(response, "usage"))
    model_reported = _hidden_model(response)
    # REA-123: a provider that stops at the output limit has produced at least
    # one output token and reports it. ``length`` with 0 output tokens is
    # LiteLLM's stand-in for the provider's output-limit 400: its prompt count
    # is a local estimate and its model name the requested one.
    if finish == "length" and usage is not None and usage.output_tokens == 0:
        _log_output_limit_synthesized(model, stream=False)
        usage = model_reported = None
    return {
        "content": content if isinstance(content, str) else "",
        "usage": usage,
        "model_reported": model_reported,
        "finish_reason": finish_reasons.get(finish, "other") if isinstance(finish, str) else None,
        "refused": isinstance(refusal, str) and bool(refusal.strip()),
    }


def _tool_calls(raw: Any) -> tuple[list[NormalizedToolCall], int]:
    """The provider's tool calls, normalized, and how many could not be.

    Arguments stay the provider's string. A provider that sent an object
    instead gets it as compact JSON, so the executor parses one form.
    """
    calls: list[NormalizedToolCall] = []
    invalid = 0
    for item in raw or []:
        call_id = _get(item, "id")
        function = _get(item, "function")
        name = _get(function, "name")
        arguments = _get(function, "arguments")
        if not isinstance(call_id, str) or not call_id or not isinstance(name, str):
            invalid += 1
            continue
        if arguments is None:
            arguments = ""
        elif not isinstance(arguments, str):
            try:
                arguments = json.dumps(arguments, separators=(",", ":"))
            except TypeError, ValueError:
                invalid += 1
                continue
        calls.append(NormalizedToolCall(id=call_id, name=name, arguments_raw=arguments))
    return calls, invalid


def _wire_tool(tool: ToolDefinition) -> dict[str, Any]:
    return {
        "type": "function",
        "function": {
            "name": tool.name,
            "description": tool.description,
            "parameters": tool.parameters,
            "strict": True,
        },
    }


def wire_messages(messages: list[ChatMessage]) -> list[dict[str, Any]]:
    """Messages in the OpenAI wire format (also Baseten's).

    A plain message is ``role`` and ``content`` only, as before M05. An
    assistant message with tool calls carries them (content ``None`` when it
    has none); a ``tool`` message names its call (``tool_call_id``).
    """
    wire: list[dict[str, Any]] = []
    for message in messages:
        item: dict[str, Any] = {"role": message.role, "content": message.content}
        if message.tool_calls:
            item["content"] = message.content or None
            item["tool_calls"] = [
                {
                    "id": call.id,
                    "type": "function",
                    "function": {"name": call.name, "arguments": call.arguments_raw},
                }
                for call in message.tool_calls
            ]
        if message.tool_call_id is not None:
            item["tool_call_id"] = message.tool_call_id
        wire.append(item)
    return wire


def _log_output_limit_synthesized(model: str, *, stream: bool) -> None:
    """REA-123: the cause, which the error code (``*_truncated``) does not name:
    the provider rejected the call because not one visible token fit the output
    limit (reasoning can use it all). No content: the model name and the path."""
    logger.warning("llm_output_limit_synthesized", model=model, stream=stream)


def _reported_usage(raw: Any) -> Usage | None:
    if raw is None:
        return None
    usage = _usage(raw)
    counts = (usage.input_tokens, usage.output_tokens, usage.total_tokens)
    if all(count in (None, 0) for count in counts):
        return None  # LiteLLM's stand-in for "the provider sent none"
    return usage


def _hidden_model(response: Any) -> str | None:
    """The provider's model name. For some providers (``baseten/``) LiteLLM puts its
    own provider prefix in front of it; that prefix is not the provider's and is removed."""
    hidden = getattr(response, "_hidden_params", None)
    if not isinstance(hidden, Mapping):
        return None
    model = hidden.get("provider_response_model")
    if not isinstance(model, str) or not model:
        return None
    prefix = hidden.get("custom_llm_provider")
    if isinstance(prefix, str) and prefix and model.startswith(f"{prefix}/"):
        model = model.removeprefix(f"{prefix}/")
    return model or None


def _map_status(model: str, key: str) -> ToolCapabilityStatus:
    """One capability from LiteLLM's local model map; no network (M05 D14).

    ``True`` is ``verified``, ``False`` is ``unsupported``; anything else, and a
    model the map does not know, is ``unverified``. LiteLLM's own
    ``supports_*`` helpers return ``False`` for a missing value, which would
    turn "unknown" into "unsupported" (REA-40), so the map is read directly.
    """
    try:
        info = litellm.get_model_info(model)
    except Exception:
        return "unverified"
    value = info.get(key)
    if value is True:
        return "verified"
    if value is False:
        return "unsupported"
    return "unverified"


def model_capabilities(model: str) -> ModelCapabilities:
    """What ``model`` can do for a decision step (M05 D14), from the local map."""
    return ModelCapabilities(
        supports_tools=_map_status(model, "supports_function_calling"),
        supports_parallel_flag=_map_status(model, "supports_parallel_function_calling"),
        supports_structured_output=_map_status(model, "supports_response_schema"),
    )


_STRUCTURED_SUPPORT: dict[ToolCapabilityStatus, StructuredSupport] = {
    "verified": "supported",
    "unsupported": "unsupported",
    "unverified": "unknown",
}


def structured_output_support(model: str) -> StructuredSupport:
    """From LiteLLM's local model map (``supports_response_schema``); no network.

    ``unknown`` when the map does not know the model or says nothing about it.
    The same reading as ``model_capabilities``, so the two cannot disagree.
    """
    return _STRUCTURED_SUPPORT[_map_status(model, "supports_response_schema")]


def capability_status(model: str) -> CapabilityStatus:
    """``verified`` if LiteLLM's local model map knows the model (D11).

    A model missing from the map is ``unverified`` and still allowed. A model the
    map says cannot stream is refused: streaming is required.
    """
    try:
        info = litellm.get_model_info(model)
    except Exception:
        return "unverified"
    if info.get("supports_native_streaming") is False:
        raise AdapterError("the model does not support streaming", code="provider_bad_request")
    return "verified"


def fits_context(model: str, request: LlmRequest) -> bool | None:
    """The M01 D16 pre-call check: estimated input tokens + ``max_output_tokens``
    must fit the model's input window (``max_input_tokens`` in LiteLLM's local map).

    ``None`` (no pre-check) only when the model or its window is unknown. When the
    window is known but the local token count fails (a broken tokenizer or
    cache), the check is not skipped: it raises ``internal_error`` and no call is
    made. The count is an estimate from LiteLLM's tokenizer; it is used only for
    this check and never stored as usage (D13). No network.
    """
    try:
        window = litellm.get_model_info(model).get("max_input_tokens")
    except Exception:
        return None
    if not isinstance(window, int) or window <= 0:
        return None
    try:
        estimate = litellm.token_counter(model=model, messages=wire_messages(request.messages))
    except Exception as exc:
        # The type only: the message could quote request content.
        logger.error("token_count_failed", error_type=type(exc).__name__)
        raise AdapterError(
            "the local token count for the context check failed", code="internal_error"
        ) from None
    return int(estimate) + request.max_output_tokens <= window


# M03 D9: the only provider whose models LiteLLM counts with their own tiktoken
# encoding by design. For any other provider tiktoken is LiteLLM's fallback.
_TIKTOKEN_NATIVE_PROVIDERS = frozenset({"openai"})


def count_message_tokens(model: str, messages: list[ChatMessage], *, provider: str) -> TokenCount:
    """The local estimate of ``messages``' input tokens for ``model`` (M03 D9).

    ``litellm.token_counter`` on the rendered messages, so role overhead is
    counted. Never ``litellm.acount_tokens`` or a provider count endpoint: they
    send interview data over the network. Offline mode keeps the tokenizer
    local: LiteLLM uses only the tokenizers its wheel bundles and the verified
    tiktoken cache (``app.llm.offline``), never a download.

    ``tokenizer_fallback`` is true when LiteLLM picked its tiktoken encoding for
    a model of another provider than OpenAI: it has no tokenizer for that model
    (or could not load it), so the count is approximate. It is recorded, not an
    error. ``select_tokenizer`` is the choice ``token_counter`` itself makes.

    A failing count raises ``internal_error`` with the error type only in the
    log: the message could quote request content.
    """
    try:
        tokens = litellm.token_counter(model=model, messages=wire_messages(messages))
        tokenizer = select_tokenizer(model)["type"]
    except Exception as exc:
        logger.error("token_count_failed", error_type=type(exc).__name__)
        raise AdapterError("the local token count failed", code="internal_error") from None
    fallback = tokenizer == "openai_tokenizer" and provider not in _TIKTOKEN_NATIVE_PROVIDERS
    return TokenCount(tokens=int(tokens), estimator="litellm_local", tokenizer_fallback=fallback)


def _limit(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        return None
    return value


def model_window(model: str) -> ModelWindow:
    """``max_input_tokens`` and ``max_output_tokens`` from LiteLLM's local model map (M03 D8).

    No network. A model the map does not know, or a missing or unusable value,
    is unknown (``None``), never a guessed default: the budget then falls back
    to ``APP_<PROVIDER>_MAX_INPUT_TOKENS`` or fails with ``context_window_unknown``.
    """
    try:
        info = litellm.get_model_info(model)
    except Exception:
        return ModelWindow()
    return ModelWindow(
        max_input_tokens=_limit(info.get("max_input_tokens")),
        max_output_tokens=_limit(info.get("max_output_tokens")),
    )


def _price(value: Any) -> Decimal | None:
    """A per-token price from the map: a number, or ``None`` when absent or unusable."""
    if isinstance(value, bool) or not isinstance(value, int | float) or value < 0:
        return None
    return Decimal(str(value))


def model_pricing(model: str) -> ModelPricing | None:
    """The model's prices from LiteLLM's local cost map (D13). No network.

    ``None`` (unpriced) when the map does not know the model (``get_model_info``
    raises) or its input or output price is missing or zero: LiteLLM reports 0.0
    for prices it does not have, and an unknown price is never treated as free.
    A missing cached-input price stays ``None``; the cost rule then uses the
    input price for cached tokens.
    """
    try:
        info = litellm.get_model_info(model)
    except Exception:
        return None
    input_price = _price(info.get("input_cost_per_token"))
    output_price = _price(info.get("output_cost_per_token"))
    if not input_price or not output_price:  # None or zero
        return None
    return ModelPricing(
        input_per_token=input_price,
        output_per_token=output_price,
        cached_input_per_token=_price(info.get("cache_read_input_token_cost")),
        source=PRICING_SOURCE,
    )
