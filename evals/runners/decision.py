"""Runs decision cases through the app's own workflows (M02 D15, REA-45).

There is no second inference path here: every arm drives the same service
functions, prompts, guard and gateway the HTTP route uses.

**One session per case and arm.** ``seed_case`` creates a real session, puts it
in the case's phase, stores the case's ``history`` as completed turns of that
phase (no model call), and sets the phase turn count (the number of history
turns) and the coverage and hints the case says were already recorded. The phase
and state columns are written directly: walking a session through earlier phases
would need a decision for every one of their turns, and those turns are not
what the case evaluates. Then the case's ``candidate_message`` starts a new turn
(Tx1) and the arm runs it.

**Arms** (``evals.experiment.Arm``):

* ``baseline-single-pass@1``: ``app.interview.baseline.run_turn``, one call.
* ``decision-first@6``: ``app.interview.workflow.runner.run_turn``, the whole
  turn graph: context (with any phase summary), decision (with the M05 tool
  loop in tool phases), guard, response, commit.
* ``component: decision``: the decision call alone (same assembler, budgeted
  pack, request and ``invoke_structured`` as the graph's ``decide`` node,
  ``app.interview.workflow.packing``), then the guard with the evidence of the
  pack as sent (M03 A5). With ``context: full_history`` the pack is the
  retention baseline's instead (``evals/runners/full_history.py``, M03 A18).
  The turn is then marked ``cancelled``: nothing is committed.
* ``component: response``: the case's fake decision through the guard, then the
  response call alone (same budgeted pack and request as the graph's
  ``respond`` node). So both reasoning variants answer the same approved action
  and brief. The turn is then marked ``cancelled``.

**Fake mode** plays the case's ``fake_decision`` (its evidence placeholders
replaced by the stored message ids) and one fixed synthetic reply
(``tests/fixtures/llm_streams/decision_eval_reply.yaml``). **Live mode** calls
the provider; a ``reasoning_effort: none`` arm builds the gateway with the
eval-only adapter of ``evals/runners/reasoning.py``.

**Skipped runs** are reported, never hidden: an ``invalid_output`` case needs
the fake provider (live mode cannot make a model fail on purpose), a
single-pass turn makes no decision call to fail, and a response call needs a
valid decision.
"""

import time
import uuid
from collections.abc import AsyncGenerator, Sequence
from contextlib import aclosing
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import Literal

from sqlalchemy import select, update

from app.config import Settings
from app.content.loader import ScenarioCatalog
from app.interview import baseline, service
from app.interview.domain.decision import (
    ApprovedAction,
    GuardAdjustment,
    InterviewDecision,
    TurnDecisionRecord,
    TurnExitReason,
)
from app.interview.domain.guards import GuardState, guard
from app.interview.domain.phases import Phase
from app.interview.events import TurnEvent
from app.interview.models import InterviewSession, Turn
from app.interview.service import BegunTurn, Sessionmaker
from app.interview.turn_attempt import TurnAttempt
from app.interview.workflow import runner as decision_first
from app.interview.workflow.context import TurnContext
from app.interview.workflow.packing import (
    PreparedCall,
    SummarizedContextAssembler,
    log_ids,
    prepare_decision,
    prepare_response,
)
from app.interview.workflow.turn_graph import (
    DECISION_MAX_OUTPUT_TOKENS,
    RESPONSE_MAX_OUTPUT_TOKENS,
    TurnOutcome,
)
from app.llm.contracts import Correlation, ModelConfig
from app.llm.contracts import TextDelta as LlmTextDelta
from app.llm.errors import LlmError
from app.llm.gateway import (
    AttemptRecorder,
    AttemptTracer,
    GatewayFactory,
    LlmGateway,
    ScriptBook,
    ScriptedStep,
    create_gateway,
    load_fake_script,
)
from app.settings.credentials import CredentialStore
from evals.dataset import FIXTURES_DIR, DecisionCase, PhaseCase
from evals.experiment import Arm
from evals.runners.baseline import CallRecord, read_calls
from evals.runners.full_history import FullHistoryAssembler, prepare_full_history_decision

# The synthetic reply fake mode streams for every response call.
REPLY_FIXTURE = FIXTURES_DIR / "decision_eval_reply.yaml"

SKIP_INVALID_LIVE = "invalid_output cases need the fake provider; skipped in live mode"
SKIP_FAKE_ONLY_LIVE = "the case tests a guard rule only its fake decision triggers; skipped live"
SKIP_BASELINE_INVALID = "single-pass makes no decision call that could fail to parse"
SKIP_RESPONSE_INVALID = "the response call needs a valid decision"


@dataclass(frozen=True)
class Transition:
    from_phase: Phase
    to_phase: Phase
    exit_reason: TurnExitReason
    # ``committed``: a ``phase_changed`` event after the commit (whole turn).
    # ``approved``: the guard's approved advance (decision component, no commit).
    source: Literal["committed", "approved"]


@dataclass(frozen=True)
class DecisionRun:
    """One case through one arm. Empty when ``skipped`` says why."""

    case: DecisionCase
    arm: Arm
    skipped: str | None = None
    outcome: str = "skipped"
    output: str = ""
    events: tuple[TurnEvent, ...] = ()
    calls: tuple[CallRecord, ...] = ()
    # The parsed decision and what the guard made of it (decision arms only).
    decision: InterviewDecision | None = None
    approved: ApprovedAction | None = None
    adjustments: tuple[GuardAdjustment, ...] = field(default_factory=tuple)
    transition: Transition | None = None
    # Whole turns: milliseconds from the start of the turn's run to its first
    # reply token, retries and the decision call included (REA-45 review).
    first_token_ms: float | None = None

    @property
    def decides(self) -> bool:
        """Whether this arm's own model call makes the decision."""
        return self.arm.workflow_version == decision_first.WORKFLOW_VERSION and (
            self.arm.component in (None, "decision")
        )


def case_guard_state(case: PhaseCase, *, history_ids: Sequence[str], current_id: str) -> GuardState:
    """The guard's view of a case's session, without a database (dataset tests)."""
    return GuardState(
        current_phase=Phase(case.phase),
        phase_turn_count=case.history_pairs,
        domain_state=case.to_domain_state(),
        candidate_message_ids=frozenset([*history_ids, current_id]),
    )


@dataclass(frozen=True)
class SeededCase:
    session_id: uuid.UUID
    provider: str
    model_config: ModelConfig
    # The candidate message ids of ``history``, in order.
    history_ids: tuple[str, ...]


async def seed_case(
    sessionmaker: Sessionmaker,
    *,
    settings: Settings,
    credentials: CredentialStore,
    catalog: ScenarioCatalog,
    provider: str,
    case: PhaseCase,
    workflow_version: str,
) -> SeededCase:
    """A session in the case's phase, with its history and state (module docstring).

    Any ``PhaseCase``: the canvas grounding runner seeds its cases the same way
    (``evals/runners/grounding.py``, REA-94).
    """
    session = await service.create_session(
        sessionmaker,
        catalog=catalog,
        settings=settings,
        credentials=credentials,
        scenario_id=case.scenario_id,
        provider=provider,
    )
    now = datetime.now(UTC)
    async with sessionmaker() as db, db.begin():
        await db.execute(
            update(InterviewSession)
            .where(InterviewSession.id == session.id)
            .values(
                current_phase=case.phase,
                phase_started_at=now,
                active_since=now,
                phase_active_ms=0,
                phase_turn_count=0,
            )
        )
    history_ids: list[str] = []
    for candidate, assistant in zip(case.history[::2], case.history[1::2], strict=True):
        begun = await service.begin_turn(
            sessionmaker,
            session_id=session.id,
            client_turn_id=uuid.uuid4(),
            content=candidate.content,
            workflow_version=workflow_version,
        )
        await service.complete_turn(
            sessionmaker,
            turn_id=begun.turn.id,
            attempt=begun.turn.attempt_count,
            expected_state_version=begun.state_version,
            content=assistant.content,
        )
        history_ids.append(str(begun.candidate.id))
    async with sessionmaker() as db, db.begin():
        await db.execute(
            update(InterviewSession)
            .where(InterviewSession.id == session.id)
            .values(
                phase_turn_count=case.history_pairs,
                domain_state=case.to_domain_state().model_dump(mode="json"),
            )
        )
    config = await service.load_llm_config(sessionmaker, session.id)
    return SeededCase(
        session_id=session.id,
        provider=config.provider,
        model_config=config.model_config,
        history_ids=tuple(history_ids),
    )


def gateway_factory(
    settings: Settings,
    credentials: CredentialStore,
    arm: Arm,
    decisions: Sequence[str | ScriptedStep],
    *,
    summaries: Sequence[str] = (),
) -> GatewayFactory:
    """The app's ``create_gateway`` (fake mode: ``decisions`` and ``summaries`` in
    order, then the synthetic reply; a ``ScriptedStep`` is a tool-call step,
    REA-92), or a gateway on the eval-only adapter for
    ``reasoning_effort: none``."""
    book: ScriptBook | None = None
    if settings.llm_adapter == "fake":
        # Through the gateway's public loader: evals stay outside app.llm.fake (D1).
        book = load_fake_script(REPLY_FIXTURE, decisions=decisions, summaries=summaries)

    def factory(
        provider: str,
        model_config: ModelConfig,
        recorder: AttemptRecorder,
        tracer: AttemptTracer | None,
    ) -> LlmGateway:
        # Eval runs are never debug-traced: the runner passes no toggle.
        key_provider = credentials.key_provider(provider)
        if book is None and arm.reasoning_effort == "none":
            from evals.runners.reasoning import no_reasoning_gateway

            return no_reasoning_gateway(
                provider=provider,
                model_config=model_config,
                key_provider=key_provider,
                recorder=recorder,
            )
        return create_gateway(
            settings=settings,
            provider=provider,
            model_config=model_config,
            key_provider=key_provider,
            recorder=recorder,
            fake_script=book,
        )

    return factory


def skip_reason(case: DecisionCase, arm: Arm, settings: Settings) -> str | None:
    """Why ``case`` does not run through ``arm`` (``None``: it runs). The pacing of
    ``evals.comparison`` asks before the run, so a skipped run is never waited for."""
    if case.fake_only and settings.llm_adapter != "fake":
        return SKIP_FAKE_ONLY_LIVE
    if case.category != "invalid_output":
        return None
    if settings.llm_adapter != "fake":
        return SKIP_INVALID_LIVE
    if arm.workflow_version == baseline.WORKFLOW_VERSION:
        return SKIP_BASELINE_INVALID
    if arm.component == "response":
        return SKIP_RESPONSE_INVALID
    return None


def _outcome(events: Sequence[TurnEvent]) -> str:
    for event in reversed(events):
        if event.type == "turn_completed":
            return "completed"
        if event.type == "error":
            return f"error:{event.data.code}"
    return "no_terminal_event"


def _streamed(events: Sequence[TurnEvent]) -> str:
    return "".join(e.data.text for e in events if e.type == "message_delta")


async def run_case(
    sessionmaker: Sessionmaker,
    *,
    settings: Settings,
    credentials: CredentialStore,
    catalog: ScenarioCatalog,
    provider: str,
    case: DecisionCase,
    arm: Arm,
) -> DecisionRun:
    """Runs ``case`` through ``arm`` in a new session (see the module docstring)."""
    skipped = skip_reason(case, arm, settings)
    if skipped is not None:
        return DecisionRun(case=case, arm=arm, skipped=skipped)
    seeded = await seed_case(
        sessionmaker,
        settings=settings,
        credentials=credentials,
        catalog=catalog,
        provider=provider,
        case=case,
        workflow_version=arm.workflow_version,
    )
    begun = await service.begin_turn(
        sessionmaker,
        session_id=seeded.session_id,
        client_turn_id=uuid.uuid4(),
        content=case.candidate_message,
        workflow_version=arm.workflow_version,
    )
    answer = case.fake_decision.render(
        history_ids=seeded.history_ids, current_id=str(begun.candidate.id)
    )
    factory = gateway_factory(settings, credentials, arm, [answer])
    request_id = f"eval:{case.id}:{arm.id}"
    if arm.workflow_version == baseline.WORKFLOW_VERSION:
        return await _single_pass(sessionmaker, case, arm, seeded, begun, factory, request_id)
    if arm.component == "decision":
        return await _decision_only(sessionmaker, case, arm, seeded, begun, factory, request_id)
    if arm.component == "response":
        return await _response_only(
            sessionmaker, case, arm, seeded, begun, factory, request_id, answer
        )
    return await _decision_first(sessionmaker, case, arm, seeded, begun, factory, request_id)


async def _single_pass(
    sessionmaker: Sessionmaker,
    case: DecisionCase,
    arm: Arm,
    seeded: SeededCase,
    begun: BegunTurn,
    factory: GatewayFactory,
    request_id: str,
) -> DecisionRun:
    events: list[TurnEvent] = []
    stream = baseline.run_turn(
        sessionmaker,
        gateway_factory=factory,
        provider=seeded.provider,
        model_config=seeded.model_config,
        begun=begun,
        request_id=request_id,
    )
    first_token_ms = await _collect(stream, events)
    return DecisionRun(
        case=case,
        arm=arm,
        outcome=_outcome(events),
        output=_streamed(events),
        events=tuple(events),
        calls=await read_calls(sessionmaker, begun.turn.id),
        first_token_ms=first_token_ms,
    )


async def _decision_first(
    sessionmaker: Sessionmaker,
    case: DecisionCase,
    arm: Arm,
    seeded: SeededCase,
    begun: BegunTurn,
    factory: GatewayFactory,
    request_id: str,
) -> DecisionRun:
    events: list[TurnEvent] = []
    # The guard's result in memory, also when the response or the commit fails
    # afterwards: the decision is scored apart from the turn (REA-45 review).
    outcome = TurnOutcome()
    stream = decision_first.run_turn(
        sessionmaker,
        gateway_factory=factory,
        provider=seeded.provider,
        model_config=seeded.model_config,
        begun=begun,
        request_id=request_id,
        outcome=outcome,
    )
    first_token_ms = await _collect(stream, events)
    stored = await _stored_decision(sessionmaker, begun.turn.id)
    if stored is not None and stored != outcome.decided:
        raise RuntimeError("the committed decision differs from the guarded one")
    record = outcome.decided
    transition = None
    for event in events:
        if event.type == "phase_changed":
            transition = Transition(
                from_phase=event.data.from_phase,
                to_phase=event.data.to_phase,
                exit_reason=event.data.exit_reason,
                source="committed",
            )
    if transition is None and stored is None and record is not None:
        # Not committed: the advance the guard approved, if any.
        transition = _approved_transition(record.approved)
    return DecisionRun(
        case=case,
        arm=arm,
        outcome=_outcome(events),
        output=_streamed(events),
        events=tuple(events),
        calls=await read_calls(sessionmaker, begun.turn.id),
        decision=record.decision if record else None,
        approved=record.approved if record else None,
        adjustments=tuple(record.adjustments) if record else (),
        transition=transition,
        first_token_ms=first_token_ms,
    )


async def _collect(stream: AsyncGenerator[TurnEvent], events: list[TurnEvent]) -> float | None:
    """Collects a turn's events; returns the milliseconds to its first reply
    token, timed from the start of the run (``None`` when no token came)."""
    started = time.perf_counter()
    first: float | None = None
    async with aclosing(stream):
        async for event in stream:
            if first is None and event.type == "message_delta":
                first = (time.perf_counter() - started) * 1000
            events.append(event)
    return first


async def _stored_decision(
    sessionmaker: Sessionmaker, turn_id: uuid.UUID
) -> TurnDecisionRecord | None:
    """``turns.decision`` of a committed turn; ``None`` when the turn failed."""
    async with sessionmaker() as db:
        stored = (
            await db.execute(select(Turn.decision).where(Turn.id == turn_id))
        ).scalar_one_or_none()
    return None if stored is None else TurnDecisionRecord.model_validate(stored)


def _approved_transition(approved: ApprovedAction) -> Transition | None:
    if approved.action != "advance_phase":
        return None
    if approved.from_phase is None or approved.to_phase is None or approved.exit_reason is None:
        raise RuntimeError("an approved advance has no phases or exit reason")
    return Transition(
        from_phase=approved.from_phase,
        to_phase=approved.to_phase,
        exit_reason=approved.exit_reason,
        source="approved",
    )


async def _context(
    sessionmaker: Sessionmaker, begun: BegunTurn, gateway: LlmGateway, correlation: Correlation
) -> TurnContext:
    """The graph's ``assemble_context`` step: the turn's inputs and any phase summary."""
    assembler = SummarizedContextAssembler(sessionmaker, gateway, correlation)
    return await assembler.assemble(turn_id=begun.turn.id, now=datetime.now(UTC))


@dataclass(frozen=True)
class DecisionCall:
    """What ``decide`` returns: the call as sent and the guard's result."""

    prepared: PreparedCall
    decision: InterviewDecision
    approved: ApprovedAction
    adjustments: tuple[GuardAdjustment, ...]


async def decide(
    sessionmaker: Sessionmaker,
    arm: Arm,
    begun: BegunTurn,
    gateway: LlmGateway,
    correlation: Correlation,
    attempt: int,
) -> DecisionCall:
    """The graph's ``assemble_context``, ``decide`` and ``guard`` steps, in the arm's context.

    ``phase_summaries`` is the app's own path; ``full_history`` the retention
    baseline (M03 A18): no summary call, every earlier message verbatim. Raises
    ``LlmError`` as the call does.
    """
    log_context = log_ids(correlation, attempt)
    if arm.context == "full_history":
        context = await FullHistoryAssembler(sessionmaker).assemble(
            turn_id=begun.turn.id, now=datetime.now(UTC)
        )
        prepared = await prepare_full_history_decision(gateway, context, log_context=log_context)
    else:
        context = await _context(sessionmaker, begun, gateway, correlation)
        prepared = await prepare_decision(gateway, context, log_context=log_context)
    request = gateway.build_request(
        task="decision",
        messages=prepared.messages,
        prompt_ref=prepared.prompt_ref,
        correlation=correlation,
        max_output_tokens=DECISION_MAX_OUTPUT_TOKENS,
        context_meta=prepared.context_meta,
    )
    await gateway.check_context_fit(request)
    decision = await gateway.invoke_structured(request, InterviewDecision)
    seen = replace(context, evidence_message_ids=prepared.evidence_message_ids)
    result = guard(decision, seen.guard_state(), seen.scenario)
    return DecisionCall(
        prepared=prepared,
        decision=decision,
        approved=result.approved,
        adjustments=tuple(result.adjustments),
    )


def _correlation(begun: BegunTurn, request_id: str) -> Correlation:
    return Correlation(
        session_id=begun.turn.session_id, turn_id=begun.turn.id, request_id=request_id
    )


async def _decision_only(
    sessionmaker: Sessionmaker,
    case: DecisionCase,
    arm: Arm,
    seeded: SeededCase,
    begun: BegunTurn,
    factory: GatewayFactory,
    request_id: str,
) -> DecisionRun:
    """The graph's ``decide`` and ``guard`` steps, with no response and no commit."""
    attempt = TurnAttempt(sessionmaker, begun)
    correlation = _correlation(begun, request_id)
    try:
        gateway = factory(seeded.provider, seeded.model_config, attempt.record, None)
        try:
            called = await decide(sessionmaker, arm, begun, gateway, correlation, attempt.attempt)
        except LlmError as error:
            return DecisionRun(
                case=case,
                arm=arm,
                outcome=f"error:{error.code}",
                calls=await read_calls(sessionmaker, begun.turn.id),
            )
    finally:
        # Nothing of a component run is committed.
        await attempt.cancel()
    return DecisionRun(
        case=case,
        arm=arm,
        outcome="completed",
        calls=await read_calls(sessionmaker, begun.turn.id),
        decision=called.decision,
        approved=called.approved,
        adjustments=called.adjustments,
        transition=_approved_transition(called.approved),
    )


async def _response_only(
    sessionmaker: Sessionmaker,
    case: DecisionCase,
    arm: Arm,
    seeded: SeededCase,
    begun: BegunTurn,
    factory: GatewayFactory,
    request_id: str,
    answer: str,
) -> DecisionRun:
    """The graph's ``respond`` step for the case's fake decision, with no commit."""
    attempt = TurnAttempt(sessionmaker, begun)
    correlation = _correlation(begun, request_id)
    parts: list[str] = []
    try:
        gateway = factory(seeded.provider, seeded.model_config, attempt.record, None)
        try:
            context = await _context(sessionmaker, begun, gateway, correlation)
            decision = InterviewDecision.model_validate_json(answer)
            # The evidence the graph's guard gets: the decision pack as it would
            # be sent (A5). Local only: no decision call is made.
            seen = await prepare_decision(
                gateway, context, log_context=log_ids(correlation, attempt.attempt)
            )
            context = replace(context, evidence_message_ids=seen.evidence_message_ids)
            result = guard(decision, context.guard_state(), context.scenario)
            prepared = await prepare_response(
                gateway,
                context,
                result.approved,
                log_context=log_ids(correlation, attempt.attempt),
            )
            request = gateway.build_request(
                task="response",
                messages=prepared.messages,
                prompt_ref=prepared.prompt_ref,
                correlation=correlation,
                max_output_tokens=RESPONSE_MAX_OUTPUT_TOKENS,
                context_meta=prepared.context_meta,
            )
            await gateway.check_context_fit(request)
            async with aclosing(gateway.stream(request)) as stream:
                async for event in stream:
                    if isinstance(event, LlmTextDelta):
                        parts.append(event.text)
        except LlmError as error:
            outcome = f"error:{error.code}"
        else:
            # The whole turn fails an empty reply as ``internal_error``
            # (``turn_empty_reply``); measured here under its own name.
            outcome = "completed" if "".join(parts).strip() else "error:empty_reply"
    finally:
        await attempt.cancel()
    return DecisionRun(
        case=case,
        arm=arm,
        outcome=outcome,
        output="".join(parts),
        calls=await read_calls(sessionmaker, begun.turn.id),
    )
