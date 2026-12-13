"""Opt-in debug traces: toggle, redaction, size cap, writer and pruning (M03 D11; REA-46).

Debug traces keep what the always-on metadata (``llm_calls``, logs) leaves out
on purpose: rendered prompts, request payloads, raw answers, context assembly
and structured-output validation failures. They duplicate sensitive local
interview content, so they are off by default and deletable on their own.

**Toggle.** ``DebugTracing`` lives in process memory (``app.state``), starts
off and is off again after a restart; there is no settings table. A turn reads
it **once**, when its attempt starts (``app.interview.workflow.runner``), and
passes a ``DebugTraceWriter`` (or ``None``) down. Nodes never read the toggle,
so switching it mid-turn changes nothing for that turn, only for the next.

**What is written** (``TraceKind``), all in the turn's own correlation
(``session_id``, ``turn_id``, ``execution_id``):

* ``context_assembly``: the fitted pack (items with priority, role, trust and
  text) and its ``context_meta``, once per call (decision, response, summary).
* ``prompt_rendered``: the rendered messages and the prompt reference, once per
  call, before any attempt exists (so no ``llm_call_id``).
* ``llm_request`` and ``llm_response``: per provider attempt, retries included,
  with the attempt's ``llm_call_id`` (from the gateway's tracer).
* ``validation_failure``: a structured answer that failed its schema, with the
  validation error text and the raw answer.
* ``tool_execution`` (M05, REA-85; migration ``0008_tool_execution_trace``):
  one per requested tool call, with its raw arguments and the result text the
  model saw (``None`` for an ignored call), linked to the decision step's
  ``llm_call_id`` (``app.interview.tool_journal``).

``execution_id`` is a fresh id per turn attempt, used only here (decision S1 on
REA-46): ``llm_calls.parent_execution_id`` stays unset until M05/M06 define
parent executions.

**Redaction** runs on every payload before anything else sees it, and the
original is never logged:

1. ``authorization`` keys (any case, ``proxy-authorization`` too) are dropped,
   and an ``Authorization: ...`` or ``Bearer ...`` quoted in text is masked;
2. ``reasoning``/``thinking`` keys are dropped, and ``<think>``,
   ``<thinking>`` and ``<reasoning>`` blocks are cut out of text. Hidden
   chain-of-thought is never requested; adapters pass on only the answer's
   ``content``, so this is a second line of defence;
3. the M00 D9 processor with its M01 extensions (``redact_value``): sensitive
   key names, every loaded secret value (exact match), ``sk-`` keys and URL
   passwords. Numbers under sensitive key names stay (decision S3), so token
   counts remain readable;
4. NUL and lone surrogates, which PostgreSQL JSONB cannot hold, are replaced.

**Size cap.** A payload whose compact UTF-8 JSON is over 256 KiB is stored as
``{"truncated_json": "<the first part of that JSON>"}`` with ``truncated=true``
(decision S4): cut JSON is not valid JSONB. ``payload_bytes`` is the size of the
redacted payload before the cut.

**Failure.** A failing write logs ``debug_trace_write_failed`` (kind and error
type, never the payload or the error text) and returns. A turn never fails
because of a trace. Cancellation is not swallowed.

**Retention.** ``prune_debug_traces`` deletes rows older than 30 days; the app
runs it once at startup, best effort.
"""

import json
import re
import threading
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Literal

import structlog
from sqlalchemy import delete, insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.context.models import ContextItem
from app.llm.contracts import AttemptTrace, ChatMessage, PromptRef
from app.observability.logging import REDACTED, mask_text, redact_value
from app.observability.models import DebugTrace

logger = structlog.stdlib.get_logger(__name__)

type Sessionmaker = async_sessionmaker[AsyncSession]
type TraceKind = Literal[
    "prompt_rendered",
    "llm_request",
    "llm_response",
    "context_assembly",
    "validation_failure",
    "tool_execution",
]

# Bump when the redaction rules change, so older rows can be told apart.
REDACTION_VERSION = "1"
MAX_PAYLOAD_BYTES = 256 * 1024
RETENTION = timedelta(days=30)

_DROPPED_KEYS = frozenset({"reasoning", "reasoning_content", "thinking", "thinking_blocks"})
_REASONING_BLOCK = re.compile(
    r"<(think|thinking|reasoning)>.*?(?:</\1>|\Z)", re.IGNORECASE | re.DOTALL
)
_AUTHORIZATION_TEXT = re.compile(
    r"(authorization\s*[:=]\s*)(?:(?:bearer|basic)\s+)?[^\s,;\"']+", re.IGNORECASE
)
_BEARER_TEXT = re.compile(r"\bbearer\s+[A-Za-z0-9._~+/=-]{8,}", re.IGNORECASE)


class DebugTracing:
    """The process-wide switch (D11): off by default, never persisted."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._enabled = False

    @property
    def enabled(self) -> bool:
        with self._lock:
            return self._enabled

    def set(self, *, enabled: bool) -> None:
        with self._lock:
            self._enabled = enabled


# --- Redaction ----------------------------------------------------------------------


def _clean_text(text: str) -> str:
    text = _REASONING_BLOCK.sub("", text)
    text = _AUTHORIZATION_TEXT.sub(lambda m: f"{m.group(1)}{REDACTED}", text)
    text = _BEARER_TEXT.sub(f"Bearer {REDACTED}", text)
    # PostgreSQL JSONB holds neither NUL nor a lone surrogate.
    text = text.replace("\x00", "�")
    return text.encode("utf-8", "replace").decode("utf-8")


def _strip(value: Any) -> Any:
    """Steps 1, 2 and 4: dropped keys and cleaned text, before the M00 processor."""
    if isinstance(value, str):
        return _clean_text(value)
    if isinstance(value, Mapping):
        return {
            _clean_text(str(key)): _strip(item)
            for key, item in value.items()
            if not _is_dropped_key(key)
        }
    if isinstance(value, list | tuple | set | frozenset):
        return [_strip(item) for item in value]
    return value


def _is_dropped_key(key: object) -> bool:
    if not isinstance(key, str):
        return False
    lowered = key.lower()
    return "authorization" in lowered or lowered in _DROPPED_KEYS


def redact_text(text: str) -> str:
    """One display string with the same text rules: reasoning blocks cut, quoted
    authorization masked, then the M00 masks. A read-side helper (the inspector,
    REA-93); the writer does not use it."""
    return mask_text(_clean_text(text))


def redact_payload(payload: Mapping[str, Any]) -> dict[str, Any]:
    """The payload as it may be stored: see the module docstring, Redaction."""
    redacted: dict[str, Any] = redact_value(_strip(payload), keep_scalars_under_sensitive_keys=True)
    return redacted


# --- Size cap -----------------------------------------------------------------------


@dataclass(frozen=True)
class CappedPayload:
    payload: dict[str, Any]
    payload_bytes: int
    truncated: bool


def _encoded(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str).encode("utf-8")


def cap_payload(payload: dict[str, Any], *, limit: int = MAX_PAYLOAD_BYTES) -> CappedPayload:
    """``payload``, or the start of its JSON when that is over ``limit`` bytes."""
    encoded = _encoded(payload)
    if len(encoded) <= limit:
        return CappedPayload(payload, len(encoded), truncated=False)
    keep = limit
    while True:
        # ``ignore`` drops a multi-byte character the cut split in two.
        prefix = encoded[:keep].decode("utf-8", "ignore")
        wrapped = {"truncated_json": prefix}
        excess = len(_encoded(wrapped)) - limit
        if excess <= 0:
            return CappedPayload(wrapped, len(encoded), truncated=True)
        # Escaping (quotes, backslashes) makes the wrapper larger than the prefix.
        keep -= max(excess, 1)


# --- Writer -------------------------------------------------------------------------


def _messages(messages: Sequence[ChatMessage]) -> list[dict[str, str]]:
    return [{"role": m.role, "content": m.content} for m in messages]


class DebugTraceWriter:
    """Writes one turn attempt's traces; built only when tracing was on at its start."""

    def __init__(
        self,
        sessionmaker: Sessionmaker,
        *,
        session_id: uuid.UUID,
        turn_id: uuid.UUID | None,
        execution_id: uuid.UUID,
    ) -> None:
        self._sessionmaker = sessionmaker
        self._session_id = session_id
        self._turn_id = turn_id
        self._execution_id = execution_id

    async def write(
        self, kind: TraceKind, payload: Mapping[str, Any], *, llm_call_id: uuid.UUID | None = None
    ) -> None:
        """Redacts, caps and stores one row in its own transaction. Never raises,
        except ``CancelledError``."""
        try:
            capped = cap_payload(redact_payload(payload))
            async with self._sessionmaker() as db, db.begin():
                await db.execute(
                    insert(DebugTrace).values(
                        id=uuid.uuid4(),
                        session_id=self._session_id,
                        turn_id=self._turn_id,
                        llm_call_id=llm_call_id,
                        execution_id=self._execution_id,
                        kind=kind,
                        payload=capped.payload,
                        payload_bytes=capped.payload_bytes,
                        truncated=capped.truncated,
                        redaction_version=REDACTION_VERSION,
                    )
                )
        except Exception as exc:
            # The type only: the error text can quote the payload.
            logger.warning(
                "debug_trace_write_failed",
                kind=kind,
                error_type=type(exc).__name__,
                session_id=str(self._session_id),
                turn_id=str(self._turn_id) if self._turn_id else None,
                execution_id=str(self._execution_id),
            )

    async def prepared_call(
        self,
        *,
        task: str,
        policy_version: str,
        items: Sequence[ContextItem],
        context_meta: Mapping[str, Any],
        prompt_ref: PromptRef,
        messages: Sequence[ChatMessage],
    ) -> None:
        """``context_assembly`` then ``prompt_rendered`` for one call, before it is sent."""
        await self.write(
            "context_assembly",
            {
                "task": task,
                "policy_version": policy_version,
                "context_meta": dict(context_meta),
                "items": [
                    {
                        "id": item.id,
                        "priority": int(item.priority),
                        "role": item.role,
                        "trusted": item.trusted,
                        "source": item.source,
                        "content": item.content,
                    }
                    for item in items
                ],
            },
        )
        await self.write(
            "prompt_rendered",
            {
                "task": task,
                "prompt_ref": prompt_ref.model_dump(mode="json"),
                "messages": _messages(messages),
            },
        )

    @staticmethod
    def attempt_payloads(trace: AttemptTrace) -> list[tuple[TraceKind, dict[str, Any]]]:
        """The rows one provider attempt becomes, before redaction."""
        request = trace.request
        payloads: list[tuple[TraceKind, dict[str, Any]]] = [
            (
                "llm_request",
                {
                    "attempt": trace.attempt,
                    "provider": request.provider,
                    "model": request.model,
                    "task": request.task,
                    "profile": request.profile,
                    "max_output_tokens": request.max_output_tokens,
                    "prompt_ref": request.prompt_ref.model_dump(mode="json"),
                    "messages": _messages(request.messages),
                },
            ),
            (
                "llm_response",
                {
                    "attempt": trace.attempt,
                    "status": trace.status,
                    "error_code": trace.error_code,
                    "finish_reason": trace.finish_reason,
                    "model_reported": trace.model_reported,
                    "usage": trace.usage.model_dump(mode="json") if trace.usage else None,
                    "text": trace.response_text,
                },
            ),
        ]
        if (failure := trace.validation_failure) is not None:
            payloads.append(
                (
                    "validation_failure",
                    {
                        "attempt": trace.attempt,
                        "task": request.task,
                        "error_code": trace.error_code,
                        "schema_name": failure.schema_name,
                        "error": failure.error,
                        "content": failure.content,
                    },
                )
            )
        return payloads

    async def llm_attempt(self, trace: AttemptTrace) -> None:
        """The gateway's ``AttemptTracer``: one provider attempt."""
        llm_call_id = trace.call_id if trace.recorded else None
        for kind, payload in self.attempt_payloads(trace):
            await self.write(kind, payload, llm_call_id=llm_call_id)


# --- Deletion and retention ---------------------------------------------------------


async def delete_debug_traces(
    sessionmaker: Sessionmaker, *, session_id: uuid.UUID | None = None
) -> int:
    """Deletes every trace, or one session's; returns how many.

    ``DELETE /api/debug-traces`` calls it, and so does the eval session runner
    (REA-149, M07 A10), which deletes its session's traces without HTTP. Only
    ``debug_traces`` is touched: sessions, turns, messages and ``llm_calls`` stay.
    """
    statement = delete(DebugTrace)
    if session_id is not None:
        statement = statement.where(DebugTrace.session_id == session_id)
    async with sessionmaker() as db, db.begin():
        result = await db.execute(statement)
    return int(result.rowcount or 0)  # type: ignore[attr-defined]


async def prune_debug_traces(sessionmaker: Sessionmaker, *, now: datetime) -> int:
    """Deletes rows older than ``RETENTION``; returns how many."""
    async with sessionmaker() as db, db.begin():
        result = await db.execute(delete(DebugTrace).where(DebugTrace.created_at < now - RETENTION))
    return int(result.rowcount or 0)  # type: ignore[attr-defined]
