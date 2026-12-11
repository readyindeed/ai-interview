"""The qualitative feedback of a report (M06 D10, D11; REA-58).

One structured call turns the validated criterion results into strengths,
weaknesses and recommendations. It sees the scores as facts and its schema has no
field for one, so it cannot change them.

An item must name criteria of the rubric and cite only evidence the model was
shown, which is what the results cite: it does not see the transcript, so any
other alias would be a guess, even one that exists in the job. Anything else is
``synthesis_output_invalid``: no repair call, and nothing is dropped.
"""

from collections.abc import Sequence

import structlog

from app.llm.contracts import Correlation
from app.llm.gateway import LlmGateway
from app.reports.errors import ReportRunError
from app.reports.evaluation import ContextPart, call_model, log_ids
from app.reports.evidence import EvidenceRefError, ReportInput, check_ref
from app.reports.prompts import render_results, synthesis_prompt
from app.reports.schemas import CriterionResult, StoredScores, SynthesisOutput

logger = structlog.stdlib.get_logger(__name__)

# What the synthesis sends, recorded in ``context_meta``. Bump it when that changes.
POLICY_VERSION = "report_synthesis@1"


async def synthesize(
    gateway: LlmGateway,
    given: ReportInput,
    results: Sequence[CriterionResult],
    scores: StoredScores,
    *,
    correlation: Correlation,
) -> SynthesisOutput:
    """The validated feedback, from one call."""
    messages, ref = synthesis_prompt(given, results, scores)
    got = await call_model(
        gateway,
        "report_synthesis",
        messages,
        ref,
        SynthesisOutput,
        parts=[ContextPart("criterion_results", render_results(given, results))],
        policy_version=POLICY_VERSION,
        correlation=correlation,
    )
    reason = _problem(given, results, got.answer)
    if reason is not None:
        # The reason is a fixed code: the answer itself may quote the candidate.
        logger.warning("report_output_invalid", **log_ids(correlation), reason=reason)
        raise ReportRunError("synthesis_output_invalid")
    return got.answer


def _problem(
    given: ReportInput, results: Sequence[CriterionResult], output: SynthesisOutput
) -> str | None:
    criteria = {c.id for c in given.scenario.rubric.criteria}
    shown = {ref.alias for result in results for ref in result.evidence_refs}
    for item in (*output.strengths, *output.weaknesses, *output.recommendations):
        if not criteria.issuperset(item.criterion_ids):
            return "unknown_criterion"
        for ref in item.evidence_refs:
            if ref.alias not in shown:
                return "unknown_alias"
            try:
                check_ref(given, ref)
            except EvidenceRefError as exc:
                return exc.code
    return None
