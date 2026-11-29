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
with ``load_stream_fixture``; the format is documented there.

**Demo answer (REA-66).** The running app in fake mode (Compose, browser E2E)
has no test fixtures, so ``demo_script`` gives it a short, synthetic answer for
every turn. It reports no usage: unknown, never invented.
"""

import asyncio
from collections.abc import AsyncGenerator, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field

from app.llm.contracts import (
    AdapterStreamEvent,
    FinishReason,
    LlmRequest,
    ProviderChunk,
    StreamEnd,
    TextDelta,
    Usage,
    UsageReport,
)
from app.llm.errors import AdapterError, ErrorCode, LlmError, ProviderMismatchError

FAKE_ADAPTER_NAME = "fake"
FAKE_PROVIDER = "fake"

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


class FakeLlmAdapter:
    def __init__(
        self,
        provider: str = FAKE_PROVIDER,
        *,
        script: Iterable[ScriptEntry],
        fits_context: bool | None = None,
    ) -> None:
        if not provider:
            raise ValueError("provider must not be empty")
        entries = list(script)
        for entry in entries:
            if not isinstance(entry, FakeStream | LlmError):
                raise TypeError("script entries must be FakeStream or LlmError instances")
        self._provider = provider
        self._script = entries
        self._fits_context = fits_context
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

    async def stream(self, request: LlmRequest) -> AsyncGenerator[AdapterStreamEvent]:
        self._requests.append(request.model_copy(deep=True))
        if request.provider != self._provider:
            # Called without the gateway: still refuse to answer for another provider.
            raise ProviderMismatchError(expected=self._provider, actual=request.provider)
        if self._next >= len(self._script):
            raise AdapterError(
                f"fake script exhausted after {len(self._script)} call(s)", code="internal_error"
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


class _File(_Fixture):
    schema_version: Literal[1]
    description: str = ""
    streams: list[_Entry] = Field(min_length=1)


def parse_stream_fixture(data: Any) -> list[ScriptEntry]:
    return [entry.build() for entry in _File.model_validate(data).streams]


def load_stream_fixture(path: Path) -> list[ScriptEntry]:
    """A script from a YAML fixture, validated (``yaml.safe_load`` only)."""
    return parse_stream_fixture(yaml.safe_load(path.read_text(encoding="utf-8")))
