"""The single entry point for runtime AI inference (minimal M00 version).

One gateway serves one interview session and its one selected provider.
It never retries, never falls back to another provider and never swaps the
model: the request reaches the adapter exactly as the caller built it, and a
result from any other provider is rejected rather than returned.
Retries, model profiles and usage recording arrive in M01.
"""

from app.llm.contracts import LlmRequest, LlmResult
from app.llm.errors import ProviderMismatchError
from app.llm.ports import LlmAdapter


class LlmGateway:
    def __init__(self, session_provider: str, adapter: LlmAdapter) -> None:
        if adapter.provider != session_provider:
            raise ProviderMismatchError(expected=session_provider, actual=adapter.provider)
        self._session_provider = session_provider
        self._adapter = adapter

    @property
    def session_provider(self) -> str:
        return self._session_provider

    async def invoke(self, request: LlmRequest) -> LlmResult:
        if request.provider != self._session_provider:
            raise ProviderMismatchError(expected=self._session_provider, actual=request.provider)
        result = await self._adapter.invoke(request)
        if result.provider != self._session_provider:
            raise ProviderMismatchError(expected=self._session_provider, actual=result.provider)
        return result
