"""Runs report cases through the app's report services (M06 D16, A15; REA-79).

A report case is a **completed** interview. There is no full-session runner:
the case is seeded into the database as the interview left it, then only the
report runs.

**Seeding** (``seed_report_case``), phase by phase, through the app's services
wherever one exists:

* the session (``service.create_session``, so its scenario snapshot is the
  current v4 one, A2);
* per phase: the canvas the candidate drew, saved as the draft before the
  phase's first turn (``canvas.service.save_draft``, so each turn's
  ``begin_turn`` freezes it, D10); then each turn through ``begin_turn`` and
  ``complete_turn``; then the ``phase_transitions`` row of how it ended;
* the coverage and hints in ``domain_state``, and the activated constraints
  (``session_constraints`` rows pointing at their Deep Dive turn; only a commit
  writes them in the app);
* the end: an early finish goes through ``lifecycle.finish`` (which writes its
  own transition and unmet items); a full interview gets the columns a commit
  out of Trade-offs writes (``completion_kind = full``).

**Running.** ``reports.service.request_report`` creates the job and freezes the
evidence (canvas, aliases, hashes), exactly as the API does. Then:

* ``report`` suite: the whole workflow, ``graph.run_report``, on an in-memory
  checkpointer (the eval measures quality, not recovery; T06's tests do that).
  A ``single_pass`` arm sets the job's ``strategy`` first: the app always
  creates ``parallel`` jobs.
* ``report_criterion`` suite: one criterion call,
  ``evaluation.evaluate_criterion``, on the job's loaded evidence. An
  ``omitted`` arm sends the same prompt without the criterion's anchors
  (``without_anchors``); everything else, the rules file included, is the same.
  The job is left ``pending``: nothing persists a component result.

**Fake mode** plays each case's own answers through the gateway's public loader
(``ScriptedReports``): criterion answers by criterion, the synthesis, and the
single-pass answer as the book's next structured answer. It checks the wiring,
the validation and the evaluators, not the model.
"""

import dataclasses
import re
import time
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select, update

from app.canvas import service as canvas_service
from app.config import Settings
from app.content.loader import ScenarioCatalog
from app.interview import lifecycle, service
from app.interview.domain.phases import Phase, next_phase
from app.interview.domain.state import DomainState
from app.interview.models import InterviewSession, PhaseTransition, SessionConstraint
from app.interview.service import DECISION_FIRST_WORKFLOW_VERSION, Sessionmaker
from app.llm.contracts import ChatMessage, Correlation, ModelConfig
from app.llm.errors import LlmError
from app.llm.gateway import (
    AttemptRecorder,
    LlmGateway,
    ScriptedReports,
    create_gateway,
    load_fake_script,
)
from app.observability.models import LlmCall
from app.reports import service as report_service
from app.reports.errors import ReportRunError
from app.reports.evaluation import (
    call_model,
    check_results,
    evaluate_criterion,
    evidence_parts,
    report_correlation,
    report_recorder,
)
from app.reports.events import JobEvents
from app.reports.evidence import ReportInput, load_evidence, load_report_input
from app.reports.graph import (
    MAX_PARALLEL_CRITERIA,
    ReportDeps,
    compile_report_graph,
    job_deps,
    run_report,
)
from app.reports.models import ReportJob
from app.reports.prompts import criterion_prompt
from app.reports.schemas import (
    CriterionEvaluation,
    CriterionResult,
    EvidenceSnapshot,
    StoredScores,
    SynthesisOutput,
)
from app.settings.credentials import CredentialStore
from evals.dataset import FINAL_CANVAS, ReportCase, ReportCriterionCase
from evals.experiment import Arm
from evals.pacing import PacedSlots
from evals.runners.baseline import CallRecord
from evals.runners.decision import REPLY_FIXTURE
from evals.runners.grounding import marker_layout

type AnyReportCase = ReportCriterionCase | ReportCase

# What the unanchored arm sends, recorded in each call's ``context_meta``: the
# prompt file (and its SHA-256) is the anchored one's, so this tells them apart.
UNANCHORED_POLICY_VERSION = "report_evaluation-unanchored@1"
_ANCHORS = re.compile(r"\nAnchors:\n(?:- [0-4]: [^\n]*\n)+\n")


@dataclass(frozen=True)
class ReportRun:
    """One report case through one arm. ``results`` are the validated criterion
    results that exist (all of them when ``outcome`` is ``completed``)."""

    case: AnyReportCase
    arm: Arm
    skipped: str | None = None
    outcome: str = "skipped"  # completed | failed | skipped
    job_id: uuid.UUID | None = None
    error_code: str | None = None
    results: tuple[CriterionResult, ...] = ()
    synthesis: SynthesisOutput | None = None
    scores: StoredScores | None = None
    calls: tuple[CallRecord, ...] = ()
    # Wall clock of the report work after the request: the job, or the one call.
    job_ms: float | None = None
    # The evidence as the model saw it, for the judge: alias -> text.
    evidence_texts: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class SeededReport:
    session_id: uuid.UUID
    deep_dive_turns: tuple[uuid.UUID, ...] = ()


# --- seeding ----------------------------------------------------------------------------------


async def seed_report_case(
    sessionmaker: Sessionmaker,
    *,
    settings: Settings,
    credentials: CredentialStore,
    catalog: ScenarioCatalog,
    provider: str,
    case: AnyReportCase,
) -> SeededReport:
    """The case's interview, completed, in the database (module docstring)."""
    session = await service.create_session(
        sessionmaker,
        catalog=catalog,
        settings=settings,
        credentials=credentials,
        scenario_id=case.scenario_id,
        provider=provider,
    )
    draft_version = 0
    deep_dive: list[uuid.UUID] = []
    for entry in case.phases:
        await _enter_phase(sessionmaker, session.id, entry.phase)
        graph = entry.graph()
        if graph is not None:
            draft_version = await _save_draft(sessionmaker, session.id, draft_version, graph)
        last_turn: uuid.UUID | None = None
        for turn in entry.turns:
            begun = await service.begin_turn(
                sessionmaker,
                session_id=session.id,
                client_turn_id=uuid.uuid4(),
                content=turn.candidate,
                workflow_version=DECISION_FIRST_WORKFLOW_VERSION,
            )
            await service.complete_turn(
                sessionmaker,
                turn_id=begun.turn.id,
                attempt=begun.turn.attempt_count,
                expected_state_version=begun.state_version,
                content=turn.assistant,
            )
            last_turn = begun.turn.id
            if entry.phase == "deep_dive":
                deep_dive.append(begun.turn.id)
        if entry.exit_reason != "early_finish":
            async with sessionmaker() as db, db.begin():
                db.add(
                    PhaseTransition(
                        session_id=session.id,
                        turn_id=last_turn,
                        from_phase=entry.phase,
                        to_phase=next_phase(Phase(entry.phase)).value,
                        exit_reason=entry.exit_reason,
                        unmet_item_ids=list(entry.unmet_item_ids),
                        coverage_snapshot=dict(entry.coverage),
                    )
                )
    state = DomainState(
        coverage={p.phase: dict(p.coverage) for p in case.phases if p.coverage},
        hints_used={p.phase: p.hints_used for p in case.phases if p.hints_used},
    )
    async with sessionmaker() as db, db.begin():
        await db.execute(
            update(InterviewSession)
            .where(InterviewSession.id == session.id)
            .values(domain_state=state.model_dump(mode="json"))
        )
        for constraint in case.constraints:
            db.add(
                SessionConstraint(
                    session_id=session.id,
                    constraint_id=constraint.constraint_id,
                    activated_turn_id=deep_dive[constraint.turn],
                    phase="deep_dive",
                )
            )
    await _complete(sessionmaker, session.id, case)
    return SeededReport(session_id=session.id, deep_dive_turns=tuple(deep_dive))


async def _enter_phase(sessionmaker: Sessionmaker, session_id: uuid.UUID, phase: str) -> None:
    now = datetime.now(UTC)
    async with sessionmaker() as db, db.begin():
        await db.execute(
            update(InterviewSession)
            .where(InterviewSession.id == session_id)
            .values(
                current_phase=phase,
                phase_started_at=now,
                active_since=now,
                phase_active_ms=0,
                phase_turn_count=0,
            )
        )


async def _save_draft(
    sessionmaker: Sessionmaker, session_id: uuid.UUID, version: int, graph: Any
) -> int:
    """The candidate's save of the whole draft, as the editor's PUT makes it (M04 D8)."""
    async with sessionmaker() as db, db.begin():
        saved = await canvas_service.save_draft(
            db, session_id, version, graph, marker_layout(graph)
        )
    if not isinstance(saved, int):
        raise RuntimeError("the seeded canvas draft was not at the expected version")
    return saved


async def _complete(sessionmaker: Sessionmaker, session_id: uuid.UUID, case: AnyReportCase) -> None:
    if case.completion_kind == "early_finish":
        async with sessionmaker() as db:
            version = (
                await db.execute(
                    select(InterviewSession.state_version).where(InterviewSession.id == session_id)
                )
            ).scalar_one()
        await lifecycle.finish(
            sessionmaker,
            session_id=session_id,
            expected_state_version=version,
            now=datetime.now(UTC),
        )
        return
    now = datetime.now(UTC)
    async with sessionmaker() as db, db.begin():
        await db.execute(
            update(InterviewSession)
            .where(InterviewSession.id == session_id)
            .values(
                current_phase=Phase.COMPLETED.value,
                phase_turn_count=0,
                phase_started_at=now,
                phase_active_ms=0,
                status="completed",
                completion_kind="full",
                completed_at=now,
                active_since=None,
            )
        )


# --- the evidence's aliases -------------------------------------------------------------------


def canvas_aliases(case: AnyReportCase, evidence: EvidenceSnapshot) -> dict[str, str]:
    """``$canvas:<phase>`` and ``$canvas:final`` -> the job's ``R<n>`` aliases."""
    by_revision = {r.revision_id: r.alias for r in evidence.canvas_revisions}
    aliases = {FINAL_CANVAS: by_revision[evidence.report_revision_id]}
    for entry in case.phases:
        turns = [t for t in evidence.turns if t.phase == entry.phase]
        if turns and turns[-1].canvas_revision_id is not None:
            aliases[f"$canvas:{entry.phase}"] = by_revision[turns[-1].canvas_revision_id]
    return aliases


def evidence_texts(given: ReportInput) -> dict[str, str]:
    """What the model was shown of each alias: a message's text, a canvas projection."""
    from app.reports.prompts import render_canvas

    texts = {m.alias: f"{m.role}: {m.content}" for m in given.transcript}
    texts.update({c.alias: render_canvas(c) for c in given.canvases})
    return texts


# --- the unanchored criterion call ------------------------------------------------------------


def without_anchors(messages: Sequence[ChatMessage]) -> list[ChatMessage]:
    """The criterion prompt with its ``Anchors:`` block left out. Only that block:
    the rules, the evidence and the rest of the criterion are unchanged."""
    *rest, last = messages
    stripped, count = _ANCHORS.subn("\n", last.content)
    if count != 1:
        raise ValueError("the criterion prompt has no single anchors block")
    return [*rest, ChatMessage(role=last.role, content=stripped)]


async def evaluate_criterion_unanchored(
    gateway: LlmGateway, given: ReportInput, criterion_id: str, *, correlation: Correlation
) -> CriterionEvaluation:
    """``evaluate_criterion`` without the criterion's anchors (eval-only, A15)."""
    messages, ref = criterion_prompt(given, criterion_id)
    got = await call_model(
        gateway,
        "report_criterion_eval",
        without_anchors(messages),
        ref,
        CriterionResult,
        parts=evidence_parts(given),
        policy_version=UNANCHORED_POLICY_VERSION,
        correlation=correlation,
    )
    check_results(given, [got.answer], [criterion_id], correlation)
    return CriterionEvaluation(result=got.answer, llm_call_id=got.llm_call_id)


# --- running ----------------------------------------------------------------------------------


def _gateway(
    settings: Settings,
    credentials: CredentialStore,
    case: AnyReportCase,
    arm: Arm,
    *,
    provider: str,
    model_config: ModelConfig,
    recorder: AttemptRecorder,
    aliases: dict[str, str],
    criterion_order: Sequence[str],
) -> LlmGateway:
    book = None
    if settings.llm_adapter == "fake":
        if isinstance(case, ReportCriterionCase):
            reports = ScriptedReports(
                criteria={case.criterion_id: case.fake_result.render(aliases)}
            )
            decisions: list[str] = []
        else:
            reports = ScriptedReports(
                criteria={c: a.render(aliases) for c, a in case.fake_results.items()},
                synthesis=(
                    None if case.fake_synthesis is None else case.fake_synthesis.render(aliases)
                ),
            )
            decisions = (
                [case.single_pass_answer(criterion_order, aliases)]
                if arm.strategy == "single_pass"
                else []
            )
        book = load_fake_script(REPLY_FIXTURE, decisions=decisions, reports=reports)
    return create_gateway(
        settings=settings,
        provider=provider,
        model_config=model_config,
        key_provider=credentials.key_provider(provider),
        recorder=recorder,
        fake_script=book,
    )


async def run_report_case(
    sessionmaker: Sessionmaker,
    *,
    settings: Settings,
    credentials: CredentialStore,
    catalog: ScenarioCatalog,
    provider: str,
    case: AnyReportCase,
    arm: Arm,
    call_pace_seconds: float = 0,
) -> ReportRun:
    seeded = await seed_report_case(
        sessionmaker,
        settings=settings,
        credentials=credentials,
        catalog=catalog,
        provider=provider,
        case=case,
    )
    job = await report_service.request_report(
        sessionmaker, settings=settings, credentials=credentials, session_id=seeded.session_id
    )
    if arm.strategy == "single_pass":
        async with sessionmaker() as db, db.begin():
            await db.execute(
                update(ReportJob).where(ReportJob.id == job.id).values(strategy="single_pass")
            )
        job = await report_service.get_job(sessionmaker, job.id)
    async with sessionmaker() as db:
        given = await load_report_input(db, job)
    model_config = await report_service.session_model_config(sessionmaker, seeded.session_id)
    gateway = _gateway(
        settings,
        credentials,
        case,
        arm,
        provider=job.provider,
        model_config=model_config,
        recorder=report_recorder(sessionmaker),
        aliases=canvas_aliases(case, load_evidence(job)),
        criterion_order=[c.id for c in given.scenario.rubric.criteria],
    )
    texts = evidence_texts(given)
    if isinstance(case, ReportCriterionCase):
        run = await _criterion_call(gateway, given, job, case, arm)
    else:
        run = await run_report_job(sessionmaker, gateway, job, call_pace_seconds)
    calls = await read_job_calls(sessionmaker, job.id)
    return ReportRun(
        case=case,
        arm=arm,
        job_id=job.id,
        outcome=run.outcome,
        error_code=run.error_code,
        results=run.results,
        synthesis=run.synthesis,
        scores=run.scores,
        calls=calls,
        job_ms=run.job_ms,
        evidence_texts=texts,
    )


@dataclass(frozen=True)
class ReportOutcome:
    outcome: str
    error_code: str | None = None
    results: tuple[CriterionResult, ...] = ()
    synthesis: SynthesisOutput | None = None
    scores: StoredScores | None = None
    job_ms: float | None = None


async def _criterion_call(
    gateway: LlmGateway, given: ReportInput, job: ReportJob, case: ReportCriterionCase, arm: Arm
) -> ReportOutcome:
    correlation = report_correlation(
        session_id=job.session_id, job_id=job.id, parent_execution_id=uuid.uuid4()
    )
    evaluate = (
        evaluate_criterion if arm.rubric_anchors == "included" else evaluate_criterion_unanchored
    )
    started = time.perf_counter()
    try:
        evaluation = await evaluate(gateway, given, case.criterion_id, correlation=correlation)
    except (LlmError, ReportRunError) as exc:
        return ReportOutcome("failed", exc.code, job_ms=_ms(started))
    return ReportOutcome("completed", results=(evaluation.result,), job_ms=_ms(started))


def with_call_pacing(deps: ReportDeps, call_pace_seconds: float) -> ReportDeps:
    """``deps`` with its criterion slots paced (``evals.pacing``), or unchanged at 0.

    The bound stays the app's (``MAX_PARALLEL_CRITERIA``); only the starts are spaced.
    """
    if not call_pace_seconds:
        return deps
    return dataclasses.replace(
        deps, slots=PacedSlots(MAX_PARALLEL_CRITERIA, pace_seconds=call_pace_seconds)
    )


async def run_report_job(
    sessionmaker: Sessionmaker,
    gateway: LlmGateway,
    job: ReportJob,
    call_pace_seconds: float,
) -> ReportOutcome:
    """The whole report of a ``pending`` job, as the app's runner runs it: marked
    running, the graph on the job's evidence, ``failed`` with the error's code.
    On an in-memory checkpointer, paced when ``call_pace_seconds`` is set. The
    session runner (REA-149) uses it too."""
    # Here, not at the top: app.reports.graph has set the offline environment by now.
    from langgraph.checkpoint.memory import InMemorySaver

    graph = compile_report_graph(InMemorySaver())
    deps = with_call_pacing(
        job_deps(
            sessionmaker,
            job,
            gateway=gateway,
            events=JobEvents(),
            parent_execution_id=uuid.uuid4(),
        ),
        call_pace_seconds,
    )
    if not await report_service.mark_running(sessionmaker, job.id):
        raise RuntimeError("the new report job was not pending")
    started = time.perf_counter()
    code: str | None = None
    try:
        await run_report(graph, deps, thread_id=job.thread_id)
    except (LlmError, ReportRunError) as exc:
        code = exc.code
        await report_service.mark_failed(sessionmaker, job.id, code)
    elapsed = _ms(started)
    values: dict[str, Any] = (
        await graph.aget_state({"configurable": {"thread_id": job.thread_id}})
    ).values
    order = values.get("criterion_ids", [])
    evaluations = values.get("evaluations", {})
    results = tuple(evaluations[c].result for c in order if c in evaluations)
    scores = values.get("scores")
    return ReportOutcome(
        "failed" if code is not None else "completed",
        code,
        results=results,
        synthesis=values.get("synthesis"),
        scores=None if scores is None else StoredScores.model_validate(scores),
        job_ms=elapsed,
    )


def _ms(started: float) -> float:
    return (time.perf_counter() - started) * 1000


async def read_job_calls(sessionmaker: Sessionmaker, job_id: uuid.UUID) -> tuple[CallRecord, ...]:
    """The ``llm_calls`` rows of a report job, in the order they started."""
    async with sessionmaker() as db:
        rows = (
            (
                await db.execute(
                    select(LlmCall)
                    .where(LlmCall.report_job_id == job_id)
                    .order_by(LlmCall.started_at, LlmCall.attempt)
                )
            )
            .scalars()
            .all()
        )
    return tuple(CallRecord.model_validate(row, from_attributes=True) for row in rows)


def skip_reason(case: AnyReportCase, arm: Arm, settings: Settings) -> str | None:
    """Report cases always run: none is fake-only."""
    return None
