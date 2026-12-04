"""Ports of the context mechanisms (M03 D1).

* ``TokenCounter`` estimates the input tokens of rendered messages, locally
  (D9): never a provider count endpoint, which would send interview data out.
  The LiteLLM-backed implementation lives in ``app.llm.adapters.litellm_common``
  (A3), the only module that may import LiteLLM.
* ``Summarizer`` makes the summary of one completed phase from its summary pack
  (``SUMMARY_POLICY``), with the session's provider (D5). ``LlmSummarizer`` in
  ``app.context.summaries`` implements it (M03-T02); the token counter comes
  with M03-T03.
"""

import uuid
from dataclasses import dataclass
from typing import Literal, Protocol

from app.context.models import ContextPack
from app.context.summaries import SummaryResult
from app.llm.contracts import ChatMessage


@dataclass(frozen=True)
class TokenEstimate:
    """An estimate, never stored as actual usage (M01 rule)."""

    tokens: int
    estimator: Literal["litellm_local"]
    # True when LiteLLM fell back to its default tiktoken encoding for the model.
    tokenizer_fallback: bool


class TokenCounter(Protocol):
    async def count(self, *, model: str, messages: list[ChatMessage]) -> TokenEstimate:
        """The estimated input tokens of ``messages`` for ``model``, role overhead included."""
        ...


class Summarizer(Protocol):
    async def summarize(
        self, *, session_id: uuid.UUID, phase: str, pack: ContextPack
    ) -> SummaryResult:
        """The summary of ``phase`` with its facts validated (and how many were
        dropped); raises an ``LlmError`` with the A6 code when it fails."""
        ...
