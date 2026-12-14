"""Runs one whole scripted session through the app's services (M07 D10, D13, A10; REA-149).

There is no second inference path here and no HTTP: the runner calls the
service functions the routes call, with the gateway factory the app builds
(``app.factory.default_gateway_factory``), so every call passes the gateway's
capability check and is recorded in ``llm_calls`` as in the app.

**One session per case.** In order:

1. ``service.create_session`` freezes the provider, the models and their
   capability snapshot (M07 D7). Debug tracing is switched on with
   ``DebugTracing.set``, the function ``PUT /api/settings/debug-tracing`` calls.
2. Each scripted turn is a new turn: ``service.begin_turn`` (Tx1), then
   ``workflow.runner.run_turn``, the decision-first turn graph with its tool
   loop, given the tracing switch as the route gives it. Just before the first
   turn written for High-Level Design, the case's canvas is saved as the draft
   (the editor's first save), so that turn and every later one freezes it.
3. When every turn completed: an explicit finish (``lifecycle.finish``, the
   Finish button's early finish) unless a turn already completed the session,
   then an explicit report: ``reports.service.request_report`` freezes the
   evidence as the API does, and the report graph runs the job on an in-memory
   checkpointer (``evals.runners.report.run_report_job``): the smoke run
   measures calls, not recovery.
4. Always, also after a failure: the session's traces are counted by kind and
   deleted with ``debug_traces.delete_debug_traces``, the function
   ``DELETE /api/debug-traces`` calls, and tracing is switched off. Report calls
   write no traces (M06 A24).

**What it never does.** The runner never skips or forces a phase: only the
guard ends one. It makes no retry of its own (transient retries are the
gateway's, M01 D10). The first failed turn stops the session: the rest are
recorded as not sent, and there is no finish and no report. When a turn
completes the session, the remaining turns are not sent either.

**Which turn comes next.** A fixed smoke case is sent in order, and ``phase_hint`` is
only recorded. An explicit ``schedule: phase_aligned`` smoke (REA-168), or a
calibration case (``expected_exits``, REA-154), is sent
phase-aligned (``next_aligned_turn``): the session's phase picks the next unsent
scripted turn written for it, else the phase's filler, until the guard ends the
phase. A phase the guard keeps past its turn limit is an engine fault, so the
runner stops there instead of sending more. The scripted turns of a phase that
ended early are recorded as not sent. Every phase exit is read back from
``phase_transitions`` with its unmet items, and a case with ``report: false``
gets no report.

**Pacing** (live only, REA-119): ``pace_seconds`` before each turn after the
first and before the report request, when the previous step made a call.
``call_pace_seconds`` spaces the report's criterion call starts.

**Fake mode** plays each turn's own script (its tool steps, then its decision,
with ``$current`` replaced by the turn's message id) and the synthetic reply of
``decision_eval_reply.yaml``; the report gets the case's ``fake_report``.
"""

import asyncio
import time
import uuid
from collections import Counter
from collections.abc import AsyncGenerator, Awaitable, Callable, Sequence
from contextlib import aclosing
from dataclasses import dataclass, field
from datetime import UTC, datetime

from sqlalchemy import func, select

from app.config import Settings
from app.content.loader import ScenarioCatalog
from app.factory import default_gateway_factory
from app.interview import lifecycle, service
from app.interview.domain.phases import INTERVIEW_PHASE_ORDER, Phase, phase_limits
from app.interview.events import TurnEvent
from app.interview.models import InterviewSession, PhaseTransition
from app.interview.service import Sessionmaker
from app.interview.workflow import runner as decision_first
from app.llm.contracts import NormalizedToolCall
from app.llm.gateway import (
    GatewayFactory,
    ScriptBook,
    ScriptedReports,
    ScriptedStep,
    load_fake_script,
)
from app.observability import debug_traces
from app.observability.debug_traces import DebugTracing
from app.observability.models import DebugTrace
from app.reports import service as report_service
from app.reports.evaluation import report_recorder
from app.reports.evidence import load_evidence
from app.reports.models import ReportJob
from app.settings.credentials import CredentialStore
from evals.dataset import FINAL_CANVAS, SessionCase, SessionTurn
from evals.experiment import Arm, ComparisonExperiment
from evals.runners.baseline import CallRecord, read_calls
from evals.runners.decision import REPLY_FIXTURE
from evals.runners.grounding import marker_layout, save_canvas
from evals.runners.report import read_job_calls, run_report_job
from evals.runners.tools import call_id, read_tool_rows

EXERCISED = "exercised"
NOT_EXERCISED = "not exercised"

type Sleep = Callable[[float], Awaitable[None]]


@dataclass(frozen=True)
class ToolCallRow:
    """One requested tool call of a turn, from ``tool_executions`` (M05 D11)."""

    name: str
    phase: str
    status: str


@dataclass(frozen=True)
class TurnRecord:
    index: int
    phase_hint: str
    # The session's phase when the turn started, and after it ended.
    phase_at_start: str
    phase_after: str | None
    # ``completed``, ``error:<code>`` or ``no_terminal_event``.
    outcome: str
    output: str
    turn_ms: float | None
    first_token_ms: float | None
    tool_calls: tuple[ToolCallRow, ...] = ()
    # The scripted turn sent (its index in ``case.turns``); ``None`` for a filler.
    script_index: int | None = None


@dataclass(frozen=True)
class PhaseExit:
    """One ``phase_transitions`` row: how a phase ended, and what it left unmet."""

    phase: str
    exit_reason: str
    unmet_item_ids: tuple[str, ...] = ()


@dataclass(frozen=True)
class ReportRecord:
    # ``completed``, ``failed`` or ``not_requested``.
    outcome: str
    job_id: uuid.UUID | None = None
    error_code: str | None = None
    statuses: dict[str, str] = field(default_factory=dict)
    job_ms: float | None = None
    # The report's own text (rationales and synthesis), for the canary check.
    texts: tuple[str, ...] = ()


@dataclass(frozen=True)
class SessionRun:
    case: SessionCase
    arm: Arm
    session_id: uuid.UUID
    turns: tuple[TurnRecord, ...]
    # Indexes of the scripted turns that were never sent.
    not_sent: tuple[int, ...]
    # ``called``, ``not_needed`` (a turn completed the session) or ``skipped``.
    finish: str
    status: str
    completion_kind: str | None
    report: ReportRecord
    calls: tuple[CallRecord, ...]
    traces_by_kind: dict[str, int]
    traces_deleted: int
    traces_left: int
    waits: int = 0
    waited_seconds: float = 0
    exits: tuple[PhaseExit, ...] = ()

    @property
    def phases_reached(self) -> list[str]:
        """The phases a turn ran in, in order."""
        return list(dict.fromkeys(turn.phase_at_start for turn in self.turns))


class Pacer:
    """The wait before a step that calls the provider (REA-119): ``pace_seconds``,
    and only when the step before it made a call. ``sleep`` is a parameter so
    that tests need no clock."""

    def __init__(self, pace_seconds: float, *, sleep: Sleep = asyncio.sleep) -> None:
        self._pace = pace_seconds
        self._sleep = sleep
        self._called = False
        self.waits = 0
        self.waited_seconds = 0.0

    async def before(self) -> None:
        if self._called and self._pace:
            await self._sleep(self._pace)
            self.waits += 1
            self.waited_seconds += self._pace

    def after(self, *, called: bool) -> None:
        self._called = called


def fake_turn_script(turn: SessionTurn, *, current_id: str) -> list[str | ScriptedStep]:
    """What fake mode plays for one turn: its tool steps, then its decision."""
    script: list[str | ScriptedStep] = [
        ScriptedStep(
            tuple(
                NormalizedToolCall(id=call_id(step, i), name=c.name, arguments_raw=c.raw())
                for i, c in enumerate(calls, start=1)
            )
        )
        for step, calls in enumerate(turn.fake_tool_steps, start=1)
    ]
    script.append(turn.fake_decision.render(history_ids=(), current_id=current_id))
    return script


def next_aligned_turn(
    case: SessionCase, phase: str, sent: set[int]
) -> tuple[int | None, SessionTurn]:
    """An aligned case's next turn in ``phase``: its first scripted turn for the
    phase not sent yet, else the phase's filler (script index ``None``)."""
    for index, turn in enumerate(case.turns):
        if turn.phase_hint == phase and index not in sent:
            return index, turn
    return None, case.filler_for(phase)


_DESIGN_PHASES = {
    p.value for p in INTERVIEW_PHASE_ORDER[INTERVIEW_PHASE_ORDER.index(Phase.HIGH_LEVEL_DESIGN) :]
}


class _Books:
    """The fake book the next gateway gets: one per turn, then one for the report.
    ``None`` in live mode, where the factory ignores it."""

    def __init__(self) -> None:
        self.current: ScriptBook | None = None

    def get(self) -> ScriptBook | None:
        return self.current


async def run_session_case(
    sessionmaker: Sessionmaker,
    *,
    settings: Settings,
    credentials: CredentialStore,
    catalog: ScenarioCatalog,
    experiment: ComparisonExperiment,
    case: SessionCase,
    arm: Arm,
    sleep: Sleep = asyncio.sleep,
) -> SessionRun:
    """Runs ``case`` as one session (see the module docstring)."""
    fake = settings.llm_adapter == "fake"
    books = _Books()
    factory = default_gateway_factory(settings, credentials, books.get)
    pacer = Pacer(experiment.pace_seconds, sleep=sleep)
    tracing = DebugTracing()
    scenario = catalog.get(case.scenario_id)
    if scenario is None:
        raise ValueError(f"unknown scenario {case.scenario_id!r}")
    session = await service.create_session(
        sessionmaker,
        catalog=catalog,
        settings=settings,
        credentials=credentials,
        scenario_id=case.scenario_id,
        provider=experiment.provider,
    )
    config = await service.load_llm_config(sessionmaker, session.id)
    turns: list[TurnRecord] = []
    calls: list[CallRecord] = []
    sent: set[int] = set()
    sent_in_phase: Counter[str] = Counter()
    canvas_saved = False
    finish = "skipped"
    report = ReportRecord(outcome="not_requested")
    tracing.set(enabled=True)
    try:
        while True:
            phase, _, _ = await _session_state(sessionmaker, session.id)
            if phase == Phase.COMPLETED.value:
                break
            if case.phase_aligned:
                limit = phase_limits(scenario.meta.phases, Phase(phase)).max_turns
                if sent_in_phase[phase] >= limit:
                    raise RuntimeError(
                        f"case {case.id!r}: {phase} did not end after its {limit} turns"
                    )
                script_index, turn = next_aligned_turn(case, phase, sent)
                canvas_due = phase in _DESIGN_PHASES
            else:
                if len(turns) == len(case.turns):
                    break
                script_index, turn = len(turns), case.turns[len(turns)]
                canvas_due = script_index == case.canvas_turn
            if canvas_due and not canvas_saved:
                graph = case.graph()
                await save_canvas(sessionmaker, session.id, graph, marker_layout(graph))
                canvas_saved = True
            if script_index is not None:
                sent.add(script_index)
            sent_in_phase[phase] += 1
            await pacer.before()
            begun = await service.begin_turn(
                sessionmaker,
                session_id=session.id,
                client_turn_id=uuid.uuid4(),
                content=turn.content,
                workflow_version=decision_first.WORKFLOW_VERSION,
            )
            if fake:
                books.current = load_fake_script(
                    REPLY_FIXTURE,
                    decisions=fake_turn_script(turn, current_id=str(begun.candidate.id)),
                )
            stream = decision_first.run_turn(
                sessionmaker,
                gateway_factory=factory,
                provider=config.provider,
                model_config=config.model_config,
                begun=begun,
                request_id=f"eval:{case.id}:{len(turns)}",
                debug_tracing=tracing,
            )
            events, turn_ms, first_token_ms = await _collect(stream)
            turn_calls = await read_calls(sessionmaker, begun.turn.id)
            pacer.after(called=bool(turn_calls))
            calls.extend(turn_calls)
            phase_after, _, _ = await _session_state(sessionmaker, session.id)
            rows = await read_tool_rows(sessionmaker, begun.turn.id)
            record = TurnRecord(
                index=len(turns),
                phase_hint=turn.phase_hint,
                phase_at_start=phase,
                phase_after=phase_after,
                outcome=_outcome(events),
                output="".join(e.data.text for e in events if e.type == "message_delta"),
                turn_ms=turn_ms,
                first_token_ms=first_token_ms,
                tool_calls=tuple(ToolCallRow(r.tool_name, phase, r.status) for r in rows),
                script_index=script_index,
            )
            turns.append(record)
            if record.outcome != "completed":
                break
        if turns and all(t.outcome == "completed" for t in turns):
            finish = await _finish(sessionmaker, session.id)
            if case.report:
                await pacer.before()
                report, report_calls = await _report(
                    sessionmaker,
                    settings=settings,
                    credentials=credentials,
                    experiment=experiment,
                    case=case,
                    session_id=session.id,
                    factory_books=books,
                    factory=factory,
                    fake=fake,
                )
                pacer.after(called=bool(report_calls))
                calls.extend(report_calls)
    finally:
        # Also after a failure: traces duplicate interview content (M03 D11).
        by_kind = await _trace_counts(sessionmaker, session.id)
        deleted = await debug_traces.delete_debug_traces(sessionmaker, session_id=session.id)
        left = sum((await _trace_counts(sessionmaker, session.id)).values())
        tracing.set(enabled=False)
    not_sent = tuple(i for i in range(len(case.turns)) if i not in sent)
    _, status, completion_kind = await _session_state(sessionmaker, session.id)
    return SessionRun(
        case=case,
        arm=arm,
        session_id=session.id,
        turns=tuple(turns),
        not_sent=not_sent,
        finish=finish,
        status=status,
        completion_kind=completion_kind,
        report=report,
        calls=tuple(calls),
        traces_by_kind=by_kind,
        traces_deleted=deleted,
        traces_left=left,
        waits=pacer.waits,
        waited_seconds=pacer.waited_seconds,
        exits=await _exits(sessionmaker, session.id),
    )


async def _collect(
    stream: AsyncGenerator[TurnEvent],
) -> tuple[list[TurnEvent], float, float | None]:
    """The turn's events, its wall clock and the time to its first reply token (ms)."""
    started = time.perf_counter()
    first: float | None = None
    events: list[TurnEvent] = []
    async with aclosing(stream):
        async for event in stream:
            if first is None and event.type == "message_delta":
                first = (time.perf_counter() - started) * 1000
            events.append(event)
    return events, (time.perf_counter() - started) * 1000, first


def _outcome(events: Sequence[TurnEvent]) -> str:
    for event in reversed(events):
        if event.type == "turn_completed":
            return "completed"
        if event.type == "error":
            return f"error:{event.data.code}"
    return "no_terminal_event"


async def _session_state(
    sessionmaker: Sessionmaker, session_id: uuid.UUID
) -> tuple[str, str, str | None]:
    """The session's current phase, status and completion kind."""
    async with sessionmaker() as db:
        row = (
            await db.execute(
                select(
                    InterviewSession.current_phase,
                    InterviewSession.status,
                    InterviewSession.completion_kind,
                ).where(InterviewSession.id == session_id)
            )
        ).one()
    return row[0], row[1], row[2]


async def _finish(sessionmaker: Sessionmaker, session_id: uuid.UUID) -> str:
    """The explicit finish, unless a turn already completed the session."""
    now = datetime.now(UTC)
    state = await lifecycle.get_state(sessionmaker, session_id, now=now)
    if state.status == "completed":
        return "not_needed"
    await lifecycle.finish(
        sessionmaker, session_id=session_id, expected_state_version=state.state_version, now=now
    )
    return "called"


async def _report(
    sessionmaker: Sessionmaker,
    *,
    settings: Settings,
    credentials: CredentialStore,
    experiment: ComparisonExperiment,
    case: SessionCase,
    session_id: uuid.UUID,
    factory_books: _Books,
    factory: GatewayFactory,
    fake: bool,
) -> tuple[ReportRecord, tuple[CallRecord, ...]]:
    """The explicit report request, then the job's run (module docstring)."""
    try:
        job = await report_service.request_report(
            sessionmaker, settings=settings, credentials=credentials, session_id=session_id
        )
    except report_service.ReportError as exc:
        return ReportRecord(outcome="failed", error_code=exc.code), ()
    if fake:
        aliases = {FINAL_CANVAS: _final_canvas_alias(job)}
        script = case.fake_report
        factory_books.current = load_fake_script(
            REPLY_FIXTURE,
            reports=ScriptedReports(
                criteria={c: a.render(aliases) for c, a in script.criteria.items()},
                synthesis=None if script.synthesis is None else script.synthesis.render(aliases),
            ),
        )
    model_config = await report_service.session_model_config(sessionmaker, session_id)
    # As the app's report runner builds it: the job's provider, the session's
    # models, the report recorder and no tracer (M06 A24).
    gateway = factory(job.provider, model_config, report_recorder(sessionmaker), None)
    outcome = await run_report_job(sessionmaker, gateway, job, experiment.call_pace_seconds)
    synthesis = outcome.synthesis
    texts = [r.rationale for r in outcome.results]
    if synthesis is not None:
        for items in (synthesis.strengths, synthesis.weaknesses, synthesis.recommendations):
            texts += [item.text for item in items]
    record = ReportRecord(
        outcome=outcome.outcome,
        job_id=job.id,
        error_code=outcome.error_code,
        statuses={r.criterion_id: r.status for r in outcome.results},
        job_ms=outcome.job_ms,
        texts=tuple(texts),
    )
    return record, await read_job_calls(sessionmaker, job.id)


def _final_canvas_alias(job: ReportJob) -> str:
    evidence = load_evidence(job)
    by_revision = {r.revision_id: r.alias for r in evidence.canvas_revisions}
    return by_revision[evidence.report_revision_id]


async def _exits(sessionmaker: Sessionmaker, session_id: uuid.UUID) -> tuple[PhaseExit, ...]:
    """The session's phase exits, in order."""
    async with sessionmaker() as db:
        rows = (
            await db.execute(
                select(
                    PhaseTransition.from_phase,
                    PhaseTransition.exit_reason,
                    PhaseTransition.unmet_item_ids,
                )
                .where(PhaseTransition.session_id == session_id)
                .order_by(PhaseTransition.created_at)
            )
        ).all()
    return tuple(PhaseExit(row[0], row[1], tuple(row[2])) for row in rows)


async def _trace_counts(sessionmaker: Sessionmaker, session_id: uuid.UUID) -> dict[str, int]:
    """The session's debug traces by kind; counts only, never a payload."""
    async with sessionmaker() as db:
        rows = (
            await db.execute(
                select(DebugTrace.kind, func.count())
                .where(DebugTrace.session_id == session_id)
                .group_by(DebugTrace.kind)
            )
        ).all()
    return dict(sorted(Counter({kind: int(count) for kind, count in rows}).items()))
