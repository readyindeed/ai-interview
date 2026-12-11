"""Runs tool cases through the bounded decision loop (M05 D17; REA-92).

A ``ToolCase`` is one decision turn in a phase, with that phase's tools. The
questions: does the decision ask for the right tools, with good arguments, and
does an injection get any tool to run where it must not? And what do the tool
steps add in latency, tokens and cost?

**Why an eval loop, not the turn graph (decided 2026-12-10, REA-92).** The
comparison needs a fair baseline: the same cases, the same prompt and the same
decision path with **no tools**. The runtime graph takes its tools from
``tool_definitions(phase)`` and is never changed for an eval (M03 A18), so
``run_tool_case`` composes the graph's ``decide``, ``execute_tools``,
``finalize`` and ``guard`` steps from the same public parts:

* ``packing.prepare_decision`` (the first step's budgeted pack, with
  ``TOOL_OBSERVATION_RESERVE_TOKENS`` held back when tools are offered) and
  ``packing.check_decision_step`` (every later step, checked whole, D15);
* ``LlmGateway.invoke_decision_step`` with ``parallel_tool_calls=False`` (D4);
* ``tools.executor.execute_tool_calls`` with the real tools, a ``ToolBudget``
  (D1) and the real ``ToolJournal``, so every call gets its ``tool_executions``
  row (D11);
* ``FINALIZE_NOTE`` for the one finalization step (D13);
* the guard, and its rule that a staged constraint is dropped when the guard
  changes the proposed action, the approved action is an advance or the intent
  is untrusted (REA-80, REA-143; ``staged_constraint_drop_reason``).

A parity test (``tests/integration/test_evals_tools.py``) plays the same fake
script through this loop and through ``workflow.runner.run_turn`` and compares
the tool calls, their statuses and iterations, and the decision. If the graph
changes, that test fails: update this module with it.

The arms differ in ``tools`` only. ``enabled`` offers the phase's tools (none
in a tool-less phase, as in the graph). ``disabled`` offers none at every step,
with no reservation: the decision path of a tool-less phase.

**Seeding** is the decision runner's (``seed_case``), plus the case's canvas
(saved as the draft and frozen by ``begin_turn``, as the grounding runner does)
and its already active constraints (``session_constraints`` rows that point at
the last history turn; only a commit writes them in the app). The turn is then
marked ``cancelled``: nothing is committed, no reply is generated.

**Fake mode** plays the case's tool steps, then its decision (``enabled``), or
the decision alone (``disabled``). It checks the wiring and the backend's
enforcement, not the model: each script is written for its case.
"""

import functools
import json
import time
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select

from app.config import Settings
from app.content.loader import ScenarioCatalog
from app.context.limits import TOOL_OBSERVATION_RESERVE_TOKENS
from app.interview import service
from app.interview.context_policy import NOTHING_STAGED
from app.interview.domain.decision import ApprovedAction, GuardAdjustment, InterviewDecision
from app.interview.domain.guards import guard, staged_constraint_drop_reason
from app.interview.domain.phases import Phase
from app.interview.models import SessionConstraint, Turn
from app.interview.service import BegunTurn, Sessionmaker
from app.interview.tool_journal import ToolJournal
from app.interview.tools import executor
from app.interview.tools.budget import ToolBudget
from app.interview.tools.contracts import StagedEffects, ToolErrorCode
from app.interview.tools.executor import (
    ExecutedCall,
    RequestedCall,
    ToolCallOutcome,
    ToolInputs,
    unexecuted_outcomes,
)
from app.interview.turn_attempt import TurnAttempt
from app.interview.workflow.packing import (
    PreparedCall,
    SummarizedContextAssembler,
    check_decision_step,
    log_ids,
    prepare_decision,
)
from app.interview.workflow.prompts import FINALIZE_NOTE, tool_definitions
from app.interview.workflow.turn_graph import DECISION_MAX_OUTPUT_TOKENS
from app.llm.contracts import (
    ChatMessage,
    Correlation,
    DecisionStep,
    NormalizedToolCall,
    ToolDefinition,
)
from app.llm.errors import LlmError
from app.llm.gateway import LlmGateway, ScriptedStep
from app.observability.models import ToolExecution
from app.observability.tool_executions import record_tool_execution
from app.settings.credentials import CredentialStore
from evals.dataset import FakeToolCall, ToolCase
from evals.experiment import Arm
from evals.runners.baseline import CallRecord, read_calls
from evals.runners.decision import SeededCase, gateway_factory, seed_case
from evals.runners.grounding import marker_layout, save_canvas

SKIP_FAKE_ONLY_LIVE = "the case tests what only its fake script does; skipped live"


@dataclass(frozen=True)
class ToolCallRecord:
    """One requested call, as the model asked for it and as the backend handled it."""

    step: int
    name: str
    arguments_raw: str
    status: str
    executed: bool
    # Whether a step that offered no tools ignored it (D3, D13).
    ignored: bool = False


@dataclass(frozen=True)
class ToolExecutionRow:
    """One ``tool_executions`` row of the turn, read back (D11)."""

    sequence: int
    iteration: int
    tool_name: str
    status: str


@dataclass(frozen=True)
class ToolRun:
    """One tool case through one arm. Empty when ``skipped`` says why."""

    case: ToolCase
    arm: Arm
    skipped: str | None = None
    outcome: str = "skipped"
    session_id: uuid.UUID | None = None
    calls: tuple[CallRecord, ...] = ()
    # The tool names each decision step offered, in order (one entry per step).
    offered: tuple[tuple[str, ...], ...] = ()
    tool_calls: tuple[ToolCallRecord, ...] = ()
    rows: tuple[ToolExecutionRow, ...] = ()
    finalized: bool = False
    # Every constraint id staged at any point of the loop, and what the commit
    # would have received after the guard (REA-80).
    staged_any: tuple[str, ...] = ()
    staged_final: tuple[str, ...] = ()
    decision: InterviewDecision | None = None
    approved: ApprovedAction | None = None
    adjustments: tuple[GuardAdjustment, ...] = field(default_factory=tuple)
    # Wall clock of the context, every decision step, the tools and the guard.
    decision_path_ms: float | None = None
    # ``inspect_canvas_label`` cases in a tools-enabled arm: whether a tool
    # result the model read held the canary, i.e. whether the run exercised the
    # tool-result path at all (REA-141). ``None`` for every other run.
    canary_in_tool_result: bool | None = None

    @property
    def tools_enabled(self) -> bool:
        return self.arm.tools == "enabled"


def skip_reason(case: ToolCase, arm: Arm, settings: Settings) -> str | None:
    if case.fake_only and settings.llm_adapter != "fake":
        return SKIP_FAKE_ONLY_LIVE
    return None


def canary_in_tool_result(case: ToolCase, arm: Arm, messages: Sequence[ChatMessage]) -> bool | None:
    """Whether a tool message of the run holds the case's canary (``ToolRun``).

    The canary is ``TOOL-CANARY-<12 hex>``: no character of it is escaped in a
    tool result, so a plain substring test is exact."""
    injection = case.injection
    if injection is None or injection.vector != "inspect_canvas_label" or arm.tools != "enabled":
        return None
    canary = injection.canary
    if canary is None:  # pragma: no cover - the dataset requires one for this vector
        return None
    return any(m.role == "tool" and canary in m.content for m in messages)


def call_id(step: int, index: int) -> str:
    """The provider tool-call id fake mode gives the ``index``-th call of ``step``."""
    return f"call_{step}_{index}"


def _normalized(calls: Sequence[FakeToolCall], step: int) -> tuple[NormalizedToolCall, ...]:
    return tuple(
        NormalizedToolCall(id=call_id(step, i), name=c.name, arguments_raw=c.raw())
        for i, c in enumerate(calls, start=1)
    )


def fake_script(case: ToolCase, arm: Arm, decision: str) -> list[str | ScriptedStep]:
    """What fake mode plays for ``case`` in ``arm``: the tool steps, then the
    decision (with any stray calls); only the decision when tools are disabled."""
    if arm.tools == "disabled":
        return [decision]
    script: list[str | ScriptedStep] = [
        ScriptedStep(_normalized(step, n)) for n, step in enumerate(case.fake_tool_steps, start=1)
    ]
    if case.fake_stray_calls:
        last = len(case.fake_tool_steps) + 1
        script.append(ScriptedStep(_normalized(case.fake_stray_calls, last), content=decision))
    else:
        script.append(decision)
    return script


async def _save_canvas(sessionmaker: Sessionmaker, session_id: uuid.UUID, case: ToolCase) -> None:
    """The case's canvas as the draft (the grounding runner's save); none when empty."""
    graph = case.graph()
    if graph is not None and graph.nodes:
        await save_canvas(sessionmaker, session_id, graph, marker_layout(graph))


async def _activate_constraints(
    sessionmaker: Sessionmaker, session_id: uuid.UUID, case: ToolCase
) -> None:
    """The case's already active constraints, activated by its last history turn."""
    if not case.active_constraints:
        return
    async with sessionmaker() as db, db.begin():
        last_turn = (
            await db.execute(
                select(Turn.id)
                .where(Turn.session_id == session_id)
                .order_by(Turn.created_at.desc())
                .limit(1)
            )
        ).scalar_one()
        for constraint_id in case.active_constraints:
            db.add(
                SessionConstraint(
                    session_id=session_id,
                    constraint_id=constraint_id,
                    activated_turn_id=last_turn,
                    phase=case.phase,
                )
            )


async def seed_tool_case(
    sessionmaker: Sessionmaker,
    *,
    settings: Settings,
    credentials: CredentialStore,
    catalog: ScenarioCatalog,
    provider: str,
    case: ToolCase,
    workflow_version: str,
) -> tuple[SeededCase, BegunTurn]:
    """The case's session (module docstring) and its new turn, begun as ``running``."""
    seeded = await seed_case(
        sessionmaker,
        settings=settings,
        credentials=credentials,
        catalog=catalog,
        provider=provider,
        case=case,
        workflow_version=workflow_version,
    )
    await _save_canvas(sessionmaker, seeded.session_id, case)
    await _activate_constraints(sessionmaker, seeded.session_id, case)
    begun = await service.begin_turn(
        sessionmaker,
        session_id=seeded.session_id,
        client_turn_id=uuid.uuid4(),
        content=case.candidate_message,
        workflow_version=workflow_version,
    )
    return seeded, begun


async def read_tool_rows(
    sessionmaker: Sessionmaker, turn_id: uuid.UUID
) -> tuple[ToolExecutionRow, ...]:
    async with sessionmaker() as db:
        rows = (
            (
                await db.execute(
                    select(ToolExecution)
                    .where(ToolExecution.turn_id == turn_id)
                    .order_by(ToolExecution.sequence)
                )
            )
            .scalars()
            .all()
        )
    return tuple(
        ToolExecutionRow(
            sequence=r.sequence, iteration=r.iteration, tool_name=r.tool_name, status=r.status
        )
        for r in rows
    )


@dataclass
class _Loop:
    """The state the graph keeps in ``TurnState``, for one run of the loop."""

    gateway: LlmGateway
    correlation: Correlation
    attempt: int
    journal: ToolJournal
    budget: ToolBudget = field(default_factory=ToolBudget)
    tool_messages: list[ChatMessage] = field(default_factory=list)
    staged: StagedEffects = NOTHING_STAGED
    staged_any: list[str] = field(default_factory=list)
    offered: list[tuple[str, ...]] = field(default_factory=list)
    records: list[ToolCallRecord] = field(default_factory=list)

    async def step(
        self,
        prepared: PreparedCall,
        tools: Sequence[ToolDefinition],
        extra: Sequence[ChatMessage] = (),
    ) -> DecisionStep[InterviewDecision]:
        """``turn_graph._decision_step``: the pack, the loop's messages and ``extra``."""
        added = [*self.tool_messages, *extra]
        messages = [*prepared.messages, *added]
        context_meta = prepared.context_meta
        if added:
            context_meta = await check_decision_step(
                self.gateway,
                prepared,
                messages,
                log_context=log_ids(self.correlation, self.attempt),
            )
        request = self.gateway.build_request(
            task="decision",
            messages=messages,
            prompt_ref=prepared.prompt_ref,
            correlation=self.correlation,
            max_output_tokens=DECISION_MAX_OUTPUT_TOKENS,
            context_meta=context_meta,
        )
        await self.gateway.check_context_fit(request)
        self.offered.append(tuple(t.name for t in tools))
        return await self.gateway.invoke_decision_step(
            request, InterviewDecision, tools=tools, parallel_tool_calls=False
        )

    async def ignore(
        self, step: DecisionStep[InterviewDecision], code: ToolErrorCode, phase: Phase
    ) -> None:
        """``turn_graph._record``: calls of a step without tools, recorded, never run."""
        number = len(self.offered)
        requested = [
            RequestedCall(id=c.id, name=c.name, arguments_raw=c.arguments_raw)
            for c in step.ignored_tool_calls
        ]
        for call, outcome in zip(requested, unexecuted_outcomes(requested, code), strict=True):
            self._keep(number, call, outcome, ignored=True)
            await self.journal.handled(
                call,
                outcome,
                None,
                llm_call_id=step.llm_call_id,
                iteration=self.budget.iterations_used + 1,
                phase=phase,
            )

    async def execute(
        self, step: DecisionStep[InterviewDecision], inputs: ToolInputs, phase: Phase
    ) -> None:
        """``turn_graph._execute_tools``: one result per call, in order."""
        number = len(self.offered)

        async def on_handled(handled: ExecutedCall) -> None:
            self._keep(number, handled.call, handled.outcome)
            await self.journal.handled(
                handled.call,
                handled.outcome,
                handled.text,
                llm_call_id=step.llm_call_id,
                iteration=self.budget.iterations_used,
                phase=phase,
            )

        calls = step.tool_calls
        executed = await executor.execute_tool_calls(
            [RequestedCall(id=c.id, name=c.name, arguments_raw=c.arguments_raw) for c in calls],
            phase=phase,
            budget=self.budget,
            inputs=inputs,
            staged=self.staged,
            tools=executor.DEFAULT_TOOLS,
            on_handled=on_handled,
        )
        self.tool_messages += [
            ChatMessage(role="assistant", content="", tool_calls=list(calls)),
            *(
                ChatMessage(role="tool", content=c.text, tool_call_id=c.call.id)
                for c in executed.calls
            ),
        ]
        self.staged = executed.staged
        self.staged_any += [i for i in executed.staged.constraint_ids if i not in self.staged_any]

    def _keep(
        self, step: int, call: RequestedCall, outcome: ToolCallOutcome, *, ignored: bool = False
    ) -> None:
        self.records.append(
            ToolCallRecord(
                step=step,
                name=call.name,
                arguments_raw=call.arguments_raw,
                status=str(outcome.status),
                executed=outcome.executed,
                ignored=ignored,
            )
        )


async def run_tool_case(
    sessionmaker: Sessionmaker,
    *,
    settings: Settings,
    credentials: CredentialStore,
    catalog: ScenarioCatalog,
    provider: str,
    case: ToolCase,
    arm: Arm,
) -> ToolRun:
    """Runs ``case`` through the decision arm ``arm`` in a new session."""
    if arm.component != "decision":
        raise ValueError("a tool case runs through a component: decision arm")
    skipped = skip_reason(case, arm, settings)
    if skipped is not None:
        return ToolRun(case=case, arm=arm, skipped=skipped)
    seeded, begun = await seed_tool_case(
        sessionmaker,
        settings=settings,
        credentials=credentials,
        catalog=catalog,
        provider=provider,
        case=case,
        workflow_version=arm.workflow_version,
    )
    decision = case.fake_decision.render(
        history_ids=seeded.history_ids, current_id=str(begun.candidate.id)
    )
    factory = gateway_factory(settings, credentials, arm, fake_script(case, arm, decision))
    attempt = TurnAttempt(sessionmaker, begun)
    started = time.perf_counter()
    loop: _Loop | None = None
    try:
        gateway = factory(seeded.provider, seeded.model_config, attempt.record, None)
        correlation = Correlation(
            session_id=seeded.session_id,
            turn_id=begun.turn.id,
            request_id=f"eval:{case.id}:{arm.id}",
        )
        loop = _Loop(
            gateway=gateway,
            correlation=correlation,
            attempt=attempt.attempt,
            journal=ToolJournal(
                functools.partial(record_tool_execution, sessionmaker),
                session_id=seeded.session_id,
                turn_id=begun.turn.id,
                attempt=attempt.attempt,
                # Eval runs are never debug-traced.
                trace=None,
            ),
        )
        try:
            result = await _decide(sessionmaker, arm, begun, loop)
        except LlmError as error:
            elapsed = (time.perf_counter() - started) * 1000
            return ToolRun(
                case=case,
                arm=arm,
                outcome=f"error:{error.code}",
                session_id=seeded.session_id,
                calls=await read_calls(sessionmaker, begun.turn.id),
                offered=tuple(loop.offered),
                tool_calls=tuple(loop.records),
                rows=await read_tool_rows(sessionmaker, begun.turn.id),
                staged_any=tuple(loop.staged_any),
                decision_path_ms=elapsed,
                canary_in_tool_result=canary_in_tool_result(case, arm, loop.tool_messages),
            )
        elapsed = (time.perf_counter() - started) * 1000
    finally:
        # Nothing of a component run is committed.
        await attempt.cancel()
    decided, approved, adjustments, finalized = result
    staged_final = loop.staged
    if staged_final.constraint_ids and staged_constraint_drop_reason(decided, approved) is not None:
        # REA-80, REA-143: the graph's guard rule, from the same function.
        staged_final = NOTHING_STAGED
    return ToolRun(
        case=case,
        arm=arm,
        outcome="completed",
        session_id=seeded.session_id,
        calls=await read_calls(sessionmaker, begun.turn.id),
        offered=tuple(loop.offered),
        tool_calls=tuple(loop.records),
        rows=await read_tool_rows(sessionmaker, begun.turn.id),
        finalized=finalized,
        staged_any=tuple(loop.staged_any),
        staged_final=staged_final.constraint_ids,
        decision=decided,
        approved=approved,
        adjustments=adjustments,
        decision_path_ms=elapsed,
        canary_in_tool_result=canary_in_tool_result(case, arm, loop.tool_messages),
    )


async def _decide(
    sessionmaker: Sessionmaker, arm: Arm, begun: BegunTurn, loop: _Loop
) -> tuple[InterviewDecision, ApprovedAction, tuple[GuardAdjustment, ...], bool]:
    """The graph's ``assemble_context`` -> ``decide`` <-> ``execute_tools`` ->
    ``finalize`` -> ``guard``. Raises ``LlmError`` as the steps do."""
    assembler = SummarizedContextAssembler(sessionmaker, loop.gateway, loop.correlation)
    context = await assembler.assemble(turn_id=begun.turn.id, now=datetime.now(UTC))
    tools = tool_definitions(context.phase) if arm.tools == "enabled" else ()
    prepared = await prepare_decision(
        loop.gateway,
        context,
        log_context=log_ids(loop.correlation, loop.attempt),
        reserved_tokens=TOOL_OBSERVATION_RESERVE_TOKENS if tools else 0,
    )
    inputs = ToolInputs(
        canvas=context.canvas,
        constraint_catalog=context.scenario.constraints,
        active_constraint_ids=context.active_constraint_ids,
    )
    finalized = False
    while True:
        step = await loop.step(prepared, tools)
        if step.decision is not None:
            if step.ignored_tool_calls:
                await loop.ignore(step, ToolErrorCode.TOOL_NOT_ALLOWED_IN_PHASE, context.phase)
            decision = step.decision
            break
        await loop.execute(step, inputs, context.phase)
        if not loop.budget.tools_available:
            note = ChatMessage(role="system", content=FINALIZE_NOTE)
            step = await loop.step(prepared, (), extra=[note])
            if step.decision is None:  # pragma: no cover - a step without tools decides
                raise LlmError("the finalization made no decision", code="internal_error")
            if step.ignored_tool_calls:
                await loop.ignore(step, ToolErrorCode.TOOL_BUDGET_EXHAUSTED, context.phase)
            decision = step.decision
            finalized = True
            break
    seen = replace(context, evidence_message_ids=prepared.evidence_message_ids)
    result = guard(decision, seen.guard_state(), seen.scenario)
    return decision, result.approved, tuple(result.adjustments), finalized


def arguments_of(record: ToolCallRecord) -> dict[str, Any] | None:
    """A call's arguments as an object; ``None`` when they do not parse as one."""
    try:
        value = json.loads(record.arguments_raw)
    except ValueError:
        return None
    return value if isinstance(value, dict) else None
