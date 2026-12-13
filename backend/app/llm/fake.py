"""A deterministic, scripted adapter. It makes no network calls (M01 D15).

Each ``stream`` call plays the next script entry:

* a ``FakeStream``: its steps in order. A step is a stream event, a pause (for
  timeout tests) or an ``LlmError`` raised at that point of the stream;
* an ``LlmError``: raised before any event, like a provider that refuses the call.

When the script runs out, ``AdapterError`` is raised.

**Identity (M01 D15, approved 2026-11-29; replaces the M00-T06 rule).** The fake
answers for the provider id it is built with, such as ``openai``, so fake mode
can run real sessions (which accept only ``openai`` or ``baseten``) without keys.
Its ``name`` is always ``fake``, and every attempt is recorded with
``adapter = "fake"``, so a fake call can never pass for a real one.

Scripts can be loaded from the YAML fixtures in ``tests/fixtures/llm_streams/``
with ``load_stream_fixture`` (the script) or ``load_fixture`` (script and
pricing); the format is documented there.

**Pricing (REA-74).** Fake mode never imports LiteLLM, so it has no cost map.
The fake is unpriced unless it is given a ``ModelPricing``; a fixture can carry
one under ``pricing``. Such prices are labelled ``fake-fixture``, never
``litellm-local``, so they cannot pass for a real estimate.

**Demo answer (REA-66).** The running app in fake mode (Compose, browser E2E)
has no test fixtures, so ``demo_script`` gives it a short, synthetic answer for
every turn. It reports no usage: unknown, never invented.

**Structured calls (M02 D9, REA-19).** ``complete_structured`` plays its own
script, separate from the stream script: a decision-first turn makes one
structured call and one stream, and each list is read in its own order. An
entry is a ``FakeStructured`` (the answer's raw text, so a test can script
output that does not parse, plus how it ended: ``finish_reason`` and ``refused``,
REA-122) or an ``LlmError``. The demo
decision (``DEMO_DECISION_JSON``, synthetic) answers once a book's ``decisions``
run out, so fake mode can run a decision-first turn without a fixture.

**Decision steps with tools (M05 D14, REA-70).** ``complete_decision_step``
plays the same structured list as ``complete_structured``, so one script can
mix plain decisions and tool steps in the order a turn makes them. A
``FakeStructured`` with ``tool_calls`` scripts a model asking for tools: alone
(content ``""``, ``finish_reason="tool_calls"``), with content (a mixed
answer), with malformed ``arguments_raw`` or an unknown tool name. Transient
errors are ``LlmError`` entries, as for any call. ``complete_structured``
ignores scripted tool calls: an M02 call offers no tools. ``capabilities`` is
what ``model_capabilities`` answers, every one ``verified`` by default (the fake
can do everything; a test sets ``known_incompatible`` to see a refusal).

**Summary calls (M03 D5, REA-31).** The first turn of a new phase makes a
structured call with task ``summary``. In book and demo mode (the running app)
it gets ``DEMO_SUMMARY_JSON``, a valid summary without facts, and takes no
scripted decision: the fixture's decisions stay in the turns they were written
for. A book given ``summaries`` (the retention eval, REA-126; the app gives
none) plays them for summary calls first, per session, in order. A strict
``structured`` script (tests) plays it in order, like any call.

**Responder (M06 A14, REA-58).** For tests only: parallel structured calls have no
fixed order, so an ordered list cannot be matched to them. ``responder`` gets
each structured request and returns its entry, or ``None`` to leave the call to
the script or book.

**Report answers (M06 A14, REA-73).** Report calls run in parallel, so they are
answered by what they ask, never from the ordered decisions. A criterion call gets
the fixture's ``reports.criteria`` entry for the criterion its prompt names (the
``## Criterion `<id>``` heading of the report prompt), the same one each time, or
``insufficient_evidence`` for that criterion; a synthesis call gets
``reports.synthesis`` or empty lists. Book and demo mode do this, so the running app
in fake mode can produce a report without a key; a strict test script does not.

**Fake script per session (REA-86, approved 2026-11-30).** ``APP_FAKE_SCRIPT``
names a fixture for the running app in fake mode. ``FakeScriptBook`` plays it
for every session from that session's first call, and the demo answer once it
runs out. The browser E2E uses it to show an error and a working Retry against
the real API, without a test-only route. The book is shared by all adapters,
because the app builds a new adapter for every turn attempt.

**Token counts and model window (M03 D8, D9).** Fake mode never imports
LiteLLM, so the fake has its own deterministic estimate: ``ceil(chars / 4)``
plus ``FAKE_TOKENS_PER_MESSAGE`` per message, labelled ``estimator = "fake"``
so it can never pass for a LiteLLM count. Its window is ``FAKE_MODEL_WINDOW``
unless the test gives another (``ModelWindow()`` for an unknown one).
"""

import asyncio
import json
import re
from collections.abc import AsyncGenerator, Callable, Iterable
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Any, Literal
from uuid import UUID

import yaml
from pydantic import BaseModel, ConfigDict, Field

from app.llm.contracts import (
    AdapterStreamEvent,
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
    TextDelta,
    TokenCount,
    Usage,
    UsageReport,
)
from app.llm.errors import AdapterError, ErrorCode, LlmError, ProviderMismatchError

FAKE_ADAPTER_NAME = "fake"
FAKE_PROVIDER = "fake"
FAKE_PRICING_SOURCE = "fake-fixture"
# M03 D8, D9: the fake's model window and token estimate (see the module docstring).
FAKE_MODEL_WINDOW = ModelWindow(max_input_tokens=128_000, max_output_tokens=16_384)
FAKE_TOKENS_PER_MESSAGE = 4
# M07 D4: the fake's model can do everything; fake mode never reads LiteLLM's map.
FAKE_CAPABILITIES = ModelCapabilities(
    structured_output="verified",
    tool_calling="verified",
    tools_with_structured_output="verified",
    streaming="verified",
    streaming_usage="verified",
    cost_known="verified",
    parallel_tool_calls="verified",
)

# The demo answer, split into deltas so the UI sees a stream. Synthetic text.
DEMO_DELTAS = (
    "This is a fake interviewer answer. ",
    "No provider was called. ",
    "What are the main requirements of the system?",
)
DEMO_ANSWER = "".join(DEMO_DELTAS)
# The demo decision: a valid ``InterviewDecision`` (decision.v1) that changes
# nothing and asks a question. Kept as text: ``app.llm`` does not import the
# interview domain; a test parses it with the real model.
DEMO_DECISION_JSON = json.dumps(
    {
        "intent": "answer",
        "proposed_action": "ask_question",
        "coverage_updates": [],
        "focus_item_id": None,
        "hint_level": 0,
        "assessment_note": "Fake decision. No provider was called.",
        "response_brief": "Ask the candidate about the main requirements of the system.",
    }
)
# The demo summary of a completed phase (M03 D6): valid, synthetic, no facts.
DEMO_SUMMARY_JSON = json.dumps(
    {
        "schema_version": 1,
        "summary_text": "Fake summary. No provider was called.",
        "facts": [],
    }
)


@dataclass(frozen=True)
class FakePause:
    seconds: float


type FakeStep = TextDelta | UsageReport | StreamEnd | ProviderChunk | FakePause | LlmError


@dataclass(frozen=True)
class FakeStream:
    steps: tuple[FakeStep, ...]

    @classmethod
    def ok(cls, *texts: str, usage: Usage | None = None) -> FakeStream:
        """A successful stream: the texts, optional usage, then ``StreamEnd``."""
        steps: list[FakeStep] = [TextDelta(text=text) for text in texts]
        if usage is not None:
            steps.append(UsageReport(usage=usage))
        steps.append(StreamEnd(finish_reason="stop", model_reported="fake-model"))
        return cls(tuple(steps))


type ScriptEntry = FakeStream | LlmError


@dataclass(frozen=True)
class FakeStructured:
    """One scripted structured answer: raw text, as a provider would send it."""

    content: str
    usage: Usage | None = None
    model_reported: str | None = "fake-model"
    pause: float = 0.0
    # REA-122: how the answer ended. ``length`` or ``content_filter`` script a
    # cut-off or filtered answer; ``refused`` an OpenAI strict-mode refusal.
    finish_reason: FinishReason | None = "stop"
    refused: bool = False
    # M05 D14: tool calls the model asks for (decision steps only).
    tool_calls: tuple[NormalizedToolCall, ...] = ()

    @classmethod
    def of(cls, answer: BaseModel, *, usage: Usage | None = None) -> FakeStructured:
        """A valid answer: ``answer`` as JSON."""
        return cls(answer.model_dump_json(), usage=usage)


type StructuredEntry = FakeStructured | LlmError
# M06 A14: picks a structured call's entry from its request; ``None`` means "not mine".
type Responder = Callable[[LlmRequest], StructuredEntry | None]


# M06 A14 (REA-73): the report tasks, and the defaults of book and demo mode.
REPORT_TASKS = frozenset({"report_criterion_eval", "report_synthesis"})
_CRITERION_HEADING = re.compile(r"^## Criterion `([^`]+)`", re.MULTILINE)
DEMO_SYNTHESIS_JSON = json.dumps({"strengths": [], "weaknesses": [], "recommendations": []})


def demo_criterion_json(criterion_id: str) -> str:
    """A valid criterion result that scores nothing (M06 D3)."""
    return json.dumps(
        {
            "criterion_id": criterion_id,
            "rationale": "Fake evaluation. No provider was called.",
            "status": "insufficient_evidence",
            "score": None,
            "evidence_refs": [],
        }
    )


@dataclass(frozen=True)
class FakeReportAnswers:
    """Scripted report answers: per criterion id, and one for the synthesis."""

    criteria: dict[str, StructuredEntry] = field(default_factory=dict)
    synthesis: StructuredEntry | None = None

    def answer(self, request: LlmRequest) -> StructuredEntry:
        if request.task == "report_synthesis":
            return self.synthesis or FakeStructured(DEMO_SYNTHESIS_JSON)
        found = _CRITERION_HEADING.search(request.messages[-1].content)
        if found is None:
            raise AdapterError("a criterion call names no criterion", code="internal_error")
        criterion_id = found.group(1)
        return self.criteria.get(criterion_id) or FakeStructured(demo_criterion_json(criterion_id))


def demo_script() -> list[ScriptEntry]:
    """One successful stream of ``DEMO_DELTAS``, without usage."""
    return [FakeStream.ok(*DEMO_DELTAS)]


class FakeScriptBook:
    """A fixture played per session: each session gets the entries in order from
    its own first call, then the demo answer for every later call. Calls without
    a session id share one position."""

    def __init__(
        self,
        entries: Iterable[ScriptEntry],
        pricing: ModelPricing | None = None,
        decisions: Iterable[StructuredEntry] = (),
        summaries: Iterable[StructuredEntry] = (),
        reports: FakeReportAnswers | None = None,
    ) -> None:
        self._entries = list(entries)
        self.reports = reports or FakeReportAnswers()
        self._decisions = list(decisions)
        self._summaries = list(summaries)
        self.pricing = pricing
        self._next: dict[UUID | None, int] = {}
        self._next_decision: dict[UUID | None, int] = {}
        self._next_summary: dict[UUID | None, int] = {}

    @classmethod
    def from_fixture(cls, fixture: StreamFixture) -> FakeScriptBook:
        return cls(fixture.script, fixture.pricing, fixture.decisions, reports=fixture.reports)

    def __len__(self) -> int:
        return len(self._entries)

    def next_entry(self, session_id: UUID | None) -> ScriptEntry:
        index = self._next.get(session_id, 0)
        self._next[session_id] = index + 1
        if index < len(self._entries):
            return self._entries[index]
        return FakeStream.ok(*DEMO_DELTAS)

    def next_decision(self, session_id: UUID | None) -> StructuredEntry:
        """The session's next structured answer, then the demo decision."""
        index = self._next_decision.get(session_id, 0)
        self._next_decision[session_id] = index + 1
        if index < len(self._decisions):
            return self._decisions[index]
        return FakeStructured(DEMO_DECISION_JSON)

    def next_summary(self, session_id: UUID | None) -> StructuredEntry:
        """The session's next summary answer, then the demo summary."""
        index = self._next_summary.get(session_id, 0)
        self._next_summary[session_id] = index + 1
        if index < len(self._summaries):
            return self._summaries[index]
        return FakeStructured(DEMO_SUMMARY_JSON)


class FakeLlmAdapter:
    def __init__(
        self,
        provider: str = FAKE_PROVIDER,
        *,
        script: Iterable[ScriptEntry] | None = None,
        book: FakeScriptBook | None = None,
        fits_context: bool | None = None,
        pricing: ModelPricing | None = None,
        structured: Iterable[StructuredEntry] | None = None,
        window: ModelWindow = FAKE_MODEL_WINDOW,
        capabilities: ModelCapabilities = FAKE_CAPABILITIES,
        responder: Responder | None = None,
    ) -> None:
        """Plays ``script`` (one entry per call, then ``AdapterError``) or ``book``
        (per session, then the demo answer). Exactly one of the two is given."""
        if not provider:
            raise ValueError("provider must not be empty")
        if (script is None) == (book is None):
            raise ValueError("pass a script or a book, not both and not neither")
        entries = list(script) if script is not None else []
        for entry in entries:
            if not isinstance(entry, FakeStream | LlmError):
                raise TypeError("script entries must be FakeStream or LlmError instances")
        self._provider = provider
        self._script = entries
        self._book = book
        self._fits_context = fits_context
        self._window = window
        self._pricing = pricing if book is None else book.pricing
        # None: every structured call gets the demo decision (a script that only
        # cares about the stream). A list is played strictly, then exhausted.
        structured_entries = list(structured) if structured is not None else []
        self._structured_demo = structured is None
        for structured_entry in structured_entries:
            if not isinstance(structured_entry, FakeStructured | LlmError):
                raise TypeError("structured entries must be FakeStructured or LlmError instances")
        self._next = 0
        self._requests: list[LlmRequest] = []
        self.closed_streams = 0
        self._structured = structured_entries
        self._next_structured = 0
        self._structured_requests: list[tuple[LlmRequest, StructuredOutput]] = []
        self._capabilities = capabilities
        self._responder = responder

    @property
    def provider(self) -> str:
        return self._provider

    @property
    def name(self) -> str:
        return FAKE_ADAPTER_NAME

    @property
    def requests(self) -> tuple[LlmRequest, ...]:
        """Every request received, in order, including those that failed."""
        return tuple(self._requests)

    @property
    def structured_requests(self) -> tuple[tuple[LlmRequest, StructuredOutput], ...]:
        """Every structured call and decision step received (request and schema), in order."""
        return tuple(self._structured_requests)

    def model_capabilities(self, model: str) -> ModelCapabilities:
        return self._capabilities

    async def complete_structured(
        self, request: LlmRequest, output: StructuredOutput
    ) -> StructuredResult:
        entry = await self._play_structured(request, output)
        return StructuredResult(
            content=entry.content,
            usage=entry.usage,
            model_reported=entry.model_reported,
            finish_reason=entry.finish_reason,
            refused=entry.refused,
        )

    async def complete_decision_step(
        self, request: LlmRequest, output: StructuredOutput
    ) -> DecisionStepResult:
        entry = await self._play_structured(request, output)
        return DecisionStepResult(
            content=entry.content,
            usage=entry.usage,
            model_reported=entry.model_reported,
            finish_reason=entry.finish_reason,
            refused=entry.refused,
            tool_calls=list(entry.tool_calls),
        )

    async def _play_structured(
        self, request: LlmRequest, output: StructuredOutput
    ) -> FakeStructured:
        """The next structured entry: raised if it is an error, after its pause."""
        self._structured_requests.append((request.model_copy(deep=True), output))
        if request.provider != self._provider:
            raise ProviderMismatchError(expected=self._provider, actual=request.provider)
        answered = self._responder(request) if self._responder is not None else None
        entry: StructuredEntry
        if answered is not None:
            entry = answered
        elif request.task in REPORT_TASKS and self._book is not None:
            entry = self._book.reports.answer(request)
        elif request.task in REPORT_TASKS and self._structured_demo:
            entry = FakeReportAnswers().answer(request)
        elif request.task == "summary" and self._book is not None:
            entry = self._book.next_summary(request.correlation.session_id)
        elif request.task == "summary" and self._structured_demo:
            entry = FakeStructured(DEMO_SUMMARY_JSON)
        elif self._book is not None:
            entry = self._book.next_decision(request.correlation.session_id)
        elif self._structured_demo:
            entry = FakeStructured(DEMO_DECISION_JSON)
        else:
            if self._next_structured >= len(self._structured):
                raise AdapterError(
                    f"fake structured script exhausted after {len(self._structured)} call(s)",
                    code="internal_error",
                )
            entry = self._structured[self._next_structured]
            self._next_structured += 1
        if isinstance(entry, LlmError):
            raise entry
        if entry.pause:
            await asyncio.sleep(entry.pause)
        return entry

    def fits_context(self, request: LlmRequest) -> bool | None:
        """Scripted answer to the context check; unknown (``None``) by default."""
        return self._fits_context

    def pricing(self, model: str) -> ModelPricing | None:
        """Scripted prices for every model; unpriced (``None``) by default."""
        return self._pricing

    def count_tokens(self, model: str, messages: list[ChatMessage]) -> TokenCount:
        """A deterministic estimate without LiteLLM: ``ceil(chars / 4)`` + 4 per message.

        The characters of a message's tool calls (name and raw arguments) count too."""
        tokens = sum(-(-_fake_chars(m) // 4) + FAKE_TOKENS_PER_MESSAGE for m in messages)
        return TokenCount(tokens=tokens, estimator="fake", tokenizer_fallback=False)

    def model_window(self, model: str) -> ModelWindow:
        """The scripted window, the same for every model."""
        return self._window

    async def stream(self, request: LlmRequest) -> AsyncGenerator[AdapterStreamEvent]:
        self._requests.append(request.model_copy(deep=True))
        if request.provider != self._provider:
            # Called without the gateway: still refuse to answer for another provider.
            raise ProviderMismatchError(expected=self._provider, actual=request.provider)
        if self._book is not None:
            entry = self._book.next_entry(request.correlation.session_id)
        else:
            if self._next >= len(self._script):
                raise AdapterError(
                    f"fake script exhausted after {len(self._script)} call(s)",
                    code="internal_error",
                )
            entry = self._script[self._next]
            self._next += 1
        if isinstance(entry, LlmError):
            raise entry
        try:
            for step in entry.steps:
                if isinstance(step, FakePause):
                    await asyncio.sleep(step.seconds)
                elif isinstance(step, LlmError):
                    raise step
                else:
                    yield step
        finally:
            self.closed_streams += 1


def _fake_chars(message: ChatMessage) -> int:
    calls = sum(len(call.name) + len(call.arguments_raw) for call in message.tool_calls)
    return len(message.content) + calls


# --- YAML fixtures --------------------------------------------------------------


class _Fixture(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class _ErrorSpec(_Fixture):
    code: ErrorCode
    transient: bool = False
    retry_after: float | None = None

    def build(self) -> LlmError:
        return AdapterError(
            f"scripted {self.code}",
            code=self.code,
            transient=self.transient,
            retry_after=self.retry_after,
        )


class _EndSpec(_Fixture):
    finish_reason: FinishReason = "stop"
    model_reported: str | None = "fake-model"


class _Step(_Fixture):
    text: Annotated[str, Field(min_length=1)] | None = None
    usage: Usage | None = None
    end: _EndSpec | None = None
    pause: Annotated[float, Field(ge=0)] | None = None
    # A provider chunk without text (keeps the gateway's chunk timeouts fresh).
    keepalive: Literal[True] | None = None
    error: _ErrorSpec | None = None

    def build(self) -> FakeStep:
        given = [name for name, value in self if value is not None]
        if len(given) != 1:
            raise ValueError(
                f"a step needs exactly one of text, usage, end, pause, keepalive, error: {given}"
            )
        if self.text is not None:
            return TextDelta(text=self.text)
        if self.usage is not None:
            return UsageReport(usage=self.usage)
        if self.end is not None:
            return StreamEnd(**self.end.model_dump())
        if self.pause is not None:
            return FakePause(self.pause)
        if self.keepalive is not None:
            return ProviderChunk()
        if self.error is not None:
            return self.error.build()
        raise AssertionError("unreachable: exactly one field is set")


class _Entry(_Fixture):
    events: list[_Step] | None = None
    error: _ErrorSpec | None = None

    def build(self) -> ScriptEntry:
        if (self.events is None) == (self.error is None):
            raise ValueError("a stream needs either events or error")
        if self.error is not None:
            return self.error.build()
        return FakeStream(tuple(step.build() for step in self.events or ()))


class _ToolCallSpec(_Fixture):
    """A tool call the scripted model asks for (REA-88), as ``NormalizedToolCall``."""

    id: str = Field(min_length=1)
    name: str
    arguments_raw: str

    def build(self) -> NormalizedToolCall:
        return NormalizedToolCall(id=self.id, name=self.name, arguments_raw=self.arguments_raw)


class _DecisionSpec(_Fixture):
    """A scripted structured answer: ``json`` (an object, dumped as is), raw
    ``content`` (for output that does not parse) or an ``error``. ``tool_calls``
    (REA-88, optional) makes it a decision step that asks for tools; without it a
    decision is what it was before."""

    json_answer: dict[str, Any] | None = Field(default=None, alias="json")
    content: str | None = None
    error: _ErrorSpec | None = None
    usage: Usage | None = None
    pause: Annotated[float, Field(ge=0)] = 0.0
    # REA-122: a cut-off, filtered or refused answer.
    finish_reason: FinishReason = "stop"
    refused: bool = False
    tool_calls: list[_ToolCallSpec] = Field(default_factory=list)

    def build(self) -> StructuredEntry:
        given = [v for v in (self.json_answer, self.content, self.error) if v is not None]
        if len(given) != 1:
            raise ValueError("a decision needs exactly one of json, content, error")
        if self.error is not None:
            return self.error.build()
        content = self.content if self.content is not None else json.dumps(self.json_answer)
        return FakeStructured(
            content,
            usage=self.usage,
            pause=self.pause,
            finish_reason=self.finish_reason,
            refused=self.refused,
            tool_calls=tuple(call.build() for call in self.tool_calls),
        )


class _ReportsSpec(_Fixture):
    """``reports``: answers per criterion id, and the synthesis (REA-73)."""

    criteria: dict[str, _DecisionSpec] = Field(default_factory=dict)
    synthesis: _DecisionSpec | None = None

    def build(self) -> FakeReportAnswers:
        return FakeReportAnswers(
            criteria={k: v.build() for k, v in self.criteria.items()},
            synthesis=self.synthesis.build() if self.synthesis is not None else None,
        )


class _PricingSpec(_Fixture):
    """USD per token. Strings keep the decimal exact (``"7.5e-7"``)."""

    input_per_token: Decimal = Field(ge=0)
    output_per_token: Decimal = Field(ge=0)
    cached_input_per_token: Decimal | None = Field(default=None, ge=0)

    def build(self) -> ModelPricing:
        return ModelPricing(**self.model_dump(), source=FAKE_PRICING_SOURCE)


class _File(_Fixture):
    schema_version: Literal[1]
    description: str = ""
    # Absent: the fake model is unpriced, as an unknown model would be (D13).
    pricing: _PricingSpec | None = None
    streams: list[_Entry] = Field(min_length=1)
    # Structured answers (M02 decision calls), played in their own order.
    decisions: list[_DecisionSpec] = Field(default_factory=list)
    # Report answers, matched by request rather than by order (REA-73).
    reports: _ReportsSpec | None = None


@dataclass(frozen=True)
class StreamFixture:
    script: list[ScriptEntry]
    pricing: ModelPricing | None
    decisions: list[StructuredEntry] = field(default_factory=list)
    reports: FakeReportAnswers | None = None


def parse_fixture(data: Any) -> StreamFixture:
    parsed = _File.model_validate(data)
    return StreamFixture(
        script=[entry.build() for entry in parsed.streams],
        pricing=parsed.pricing.build() if parsed.pricing is not None else None,
        decisions=[decision.build() for decision in parsed.decisions],
        reports=parsed.reports.build() if parsed.reports is not None else None,
    )


def parse_stream_fixture(data: Any) -> list[ScriptEntry]:
    return parse_fixture(data).script


def load_fixture(path: Path) -> StreamFixture:
    """A fixture's script and pricing, validated (``yaml.safe_load`` only)."""
    return parse_fixture(yaml.safe_load(path.read_text(encoding="utf-8")))


def load_stream_fixture(path: Path) -> list[ScriptEntry]:
    """A script from a YAML fixture, validated (``yaml.safe_load`` only)."""
    return load_fixture(path).script
