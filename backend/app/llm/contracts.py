"""Provider-neutral shapes for one LLM call (M01 D9, D11).

The models are frozen, so a request cannot be re-pointed at another provider or
model after it is built. A call streams ``LlmStreamEvent`` values:

* ``TextDelta``: a piece of the answer, in order;
* ``UsageReport``: token usage **as the provider reported it**, sent as soon as
  it arrives, so a call that later fails or is cancelled keeps it. It can come
  before the last text and, if the provider updates it, more than once: the
  last one counts. LiteLLM can invent usage from a local token count when the
  provider sends none; that estimate is never reported here (D13), so unknown
  stays unknown;
* ``StreamEnd``: the last event of a successful call.

Adapters also yield ``ProviderChunk`` for a provider chunk that produced none of
these (a role-only or finish-only chunk, for example). The gateway uses it only
to reset its chunk timeouts and never passes it on.

A **structured call** (M02 D9) is not streamed: the adapter gets a
``StructuredOutput`` (a strict JSON schema) and returns one
``StructuredResult``, the raw text of the answer plus usage as the provider
reported it. The gateway parses the text; adapters never do.

**Context budget (M03 D8, D9).** ``TokenCount`` is a local estimate of the
input tokens of rendered messages, never actual usage. ``ModelWindow`` is the
model's input and output limits from a local table; ``None`` is unknown.

**Context record (M03 D13, REA-31).** ``LlmRequest.context_meta`` is how the
call's context was built (``app.context.budget.ContextMeta`` as JSON). The
gateway does not read it: it only copies it into every ``AttemptRecord`` of the
call, so each ``llm_calls`` row stores it. It is a plain JSON object here
because ``app.llm`` does not import ``app.context``. It holds ids, priorities,
numbers and versions, never prompt text.

**Debug traces (M03 D11, REA-46).** ``AttemptTrace`` is the one shape here that
holds prompt and answer text. The gateway hands it only to an opt-in tracer
(``app.observability.debug_traces``), which redacts it before it is stored. It
never goes into ``AttemptRecord``, ``llm_calls`` or a log line.
"""

from datetime import datetime
from decimal import Decimal
from typing import Annotated, Any, Literal
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field

type Role = Literal["system", "user", "assistant"]
# ``baseline_response``: the M01 single-pass baseline (kept for the T08 comparison).
# ``decision`` and ``response``: the two calls of an M02 decision-first turn (D8).
# ``summary``: the summary of a completed phase (M03 D5, A9).
type Task = Literal["baseline_response", "decision", "response", "judge", "summary"]
type Profile = Literal["fast", "balanced", "quality"]
type FinishReason = Literal["stop", "length", "content_filter", "other"]
# D11: ``verified`` when LiteLLM's local model map knows the model; checked locally, no network.
type CapabilityStatus = Literal["verified", "unverified"]
# M02 D9: whether a model can answer with a strict JSON schema, from a local table.
# ``unknown`` is allowed with a logged warning; ``unsupported`` is refused before any call.
type StructuredSupport = Literal["supported", "unsupported", "unknown"]
# M03 D9: who estimated input tokens. ``litellm_local`` is LiteLLM's local
# ``token_counter``; ``fake`` is the fake adapter's heuristic (fake mode never
# loads LiteLLM), so a fake estimate cannot pass for a real one.
type TokenEstimator = Literal["litellm_local", "fake"]


class _Contract(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class ChatMessage(_Contract):
    role: Role
    content: str


class PromptRef(_Contract):
    """Which prompt a call used (M03 D2, A2).

    ``prompt_id`` is the manifest task (``decision``), ``prompt_version`` its
    ``<task>@<N>`` and ``prompt_sha256`` the full digest of the exact template
    text the call joined from its files, before variables were filled.
    """

    prompt_id: str = Field(min_length=1)
    prompt_version: str = Field(min_length=1)
    prompt_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class Correlation(_Contract):
    """IDs that tie a call to its session, turn, HTTP request and parent execution."""

    session_id: UUID | None = None
    turn_id: UUID | None = None
    request_id: str | None = None
    parent_execution_id: UUID | None = None


class ModelConfig(_Contract):
    """The session's model per profile, frozen when the session is created (D11)."""

    fast: str = Field(min_length=1)
    balanced: str = Field(min_length=1)
    quality: str = Field(min_length=1)

    @classmethod
    def single(cls, model: str) -> ModelConfig:
        """The default configuration: one model for all three profiles."""
        return cls(fast=model, balanced=model, quality=model)

    def model_for(self, profile: Profile) -> str:
        model: str = getattr(self, profile)
        return model


class LlmRequest(_Contract):
    provider: str = Field(min_length=1)
    model: str = Field(min_length=1)
    messages: list[ChatMessage] = Field(min_length=1)
    task: Task
    profile: Profile
    max_output_tokens: int = Field(ge=1)
    prompt_ref: PromptRef
    correlation: Correlation = Correlation()
    # M03 D13: how the context was built; copied into every attempt record.
    context_meta: dict[str, Any] | None = None


# --- Stream events -----------------------------------------------------------


class Usage(_Contract):
    """Token counts. ``None`` means unknown, never zero (D13)."""

    input_tokens: int | None = Field(default=None, ge=0)
    output_tokens: int | None = Field(default=None, ge=0)
    cached_input_tokens: int | None = Field(default=None, ge=0)
    reasoning_tokens: int | None = Field(default=None, ge=0)
    total_tokens: int | None = Field(default=None, ge=0)


class TextDelta(_Contract):
    type: Literal["text_delta"] = "text_delta"
    text: str = Field(min_length=1)


class UsageReport(_Contract):
    type: Literal["usage"] = "usage"
    usage: Usage


class StreamEnd(_Contract):
    type: Literal["end"] = "end"
    finish_reason: FinishReason
    # The model name the provider answered with, often a dated version.
    model_reported: str | None = None


class ProviderChunk(_Contract):
    """Adapter to gateway only: the provider sent a chunk with no text or new usage."""

    type: Literal["provider_chunk"] = "provider_chunk"


type LlmStreamEvent = Annotated[TextDelta | UsageReport | StreamEnd, Field(discriminator="type")]
# What an adapter yields: the public events plus ProviderChunk (see the module docstring).
type AdapterStreamEvent = Annotated[
    TextDelta | UsageReport | StreamEnd | ProviderChunk, Field(discriminator="type")
]


# --- Structured calls (M02 D9) ----------------------------------------------


class StructuredOutput(_Contract):
    """The strict JSON schema a structured call must answer with (M02 D9).

    ``json_schema`` comes from ``app.llm.structured.strict_json_schema``:
    every field required, no extra properties, no ``$ref``.
    """

    name: str = Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")
    json_schema: dict[str, Any]


class StructuredResult(_Contract):
    """What an adapter returns for a structured call: the answer's raw text, not parsed.

    ``usage`` is as the provider reported it, ``None`` when it reported none (D13).

    Why the answer ended (REA-122), so the gateway can tell a cut-off or
    refused answer from one that does not match the schema:

    * ``finish_reason``: the provider's, mapped as for a stream; ``None`` when
      the provider sent none.
    * ``refused``: the model refused (OpenAI strict mode sets ``message.refusal``
      instead of ``content``). Only the fact is kept, never the refusal text.
    """

    content: str
    usage: Usage | None = None
    model_reported: str | None = None
    finish_reason: FinishReason | None = None
    refused: bool = False


# --- Context budget (M03 D8, D9) ---------------------------------------------


class TokenCount(_Contract):
    """The estimated input tokens of rendered messages, role overhead included.

    Local only, never a provider count endpoint, and never stored as usage.
    ``tokenizer_fallback`` is true when LiteLLM had no tokenizer for the model
    and counted with its default tiktoken encoding.
    """

    tokens: int = Field(ge=0)
    estimator: TokenEstimator
    tokenizer_fallback: bool


class ModelWindow(_Contract):
    """A model's limits from a local table (LiteLLM's model map); ``None`` is unknown."""

    max_input_tokens: int | None = Field(default=None, ge=1)
    max_output_tokens: int | None = Field(default=None, ge=1)


# --- Attempt metadata (persisted by M01-T06) -----------------------------------

type AttemptStatus = Literal["succeeded", "failed", "cancelled"]


class ModelPricing(_Contract):
    """A model's prices in USD per token, from a local price table (D13).

    ``source`` names the table, such as ``litellm-local@1.111.0``. A missing
    cached-input price means the provider's map has none; the input price then
    applies to cached tokens too.
    """

    input_per_token: Decimal = Field(ge=0)
    output_per_token: Decimal = Field(ge=0)
    cached_input_per_token: Decimal | None = Field(default=None, ge=0)
    source: str = Field(min_length=1)


class CallParams(_Contract):
    """The non-sensitive parameters of one call (D5): never messages, prompts or keys.

    A structured call (``response_format = json_schema``) is not streamed: it has
    no chunk timeouts, only ``total_timeout_s`` (45 s, decided on 2026-12-02).
    """

    max_output_tokens: int = Field(ge=1)
    stream: bool = True
    response_format: Literal["text", "json_schema"] = "text"
    first_chunk_timeout_s: float | None
    idle_timeout_s: float | None
    total_timeout_s: float


class AttemptRecord(_Contract):
    """One provider attempt, as the gateway saw it. Retries are separate records.

    It never holds prompt text, answer text or credentials (D5). ``call_id``
    becomes the ``llm_calls`` row id, so a debug trace of the same attempt can
    point at that row (REA-46).
    """

    call_id: UUID = Field(default_factory=uuid4)
    attempt: int = Field(ge=1)
    status: AttemptStatus
    error_code: str | None = None
    provider: str
    adapter: str
    model_requested: str
    model_reported: str | None = None
    task: Task
    profile: Profile
    prompt_ref: PromptRef
    correlation: Correlation
    params: CallParams
    # M03 D13: the request's ``context_meta``, as sent; ``None`` for a call without one.
    context_meta: dict[str, Any] | None = None
    usage: Usage | None = None
    # D13: ``None`` when the model is unpriced or the usage is incomplete; never 0 for unknown.
    estimated_cost_usd: Decimal | None = None
    pricing_source: str | None = None
    ttft_ms: float | None = None
    latency_ms: float
    started_at: datetime
    finished_at: datetime


class TraceValidationFailure(_Contract):
    """Why a structured answer did not match its schema, for a debug trace only.

    ``error`` lists each validation error's location, message and type, without
    the input values; ``content`` is the raw answer, which can quote the
    conversation, so it never reaches a log line.
    """

    schema_name: str
    error: str
    content: str


class AttemptTrace(_Contract):
    """What one attempt sent and received, for the opt-in debug traces (M03 D11).

    ``call_id`` is the attempt's ``AttemptRecord.call_id``; ``recorded`` says
    whether that ``llm_calls`` row was written, so the trace only points at a
    row that exists. ``response_text`` is the streamed text or the structured
    call's raw answer, as far as it got; ``None`` when nothing came. Never
    hidden reasoning: adapters only pass on the answer's ``content``.
    """

    call_id: UUID
    recorded: bool
    request: LlmRequest
    attempt: int = Field(ge=1)
    status: AttemptStatus
    error_code: str | None = None
    response_text: str | None = None
    finish_reason: FinishReason | None = None
    usage: Usage | None = None
    model_reported: str | None = None
    validation_failure: TraceValidationFailure | None = None
