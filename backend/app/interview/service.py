"""Session and turn persistence (REA-59, M01 D4/D6/D7).

A turn runs in two short transactions with the model call between them:

* **Tx1** ``begin_turn`` (or ``begin_retry``): lock the session row, refuse a
  paused or completed session (M02 D12), apply the idempotency rules, store a
  ``running`` turn and the candidate message, commit. The candidate input is
  durable before any model call. A new turn also freezes the canvas draft in
  Tx1 (M04 D10): the turn's revision exists before any model call, and a retry
  reuses it. ``BegunTurn`` carries the ``state_version``
  Tx1 saw: the commit compares against it (M02 D7, REA-23).
* **Tx2**: the decision-first workflow commits through ``turn_commit.commit_turn``
  (reply, decision and state effects at once); the M01 baseline, which the eval
  runner still runs, through ``complete_turn`` here. Both are a compare-and-set
  on ``state_version``: a session changed since Tx1 fails with ``state_conflict``.
* Otherwise ``fail_turn`` / ``cancel_turn`` record why the turn ended. No
  assistant message is written; partial text is discarded by the caller.

Locking: ``SELECT ... FOR UPDATE`` on the session row serialises every Tx1 and
Tx2 of one session, and every lifecycle change, so the checks below see each
other's commits. Nothing is locked between Tx1 and Tx2, while the model runs.
The partial unique index on running turns is the database's own guarantee on
top of that; its violation maps to ``turn_in_progress``, never to a 500.

Every function opens its own session and transaction (M00 D8); none of them
takes a caller's transaction.
"""

import asyncio
import uuid
from collections.abc import Callable, Coroutine
from dataclasses import dataclass
from datetime import UTC, datetime
from importlib import metadata
from typing import Any, Literal

import structlog
from pydantic import ValidationError
from sqlalchemy import case, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.canvas import service as canvas_service
from app.canvas.repository import ensure_draft, lock_draft_for_freeze
from app.canvas.schemas import SemanticGraphV1
from app.config import Settings
from app.content.loader import ScenarioCatalog
from app.content.projection import (
    SUPPORTED_SNAPSHOT_SCHEMA_VERSIONS,
    ScenarioSnapshot,
    TurnProjection,
)
from app.interview import session_constraints
from app.interview.domain.state import DomainState
from app.interview.model_config import ProfileSnapshot, parse_model_config, stored_model_config
from app.interview.models import (
    ONE_RUNNING_TURN_INDEX,
    InterviewSession,
    Message,
    PhaseTransition,
    Turn,
)
from app.llm.capabilities import check_eligibility, required_for_profile
from app.llm.contracts import ModelCapabilities, ModelConfig, Profile
from app.llm.gateway import model_capabilities
from app.llm.model_ids import check_model_id
from app.settings.credentials import PROVIDERS, CredentialStore

logger = structlog.stdlib.get_logger(__name__)

type Sessionmaker = async_sessionmaker[AsyncSession]

# D16: the M01 baseline workflow, the default of ``begin_turn``: the eval runner
# still runs it for the T08 comparison.
WORKFLOW_VERSION = "baseline-single-pass@1"
# M02 D8: the decision-first turn graph, which the HTTP API runs. @2 (REA-45): guard
# step D also replaces the brief after a changed action or on an advance. @3
# (M03, REA-31): the lazy phase summary, and budgeted packs instead of the full
# transcript. @4 (M05, REA-63): active constraints in the decision context, the
# staged constraint in the response and in the commit. @5 (M05, REA-80): the
# bounded tool loop (decide, execute_tools, finalize) before the guard. @6 (M05,
# REA-143): the guard also drops a staged constraint on an approved advance or an
# untrusted intent, so the response gets no ``new_constraint`` there.
DECISION_FIRST_WORKFLOW_VERSION = "decision-first@6"
# Turns stored before M02 have no ``phase_at_start``. Every such session was still
# in its first phase (the migration's default), so that is where they belong.
PRE_M02_PHASE = "problem_introduction"
# D7: candidate content is 1 to 8000 characters after trimming.
MAX_CONTENT_CHARS = 8000

CANCELLED_BY_CLIENT = "cancelled_by_client"
PROCESS_RESTARTED = "process_restarted"

type ErrorCode = Literal[
    "validation_error",
    "scenario_not_found",
    "provider_key_missing",
    "model_not_configured",
    "session_not_found",
    "session_outdated",
    "idempotency_conflict",
    "turn_in_progress",
    "turn_already_completed",
    "turn_retry_required",
    "turn_not_retryable",
    "turn_not_running",
    # M02 lifecycle (D12).
    "session_paused",
    "session_completed",
    "state_conflict",
    # M04 D10: the turn's ``canvas_version`` is not the draft's version.
    "canvas_out_of_sync",
    # M07 D7, A2 (REA-77): a requested model the session cannot use.
    "provider_not_supported",
    "model_not_discovered",
    "model_capability_missing",
]

_MESSAGES: dict[ErrorCode, str] = {
    "validation_error": "Request validation failed.",
    "scenario_not_found": "Scenario not found.",
    "provider_key_missing": "No API key is configured for this provider.",
    "model_not_configured": "No model is configured for this provider.",
    "session_not_found": "Session not found.",
    "session_outdated": "This session was created by an older version and cannot continue. "
    "Start a new session.",
    "idempotency_conflict": "This turn was already submitted with different content.",
    "turn_in_progress": "A turn is already running in this session.",
    "turn_already_completed": "This turn is already completed.",
    "turn_retry_required": "This turn failed or was cancelled. Use retry.",
    "turn_not_retryable": "Only the latest failed or cancelled turn can be retried.",
    "turn_not_running": "This turn is no longer running.",
    "session_paused": "This session is paused. Resume it first.",
    "session_completed": "This session has ended.",
    "state_conflict": "The session changed in the meantime. Reload its state and try again.",
    "canvas_out_of_sync": "The canvas changed since it was last saved. Save it and submit again.",
    "provider_not_supported": "A model ID must not name a provider. Use the provider's own "
    "model ID.",
    "model_not_discovered": "This model is not in the provider's discovered model list. "
    "Discover the provider's models first, or use the default model.",
    "model_capability_missing": "This model cannot do what the interview needs. "
    "Choose another model.",
}


class InterviewError(Exception):
    """A refusal the client can act on. ``code`` is the D7 error code; the
    message is fixed text and never contains input."""

    def __init__(self, code: ErrorCode) -> None:
        super().__init__(_MESSAGES[code])
        self.code: ErrorCode = code
        self.message = _MESSAGES[code]


class CanvasOutOfSync(InterviewError):
    """``canvas_out_of_sync`` (M04 D10). ``current_version`` is the draft's version,
    which the API returns as the ``ETag`` header."""

    def __init__(self, current_version: int) -> None:
        super().__init__("canvas_out_of_sync")
        self.current_version = current_version


class StoredDataError(ValueError):
    """A JSONB column failed validation on read. Not a client error."""


@dataclass(frozen=True)
class BegunTurn:
    turn: Turn
    candidate: Message
    # The session's ``state_version`` when Tx1 committed: the commit's expected value.
    state_version: int


@dataclass(frozen=True)
class CompletedTurn:
    assistant: Message
    # The session's version after the commit.
    state_version: int


@dataclass(frozen=True)
class HistoryMessage:
    role: Literal["candidate", "assistant"]
    content: str


@dataclass(frozen=True)
class TranscriptEntry:
    """One message the model may see, with its id (coverage evidence cites it) and
    the phase its turn started in.

    ``opens_phase`` is set only on the reply of a turn that advanced the
    interview: the phase it went to. That reply asks the new phase's opening
    question, so the new phase's packs hold it (M03 A15, REA-125).
    ``phase`` stays the turn's ``phase_at_start``.
    """

    message_id: uuid.UUID
    role: Literal["candidate", "assistant"]
    content: str
    phase: str
    opens_phase: str | None = None


@dataclass(frozen=True)
class TurnCanvas:
    """The canvas a turn's calls may see (M04 D10, D11; REA-75): the frozen
    revision's ID, number and semantic graph. Never the layout, never the draft.
    ``inspect_canvas`` analyses it and returns ``revision_id`` (M05 D8; REA-56)."""

    revision_id: uuid.UUID
    revision_no: int
    graph: SemanticGraphV1


@dataclass(frozen=True)
class TurnInputs:
    """What a decision-first turn reads from the database before its calls (REA-19).

    ``transcript`` follows the D6 history rule: completed turns before this one,
    then this turn's candidate message. ``evidence_message_ids`` are every
    candidate message of the session in the current phase, as strings, this
    turn's included (module spec §8): the only valid coverage evidence.
    """

    session_id: uuid.UUID
    turn_id: uuid.UUID
    candidate_message_id: uuid.UUID
    # Never the full snapshot: the reference design is report-only (M03 A17).
    scenario: TurnProjection
    current_phase: str
    phase_turn_count: int
    phase_active_ms: int
    active_since: datetime | None
    domain_state: DomainState
    transcript: list[TranscriptEntry]
    evidence_message_ids: frozenset[str]
    # M04 D10: the revision frozen when the turn started (a retry reads the same
    # one). ``None`` for a turn from before M04, which has no revision (REA-68).
    canvas: TurnCanvas | None = None
    # M05 D10: the constraints active in the session, oldest first, read once at
    # turn start. ``add_constraint`` and the decision context use this list.
    active_constraint_ids: tuple[str, ...] = ()


@dataclass(frozen=True)
class SessionView:
    session: InterviewSession
    model_config: ModelConfig
    messages: list[Message]
    turns: list[Turn]


def app_version() -> str:
    return metadata.version("ai-interview")


def is_running_turn_violation(exc: IntegrityError) -> bool:
    """True when ``exc`` comes from the one-running-turn partial index.

    asyncpg's exception (the DBAPI error's cause) names the violated constraint.
    """
    cause = getattr(exc.orig, "__cause__", None)
    return getattr(cause, "constraint_name", None) == ONE_RUNNING_TURN_INDEX


def _storable(text: str) -> bool:
    """False for text PostgreSQL ``text`` cannot hold: NUL (U+0000), or a lone
    surrogate (valid in JSON, not encodable as UTF-8). Without this check the
    insert fails inside Tx1 with a 500 (REA-111)."""
    if "\x00" in text:
        return False
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def _clean_content(content: str) -> str:
    cleaned = content.strip()
    if not 1 <= len(cleaned) <= MAX_CONTENT_CHARS or not _storable(cleaned):
        raise InterviewError("validation_error")
    return cleaned


def _model_config(row: InterviewSession) -> ModelConfig:
    try:
        return parse_model_config(row.model_config)[0]
    except ValidationError:
        raise StoredDataError("interview_sessions.model_config failed validation") from None


# --- Sessions ---------------------------------------------------------------------


@dataclass(frozen=True)
class RequestedModels:
    """``POST /api/sessions`` ``model_config`` (M07 D7): ``None`` is the provider default."""

    fast: str | None = None
    balanced: str | None = None
    quality: str | None = None


_PROFILES: tuple[Profile, ...] = ("fast", "balanced", "quality")


def _never_discovered(provider: str, model: str) -> bool:
    return False


async def create_session(
    sessionmaker: Sessionmaker,
    *,
    catalog: ScenarioCatalog,
    settings: Settings,
    credentials: CredentialStore,
    scenario_id: str,
    provider: str,
    requested: RequestedModels | None = None,
    is_discovered: Callable[[str, str], bool] = _never_discovered,
) -> InterviewSession:
    """Snapshots the scenario and freezes the provider, its models and what was known
    about their capabilities (D4, D11; M07 D7).

    The key check is skipped in ``fake`` mode, where no provider is called (D15).
    Each requested model must pass the D1 ID rule (``provider_not_supported``,
    ``validation_error``) and be the provider's default or in ``is_discovered``,
    the session provider's current discovery result (``model_not_discovered``).
    Then each profile's required capabilities (D5) are checked: a
    ``known_incompatible`` one refuses (``model_capability_missing``, A2);
    unverified or unknown ones are stored as warnings. Nothing is switched.
    """
    if provider not in PROVIDERS:
        raise InterviewError("validation_error")
    scenario = catalog.get(scenario_id)
    if scenario is None:
        raise InterviewError("scenario_not_found")
    default = settings.model_for(provider)
    if default is None:
        raise InterviewError("model_not_configured")
    if settings.llm_adapter != "fake" and credentials.key(provider) is None:
        raise InterviewError("provider_key_missing")
    models = _resolve_models(provider, default, requested or RequestedModels(), is_discovered)
    stored_models = await _checked_model_config(settings, provider, models)

    snapshot = ScenarioSnapshot.from_scenario(scenario)
    row = InterviewSession(
        scenario_id=scenario.meta.id,
        scenario_version=scenario.meta.version,
        scenario_content_hash=scenario.content_hash,
        scenario_snapshot=snapshot.model_dump(mode="json"),
        snapshot_schema_version=snapshot.snapshot_schema_version,
        provider=provider,
        model_config=stored_models,
        app_version=app_version(),
    )
    async with sessionmaker() as db, db.begin():
        db.add(row)
    async with sessionmaker() as db:
        # Re-read for the server defaults (status, state_version, timestamps).
        return await _get_session(db, row.id)


def _resolve_models(
    provider: str,
    default: str,
    requested: RequestedModels,
    is_discovered: Callable[[str, str], bool],
) -> ModelConfig:
    chosen: dict[Profile, str] = {}
    for profile in _PROFILES:
        model = getattr(requested, profile)
        if model is None:
            chosen[profile] = default
            continue
        check = check_model_id(model)
        if check == "provider_prefix":
            raise InterviewError("provider_not_supported")
        if check == "invalid":
            raise InterviewError("validation_error")
        if model != default and not is_discovered(provider, model):
            raise InterviewError("model_not_discovered")
        chosen[profile] = model
    return ModelConfig(**chosen)


async def _checked_model_config(
    settings: Settings, provider: str, models: ModelConfig
) -> dict[str, Any]:
    """The v2 ``model_config`` (``app.interview.model_config``), after the D5 check.

    In fake mode nothing is checked: the snapshot holds no statuses."""
    profiles: dict[Profile, ProfileSnapshot] = {}
    extra_warnings: list[str] = []
    checked: dict[str, ModelCapabilities | None] = {}
    for profile in _PROFILES:
        model = models.model_for(profile)
        if model not in checked:
            # Local records and LiteLLM's map, no network; the first call imports
            # LiteLLM, so it runs off the event loop.
            checked[model] = await asyncio.to_thread(model_capabilities, settings, provider, model)
        capabilities = checked[model]
        if capabilities is None:
            profiles[profile] = ProfileSnapshot(model=model, capabilities={})
            continue
        required = required_for_profile(profile)
        if check_eligibility(capabilities, required).verdict == "incompatible":
            logger.info("session_model_refused", provider=provider, model=model, profile=profile)
            raise InterviewError("model_capability_missing")
        profiles[profile] = ProfileSnapshot(
            model=model, capabilities={c: capabilities.status(c) for c in required}
        )
        extra_warnings.extend(capabilities.warnings)
    litellm_version = None if settings.llm_adapter == "fake" else metadata.version("litellm")
    return stored_model_config(
        models,
        profiles=profiles,
        extra_warnings=extra_warnings,
        litellm_version=litellm_version,
        checked_at=datetime.now(UTC),
    )


async def _get_session(
    db: AsyncSession, session_id: uuid.UUID, *, lock: bool = False
) -> InterviewSession:
    query = select(InterviewSession).where(InterviewSession.id == session_id)
    if lock:
        query = query.with_for_update()
    row = (await db.execute(query)).scalar_one_or_none()
    if row is None:
        raise InterviewError("session_not_found")
    return row


async def load_snapshot(sessionmaker: Sessionmaker, session_id: uuid.UUID) -> ScenarioSnapshot:
    async with sessionmaker() as db:
        row = await _get_session(db, session_id)
    try:
        return ScenarioSnapshot.model_validate(row.scenario_snapshot)
    except ValidationError:
        raise StoredDataError("interview_sessions.scenario_snapshot failed validation") from None


@dataclass(frozen=True)
class SessionLlmConfig:
    """What a turn needs to build the session's gateway: frozen at creation (D11)."""

    provider: str
    model_config: ModelConfig


async def load_llm_config(sessionmaker: Sessionmaker, session_id: uuid.UUID) -> SessionLlmConfig:
    async with sessionmaker() as db:
        row = await _get_session(db, session_id)
    return SessionLlmConfig(provider=row.provider, model_config=_model_config(row))


async def get_session_view(sessionmaker: Sessionmaker, session_id: uuid.UUID) -> SessionView:
    """The session, its whole transcript and its turns, in turn order."""
    async with sessionmaker() as db:
        row = await _get_session(db, session_id)
        turns = list(
            (await db.execute(select(Turn).where(Turn.session_id == session_id).order_by(Turn.seq)))
            .scalars()
            .all()
        )
        messages = list(
            (
                await db.execute(
                    select(Message)
                    .join(Turn, Message.turn_id == Turn.id)
                    .where(Message.session_id == session_id)
                    .order_by(Turn.seq, _role_order())
                )
            )
            .scalars()
            .all()
        )
    return SessionView(session=row, model_config=_model_config(row), messages=messages, turns=turns)


def _role_order() -> Any:
    """Within a turn the candidate message comes before the assistant reply."""
    return case((Message.role == "candidate", 0), else_=1)


# --- Tx1: begin a turn ---------------------------------------------------------------


async def begin_turn(
    sessionmaker: Sessionmaker,
    *,
    session_id: uuid.UUID,
    client_turn_id: uuid.UUID,
    content: str,
    canvas_version: int | None = None,
    workflow_version: str = WORKFLOW_VERSION,
) -> BegunTurn:
    """Stores a ``running`` turn and its candidate message (Tx1, D6).

    The turn records the workflow that runs it and the phase it starts in
    (``phase_at_start``, M02 D6), read under the session lock.

    It also freezes the canvas (M04 D10): after the checks below, the draft row
    is locked ``FOR UPDATE`` (D8 lock order: session row, then draft) and
    ``canvas.service.freeze`` snapshots it, with dedup, into the revision the
    turn references. ``canvas_version`` given and not the draft's version is
    ``canvas_out_of_sync``. Absent, the current draft is frozen. Any failure,
    the freeze's included, rolls the whole Tx1 back. ``canvas_revision_frozen``
    is logged after the commit (D14).

    Checked under the session lock, in this order (module spec §11):

    * ``session_outdated``, ``session_completed``, ``session_paused`` (M02 D12)

    then idempotency (D7):

    * same ``client_turn_id``, different content -> ``idempotency_conflict``
    * same ``client_turn_id`` and running -> ``turn_in_progress``
    * same ``client_turn_id`` and completed -> ``turn_already_completed``
    * same ``client_turn_id`` and failed/cancelled -> ``turn_retry_required``
    * another turn running -> ``turn_in_progress``

    then the canvas (M04 D10, after idempotency: a resubmission gets the same
    answer whatever the canvas, REA-68):

    * ``canvas_version`` given and not the draft's version -> ``canvas_out_of_sync``
    """
    cleaned = _clean_content(content)
    try:
        async with sessionmaker() as db, db.begin():
            session = await _get_session(db, session_id, lock=True)
            require_current_snapshot(session)
            require_open(session)
            existing = (
                await db.execute(
                    select(Turn, Message.content)
                    .join(Message, (Message.turn_id == Turn.id) & (Message.role == "candidate"))
                    .where(Turn.session_id == session_id, Turn.client_turn_id == client_turn_id)
                )
            ).one_or_none()
            if existing is not None:
                turn, stored_content = existing
                raise InterviewError(_duplicate_code(turn.status, stored_content == cleaned))

            running = await db.execute(
                select(Turn.id).where(Turn.session_id == session_id, Turn.status == "running")
            )
            if running.first() is not None:
                raise InterviewError("turn_in_progress")

            if canvas_version is not None:
                await ensure_draft(db, session_id)
                draft = await lock_draft_for_freeze(db, session_id)
                if draft.version != canvas_version:
                    raise CanvasOutOfSync(draft.version)
            frozen = await canvas_service.freeze(db, session_id, "turn_submission")

            last_seq = (
                await db.execute(
                    select(func.coalesce(func.max(Turn.seq), 0)).where(
                        Turn.session_id == session_id
                    )
                )
            ).scalar_one()
            turn = Turn(
                session_id=session_id,
                seq=last_seq + 1,
                client_turn_id=client_turn_id,
                status="running",
                attempt_count=1,
                workflow_version=workflow_version,
                phase_at_start=session.current_phase,
                canvas_revision_id=frozen.revision_id,
            )
            db.add(turn)
            await db.flush()  # the message's FK needs the turn row first
            candidate = Message(
                session_id=session_id, turn_id=turn.id, role="candidate", content=cleaned
            )
            db.add(candidate)
            await db.flush()
    except IntegrityError as exc:
        if is_running_turn_violation(exc):
            raise InterviewError("turn_in_progress") from None
        raise
    logger.info(
        "canvas_revision_frozen",
        session_id=str(session_id),
        turn_id=str(turn.id),
        revision_id=str(frozen.revision_id),
        revision_no=frozen.revision_no,
        reused=frozen.reused,
    )
    return BegunTurn(turn=turn, candidate=candidate, state_version=session.state_version)


def require_open(row: InterviewSession) -> None:
    """A turn needs an active session (M02 D12): a completed one has ended, a
    paused one must be resumed first."""
    if row.status == "completed":
        raise InterviewError("session_completed")
    if row.status == "paused":
        raise InterviewError("session_paused")


def require_current_snapshot(row: InterviewSession) -> None:
    """Refuses turns in a session whose snapshot predates the phase checklists.

    The snapshot is never rewritten (it is the session's content of record), so
    a version 1 session cannot gain the checklists it would need. Its transcript
    stays readable. Approved on 2026-11-30 (REA-16). A version 2 snapshot only
    lacks the constraint catalog (REA-63), which reads as empty, so it is still
    current (approved 2026-12-09).
    """
    if row.snapshot_schema_version not in SUPPORTED_SNAPSHOT_SCHEMA_VERSIONS:
        raise InterviewError("session_outdated")


def _duplicate_code(status: str, same_content: bool) -> ErrorCode:
    if not same_content:
        return "idempotency_conflict"
    if status == "running":
        return "turn_in_progress"
    if status == "completed":
        return "turn_already_completed"
    return "turn_retry_required"


async def begin_retry(
    sessionmaker: Sessionmaker,
    *,
    session_id: uuid.UUID,
    turn_id: uuid.UUID,
    workflow_version: str = WORKFLOW_VERSION,
) -> BegunTurn:
    """Sets the session's latest turn back to ``running`` when it failed or was
    cancelled, and counts the attempt. The stored candidate message is reused,
    and so is the turn's ``canvas_revision_id`` (M04 D10): a retry never freezes,
    so it runs on the canvas of the first attempt. A turn from before M04 keeps
    no revision (REA-68).

    The attempt runs ``workflow_version`` and records it: a baseline turn retried
    after M02 runs decision-first and says so (decided on 2026-12-02). Its
    ``phase_at_start`` is the session's current phase.

    Checked under the session lock, in this order (module spec §11, REA-23):

    * ``session_outdated``, ``session_completed``, ``session_paused``
    * any turn of the session ``running`` -> ``turn_in_progress``
    * the turn is ``completed`` -> ``turn_already_completed``
    * not this session's latest turn (or unknown here) -> ``turn_not_retryable``
    """
    try:
        async with sessionmaker() as db, db.begin():
            session = await _get_session(db, session_id, lock=True)
            require_current_snapshot(session)
            require_open(session)
            latest = (
                await db.execute(
                    select(Turn)
                    .where(Turn.session_id == session_id)
                    .order_by(Turn.seq.desc())
                    .limit(1)
                    .with_for_update()
                )
            ).scalar_one_or_none()
            # The latest turn is the only one that can be running: Tx1 refuses a
            # new turn while one runs.
            if latest is not None and latest.status == "running":
                raise InterviewError("turn_in_progress")
            target_status = (
                await db.execute(
                    select(Turn.status).where(Turn.id == turn_id, Turn.session_id == session_id)
                )
            ).scalar_one_or_none()
            if target_status == "completed":
                raise InterviewError("turn_already_completed")
            if (
                latest is None
                or latest.id != turn_id
                or latest.status not in {"failed", "cancelled"}
            ):
                raise InterviewError("turn_not_retryable")
            retried = (
                await db.execute(
                    update(Turn)
                    .where(Turn.id == turn_id)
                    .values(
                        status="running",
                        attempt_count=Turn.attempt_count + 1,
                        workflow_version=workflow_version,
                        phase_at_start=session.current_phase,
                        error_code=None,
                        finished_at=None,
                        updated_at=func.now(),
                    )
                    .returning(Turn)
                    .execution_options(populate_existing=True)
                )
            ).scalar_one()
            candidate = (
                await db.execute(
                    select(Message).where(Message.turn_id == turn_id, Message.role == "candidate")
                )
            ).scalar_one()
    except IntegrityError as exc:
        if is_running_turn_violation(exc):
            raise InterviewError("turn_in_progress") from None
        raise
    return BegunTurn(turn=retried, candidate=candidate, state_version=session.state_version)


# --- Tx2 and terminal states ----------------------------------------------------------


async def lock_running_turn(
    db: AsyncSession, *, turn_id: uuid.UUID, attempt: int, expected_state_version: int
) -> tuple[InterviewSession, Turn]:
    """The first step of every Tx2, inside the caller's transaction: locks the
    session row, then the turn, and checks that the commit may proceed.

    * ``turn_not_running``: the turn already ended (for example the startup
      sweep marked it failed) or a retry started a newer attempt. A late writer
      from an earlier attempt never completes the turn.
    * ``state_conflict``: the session's ``state_version`` is no longer the one
      Tx1 saw (D7). Under the row lock a change is already visible here;
      ``compare_and_set_version`` repeats the rule in its ``WHERE``.

    Lock order is session, then turn, as in ``begin_retry``, so the two cannot
    deadlock.
    """
    session_id = (
        await db.execute(select(Turn.session_id).where(Turn.id == turn_id))
    ).scalar_one_or_none()
    if session_id is None:
        raise InterviewError("turn_not_running")
    session = await _get_session(db, session_id, lock=True)
    turn = (await db.execute(select(Turn).where(Turn.id == turn_id).with_for_update())).scalar_one()
    if turn.status != "running" or turn.attempt_count != attempt:
        raise InterviewError("turn_not_running")
    if session.state_version != expected_state_version:
        raise InterviewError("state_conflict")
    return session, turn


async def compare_and_set_version(
    db: AsyncSession, session_id: uuid.UUID, expected_state_version: int, **values: Any
) -> InterviewSession:
    """D7: writes ``values`` and increments ``state_version`` only where the
    session is still at ``expected_state_version``. Zero rows is ``state_conflict``;
    raising rolls the caller's whole transaction back."""
    updated = (
        await db.execute(
            update(InterviewSession)
            .where(
                InterviewSession.id == session_id,
                InterviewSession.state_version == expected_state_version,
            )
            .values(
                **values, state_version=InterviewSession.state_version + 1, updated_at=func.now()
            )
            .returning(InterviewSession)
            .execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()
    if updated is None:
        raise InterviewError("state_conflict")
    return updated


async def complete_turn(
    sessionmaker: Sessionmaker,
    *,
    turn_id: uuid.UUID,
    attempt: int,
    expected_state_version: int,
    content: str,
) -> CompletedTurn:
    """The M01 baseline's Tx2 (D6): stores the assistant reply and completes the
    turn in one commit. It changes no phase state; the decision-first workflow
    commits through ``turn_commit.commit_turn``.

    ``attempt`` and ``expected_state_version`` are what the caller's Tx1 returned
    (``lock_running_turn`` explains the refusals).
    """
    async with sessionmaker() as db, db.begin():
        session, turn = await lock_running_turn(
            db, turn_id=turn_id, attempt=attempt, expected_state_version=expected_state_version
        )
        updated = await compare_and_set_version(db, session.id, expected_state_version)
        assistant = Message(
            session_id=turn.session_id, turn_id=turn.id, role="assistant", content=content
        )
        db.add(assistant)
        await db.execute(
            update(Turn)
            .where(Turn.id == turn_id)
            .values(status="completed", finished_at=func.now(), updated_at=func.now())
        )
        await db.flush()
    return CompletedTurn(assistant=assistant, state_version=updated.state_version)


async def _end_turn(
    sessionmaker: Sessionmaker, turn_id: uuid.UUID, attempt: int, status: str, code: str
) -> None:
    async with sessionmaker() as db, db.begin():
        # Only the caller's own running attempt changes: a completed turn is
        # never downgraded, and a late write cannot end a newer retry.
        await db.execute(
            update(Turn)
            .where(Turn.id == turn_id, Turn.status == "running", Turn.attempt_count == attempt)
            .values(status=status, error_code=code, finished_at=func.now(), updated_at=func.now())
        )


# Shielded writes still running after their caller was cancelled. Holding the
# task here keeps it from being garbage collected before it finishes.
_shielded_writes: set[asyncio.Task[None]] = set()


def _log_shielded_failure(task: asyncio.Task[None]) -> None:
    _shielded_writes.discard(task)
    if not task.cancelled() and (exc := task.exception()) is not None:
        # The type only: driver messages can quote connection details.
        logger.error("turn_status_write_failed", error_type=type(exc).__name__)


async def _shielded(write: Coroutine[Any, Any, None]) -> None:
    """Runs ``write`` so that cancelling the caller does not cancel it (D6).

    The caller still gets ``CancelledError`` immediately and must re-raise it.
    """
    task = asyncio.ensure_future(write)
    _shielded_writes.add(task)
    task.add_done_callback(_log_shielded_failure)
    await asyncio.shield(task)


async def fail_turn(
    sessionmaker: Sessionmaker, *, turn_id: uuid.UUID, attempt: int, code: str
) -> None:
    """Marks attempt ``attempt`` of a running turn ``failed`` with ``code``.
    Shielded from cancellation."""
    await _shielded(_end_turn(sessionmaker, turn_id, attempt, "failed", code))


async def cancel_turn(sessionmaker: Sessionmaker, *, turn_id: uuid.UUID, attempt: int) -> None:
    """Marks attempt ``attempt`` of a running turn ``cancelled`` (client stop or
    disconnect). Shielded."""
    await _shielded(_end_turn(sessionmaker, turn_id, attempt, "cancelled", CANCELLED_BY_CLIENT))


async def sweep_running_turns(sessionmaker: Sessionmaker) -> int:
    """Startup: no turn can still be running in a fresh process (D6). Marks
    every ``running`` turn ``failed`` with ``process_restarted``; returns the count."""
    async with sessionmaker() as db, db.begin():
        result = await db.execute(
            update(Turn)
            .where(Turn.status == "running")
            .values(
                status="failed",
                error_code=PROCESS_RESTARTED,
                finished_at=func.now(),
                updated_at=func.now(),
            )
            .returning(Turn.id)
        )
        return len(result.all())


# --- History ------------------------------------------------------------------------


async def load_history(sessionmaker: Sessionmaker, *, turn_id: uuid.UUID) -> list[HistoryMessage]:
    """What the model sees for ``turn_id`` (D6): the messages of completed turns
    before it, then its own candidate message. Failed and cancelled turns stay
    in the transcript but are left out here."""
    async with sessionmaker() as db:
        current = (await db.execute(select(Turn).where(Turn.id == turn_id))).scalar_one()
        rows = await db.execute(
            select(Message.role, Message.content)
            .join(Turn, Message.turn_id == Turn.id)
            .where(
                Message.session_id == current.session_id,
                ((Turn.status == "completed") & (Turn.seq < current.seq))
                | ((Turn.id == current.id) & (Message.role == "candidate")),
            )
            .order_by(Turn.seq, _role_order())
        )
        return [
            HistoryMessage(role="candidate" if role == "candidate" else "assistant", content=text)
            for role, text in rows
        ]


async def load_turn_inputs(sessionmaker: Sessionmaker, *, turn_id: uuid.UUID) -> TurnInputs:
    """The session state, transcript and evidence ids for a running turn (REA-19).

    The evidence ids are the transcript's candidate messages of the current
    phase: completed turns and this turn, the messages the decision sees
    (REA-27). A message of a failed or cancelled turn is not evidence.

    Read in one transaction. Under READ COMMITTED that is not one snapshot, but
    nothing it reads can change meanwhile: the turn is ``running``, so no other
    turn commits and pause, resume and finish are refused (D7).
    """
    async with sessionmaker() as db, db.begin():
        current = (await db.execute(select(Turn).where(Turn.id == turn_id))).scalar_one()
        row = await _get_session(db, current.session_id)
        phase = func.coalesce(Turn.phase_at_start, PRE_M02_PHASE)
        # M03 A15: the phase each advancing turn's reply opened. A turn exits at
        # most one phase (one row per ``(session_id, from_phase)``); an early
        # finish has no turn. A session at ``completed`` takes no turns, so that
        # target never matches a current phase.
        opened = await db.execute(
            select(PhaseTransition.turn_id, PhaseTransition.to_phase).where(
                PhaseTransition.session_id == current.session_id
            )
        )
        opened_by_turn = {turn: to_phase for turn, to_phase in opened}
        transcript_rows = await db.execute(
            select(Message.id, Message.role, Message.content, phase, Turn.id)
            .join(Turn, Message.turn_id == Turn.id)
            .where(
                Message.session_id == current.session_id,
                ((Turn.status == "completed") & (Turn.seq < current.seq))
                | ((Turn.id == current.id) & (Message.role == "candidate")),
            )
            .order_by(Turn.seq, _role_order())
        )
        transcript = [
            TranscriptEntry(
                message_id=message_id,
                role="candidate" if role == "candidate" else "assistant",
                content=content,
                phase=message_phase,
                opens_phase=opened_by_turn.get(message_turn) if role == "assistant" else None,
            )
            for message_id, role, content, message_phase, message_turn in transcript_rows
        ]
        candidate_id = (
            await db.execute(
                select(Message.id).where(Message.turn_id == turn_id, Message.role == "candidate")
            )
        ).scalar_one()
        # The turn's frozen revision, never the draft (M04 D10; REA-75).
        revision = await canvas_service.get_turn_revision(db, turn_id)
        # M05 D10: read once per turn attempt; no tool reads the table again.
        active = await session_constraints.active_constraint_ids(db, current.session_id)
    try:
        snapshot = ScenarioSnapshot.model_validate(row.scenario_snapshot)
        domain_state = DomainState.model_validate(row.domain_state)
    except ValidationError:
        raise StoredDataError("interview_sessions state failed validation") from None
    return TurnInputs(
        session_id=row.id,
        turn_id=current.id,
        candidate_message_id=candidate_id,
        scenario=TurnProjection.from_snapshot(snapshot),
        current_phase=row.current_phase,
        phase_turn_count=row.phase_turn_count,
        phase_active_ms=row.phase_active_ms,
        active_since=row.active_since,
        domain_state=domain_state,
        transcript=transcript,
        # Module spec §8 (REA-27): the current phase's candidate messages that
        # the decision sees, so a failed or cancelled turn's message never counts.
        evidence_message_ids=frozenset(
            str(entry.message_id)
            for entry in transcript
            if entry.role == "candidate" and entry.phase == row.current_phase
        ),
        canvas=(
            None
            if revision is None
            else TurnCanvas(
                revision_id=revision.id,
                revision_no=revision.revision_no,
                graph=revision.semantic_graph,
            )
        ),
        active_constraint_ids=active,
    )
