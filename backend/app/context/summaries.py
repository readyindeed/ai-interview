"""Phase summaries: the call, its output, and the stored row (M03 D5, D6, D7, A6, A7).

The summary of a phase is made once, from that phase's raw transcript, never
from an earlier summary. This module holds the mechanism; which messages go in
is the interview's policy (``SUMMARY_POLICY`` and
``app.interview.phase_summaries.ensure_phase_summaries``).

**The call** (``LlmSummarizer``): one structured call through the session's
gateway, task ``summary`` (profile Fast, A9), ``SUMMARY_MAX_OUTPUT_TOKENS``
output tokens (A7: the budget's output reserve reads the same constant). The
pack is first fitted to the summary budget (``fit_for_gateway``, D8; every item
of a summary pack is P0, so it is sent whole or the call fails with
``context_budget_exceeded``), and the call carries its ``context_meta`` (D13,
REA-31). The pack is rendered by a function the caller passes in, because
rendering uses LangChain, which stays inside ``app.interview.workflow`` and
``app.llm``. The facts of the answer are then validated against the candidate
messages of the pack (``validate_facts``).

**Errors (A6, approved for REA-20).** There is no repair call and no fallback.

* ``decision_invalid`` (the answer does not match the schema) becomes
  ``phase_summary_invalid``;
* a retryable provider or transport failure (``provider_rate_limited``,
  ``provider_unavailable``, ``provider_timeout``, ``stream_interrupted``,
  ``internal_error``) becomes ``phase_summary_failed``;
* everything else passes through unchanged: ``decision_refused`` and
  ``content_policy`` (not retryable, REA-122), ``decision_truncated``
  (retryable), and every code whose user action is not Retry (a missing key,
  a quota, ``model_capability_missing``...), so the user is never told to
  retry what only a key or a new session can fix.

The gateway has already recorded the attempt with its own code in
``llm_calls``; ``phase_summary_call_failed`` logs both codes.

**The row.** ``phase_summaries.content`` (JSONB) is ``PhaseSummaryContent``,
validated on write and on read, with ``schema_version`` inside. The row also
names the first and last message it was made from and ``transcript_sha256`` of
that input. ``insert_phase_summary`` is idempotent: one row per
``(session_id, phase)``; a repeated or concurrent insert changes nothing and
returns the stored row.
"""

import hashlib
import json
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Annotated, Any, Literal

import structlog
from pydantic import BaseModel, BeforeValidator, ConfigDict, Field
from sqlalchemy import DateTime, ForeignKey, Text, func, select
from sqlalchemy.dialects.postgresql import JSONB, UUID, insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import Mapped, mapped_column

from app.context.compression import fit_for_gateway
from app.context.facts import FactOutput, StructuredFact, validate_facts
from app.context.limits import TASK_MAX_OUTPUT_TOKENS
from app.context.models import ContextPack
from app.llm.contracts import ChatMessage, Correlation, PromptRef
from app.llm.errors import ErrorCode, LlmError
from app.llm.gateway import LlmGateway
from app.observability.debug_traces import DebugTraceWriter
from app.persistence.base import Base

logger = structlog.stdlib.get_logger(__name__)

type Sessionmaker = async_sessionmaker[AsyncSession]
type Render = Callable[[ContextPack], list[ChatMessage]]

MAX_SUMMARY_CHARS = 1500
MAX_FACTS = 20
# A7: the summary call's output limit, and the output reserve of its budget (M03-T03).
SUMMARY_MAX_OUTPUT_TOKENS = TASK_MAX_OUTPUT_TOKENS["summary"]

# A6: the retryable gateway failures that become ``phase_summary_failed``.
_FAILED_FROM: frozenset[ErrorCode] = frozenset(
    {
        "provider_rate_limited",
        "provider_unavailable",
        "provider_timeout",
        "stream_interrupted",
        "internal_error",
    }
)


class PhaseSummaryContent(BaseModel):
    """What ``phase_summaries.content`` holds: validated facts only."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    schema_version: Literal[1] = 1
    summary_text: str = Field(max_length=MAX_SUMMARY_CHARS)
    facts: tuple[StructuredFact, ...] = Field(default=(), max_length=MAX_FACTS)


def _exact_int(value: Any) -> Any:
    """Strict mode still lets JSON ``true`` match ``Literal[1]`` (``True == 1``)."""
    if type(value) is not int:
        raise ValueError("must be an integer")
    return value


class PhaseSummaryOutput(BaseModel):
    """The summary call's structured output (D6), before its facts are validated."""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    schema_version: Annotated[Literal[1], BeforeValidator(_exact_int)]
    summary_text: Annotated[str, Field(max_length=MAX_SUMMARY_CHARS)]
    facts: Annotated[list[FactOutput], Field(max_length=MAX_FACTS)]


class PhaseSummaryRow(Base):
    """One summary per completed phase of a session (``0005_context``)."""

    __tablename__ = "phase_summaries"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    session_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("interview_sessions.id"))
    phase: Mapped[str] = mapped_column(Text)
    source_first_message_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    source_last_message_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    source_transcript_sha256: Mapped[str] = mapped_column(Text)
    # Validated with ``PhaseSummaryContent`` on write and read.
    content: Mapped[dict[str, Any]] = mapped_column(JSONB)
    prompt_version: Mapped[str] = mapped_column(Text)
    llm_call_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("llm_calls.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


def transcript_sha256(messages: Sequence[tuple[uuid.UUID, str]]) -> str:
    """The digest of a summary's input: each message's id and content, in order.

    The pairs are JSON-encoded (no delimiter can be ambiguous) as UTF-8, so the
    digest is the same on every platform and every run. Content is hashed as
    stored: no line ending is changed.
    """
    data = json.dumps(
        [[str(message_id), content] for message_id, content in messages],
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return hashlib.sha256(data.encode("utf-8")).hexdigest()


# --- The call ------------------------------------------------------------------------


@dataclass(frozen=True)
class SummaryResult:
    content: PhaseSummaryContent
    facts_kept: int
    facts_dropped: int


def summary_error(error: LlmError) -> LlmError:
    """The error a failed summary call raises (A6): see the module docstring."""
    if error.code == "decision_invalid":
        return LlmError("the phase summary did not match its schema", code="phase_summary_invalid")
    if error.code in _FAILED_FROM and error.retryable:
        return LlmError("the phase summary call failed", code="phase_summary_failed")
    return error


class LlmSummarizer:
    """The ``Summarizer`` port over the session's gateway (D5)."""

    def __init__(
        self,
        gateway: LlmGateway,
        *,
        render: Render,
        prompt_ref: PromptRef,
        correlation: Correlation,
        trace: DebugTraceWriter | None = None,
    ) -> None:
        self._gateway = gateway
        self._trace = trace
        self._render = render
        self._prompt_ref = prompt_ref
        self._correlation = correlation

    async def summarize(
        self, *, session_id: uuid.UUID, phase: str, pack: ContextPack
    ) -> SummaryResult:
        if self._correlation.session_id != session_id:
            raise ValueError("the summarizer serves another session")
        fitted = await fit_for_gateway(
            pack,
            gateway=self._gateway,
            render=self._render,
            log_context={
                "session_id": str(session_id),
                "turn_id": _text(self._correlation.turn_id),
                "request_id": self._correlation.request_id,
                "phase": phase,
            },
        )
        if self._trace is not None:
            # M03 D11: the opt-in debug trace of this call's context and prompt.
            await self._trace.prepared_call(
                task=fitted.pack.task,
                policy_version=fitted.pack.policy_version,
                items=fitted.pack.items,
                context_meta=fitted.meta.model_dump(mode="json"),
                prompt_ref=self._prompt_ref,
                messages=fitted.messages,
            )
        request = self._gateway.build_request(
            task="summary",
            messages=fitted.messages,
            prompt_ref=self._prompt_ref,
            correlation=self._correlation,
            max_output_tokens=SUMMARY_MAX_OUTPUT_TOKENS,
            context_meta=fitted.meta.model_dump(mode="json"),
        )
        try:
            output = await self._gateway.invoke_structured(request, PhaseSummaryOutput)
        except LlmError as error:
            mapped = summary_error(error)
            logger.warning(
                "phase_summary_call_failed",
                error_code=mapped.code,
                gateway_error_code=error.code,
                phase=phase,
                session_id=str(session_id),
                turn_id=_text(self._correlation.turn_id),
            )
            if mapped is error:
                raise
            raise mapped from None
        # A4: the candidate messages the call saw are the only valid evidence.
        seen = frozenset(uuid.UUID(item.id) for item in fitted.pack.items if item.role == "user")
        facts = validate_facts(output.facts, seen=seen)
        return SummaryResult(
            content=PhaseSummaryContent(summary_text=output.summary_text, facts=facts.kept),
            facts_kept=len(facts.kept),
            facts_dropped=facts.dropped,
        )


def _text(value: uuid.UUID | None) -> str | None:
    return None if value is None else str(value)


# --- The row ---------------------------------------------------------------------------


@dataclass(frozen=True)
class SummarySource:
    """What a summary was made from (D7)."""

    first_message_id: uuid.UUID
    last_message_id: uuid.UUID
    transcript_sha256: str


async def insert_phase_summary(
    sessionmaker: Sessionmaker,
    *,
    session_id: uuid.UUID,
    phase: str,
    source: SummarySource,
    content: PhaseSummaryContent,
    prompt_version: str,
    llm_call_id: uuid.UUID | None,
) -> tuple[PhaseSummaryRow, bool]:
    """Stores the summary in its own transaction; ``(row, created)``.

    A row for ``(session_id, phase)`` already there (a repeated or concurrent
    insert) is kept as it is and returned with ``created = False``.
    """
    async with sessionmaker() as db, db.begin():
        inserted = await db.execute(
            insert(PhaseSummaryRow)
            .values(
                id=uuid.uuid4(),
                session_id=session_id,
                phase=phase,
                source_first_message_id=source.first_message_id,
                source_last_message_id=source.last_message_id,
                source_transcript_sha256=source.transcript_sha256,
                content=content.model_dump(mode="json"),
                prompt_version=prompt_version,
                llm_call_id=llm_call_id,
            )
            .on_conflict_do_nothing(constraint="uq_phase_summaries_session_phase")
            .returning(PhaseSummaryRow.id)
        )
        created = inserted.scalar_one_or_none() is not None
        row = (
            await db.execute(
                select(PhaseSummaryRow).where(
                    PhaseSummaryRow.session_id == session_id, PhaseSummaryRow.phase == phase
                )
            )
        ).scalar_one()
    return row, created


def stored_content(row: PhaseSummaryRow) -> PhaseSummaryContent:
    """The row's content, validated on read."""
    return PhaseSummaryContent.model_validate(row.content)
