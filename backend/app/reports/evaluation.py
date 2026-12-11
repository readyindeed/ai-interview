"""Evaluating rubric criteria with the model (M06 D10-D12, A7, A8; REA-47).

``evaluate_criterion`` judges one criterion with one structured call.
``evaluate_single_pass`` judges all of them in one call: the experimental
baseline. Neither touches the database, so no connection is held while the model
answers: the caller loads a ``ReportInput`` first (``evidence.load_report_input``).

1. **Budget.** The prompt is counted locally. One that does not fit fails with
   ``context_budget_exceeded`` before any call; evidence is never cut to fit.
2. **Call.** ``invoke_structured`` on the session's Quality model, without tools.
   The gateway checks the schema; its errors keep their own codes (A8).
3. **Validation.** A result must be for a criterion that was asked about and cite
   evidence that was sent. Otherwise ``criterion_output_invalid``: no repair call,
   no fallback, and no bad reference is dropped.
"""

import uuid
from collections.abc import Sequence

import structlog
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.context.budget import (
    Budget,
    ContextMeta,
    ContextMetaItem,
    GatewayTokenCounter,
    ItemAction,
    compute_budget,
)
from app.context.limits import TASK_MAX_OUTPUT_TOKENS
from app.context.models import Priority
from app.llm.contracts import AttemptRecord, ChatMessage, Correlation, PromptRef
from app.llm.errors import LlmError
from app.llm.gateway import AttemptRecorder, LlmGateway
from app.observability.llm_calls import record_llm_call
from app.reports.errors import ReportRunError
from app.reports.evidence import EvidenceRefError, ReportInput, check_ref
from app.reports.prompts import (
    ReportTask,
    criterion_prompt,
    render_canvas,
    render_transcript,
    single_pass_prompt,
)
from app.reports.schemas import CriterionResult, SinglePassOutput

logger = structlog.stdlib.get_logger(__name__)

# What the evaluation sends, recorded in ``context_meta``. Bump it when that changes.
POLICY_VERSION = "report_evaluation@1"


def report_correlation(
    *, session_id: uuid.UUID, job_id: uuid.UUID, parent_execution_id: uuid.UUID
) -> Correlation:
    """The ids of a report call (A11). ``parent_execution_id`` is new for each job attempt."""
    return Correlation(
        session_id=session_id, report_job_id=job_id, parent_execution_id=parent_execution_id
    )


def report_recorder(sessionmaker: async_sessionmaker[AsyncSession]) -> AttemptRecorder:
    """The recorder of a report job's gateway: one ``llm_calls`` row per attempt."""

    async def record(attempt: AttemptRecord) -> None:
        await record_llm_call(sessionmaker, attempt)

    return record


async def evaluate_criterion(
    gateway: LlmGateway, given: ReportInput, criterion_id: str, *, correlation: Correlation
) -> CriterionResult:
    """One criterion's validated result, from one call."""
    messages, ref = criterion_prompt(given, criterion_id)
    result = await _call(
        gateway,
        "report_criterion_eval",
        given,
        messages,
        ref,
        CriterionResult,
        correlation=correlation,
    )
    _check(given, [result], [criterion_id], correlation)
    return result


async def evaluate_single_pass(
    gateway: LlmGateway, given: ReportInput, *, correlation: Correlation
) -> tuple[CriterionResult, ...]:
    """Every criterion's validated result in rubric order, from one call."""
    messages, ref = single_pass_prompt(given)
    output = await _call(
        gateway,
        "report_single_pass_eval",
        given,
        messages,
        ref,
        SinglePassOutput,
        correlation=correlation,
    )
    wanted = [c.id for c in given.scenario.rubric.criteria]
    _check(given, output.results, wanted, correlation)
    return tuple(sorted(output.results, key=lambda r: wanted.index(r.criterion_id)))


async def _call[M: BaseModel](
    gateway: LlmGateway,
    task: ReportTask,
    given: ReportInput,
    messages: list[ChatMessage],
    prompt_ref: PromptRef,
    schema: type[M],
    *,
    correlation: Correlation,
) -> M:
    model = gateway.model_for(task)
    budget = compute_budget(
        task=task,
        provider=gateway.session_provider,
        window=gateway.model_window(model),
        configured_max_input_tokens=gateway.configured_max_input_tokens,
    )
    meta = await _fit(gateway, model, given, messages, budget, correlation)
    request = gateway.build_request(
        task=task,
        messages=messages,
        prompt_ref=prompt_ref,
        correlation=correlation,
        max_output_tokens=TASK_MAX_OUTPUT_TOKENS[task],
        context_meta=meta.model_dump(mode="json"),
    )
    return await gateway.invoke_structured(request, schema)


async def _fit(
    gateway: LlmGateway,
    model: str,
    given: ReportInput,
    messages: list[ChatMessage],
    budget: Budget,
    correlation: Correlation,
) -> ContextMeta:
    """The call's context record, or ``context_budget_exceeded``."""
    counter = GatewayTokenCounter(gateway)
    estimate = await counter.count(model=model, messages=messages)
    if estimate.tokens > budget.input_budget:
        logger.warning(
            "context_budget_exceeded",
            **_log_ids(correlation),
            task=budget.task,
            policy_version=POLICY_VERSION,
            input_budget=budget.input_budget,
            estimated_input=estimate.tokens,
        )
        raise LlmError(
            "the report's evidence does not fit the model's input budget",
            code="context_budget_exceeded",
        )

    async def item(name: str, text: str, action: ItemAction, priority: Priority) -> ContextMetaItem:
        count = await counter.count(model=model, messages=[ChatMessage(role="user", content=text)])
        return ContextMetaItem(item_id=name, priority=priority, tokens=count.tokens, action=action)

    items = [await item("transcript", render_transcript(given.transcript), "kept", Priority.P0)]
    for canvas in given.canvases:
        items.append(await item(canvas.alias, render_canvas(canvas), "kept", Priority.P0))
    for canvas in given.omitted_canvases:
        # Left out by the canvas policy (``select_canvases``), not to save space.
        items.append(await item(canvas.alias, render_canvas(canvas), "dropped", Priority.P5))
    return ContextMeta(
        policy_version=POLICY_VERSION,
        W=budget.W,
        R=budget.R,
        m=budget.m,
        input_budget=budget.input_budget,
        estimated_input_tokens=estimate.tokens,
        estimator=estimate.estimator,
        tokenizer_fallback=estimate.tokenizer_fallback,
        items=tuple(items),
    )


def _check(
    given: ReportInput,
    results: Sequence[CriterionResult],
    wanted: Sequence[str],
    correlation: Correlation,
) -> None:
    """Raises ``criterion_output_invalid`` unless ``results`` hold for this job."""
    reason = _problem(given, results, wanted)
    if reason is not None:
        # The reason is a fixed code: the answer itself may quote the candidate.
        logger.warning("report_output_invalid", **_log_ids(correlation), reason=reason)
        raise ReportRunError("criterion_output_invalid")


def _problem(
    given: ReportInput, results: Sequence[CriterionResult], wanted: Sequence[str]
) -> str | None:
    # Sorted lists, not sets: a criterion judged twice is wrong too.
    if sorted(r.criterion_id for r in results) != sorted(wanted):
        return "wrong_criteria"
    for result in results:
        for ref in result.evidence_refs:
            try:
                check_ref(given, ref)
            except EvidenceRefError as exc:
                return exc.code
    return None


def _log_ids(correlation: Correlation) -> dict[str, str]:
    return {
        "session_id": str(correlation.session_id),
        "report_job_id": str(correlation.report_job_id),
    }
