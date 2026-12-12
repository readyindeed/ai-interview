"""The single entry point for runtime AI inference (M01 D9, D10; M02 D9).

One gateway serves one interview session and its one selected provider and
``ModelConfig``. What it adds on top of the adapter:

* **Isolation.** A request for another provider, or for a model or profile other
  than the session's, is rejected before any call. Nothing is rerouted, no model
  is swapped and there is no fallback provider.
* **Retries.** Transient failures are retried per ``RetryPolicy``, but only until
  the first ``TextDelta`` reaches the caller. After that an error becomes
  ``stream_interrupted``: retrying then would repeat text the user already saw.
* **A stream that ends early (REA-122).** ``StreamEnd`` with ``finish_reason``
  ``length`` fails the attempt with ``response_truncated``, ``content_filter``
  with ``content_policy``. The ``StreamEnd`` is not passed on, so the caller
  commits nothing; neither is retried automatically. Both codes, like the
  gateway's timeouts, keep their name after text (``_KEPT_AFTER_TEXT``).
* **Timeouts** (``asyncio.timeout``): to the first chunk, between chunks, and in
  total per attempt. They are measured on the provider's chunks: adapters yield
  ``ProviderChunk`` for a chunk without text, which resets the timer and is
  never passed on, so a provider that sends role or keep-alive chunks before
  its first text does not time out. Each maps to ``provider_timeout``
  (``retryable``: the user may press Retry) and is **never retried
  automatically** (REA-113, amending D10). With the D10 numbers every gateway
  timeout fires at 30 s or later, past the 30 s retry budget, so a retry could
  never start anyway; and another 45 s of waiting inside the turn is worse than
  an immediate Retry button. A timeout raised by the provider SDK (LiteLLM
  ``Timeout``, such as a connect timeout) is a different error and stays
  transient.
* **Attempt metadata.** Every attempt that reached the provider, including
  failed, cancelled and retried ones, is passed to the ``recorder`` callback as
  an ``AttemptRecord``
  (M01-T06 persists it). The record carries the cost estimate (D13): the
  adapter's local prices (``LlmAdapter.pricing``) applied to the reported
  usage by ``app.llm.usage``. It is computed here, inside ``app.llm``, because
  code outside the package may not import ``usage`` or an adapter. A failing
  price lookup leaves the cost unknown; it never fails the call. The record is
  written even when the caller is cancelled (``asyncio.shield``); a failing
  recorder is logged, never fatal. A refusal before any call
  (``LlmError.before_call``: no key, wrong provider) is not a provider attempt
  (D5): it gets no record, only an ``llm_call_refused`` log line (REA-113).

**Debug traces (M03 D11, REA-46).** An optional ``tracer`` gets an
``AttemptTrace`` for every recorded attempt: the request as sent, the answer
text as far as it got and, for a structured answer that failed its schema, the
validation error and the raw answer. It runs after the recorder, in the same
shielded task, so the trace can name the attempt's ``llm_calls`` row
(``call_id``). Without a tracer no answer text is kept. A failing tracer is
logged (``llm_attempt_trace_failed``, type only) and never fails the call. It
changes nothing about the call itself: no extra request, no other retry.

The adapter's stream is always closed (``aclosing``), also on cancellation and
when the caller stops reading early. ``CancelledError`` is never swallowed.

**Structured calls (M02 D9).** ``invoke_structured`` makes one non-streamed
call with a strict JSON schema and parses the answer; see its docstring. It
shares the attempt loop (``_attempts`` and ``_recorded``) with ``stream``, so
retries, records and pre-call refusals follow one set of rules.

**Decision steps with tools (M05 D4, D14; REA-70).** ``invoke_decision_step``
is the structured call plus tools, in the same attempt loop; see its docstring.
``stream`` and ``invoke_structured`` refuse a request that carries tools: the
response model never receives tools (M05 D2).

**Context fit (D16).** ``check_context_fit`` asks the adapter whether the
request fits the model window before any call; it raises ``context_too_large``
when it does not. Callers run it before ``stream``. It stays the last safety
net: the M03 context budget (``app.context.budget``) is the primary check, and
reads ``count_input_tokens`` and ``model_window`` (M03 D8, D9, A3) for one of
the session's models. Both are local: no provider call, no attempt record.

``create_gateway`` builds the gateway for a session from the settings:
``APP_LLM_ADAPTER=fake`` serves the provider with ``FakeLlmAdapter`` (D15),
playing the built-in demo answer unless a script is given.
"""

import asyncio
import contextlib
import functools
import random
import time
import uuid
from collections.abc import (
    AsyncGenerator,
    AsyncIterator,
    Awaitable,
    Callable,
    Iterable,
    Mapping,
    Sequence,
)
from contextlib import aclosing
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

import structlog
from pydantic import BaseModel, ValidationError

from app.config import Settings
from app.llm.capabilities import check_eligibility, required_for_task
from app.llm.contracts import (
    AdapterStreamEvent,
    AttemptRecord,
    AttemptStatus,
    AttemptTrace,
    CallParams,
    ChatMessage,
    Correlation,
    DecisionStep,
    DecisionStepResult,
    FinishReason,
    LlmRequest,
    LlmStreamEvent,
    ModelCapabilities,
    ModelConfig,
    ModelPricing,
    ModelWindow,
    NormalizedToolCall,
    PromptRef,
    ProviderChunk,
    StreamEnd,
    StructuredAnswer,
    StructuredOutput,
    StructuredResult,
    Task,
    TextDelta,
    TokenCount,
    ToolDefinition,
    TraceValidationFailure,
    Usage,
    UsageReport,
)
from app.llm.errors import ErrorCode, LlmError, ProviderMismatchError
from app.llm.fake import (
    FakeLlmAdapter,
    FakeReportAnswers,
    FakeScriptBook,
    FakeStructured,
    ScriptEntry,
    StructuredEntry,
    demo_script,
    load_fixture,
)
from app.llm.offline import ensure_offline_env
from app.llm.ports import LlmAdapter
from app.llm.profiles import profile_for
from app.llm.retry import RetryPolicy
from app.llm.structured import strict_json_schema
from app.llm.usage import estimate_cost

if TYPE_CHECKING:  # the adapters import LiteLLM; only their types are needed here
    from app.llm.adapters.baseten import BasetenAdapter
    from app.llm.adapters.openai import OpenAIAdapter

logger = structlog.get_logger(__name__)

DEFAULT_MAX_OUTPUT_TOKENS = 1024  # D11
SUPPORTED_PROVIDERS = ("openai", "baseten")  # D11; M07a adds anthropic and gemini

type AttemptRecorder = Callable[[AttemptRecord], Awaitable[None]]
# M03 D11: receives each recorded attempt's request and answer for a debug trace.
type AttemptTracer = Callable[[AttemptTrace], Awaitable[None]]
type KeyProvider = Callable[[], str | None]
# Builds the gateway of one turn attempt for a session's provider and frozen
# ``ModelConfig``, with its recorder and its tracer (``None`` when debug tracing
# is off). The app's default wraps ``create_gateway``; tests pass their own.
type GatewayFactory = Callable[
    [str, ModelConfig, AttemptRecorder, AttemptTracer | None], LlmGateway
]


@dataclass(frozen=True)
class Timeouts:
    first_chunk_seconds: float = 45
    idle_seconds: float = 30
    total_seconds: float = 120
    # A structured call is not streamed: one limit for the whole call (decided
    # on 2026-12-02, REA-19). Like the stream timeouts, never retried automatically.
    structured_seconds: float = 45


DEFAULT_RETRY_POLICY = RetryPolicy()
DEFAULT_TIMEOUTS = Timeouts()


@dataclass
class _Attempt:
    """What one attempt has seen so far; becomes an ``AttemptRecord``."""

    number: int
    started_clock: float
    started_at: datetime
    status: AttemptStatus = "failed"
    error_code: str | None = None
    answered: bool = False  # the adapter yielded something: the request reached the provider
    refused: bool = False  # refused before any call: no attempt record
    text_seen: bool = False
    ttft_ms: float | None = None
    usage: Usage | None = None
    model_reported: str | None = None
    # For the tracer only (REA-46): kept only when the gateway has one.
    call_id: uuid.UUID = field(default_factory=uuid.uuid4)
    text_parts: list[str] = field(default_factory=list)
    finish_reason: FinishReason | None = None
    validation_failure: TraceValidationFailure | None = None


class LlmGateway:
    def __init__(
        self,
        session_provider: str,
        adapter: LlmAdapter,
        *,
        model_config: ModelConfig,
        recorder: AttemptRecorder | None = None,
        tracer: AttemptTracer | None = None,
        retry_policy: RetryPolicy = DEFAULT_RETRY_POLICY,
        timeouts: Timeouts = DEFAULT_TIMEOUTS,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        clock: Callable[[], float] = time.monotonic,
        rand: Callable[[], float] = random.random,  # backoff jitter, not cryptography
        configured_max_input_tokens: int | None = None,
    ) -> None:
        if adapter.provider != session_provider:
            raise ProviderMismatchError(expected=session_provider, actual=adapter.provider)
        self._session_provider = session_provider
        self._adapter = adapter
        self._model_config = model_config
        self._recorder = recorder
        self._tracer = tracer
        self._retry_policy = retry_policy
        self._timeouts = timeouts
        self._sleep = sleep
        self._clock = clock
        self._rand = rand
        self._configured_max_input_tokens = configured_max_input_tokens

    @property
    def session_provider(self) -> str:
        return self._session_provider

    @property
    def configured_max_input_tokens(self) -> int | None:
        """``APP_<PROVIDER>_MAX_INPUT_TOKENS``: the window when the model map has none (M03 D8)."""
        return self._configured_max_input_tokens

    def model_for(self, task: Task) -> str:
        """The session's model for ``task``: the one ``build_request`` would use."""
        return self._model_config.model_for(profile_for(task))

    @property
    def adapter_name(self) -> str:
        return self._adapter.name

    def build_request(
        self,
        *,
        task: Task,
        messages: list[ChatMessage],
        prompt_ref: PromptRef,
        correlation: Correlation | None = None,
        max_output_tokens: int = DEFAULT_MAX_OUTPUT_TOKENS,
        context_meta: dict[str, Any] | None = None,
    ) -> LlmRequest:
        """A request for this session: its provider, the task's profile and that profile's model.

        ``context_meta`` (M03 D13) is recorded with every attempt of the call.
        """
        profile = profile_for(task)
        return LlmRequest(
            provider=self._session_provider,
            model=self._model_config.model_for(profile),
            messages=messages,
            task=task,
            profile=profile,
            max_output_tokens=max_output_tokens,
            prompt_ref=prompt_ref,
            correlation=correlation or Correlation(),
            context_meta=context_meta,
        )

    def _check(self, request: LlmRequest) -> None:
        if request.provider != self._session_provider:
            raise ProviderMismatchError(expected=self._session_provider, actual=request.provider)
        if request.profile != profile_for(request.task) or request.model != (
            self._model_config.model_for(request.profile)
        ):
            raise LlmError(
                "the request's model or profile does not match the session's configuration",
                code="internal_error",
                retryable=False,
            )

    def _check_session_model(self, model: str) -> None:
        config = self._model_config
        if model not in (config.fast, config.balanced, config.quality):
            raise LlmError(
                "the model is not one of the session's models",
                code="internal_error",
                retryable=False,
            )

    def count_input_tokens(self, *, model: str, messages: list[ChatMessage]) -> TokenCount:
        """The local estimate of ``messages``' input tokens for one of the session's models.

        Synchronous and CPU-bound (it may load a tokenizer the first time);
        ``app.context.budget.GatewayTokenCounter`` runs a large input in a thread.
        Never a provider count endpoint (M03 D9).
        """
        self._check_session_model(model)
        return self._adapter.count_tokens(model, messages)

    def model_window(self, model: str) -> ModelWindow:
        """One of the session's models' limits from the adapter's local table (M03 D8)."""
        self._check_session_model(model)
        return self._adapter.model_window(model)

    async def check_context_fit(self, request: LlmRequest) -> None:
        """Raises ``context_too_large`` when the adapter knows the request cannot fit.

        An unknown window means no pre-check (D16). The token count is CPU work
        (and loads the tokenizer the first time), so it runs in a thread.
        """
        self._check(request)
        fits = await asyncio.to_thread(self._adapter.fits_context, request)
        if fits is False:
            raise LlmError("the conversation is too long for this model", code="context_too_large")

    async def stream(self, request: LlmRequest) -> AsyncGenerator[LlmStreamEvent]:
        """Stream the call, retrying transient failures until the first text delta.

        Iterate it inside ``async with contextlib.aclosing(gateway.stream(...))``:
        if the caller is cancelled while it handles an event, the stream (and the
        provider's HTTP stream) is then closed and the attempt recorded at once,
        not later when the event loop finalizes the abandoned generator.
        """
        self._check(request)
        _check_no_tools(request)
        self._check_capabilities(
            request, self._adapter.model_capabilities(request.model), tools=False
        )
        params = self._stream_params(request)
        run = functools.partial(self._stream_attempt, request)
        async with aclosing(self._attempts(request, params, run)) as events:
            async for event in events:
                yield event

    async def invoke_structured[M: BaseModel](self, request: LlmRequest, schema: type[M]) -> M:
        """One structured, non-streamed call, parsed into ``schema`` (M02 D9).

        * Before any call: the session's provider and model (as ``stream``), then
          the model's ``structured_output`` capability (M07 D5).
          ``known_incompatible`` raises ``model_capability_missing`` (not
          retryable) and nothing is recorded; ``unverified`` is allowed,
          ``unknown`` with a logged warning (A1).
        * The schema sent is strict (``strict_json_schema``). There is never a
          fallback to JSON mode or to prompt-only JSON.
        * The same attempt loop as ``stream``: retries, the recorded attempt,
          pre-call refusals. One limit covers the whole call
          (``Timeouts.structured_seconds``, 45 s): with no stream there is no
          first chunk to wait for separately.
        * An answer that cannot be used fails the attempt with the code of its
          cause (REA-122), checked in this order: a refusal is
          ``decision_refused``; ``finish_reason = content_filter`` is
          ``content_policy``, even if it parses; text that does not parse is
          ``decision_truncated`` after ``length`` and ``decision_invalid``
          otherwise. A parsing answer at ``length`` is used. There is no repair
          call and no automatic retry. The attempt is recorded with its usage
          (the provider answered) and that code, which never quotes the output.
        """
        return (await self.invoke_structured_call(request, schema)).answer

    async def invoke_structured_call[M: BaseModel](
        self, request: LlmRequest, schema: type[M]
    ) -> StructuredAnswer[M]:
        """``invoke_structured``, with the id of the call that answered (M06 D6)."""
        self._check(request)
        _check_no_tools(request)
        self._check_capabilities(
            request, self._adapter.model_capabilities(request.model), tools=False
        )
        output = StructuredOutput(name=schema.__name__, json_schema=strict_json_schema(schema))
        params = self._structured_params(request)
        run = functools.partial(self._structured_attempt, request, output, schema)
        async with aclosing(self._attempts(request, params, run)) as results:
            # Read to the end, so the attempt finishes (and is recorded) as succeeded.
            parsed = [result async for result in results]
        if len(parsed) != 1:
            raise LlmError("the structured call gave no single answer", code="internal_error")
        return parsed[0]

    async def invoke_decision_step[M: BaseModel](
        self,
        request: LlmRequest,
        schema: type[M],
        *,
        tools: Sequence[ToolDefinition] = (),
        parallel_tool_calls: bool = False,
    ) -> DecisionStep[M]:
        """One decision step (M05 D4, D14): ``schema`` and ``tools`` in the same
        non-streamed call. Returns tool calls or a validated decision.

        * **Before any call.** The session's provider, model and profile (as
          ``invoke_structured``), task ``decision`` only. Then the model's
          capabilities (``LlmAdapter.model_capabilities``, M07 D5): structured
          output always; tool calling and tools with structured output when
          ``tools`` is not empty. ``known_incompatible`` raises
          ``model_capability_missing`` (not retryable, no record); nothing is
          switched. ``unverified`` is allowed, ``unknown`` with one warning per
          step (A1).
        * **What is sent.** ``tools`` replaces any on the request; none means no
          ``tools`` parameter (tool-less phases, finalization). The parallel
          flag (``parallel_tool_calls``, false in D4) is sent with tools only
          when its capability is ``verified`` or ``unverified`` (M07 A1; REA-70
          S1): Baseten's default model, which no source supports, gets none.
        * **Retries and records.** The attempt loop of ``invoke_structured``:
          a retried step is still one step, each attempt one ``llm_calls`` row
          whose ``params`` hold the tools offered, the flag as sent and the
          capabilities as checked.
        * **Reading the answer** (REA-122 order, agreed for REA-70 S2/S4): a
          refusal is ``decision_refused``; a filter is ``content_policy``. With
          tools offered, tool calls win: cut off (``length``) they are
          ``decision_truncated``, a call without id or name is
          ``decision_invalid``, otherwise the step returns them with raw
          arguments, and any content only reaches the debug trace. Without
          tool calls, or when no tools were offered, the content must parse
          as ``schema`` (M02 rules: ``decision_truncated`` after ``length``,
          else ``decision_invalid``; no repair call); calls from a step that
          offered no tools come back as ``ignored_tool_calls``.
        """
        self._check(request)
        if request.task != "decision":
            raise LlmError(
                "a decision step must use the decision task", code="internal_error", retryable=False
            )
        capabilities = self._adapter.model_capabilities(request.model)
        self._check_capabilities(request, capabilities, tools=bool(tools))
        send_parallel = bool(tools) and capabilities.parallel_tool_calls in (
            "verified",
            "unverified",
        )
        request = request.model_copy(
            update={
                "tools": list(tools),
                "parallel_tool_calls": parallel_tool_calls if send_parallel else None,
            }
        )
        output = StructuredOutput(name=schema.__name__, json_schema=strict_json_schema(schema))
        params = self._structured_params(request).model_copy(
            update={
                "tools_offered": len(tools),
                "parallel_tool_calls": request.parallel_tool_calls,
                "capabilities": capabilities,
            }
        )
        run = functools.partial(self._decision_step_attempt, request, output, schema)
        async with aclosing(self._attempts(request, params, run)) as results:
            steps = [result async for result in results]
        if len(steps) != 1:
            raise LlmError("the decision step gave no single answer", code="internal_error")
        return steps[0]

    def _check_capabilities(
        self, request: LlmRequest, capabilities: ModelCapabilities, *, tools: bool
    ) -> None:
        """The call-time check (M07 D5, A1, A2): what ``request.task`` needs, through
        the one eligibility function. A ``known_incompatible`` capability refuses
        the call before it is made; the model is never switched. Unverified and
        unknown ones are allowed; only ``unknown`` ones (no source says the model
        can do it) are logged, once per call, as before A1. ``unverified`` is the
        normal V1 state, shown in the UI and the session snapshot instead."""
        required = required_for_task(request.task, tools=tools)
        result = check_eligibility(capabilities, required)
        if result.verdict == "incompatible":
            logger.warning(
                "llm_capability_missing",
                capabilities=list(result.incompatible),
                provider=request.provider,
                model=request.model,
                task=request.task,
            )
            raise LlmError(
                "the session's model cannot do what this call needs; "
                "start a new session with another model",
                code="model_capability_missing",
                before_call=True,
            )
        unknown = [c for c in result.uncertain if capabilities.status(c) == "unknown"]
        if unknown:
            logger.warning(
                "llm_capability_unverified",
                capabilities=unknown,
                provider=request.provider,
                model=request.model,
                task=request.task,
            )

    async def _attempts[T](
        self,
        request: LlmRequest,
        params: CallParams,
        run: Callable[[_Attempt], AsyncGenerator[T]],
    ) -> AsyncGenerator[T]:
        """The retry loop shared by ``stream`` and ``invoke_structured`` (D10).

        ``run`` performs one attempt and yields its results. Transient errors are
        retried per ``RetryPolicy``, but never once text has reached the caller.
        """
        first_started = self._clock()
        number = 0
        while True:
            number += 1
            attempt = _Attempt(number, self._clock(), datetime.now(UTC))
            try:
                # aclosing: if the caller stops reading, the attempt (and the
                # adapter call inside it) is closed now, not at garbage collection.
                async with aclosing(
                    self._recorded(request, params, attempt, run(attempt))
                ) as items:
                    async for item in items:
                        yield item
                return
            except LlmError as error:
                if attempt.text_seen:
                    raise
                delay = self._retry_policy.next_delay(
                    number, error, elapsed=self._clock() - first_started, rand=self._rand
                )
                if delay is None:
                    raise
                await self._sleep(delay)

    async def _recorded[T](
        self,
        request: LlmRequest,
        params: CallParams,
        attempt: _Attempt,
        items: AsyncGenerator[T],
    ) -> AsyncGenerator[T]:
        """Runs one attempt, maps its failure and records it, whatever happened."""
        try:
            async with aclosing(items) as inner:
                async for item in inner:
                    yield item
            attempt.status = "succeeded"
        except asyncio.CancelledError, GeneratorExit:
            attempt.status = "cancelled"
            raise
        except LlmError as error:
            if attempt.text_seen and error.code not in _KEPT_AFTER_TEXT:
                attempt.error_code = "stream_interrupted"
                raise LlmError(
                    "the provider stream was interrupted", code="stream_interrupted"
                ) from None
            attempt.error_code = error.code
            # Only an adapter that has yielded nothing can have refused before the call.
            attempt.refused = error.before_call and not attempt.answered
            raise
        except Exception as exc:
            # Never let unknown exception text (it may hold provider output) escape.
            # The type only, also in the log: the text can quote prompts or
            # provider output, which logs never hold (M00 D9, REA-111).
            attempt.error_code = "internal_error"
            logger.error(
                "llm_adapter_unexpected_error",
                attempt=attempt.number,
                error_type=type(exc).__name__,
            )
            raise LlmError("unexpected error in the LLM adapter", code="internal_error") from None
        finally:
            if attempt.refused:
                _log_refusal(request, attempt, self._adapter.name)
            else:
                await self._record(request, params, attempt)

    async def _stream_attempt(
        self, request: LlmRequest, attempt: _Attempt
    ) -> AsyncGenerator[LlmStreamEvent]:
        async with (
            aclosing(self._adapter.stream(request)) as raw,
            aclosing(self._with_timeouts(raw)) as events,
        ):
            async for event in events:
                attempt.answered = True
                if isinstance(event, ProviderChunk):
                    continue  # it only reset the chunk timeouts; never passed on
                if isinstance(event, TextDelta):
                    if not attempt.text_seen:
                        attempt.text_seen = True
                        attempt.ttft_ms = (self._clock() - attempt.started_clock) * 1000
                    if self._tracer is not None:
                        attempt.text_parts.append(event.text)
                elif isinstance(event, UsageReport):
                    attempt.usage = event.usage
                elif isinstance(event, StreamEnd):
                    attempt.model_reported = event.model_reported
                    attempt.finish_reason = event.finish_reason
                    _check_stream_end(event)
                yield event

    async def _structured_attempt[M: BaseModel](
        self, request: LlmRequest, output: StructuredOutput, schema: type[M], attempt: _Attempt
    ) -> AsyncGenerator[StructuredAnswer[M]]:
        result = await self._timed(attempt, self._adapter.complete_structured(request, output))
        _check_answer_end(result)
        # A complete answer at the limit (``length``) is used: its last token closed it.
        yield StructuredAnswer(
            llm_call_id=attempt.call_id, answer=self._parse(result, schema, attempt)
        )

    async def _decision_step_attempt[M: BaseModel](
        self, request: LlmRequest, output: StructuredOutput, schema: type[M], attempt: _Attempt
    ) -> AsyncGenerator[DecisionStep[M]]:
        result: DecisionStepResult = await self._timed(
            attempt, self._adapter.complete_decision_step(request, output)
        )
        _check_answer_end(result)
        if request.tools and (result.tool_calls or result.invalid_tool_calls):
            # D4: the tool calls win; the content only went to the debug trace.
            if result.finish_reason == "length":
                raise LlmError(
                    "the model's tool calls were cut off at the output limit",
                    code="decision_truncated",
                )
            if result.invalid_tool_calls:
                raise LlmError(
                    "the model asked for a tool call without an id or a name",
                    code="decision_invalid",
                )
            yield DecisionStep(llm_call_id=attempt.call_id, tool_calls=tuple(result.tool_calls))
            return
        decision = self._parse(result, schema, attempt)
        yield DecisionStep(
            llm_call_id=attempt.call_id,
            decision=decision,
            ignored_tool_calls=tuple(result.tool_calls),
        )

    async def _timed[R: StructuredResult](self, attempt: _Attempt, call: Awaitable[R]) -> R:
        """One non-streamed adapter call within ``Timeouts.structured_seconds``,
        noted on the attempt (usage, model, finish reason; the text for a tracer)."""
        try:
            async with asyncio.timeout(self._timeouts.structured_seconds):
                result = await call
        except TimeoutError:
            # Not retried automatically (REA-113), as the stream timeouts.
            raise LlmError("the provider did not answer in time", code="provider_timeout") from None
        attempt.answered = True
        attempt.usage = result.usage
        attempt.model_reported = result.model_reported
        attempt.finish_reason = result.finish_reason
        if self._tracer is not None:
            attempt.text_parts.append(result.content)
        return result

    def _parse[M: BaseModel](
        self, result: StructuredResult, schema: type[M], attempt: _Attempt
    ) -> M:
        """The answer's text as ``schema``; ``decision_truncated`` after ``length``,
        otherwise ``decision_invalid``. Never quotes the output (it may echo the
        conversation)."""
        try:
            return schema.model_validate_json(result.content)
        except ValidationError as exc:
            if self._tracer is not None:
                # Only for the redacted debug trace: the text quotes the answer.
                attempt.validation_failure = TraceValidationFailure(
                    schema_name=schema.__name__,
                    error=_validation_summary(exc),
                    content=result.content,
                )
            if result.finish_reason == "length":
                raise LlmError(
                    "the model's structured answer was cut off at the output limit",
                    code="decision_truncated",
                ) from None
            raise LlmError(
                "the model's structured answer did not match the schema", code="decision_invalid"
            ) from None

    async def _with_timeouts(
        self, events: AsyncIterator[AdapterStreamEvent]
    ) -> AsyncGenerator[AdapterStreamEvent]:
        loop = asyncio.get_running_loop()
        total_deadline = loop.time() + self._timeouts.total_seconds
        first = True
        while True:
            per_chunk = self._timeouts.first_chunk_seconds if first else self._timeouts.idle_seconds
            try:
                async with asyncio.timeout(
                    min(loop.time() + per_chunk, total_deadline) - loop.time()
                ):
                    event = await anext(events)
            except StopAsyncIteration:
                return
            except TimeoutError:
                # Never retried automatically (REA-113); see the module docstring.
                raise LlmError(
                    "the provider did not answer in time", code="provider_timeout"
                ) from None
            first = False
            yield event

    def _pricing(self, model: str) -> ModelPricing | None:
        try:
            return self._adapter.pricing(model)
        except Exception as exc:
            logger.warning("llm_pricing_lookup_failed", error_type=type(exc).__name__)
            return None

    def _stream_params(self, request: LlmRequest) -> CallParams:
        return CallParams(
            max_output_tokens=request.max_output_tokens,
            stream=True,
            first_chunk_timeout_s=self._timeouts.first_chunk_seconds,
            idle_timeout_s=self._timeouts.idle_seconds,
            total_timeout_s=self._timeouts.total_seconds,
        )

    def _structured_params(self, request: LlmRequest) -> CallParams:
        return CallParams(
            max_output_tokens=request.max_output_tokens,
            stream=False,
            response_format="json_schema",
            first_chunk_timeout_s=None,
            idle_timeout_s=None,
            total_timeout_s=self._timeouts.structured_seconds,
        )

    async def _record(self, request: LlmRequest, params: CallParams, attempt: _Attempt) -> None:
        if self._recorder is None and self._tracer is None:
            return
        pricing = self._pricing(request.model)
        cost = estimate_cost(attempt.usage, pricing)
        record = AttemptRecord(
            call_id=attempt.call_id,
            attempt=attempt.number,
            status=attempt.status,
            error_code=attempt.error_code,
            provider=request.provider,
            adapter=self._adapter.name,
            model_requested=request.model,
            model_reported=attempt.model_reported,
            task=request.task,
            profile=request.profile,
            prompt_ref=request.prompt_ref,
            correlation=request.correlation,
            params=params,
            context_meta=request.context_meta,
            usage=attempt.usage,
            estimated_cost_usd=cost,
            # The source of an estimate that exists; nothing when the cost is unknown.
            pricing_source=pricing.source if pricing is not None and cost is not None else None,
            ttft_ms=attempt.ttft_ms,
            latency_ms=(self._clock() - attempt.started_clock) * 1000,
            started_at=attempt.started_at,
            finished_at=datetime.now(UTC),
        )
        # Shielded: a cancelled turn must still record its attempt (D6). The write
        # runs as its own task. If the caller is cancelled again while waiting, the
        # write goes on alone, so its failure is logged by the done callback, not
        # here: ``shield`` would otherwise swallow it unseen.
        task = asyncio.ensure_future(self._persist(record, request, attempt))
        _pending_records.add(task)
        task.add_done_callback(functools.partial(_record_done, attempt=attempt.number))
        with contextlib.suppress(Exception):  # logged by ``_record_done``
            await asyncio.shield(task)

    async def _persist(self, record: AttemptRecord, request: LlmRequest, attempt: _Attempt) -> None:
        """The record, then the trace (it names the record's row). A recorder
        failure still propagates (``_record_done`` logs it) after the trace."""
        recorded = False
        try:
            if self._recorder is not None:
                await self._recorder(record)
                recorded = True
        finally:
            if self._tracer is not None:
                await self._trace(request, attempt, recorded=recorded)

    async def _trace(self, request: LlmRequest, attempt: _Attempt, *, recorded: bool) -> None:
        if self._tracer is None:
            return
        trace = AttemptTrace(
            call_id=attempt.call_id,
            recorded=recorded,
            request=request,
            attempt=attempt.number,
            status=attempt.status,
            error_code=attempt.error_code,
            response_text="".join(attempt.text_parts) if attempt.text_parts else None,
            finish_reason=attempt.finish_reason,
            usage=attempt.usage,
            model_reported=attempt.model_reported,
            validation_failure=attempt.validation_failure,
        )
        try:
            await self._tracer(trace)
        except Exception as exc:
            # The type only: the text could quote the traced content.
            logger.warning(
                "llm_attempt_trace_failed", attempt=attempt.number, error_type=type(exc).__name__
            )


# Errors that keep their own code after text has reached the caller, instead of
# becoming ``stream_interrupted``: the gateway's own timeout (REA-113), and a
# stream the provider ended on purpose, cut off or filtered (REA-122).
_KEPT_AFTER_TEXT: frozenset[ErrorCode] = frozenset(
    {"provider_timeout", "response_truncated", "content_policy"}
)


def _validation_summary(exc: ValidationError) -> str:
    """One ``loc: message (type)`` line per error, **without the input values**.

    ``str(exc)`` quotes each input, shortened in the middle for long ones; a
    secret shortened that way no longer matches its exact value, so the trace
    redaction could miss the rest of it (found on REA-46). The raw answer is
    traced whole, next to this, where the exact match does apply.
    """
    lines = []
    for error in exc.errors(include_url=False, include_context=False, include_input=False):
        location = ".".join(str(part) for part in error["loc"]) or "<root>"
        lines.append(f"{location}: {error['msg']} ({error['type']})")
    return "\n".join(lines)


def _check_answer_end(result: StructuredResult) -> None:
    """REA-122: a refused or filtered answer cannot be used, whatever it holds.
    Checked first, before tool calls or parsing; the output is never quoted."""
    if result.refused:
        raise LlmError("the model refused to answer", code="decision_refused")
    if result.finish_reason == "content_filter":
        # Even if what came parses: a filter stops the answer at any point.
        raise LlmError("the provider filtered the answer", code="content_policy")


def _check_no_tools(request: LlmRequest) -> None:
    """Only ``invoke_decision_step`` offers tools (M05 D2: never the response model)."""
    if request.tools or request.parallel_tool_calls is not None:
        raise LlmError(
            "tools are only offered in a decision step", code="internal_error", retryable=False
        )


def _check_stream_end(end: StreamEnd) -> None:
    """A stream that ended at the output limit or in a provider filter is not a
    complete answer (REA-122). The attempt fails with its own code and is not
    retried automatically; the caller commits nothing, and the user may Retry."""
    if end.finish_reason == "length":
        raise LlmError("the answer was cut off at the output limit", code="response_truncated")
    if end.finish_reason == "content_filter":
        raise LlmError("the provider filtered the answer", code="content_policy")


def _log_refusal(request: LlmRequest, attempt: _Attempt, adapter: str) -> None:
    """The trace of a refusal before any call, which has no ``llm_calls`` row (REA-113)."""
    correlation = request.correlation
    logger.warning(
        "llm_call_refused",
        error_code=attempt.error_code,
        provider=request.provider,
        adapter=adapter,
        task=request.task,
        profile=request.profile,
        model_requested=request.model,
        attempt=attempt.number,
        session_id=str(correlation.session_id) if correlation.session_id else None,
        turn_id=str(correlation.turn_id) if correlation.turn_id else None,
        report_job_id=str(correlation.report_job_id) if correlation.report_job_id else None,
        request_id=correlation.request_id,
        parent_execution_id=(
            str(correlation.parent_execution_id) if correlation.parent_execution_id else None
        ),
    )


# Record writes that may outlive their caller. Holding them here keeps them from
# being garbage collected before they finish.
_pending_records: set[asyncio.Task[None]] = set()


def _record_done(task: asyncio.Task[None], *, attempt: int) -> None:
    _pending_records.discard(task)
    if task.cancelled():
        return
    if (exc := task.exception()) is not None:
        logger.warning("llm_attempt_record_failed", attempt=attempt, exc_info=exc)


def prepare_offline_environment() -> None:
    """Applies the D10 offline environment to the process, once (REA-19).

    For code outside ``app.llm`` that loads LangChain or LangGraph: those read
    the LangSmith variables, so D10 must be in place first. Fake mode never
    loads the LiteLLM adapter, which would otherwise apply it.
    """
    ensure_offline_env()


# REA-86: the per-session fake script of ``APP_FAKE_SCRIPT``. Code outside
# ``app.llm`` must not import ``app.llm.fake``, so the app loads it through here.
ScriptBook = FakeScriptBook


@dataclass(frozen=True)
class ScriptedStep:
    """A scripted decision step for ``load_fake_script`` (REA-92, the tool eval):
    the model asks for ``tool_calls``. With ``content`` it is a mixed answer: a
    step that offered no tools parses the content and ignores the calls (D3,
    D13)."""

    tool_calls: tuple[NormalizedToolCall, ...]
    content: str = ""

    def __post_init__(self) -> None:
        if not self.tool_calls:
            raise ValueError("a scripted tool-call step needs at least one tool call")


@dataclass(frozen=True)
class ScriptedReports:
    """Report answers for ``load_fake_script`` (REA-79, the report eval): raw
    answers per criterion id and for the synthesis. They replace the fixture's
    ``reports``; a criterion without one gets the demo ``insufficient_evidence``
    answer. A single-pass call is not matched by criterion: a book plays it from
    its ordered ``decisions``."""

    criteria: Mapping[str, str] = field(default_factory=dict)
    synthesis: str | None = None


def _scripted_decision(answer: str | ScriptedStep) -> StructuredEntry:
    if isinstance(answer, str):
        return FakeStructured(answer)
    return FakeStructured(answer.content, finish_reason="tool_calls", tool_calls=answer.tool_calls)


def load_fake_script(
    path: Path,
    *,
    decisions: Iterable[str | ScriptedStep] = (),
    summaries: Iterable[str] = (),
    reports: ScriptedReports | None = None,
) -> ScriptBook:
    """The ``APP_FAKE_SCRIPT`` fixture as a book; raises if it is invalid.

    ``decisions`` are structured answers played before the fixture's own
    (REA-45): the eval runner gives each decision case its own answer this way,
    without importing ``app.llm.fake``. A string is a raw answer; a
    ``ScriptedStep`` a decision step that asks for tools, with
    ``finish_reason="tool_calls"`` (REA-92, the tool eval).
    ``summaries`` are raw answers for summary calls, in order (REA-126: each
    retention case's fake summaries). ``reports`` replaces the fixture's report
    answers (REA-79: each report eval case's own). The app passes none of them.
    """
    fixture = load_fixture(path)
    scripted = [_scripted_decision(answer) for answer in decisions]
    return FakeScriptBook(
        fixture.script,
        fixture.pricing,
        [*scripted, *fixture.decisions],
        summaries=[FakeStructured(content) for content in summaries],
        reports=fixture.reports if reports is None else _report_answers(reports),
    )


def _report_answers(reports: ScriptedReports) -> FakeReportAnswers:
    return FakeReportAnswers(
        criteria={k: FakeStructured(v) for k, v in reports.criteria.items()},
        synthesis=None if reports.synthesis is None else FakeStructured(reports.synthesis),
    )


def create_gateway(
    *,
    settings: Settings,
    provider: str,
    model_config: ModelConfig,
    key_provider: KeyProvider,
    recorder: AttemptRecorder | None = None,
    fake_script: Iterable[ScriptEntry] | FakeScriptBook | None = None,
    tracer: AttemptTracer | None = None,
) -> LlmGateway:
    """The gateway for one session.

    ``key_provider`` is called before every provider call (M01-T03 supplies the
    in-memory credential store). In fake mode (``APP_LLM_ADAPTER=fake``) the
    provider is served by ``FakeLlmAdapter`` playing ``fake_script``, or the
    demo answer without one; LiteLLM is then never imported.
    """
    if provider not in SUPPORTED_PROVIDERS:
        raise ValueError(f"unsupported provider {provider!r}")
    adapter: LlmAdapter
    if settings.llm_adapter == "fake":
        if isinstance(fake_script, FakeScriptBook):
            adapter = FakeLlmAdapter(provider, book=fake_script)
        else:
            script = demo_script() if fake_script is None else fake_script
            adapter = FakeLlmAdapter(provider, script=script)
    else:
        adapter = _litellm_adapter(provider, key_provider)
    return LlmGateway(
        provider,
        adapter,
        model_config=model_config,
        recorder=recorder,
        tracer=tracer,
        configured_max_input_tokens=settings.max_input_tokens_for(provider),
    )


def _litellm_adapter(provider: str, key_provider: KeyProvider) -> OpenAIAdapter | BasetenAdapter:
    """The LiteLLM adapter of a supported provider.

    Imported here, so fake mode and code that never calls a provider do not load LiteLLM.
    """
    if provider == "openai":
        from app.llm.adapters.openai import OpenAIAdapter

        return OpenAIAdapter(key_provider=key_provider)
    from app.llm.adapters.baseten import BasetenAdapter

    return BasetenAdapter(key_provider=key_provider)


def model_capabilities(settings: Settings, provider: str, model: str) -> ModelCapabilities | None:
    """``model``'s D4 status per capability (M07 D4, A1): the capability records,
    then LiteLLM's local map. ``None`` in fake mode, where LiteLLM is not loaded
    and there is nothing to check.

    No network and no key. The first call imports LiteLLM, which takes seconds;
    callers on the event loop run it in a thread. Session creation, the report
    request, the settings page and discovery use it with
    ``app.llm.capabilities.check_eligibility``, the same rule as the gateway.
    """
    if provider not in SUPPORTED_PROVIDERS:
        raise ValueError(f"unsupported provider {provider!r}")
    if settings.llm_adapter == "fake":
        return None
    return _litellm_adapter(provider, lambda: None).model_capabilities(model)


def model_metadata(settings: Settings, provider: str, model: str) -> ModelMetadata | None:
    """What discovery merges from LiteLLM's map for one listed model (M07 D6): its
    capabilities, its limits and what the map says it is for. ``None`` in fake mode.
    No network; a slow first call, like ``model_capabilities``."""
    if provider not in SUPPORTED_PROVIDERS:
        raise ValueError(f"unsupported provider {provider!r}")
    if settings.llm_adapter == "fake":
        return None
    from app.llm.adapters.litellm_common import model_mode

    adapter = _litellm_adapter(provider, lambda: None)
    return ModelMetadata(
        capabilities=adapter.model_capabilities(model),
        window=adapter.model_window(model),
        mode=model_mode(adapter.litellm_model(model)),
    )


@dataclass(frozen=True)
class ModelMetadata:
    capabilities: ModelCapabilities
    window: ModelWindow
    # LiteLLM's ``mode`` (``chat``, ``embedding``...); ``None`` when unknown.
    mode: str | None
