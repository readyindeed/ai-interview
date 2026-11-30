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

**Fake script per session (REA-86, approved 2026-11-30).** ``APP_FAKE_SCRIPT``
names a fixture for the running app in fake mode. ``FakeScriptBook`` plays it
for every session from that session's first call, and the demo answer once it
runs out. The browser E2E uses it to show an error and a working Retry against
the real API, without a test-only route. The book is shared by all adapters,
because the app builds a new adapter for every turn attempt.
"""

import asyncio
from collections.abc import AsyncGenerator, Iterable
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Any, Literal
from uuid import UUID

import yaml
from pydantic import BaseModel, ConfigDict, Field

from app.llm.contracts import (
    AdapterStreamEvent,
    FinishReason,
    LlmRequest,
    ModelPricing,
    ProviderChunk,
    StreamEnd,
    TextDelta,
    Usage,
    UsageReport,
)
from app.llm.errors import AdapterError, ErrorCode, LlmError, ProviderMismatchError

FAKE_ADAPTER_NAME = "fake"
FAKE_PROVIDER = "fake"
FAKE_PRICING_SOURCE = "fake-fixture"

# The demo answer, split into deltas so the UI sees a stream. Synthetic text.
DEMO_DELTAS = (
    "This is a fake interviewer answer. ",
    "No provider was called. ",
    "What are the main requirements of the system?",
)
DEMO_ANSWER = "".join(DEMO_DELTAS)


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


def demo_script() -> list[ScriptEntry]:
    """One successful stream of ``DEMO_DELTAS``, without usage."""
    return [FakeStream.ok(*DEMO_DELTAS)]


class FakeScriptBook:
    """A fixture played per session: each session gets the entries in order from
    its own first call, then the demo answer for every later call. Calls without
    a session id share one position."""

    def __init__(self, entries: Iterable[ScriptEntry], pricing: ModelPricing | None = None) -> None:
        self._entries = list(entries)
        self.pricing = pricing
        self._next: dict[UUID | None, int] = {}

    @classmethod
    def from_fixture(cls, fixture: StreamFixture) -> FakeScriptBook:
        return cls(fixture.script, fixture.pricing)

    def __len__(self) -> int:
        return len(self._entries)

    def next_entry(self, session_id: UUID | None) -> ScriptEntry:
        index = self._next.get(session_id, 0)
        self._next[session_id] = index + 1
        if index < len(self._entries):
            return self._entries[index]
        return FakeStream.ok(*DEMO_DELTAS)


class FakeLlmAdapter:
    def __init__(
        self,
        provider: str = FAKE_PROVIDER,
        *,
        script: Iterable[ScriptEntry] | None = None,
        book: FakeScriptBook | None = None,
        fits_context: bool | None = None,
        pricing: ModelPricing | None = None,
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
        self._pricing = pricing if book is None else book.pricing
        self._next = 0
        self._requests: list[LlmRequest] = []
        self.closed_streams = 0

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

    def fits_context(self, request: LlmRequest) -> bool | None:
        """Scripted answer to the context check; unknown (``None``) by default."""
        return self._fits_context

    def pricing(self, model: str) -> ModelPricing | None:
        """Scripted prices for every model; unpriced (``None``) by default."""
        return self._pricing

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


@dataclass(frozen=True)
class StreamFixture:
    script: list[ScriptEntry]
    pricing: ModelPricing | None


def parse_fixture(data: Any) -> StreamFixture:
    parsed = _File.model_validate(data)
    return StreamFixture(
        script=[entry.build() for entry in parsed.streams],
        pricing=parsed.pricing.build() if parsed.pricing is not None else None,
    )


def parse_stream_fixture(data: Any) -> list[ScriptEntry]:
    return parse_fixture(data).script


def load_fixture(path: Path) -> StreamFixture:
    """A fixture's script and pricing, validated (``yaml.safe_load`` only)."""
    return parse_fixture(yaml.safe_load(path.read_text(encoding="utf-8")))


def load_stream_fixture(path: Path) -> list[ScriptEntry]:
    """A script from a YAML fixture, validated (``yaml.safe_load`` only)."""
    return load_fixture(path).script
