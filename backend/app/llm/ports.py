"""The port that every LLM adapter implements.

A ``Protocol``, so an adapter conforms by shape, not by inheritance: domain code
and the gateway depend on this port, never on a concrete adapter or SDK.
"""

from typing import Protocol

from app.llm.contracts import LlmRequest, LlmResult


class LlmAdapter(Protocol):
    @property
    def provider(self) -> str:
        """The provider id this adapter talks to, such as ``openai``. Fixed for its lifetime."""
        ...

    async def invoke(self, request: LlmRequest) -> LlmResult:
        """Run one call. Failures are raised as ``LlmError`` with a ``kind``."""
        ...
