"""The stored content of a phase summary (M03 D6, D7).

``phase_summaries.content`` (JSONB) is validated with ``PhaseSummaryContent``
on write and on read. ``schema_version`` is stored inside the document, so a
later version can be read next to this one.

The summary of a phase is made once, from that phase's raw transcript, never
from an earlier summary (M03-T02).
"""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.context.facts import StructuredFact

MAX_SUMMARY_CHARS = 1500
MAX_FACTS = 20


class PhaseSummaryContent(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    schema_version: Literal[1] = 1
    summary_text: str = Field(max_length=MAX_SUMMARY_CHARS)
    facts: tuple[StructuredFact, ...] = Field(default=(), max_length=MAX_FACTS)
