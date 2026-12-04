"""Runs dataset cases through the app's own baseline turn (M01 D16, D18).

There is no second inference path here. Each case is a real interview session
in PostgreSQL, created and driven by the same service functions and the same
``baseline.run_turn`` the HTTP route uses, with the gateway from
``create_gateway``:

1. ``create_session`` snapshots the scenario and freezes provider and model.
2. Each ``history`` pair is stored as a completed turn (``begin_turn`` then
   ``complete_turn``). No model is called for it.
3. The case's ``candidate_message`` is a new turn (Tx1), and ``run_turn``
   streams it: context, fit check, gateway call, ``llm_calls`` rows, Tx2.

In fake mode the gateway plays the case's ``fake_fixture`` (``create_gateway``
with ``fake_script``); in live mode it calls the provider. Fake mode never
imports LiteLLM.

What the runner keeps per case: every event ``run_turn`` yielded, the
``llm_calls`` rows of the turn and the prompt. The prompt is rebuilt after the
turn with ``baseline.build_messages`` from the stored snapshot and history,
the same function and inputs ``run_turn`` used; the gateway does not expose the
request it sent.
"""

import uuid
from collections.abc import Sequence
from contextlib import aclosing
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from pydantic import BaseModel, ConfigDict
from sqlalchemy import select

from app.config import Settings
from app.content.loader import ScenarioCatalog
from app.content.projection import InterviewProjection
from app.interview import baseline, service
from app.interview.events import TurnEvent
from app.interview.service import Sessionmaker
from app.llm.contracts import ChatMessage, ModelConfig
from app.llm.gateway import (
    AttemptRecorder,
    AttemptTracer,
    GatewayFactory,
    LlmGateway,
    create_gateway,
    load_fake_script,
)
from app.observability.models import LlmCall
from app.settings.credentials import CredentialStore
from evals.dataset import FIXTURES_DIR, Case

__all__ = ["FIXTURES_DIR", "CallRecord", "CaseRun", "read_calls", "run_case", "run_cases"]


class CallRecord(BaseModel):
    """One provider attempt, read back from its ``llm_calls`` row."""

    model_config = ConfigDict(frozen=True)

    attempt: int
    # ``baseline_response``, ``decision`` or ``response`` (M02 D8).
    task: str
    status: str
    error_code: str | None
    adapter: str
    provider: str
    model_requested: str
    model_reported: str | None
    input_tokens: int | None
    output_tokens: int | None
    cached_input_tokens: int | None
    reasoning_tokens: int | None
    total_tokens: int | None
    estimated_cost_usd: Decimal | None
    pricing_source: str | None
    ttft_ms: float | None
    latency_ms: float | None
    started_at: datetime


@dataclass(frozen=True)
class CaseRun:
    case: Case
    prompt: tuple[ChatMessage, ...]
    events: tuple[TurnEvent, ...]
    calls: tuple[CallRecord, ...]

    @property
    def output(self) -> str:
        """The streamed text, as the user saw it (also when the turn failed later)."""
        return "".join(e.data.text for e in self.events if e.type == "message_delta")

    @property
    def outcome(self) -> str:
        """``completed``, ``error:<code>``, or ``no_terminal_event``."""
        for event in reversed(self.events):
            if event.type == "turn_completed":
                return "completed"
            if event.type == "error":
                return f"error:{event.data.code}"
        return "no_terminal_event"


def _gateway_factory(
    settings: Settings, credentials: CredentialStore, case: Case
) -> GatewayFactory:
    """The app's ``create_gateway``; in fake mode it plays the case's fixture.

    Loaded as the app loads ``APP_FAKE_SCRIPT`` (D1 boundary rule), so a fixture's
    ``pricing`` applies here too. Each case runs in its own session, which plays
    the fixture from its first entry."""
    script = (
        load_fake_script(FIXTURES_DIR / case.fake_fixture)
        if settings.llm_adapter == "fake"
        else None
    )

    def factory(
        provider: str,
        model_config: ModelConfig,
        recorder: AttemptRecorder,
        tracer: AttemptTracer | None,
    ) -> LlmGateway:
        # Eval runs are never debug-traced: the runner passes no toggle.
        return create_gateway(
            settings=settings,
            provider=provider,
            model_config=model_config,
            key_provider=credentials.key_provider(provider),
            recorder=recorder,
            fake_script=script,
        )

    return factory


async def _seed_history(sessionmaker: Sessionmaker, session_id: uuid.UUID, case: Case) -> None:
    pairs = zip(case.history[::2], case.history[1::2], strict=True)
    for candidate, assistant in pairs:
        begun = await service.begin_turn(
            sessionmaker,
            session_id=session_id,
            client_turn_id=uuid.uuid4(),
            content=candidate.content,
        )
        await service.complete_turn(
            sessionmaker,
            turn_id=begun.turn.id,
            attempt=begun.turn.attempt_count,
            expected_state_version=begun.state_version,
            content=assistant.content,
        )


async def read_calls(sessionmaker: Sessionmaker, turn_id: uuid.UUID) -> tuple[CallRecord, ...]:
    """The ``llm_calls`` rows of ``turn_id``, in the order they started."""
    async with sessionmaker() as db:
        rows = (
            (
                await db.execute(
                    select(LlmCall)
                    .where(LlmCall.turn_id == turn_id)
                    .order_by(LlmCall.started_at, LlmCall.attempt)
                )
            )
            .scalars()
            .all()
        )
    return tuple(CallRecord.model_validate(row, from_attributes=True) for row in rows)


async def run_case(
    sessionmaker: Sessionmaker,
    *,
    settings: Settings,
    credentials: CredentialStore,
    catalog: ScenarioCatalog,
    provider: str,
    case: Case,
) -> CaseRun:
    session = await service.create_session(
        sessionmaker,
        catalog=catalog,
        settings=settings,
        credentials=credentials,
        scenario_id=case.scenario_id,
        provider=provider,
    )
    await _seed_history(sessionmaker, session.id, case)
    config = await service.load_llm_config(sessionmaker, session.id)
    begun = await service.begin_turn(
        sessionmaker,
        session_id=session.id,
        client_turn_id=uuid.uuid4(),
        content=case.candidate_message,
    )
    events: list[TurnEvent] = []
    stream = baseline.run_turn(
        sessionmaker,
        gateway_factory=_gateway_factory(settings, credentials, case),
        provider=config.provider,
        model_config=config.model_config,
        begun=begun,
        request_id=f"eval:{case.id}",
    )
    async with aclosing(stream):
        async for event in stream:
            events.append(event)

    snapshot = await service.load_snapshot(sessionmaker, session.id)
    history = await service.load_history(sessionmaker, turn_id=begun.turn.id)
    prompt = baseline.build_messages(InterviewProjection.from_snapshot(snapshot), history)
    return CaseRun(
        case=case,
        prompt=tuple(prompt),
        events=tuple(events),
        calls=await read_calls(sessionmaker, begun.turn.id),
    )


async def run_cases(
    sessionmaker: Sessionmaker,
    *,
    settings: Settings,
    credentials: CredentialStore,
    catalog: ScenarioCatalog,
    provider: str,
    cases: Sequence[Case],
) -> list[CaseRun]:
    """Runs the cases one after another, one session each, in dataset order."""
    return [
        await run_case(
            sessionmaker,
            settings=settings,
            credentials=credentials,
            catalog=catalog,
            provider=provider,
            case=case,
        )
        for case in cases
    ]
