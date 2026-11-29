"""One streamed chat call through LiteLLM, reduced to safe measurements.

Used by the keyless tests (against ``spike.fake_baseten``) and by the paid
smoke (``spike.live_probe``). The summary keeps timings, sizes, usage and the
finish reason. The answer text stays in memory for checks such as "is it valid
JSON"; callers decide what to persist. Provider error text is never kept: only
the exception class and HTTP status.
"""

import contextlib
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Literal

import litellm


@dataclass(frozen=True)
class UsageFacts:
    input_tokens: int | None
    output_tokens: int | None
    total_tokens: int | None
    cached_input_tokens: int | None
    reasoning_tokens: int | None


@dataclass
class StreamSummary:
    first_chunk_ms: float | None = None
    first_content_ms: float | None = None
    total_ms: float | None = None
    chunk_count: int = 0
    content: str = field(default="", repr=False)
    reasoning_chars: int = 0
    tool_calls: list[tuple[str, str]] = field(default_factory=list, repr=False)
    finish_reason: str | None = None
    usage: UsageFacts | None = None
    # "provider": a raw chunk carried usage. "litellm_estimate": LiteLLM built
    # it from a local token count (finding L2). "unknown": cannot tell.
    usage_source: Literal["provider", "litellm_estimate", "unknown"] | None = None
    error: str | None = None

    @property
    def content_chars(self) -> int:
        return len(self.content)


def _get(obj: Any, name: str) -> Any:
    if obj is None:
        return None
    if isinstance(obj, dict):
        return obj.get(name)
    return getattr(obj, name, None)


def _usage(raw: Any) -> UsageFacts:
    return UsageFacts(
        input_tokens=_get(raw, "prompt_tokens"),
        output_tokens=_get(raw, "completion_tokens"),
        total_tokens=_get(raw, "total_tokens"),
        cached_input_tokens=_get(_get(raw, "prompt_tokens_details"), "cached_tokens"),
        reasoning_tokens=_get(_get(raw, "completion_tokens_details"), "reasoning_tokens"),
    )


def _usage_source(stream: Any) -> Literal["provider", "litellm_estimate", "unknown"]:
    # CustomStreamWrapper.chunks holds the provider chunks as LiteLLM parsed
    # them, before it appends a usage block of its own. Internal API of
    # litellm 1.111.0: if it disappears, say so rather than guess.
    raw_chunks = getattr(stream, "chunks", None)
    if not isinstance(raw_chunks, list):
        return "unknown"
    reported = any(_get(chunk, "usage") is not None for chunk in raw_chunks)
    return "provider" if reported else "litellm_estimate"


def _error_label(exc: Exception) -> str:
    status = getattr(exc, "status_code", None)
    return f"{type(exc).__name__}({status})" if status is not None else type(exc).__name__


async def probe_stream(
    *,
    model: str,
    messages: list[dict[str, Any]],
    api_key: str,
    api_base: str,
    max_tokens: int,
    extra: dict[str, Any] | None = None,
    raise_client_errors: bool = False,
    clock: Callable[[], float] = time.perf_counter,
) -> StreamSummary:
    """Stream one completion and summarise it.

    ``api_key`` and ``api_base`` are always explicit: LiteLLM would otherwise
    fall back to ``BASETEN_API_KEY`` / ``BASETEN_API_BASE``, and an empty key
    to ``OPENAI_API_KEY`` (finding L3), so an empty key is refused here.

    Retries are off at both layers (M00 D10). For ``baseten/`` LiteLLM drops
    ``max_retries`` unless it is listed in ``allowed_openai_params`` (finding
    L1), so it always is. ``raise_client_errors`` re-raises LiteLLM's own
    pre-request validation errors (``UnsupportedParamsError``), which never
    reach the provider.
    """
    if not api_key.strip():
        raise ValueError(
            "api_key is empty; refusing to let LiteLLM pick a key from the environment"
        )
    params = dict(extra or {})
    params["allowed_openai_params"] = [*params.get("allowed_openai_params", []), "max_retries"]
    summary = StreamSummary()
    tool_names: dict[int, str] = {}
    tool_args: dict[int, list[str]] = {}
    started = clock()
    stream: Any = None

    def elapsed_ms() -> float:
        return (clock() - started) * 1000

    try:
        stream = await litellm.acompletion(
            model=model,
            messages=messages,
            api_key=api_key,
            api_base=api_base,
            max_tokens=max_tokens,
            stream=True,
            stream_options={"include_usage": True},
            num_retries=0,
            max_retries=0,
            **params,
        )
        async for chunk in stream:
            summary.chunk_count += 1
            if summary.first_chunk_ms is None:
                summary.first_chunk_ms = elapsed_ms()
            raw_usage = _get(chunk, "usage")
            if raw_usage is not None:
                summary.usage = _usage(raw_usage)
            for choice in _get(chunk, "choices") or []:
                delta = _get(choice, "delta")
                text = _get(delta, "content")
                if text:
                    if summary.first_content_ms is None:
                        summary.first_content_ms = elapsed_ms()
                    summary.content += text
                reasoning = _get(delta, "reasoning_content")
                if reasoning:
                    summary.reasoning_chars += len(reasoning)
                for call in _get(delta, "tool_calls") or []:
                    index = _get(call, "index") or 0
                    function = _get(call, "function")
                    name = _get(function, "name")
                    if name:
                        tool_names[index] = name
                    tool_args.setdefault(index, []).append(_get(function, "arguments") or "")
                finish = _get(choice, "finish_reason")
                if finish:
                    summary.finish_reason = finish
        if summary.usage is not None:
            summary.usage_source = _usage_source(stream)
    except litellm.UnsupportedParamsError:
        if raise_client_errors:
            raise
        summary.error = "UnsupportedParamsError"
    except Exception as exc:  # summarised by class and status only, never its text
        summary.error = _error_label(exc)
    finally:
        # Release the HTTP stream even when it failed half way.
        close = getattr(stream, "aclose", None)
        if close is not None:
            with contextlib.suppress(Exception):  # closing is best effort
                await close()
    summary.total_ms = elapsed_ms()
    summary.tool_calls = [
        (tool_names.get(i, ""), "".join(parts)) for i, parts in sorted(tool_args.items())
    ]
    return summary
