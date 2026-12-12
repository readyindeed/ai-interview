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

**Decision steps with tools (M05 D4, D14; REA-70).** A decision step is a
structured call that may also offer tools (``ToolDefinition``). The adapter
returns a ``DecisionStepResult``: the raw answer text plus the tool calls the
model asked for (``NormalizedToolCall``, arguments as the raw string the
provider sent, never parsed here). The gateway turns it into a
``DecisionStep``: either tool calls or a validated decision. A later step sends
the calls and their results back as messages: an assistant ``ChatMessage``
with ``tool_calls`` and one ``tool`` message per call. ``ModelCapabilities``
says what the session's model can do (M07 D4: ``app.llm.capabilities``).

**Debug traces (M03 D11, REA-46).** ``AttemptTrace`` is the one shape here that
holds prompt and answer text. The gateway hands it only to an opt-in tracer
(``app.observability.debug_traces``), which redacts it before it is stored. It
never goes into ``AttemptRecord``, ``llm_calls`` or a log line.
"""

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Annotated, Any, Literal, Self
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, model_validator

# ``tool``: the result of one tool call, sent back in a later decision step (M05).
type Role = Literal["system", "user", "assistant", "tool"]
# ``baseline_response``: the M01 single-pass baseline (kept for the T08 comparison).
# ``decision`` and ``response``: the two calls of an M02 decision-first turn (D8).
# ``summary``: the summary of a completed phase (M03 D5, A9).
# ``report_*``: the calls of a report job (M06 A7); ``report_synthesis`` is M06-T05.
type Task = Literal[
    "baseline_response",
    "decision",
    "response",
    "judge",
    "summary",
    "report_criterion_eval",
    "report_single_pass_eval",
    "report_synthesis",
]
type Profile = Literal["fast", "balanced", "quality"]
# ``tool_calls`` only for a decision step (REA-70); other calls map it to ``other``.
type FinishReason = Literal["stop", "length", "content_filter", "tool_calls", "other"]
# M07 D4, A1: one status vocabulary for every capability.
# ``verified``: a smoke run showed it (M07-T10 only), on the installed LiteLLM.
# ``unverified``: some source says it works (LiteLLM's map, a recorded experiment).
# ``known_incompatible``: a provider API says it is missing; the only status that refuses.
# ``unknown``: no data, or only LiteLLM's map saying no. Never treated as incompatible.
type CapabilityStatus = Literal["verified", "unverified", "known_incompatible", "unknown"]
# D4, A1: ``parallel_tool_calls`` is optional (the flag is only sent when it is
# ``verified`` or ``unverified``); ``streaming_usage`` and ``cost_known`` are
# optional too: missing means usage or cost is recorded as unknown.
type Capability = Literal[
    "structured_output",
    "tool_calling",
    "tools_with_structured_output",
    "streaming",
    "streaming_usage",
    "cost_known",
    "parallel_tool_calls",
]
# M03 D9: who estimated input tokens. ``litellm_local`` is LiteLLM's local
# ``token_counter``; ``fake`` is the fake adapter's heuristic (fake mode never
# loads LiteLLM), so a fake estimate cannot pass for a real one.
type TokenEstimator = Literal["litellm_local", "fake"]


def _none(value: object) -> bool:
    return value is None


def _empty(value: object) -> bool:
    return value == []


class _Contract(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class NormalizedToolCall(_Contract):
    """One tool call the model asked for, in a provider-neutral shape (M05 D14).

    ``id`` is the provider's tool-call id: the result message must name it.
    ``name`` is what the model sent, possibly a tool that does not exist (the
    executor answers ``unknown_tool``). ``arguments_raw`` is the provider's
    argument string, unparsed and possibly malformed; the T07 executor parses
    it (``invalid_arguments``). It can quote the conversation: never logged.
    """

    id: str = Field(min_length=1)
    name: str
    arguments_raw: str


class ChatMessage(_Contract):
    """One message. ``tool_calls`` only on an assistant message, the model's
    earlier calls; ``tool_call_id`` only, and always, on a ``tool`` message,
    the result of the call with that id."""

    role: Role
    content: str
    # Left out of a dump when unset, so a plain message keeps its M01-M04 shape
    # (debug traces, stored request copies).
    tool_calls: list[NormalizedToolCall] = Field(default_factory=list, exclude_if=_empty)
    tool_call_id: str | None = Field(default=None, min_length=1, exclude_if=_none)

    @model_validator(mode="after")
    def _tool_fields_match_the_role(self) -> Self:
        if self.tool_calls and self.role != "assistant":
            raise ValueError("only an assistant message carries tool calls")
        if (self.role == "tool") != (self.tool_call_id is not None):
            raise ValueError("a tool message, and only a tool message, names its tool call")
        return self


class ToolDefinition(_Contract):
    """A tool offered to the model (M05 D4). ``parameters`` is a strict JSON
    schema (``additionalProperties: false``, every property required), such as
    a T01 argument model's export. Provider-neutral: the adapter writes the
    provider's wire format."""

    name: str = Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")
    description: str = Field(min_length=1)
    parameters: dict[str, Any]


class ModelCapabilities(_Contract):
    """What a model can do, one D4 status per capability (M07 D4, A1).

    A capability nobody says anything about is ``unknown``. ``warnings`` are
    fixed texts for the user: LiteLLM's map saying no, or a ``verified`` record
    made on another LiteLLM version. No network went into any of it.
    """

    structured_output: CapabilityStatus = "unknown"
    tool_calling: CapabilityStatus = "unknown"
    tools_with_structured_output: CapabilityStatus = "unknown"
    streaming: CapabilityStatus = "unknown"
    streaming_usage: CapabilityStatus = "unknown"
    cost_known: CapabilityStatus = "unknown"
    parallel_tool_calls: CapabilityStatus = "unknown"
    warnings: tuple[str, ...] = ()

    def status(self, capability: Capability) -> CapabilityStatus:
        status: CapabilityStatus = getattr(self, capability)
        return status

    def statuses(self) -> dict[Capability, CapabilityStatus]:
        """Every capability's status, without the warnings."""
        return {c: self.status(c) for c in CAPABILITY_NAMES}


# The capabilities in D4 order (``parallel_tool_calls`` from A1).
CAPABILITY_NAMES: tuple[Capability, ...] = (
    "structured_output",
    "tool_calling",
    "tools_with_structured_output",
    "streaming",
    "streaming_usage",
    "cost_known",
    "parallel_tool_calls",
)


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
    """IDs that tie a call to its session, turn or report job, HTTP request and parent
    execution."""

    session_id: UUID | None = None
    turn_id: UUID | None = None
    report_job_id: UUID | None = None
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
    # M05 D4: set only by ``LlmGateway.invoke_decision_step``. Empty: no
    # ``tools`` parameter is sent. ``parallel_tool_calls``: ``None`` is not sent.
    # Left out of a dump when unset, like ``ChatMessage``'s tool fields.
    tools: list[ToolDefinition] = Field(default_factory=list, exclude_if=_empty)
    parallel_tool_calls: bool | None = Field(default=None, exclude_if=_none)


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


class DecisionStepResult(StructuredResult):
    """What an adapter returns for a decision step (M05 D14): the structured
    answer's raw text and the tool calls, both unparsed.

    ``invalid_tool_calls`` counts calls the adapter could not normalize (no id
    or no name): they cannot be answered, so the gateway fails a step that
    offered tools with ``decision_invalid``.
    """

    tool_calls: list[NormalizedToolCall] = Field(default_factory=list)
    invalid_tool_calls: int = Field(default=0, ge=0)


@dataclass(frozen=True)
class StructuredAnswer[M: BaseModel]:
    """A structured call's parsed answer and the ``llm_calls`` row of the attempt that
    gave it (M06 D6). The recorder is best effort, so that row can be missing."""

    llm_call_id: UUID
    answer: M


@dataclass(frozen=True)
class DecisionStep[M: BaseModel]:
    """One decision step as the gateway hands it on (M05 D4, D14).

    Exactly one of ``tool_calls`` (the step offered tools and the model called
    some) and ``decision`` (validated against the schema). ``ignored_tool_calls``
    are calls from a step that offered no tools (finalization, tool-less
    phases, D3/D13): never work to do, only to record. ``llm_call_id`` is the
    ``llm_calls`` row of the attempt that answered (``tool_executions``, T08).
    """

    llm_call_id: UUID
    tool_calls: tuple[NormalizedToolCall, ...] = ()
    decision: M | None = None
    ignored_tool_calls: tuple[NormalizedToolCall, ...] = ()

    def __post_init__(self) -> None:
        if bool(self.tool_calls) == (self.decision is not None):
            raise ValueError("a decision step has exactly one of tool calls and a decision")

    @property
    def kind(self) -> Literal["tool_calls", "decision"]:
        return "tool_calls" if self.tool_calls else "decision"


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
    # M05 D4, D14: a decision step only; left out of other calls' params.
    # How many tools were offered, the parallel flag as sent (``None``: not
    # sent) and the model's capabilities as checked.
    tools_offered: int | None = Field(default=None, ge=0, exclude_if=_none)
    parallel_tool_calls: bool | None = Field(default=None, exclude_if=_none)
    capabilities: ModelCapabilities | None = Field(default=None, exclude_if=_none)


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
