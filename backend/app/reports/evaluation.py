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
from dataclasses import dataclass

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
from app.llm.contracts import (
    AttemptRecord,
    ChatMessage,
    Correlation,
    PromptRef,
    StructuredAnswer,
)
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
from app.reports.schemas import CriterionEvaluation, CriterionResult, SinglePassOutput

logger = structlog.stdlib.get_logger(__name__)


@dataclass(frozen=True)
class ContextPart:
    """Something a prompt holds, or leaves out, for the call's ``context_meta``."""

    item_id: str
    text: str
    action: ItemAction = "kept"
    priority: Priority = Priority.P0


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
) -> CriterionEvaluation:
    """One criterion's validated result, from one call."""
    messages, ref = criterion_prompt(given, criterion_id)
    got = await call_model(
        gateway,
        "report_criterion_eval",
        messages,
        ref,
        CriterionResult,
        parts=evidence_parts(given),
        policy_version=POLICY_VERSION,
        correlation=correlation,
    )
    check_results(given, [got.answer], [criterion_id], correlation)
    return CriterionEvaluation(result=got.answer, llm_call_id=got.llm_call_id)


async def evaluate_single_pass(
    gateway: LlmGateway, given: ReportInput, *, correlation: Correlation
) -> tuple[CriterionEvaluation, ...]:
    """Every criterion's validated result in rubric order, from one call."""
    messages, ref = single_pass_prompt(given)
    got = await call_model(
        gateway,
        "report_single_pass_eval",
        messages,
        ref,
        SinglePassOutput,
        parts=evidence_parts(given),
        policy_version=POLICY_VERSION,
        correlation=correlation,
    )
    wanted = [c.id for c in given.scenario.rubric.criteria]
    check_results(given, got.answer.results, wanted, correlation)
    return tuple(
        CriterionEvaluation(result=result, llm_call_id=got.llm_call_id)
        for result in sorted(got.answer.results, key=lambda r: wanted.index(r.criterion_id))
    )


def evidence_parts(given: ReportInput) -> list[ContextPart]:
    return [
        ContextPart("transcript", render_transcript(given.transcript)),
        *(ContextPart(c.alias, render_canvas(c)) for c in given.canvases),
        # Left out by the canvas policy (``select_canvases``), not to save space.
        *(
            ContextPart(c.alias, render_canvas(c), "dropped", Priority.P5)
            for c in given.omitted_canvases
        ),
    ]


async def call_model[M: BaseModel](
    gateway: LlmGateway,
    task: ReportTask,
    messages: list[ChatMessage],
    prompt_ref: PromptRef,
    schema: type[M],
    *,
    parts: Sequence[ContextPart],
    policy_version: str,
    correlation: Correlation,
) -> StructuredAnswer[M]:
    """One report call: the budget check, then one structured call. ``parts`` and
    ``policy_version`` only describe the prompt, in the call's ``context_meta``."""
    model = gateway.model_for(task)
    budget = compute_budget(
        task=task,
        provider=gateway.session_provider,
        window=gateway.model_window(model),
        configured_max_input_tokens=gateway.configured_max_input_tokens,
    )
    meta = await _fit(gateway, model, messages, budget, parts, policy_version, correlation)
    request = gateway.build_request(
        task=task,
        messages=messages,
        prompt_ref=prompt_ref,
        correlation=correlation,
        max_output_tokens=TASK_MAX_OUTPUT_TOKENS[task],
        context_meta=meta.model_dump(mode="json"),
    )
    return await gateway.invoke_structured_call(request, schema)


async def _fit(
    gateway: LlmGateway,
    model: str,
    messages: list[ChatMessage],
    budget: Budget,
    parts: Sequence[ContextPart],
    policy_version: str,
    correlation: Correlation,
) -> ContextMeta:
    """The call's context record, or ``context_budget_exceeded``."""
    counter = GatewayTokenCounter(gateway)
    estimate = await counter.count(model=model, messages=messages)
    if estimate.tokens > budget.input_budget:
        logger.warning(
            "context_budget_exceeded",
            **log_ids(correlation),
            task=budget.task,
            policy_version=policy_version,
            input_budget=budget.input_budget,
            estimated_input=estimate.tokens,
        )
        raise LlmError(
            "what the report call needs does not fit the model's input budget",
            code="context_budget_exceeded",
        )

    async def item(part: ContextPart) -> ContextMetaItem:
        message = ChatMessage(role="user", content=part.text)
        count = await counter.count(model=model, messages=[message])
        return ContextMetaItem(
            item_id=part.item_id, priority=part.priority, tokens=count.tokens, action=part.action
        )

    items = [await item(part) for part in parts]
    return ContextMeta(
        policy_version=policy_version,
        W=budget.W,
        R=budget.R,
        m=budget.m,
        input_budget=budget.input_budget,
        estimated_input_tokens=estimate.tokens,
        estimator=estimate.estimator,
        tokenizer_fallback=estimate.tokenizer_fallback,
        items=tuple(items),
    )


def check_results(
    given: ReportInput,
    results: Sequence[CriterionResult],
    wanted: Sequence[str],
    correlation: Correlation,
) -> None:
    """Raises ``criterion_output_invalid`` unless ``results`` hold for this job."""
    reason = _problem(given, results, wanted)
    if reason is not None:
        # The reason is a fixed code: the answer itself may quote the candidate.
        logger.warning("report_output_invalid", **log_ids(correlation), reason=reason)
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


def log_ids(correlation: Correlation) -> dict[str, str]:
    return {
        "session_id": str(correlation.session_id),
        "report_job_id": str(correlation.report_job_id),
    }
