"""A deterministic, scripted adapter for tests. It makes no network calls.

Each ``invoke`` consumes the next script step: an ``LlmResult`` is returned and
an ``LlmError`` is raised. When the script runs out, ``AdapterError`` is raised.
Its provider id is always ``fake``, so it can only be used by a session whose
provider is ``fake``; it never stands in for a real provider.

Nothing in the application selects it. Tests construct it explicitly.
"""

from collections.abc import Iterable

from app.llm.contracts import LlmRequest, LlmResult
from app.llm.errors import AdapterError, LlmError, ProviderMismatchError

FAKE_PROVIDER = "fake"

type ScriptStep = LlmResult | LlmError


class FakeLlmAdapter:
    def __init__(self, provider: str = FAKE_PROVIDER, *, script: Iterable[ScriptStep]) -> None:
        if provider != FAKE_PROVIDER:
            raise ValueError(f"FakeLlmAdapter provider must be {FAKE_PROVIDER!r}")
        steps = list(script)
        for step in steps:
            if not isinstance(step, LlmResult | LlmError):
                raise TypeError("script steps must be LlmResult or LlmError instances")
            if isinstance(step, LlmResult) and step.provider != FAKE_PROVIDER:
                raise ValueError(f"scripted results must have provider {FAKE_PROVIDER!r}")
        self._script = steps
        self._next_step = 0
        self._requests: list[LlmRequest] = []

    @property
    def provider(self) -> str:
        return FAKE_PROVIDER

    @property
    def requests(self) -> tuple[LlmRequest, ...]:
        """Every request received, in order, including those that failed."""
        return tuple(self._requests)

    async def invoke(self, request: LlmRequest) -> LlmResult:
        # A deep copy: the caller may still mutate its own message list afterwards.
        self._requests.append(request.model_copy(deep=True))
        if request.provider != FAKE_PROVIDER:
            # Called without the gateway: still refuse to answer for a real provider.
            raise ProviderMismatchError(expected=FAKE_PROVIDER, actual=request.provider)
        if self._next_step >= len(self._script):
            raise AdapterError(
                f"fake script exhausted after {len(self._script)} step(s)", kind="permanent"
            )
        step = self._script[self._next_step]
        self._next_step += 1
        if isinstance(step, LlmError):
            raise step
        return step
