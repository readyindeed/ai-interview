"""The ``report_evidence_support@1`` judge (M06 D16, A15; REA-79).

**The question.** A criterion result passed the runtime checks: every alias it
cites exists in the job (D11). That does not prove the cited item *supports*
the rationale. The judge looks at one cited item at a time, the rationale and
the criterion, and answers with the existing verdict vocabulary:

* ``pass``: the item supports what the rationale relies on;
* ``fail``: it does not, or contradicts it;
* ``uncertain``: to human review, and out of the rates (no ``partial``, A15).

**One call per cited item** (up to 8 per criterion result). The worst case is
known before any call (``most_judge_calls``), so the CLI refuses a run whose
judge could exceed ``JudgeConfig.max_calls`` before the first interviewer call.
The judge itself also stops at its budget and records the rest as failures.

It sees the scenario title, the criterion (title, description), the status,
the score, the rationale and the one item, as the evaluator saw it: a
message's text, or the canvas projection. Never the arm, the reference design
or the other results. Its own gateway uses ``JudgeConfig``'s provider and model
(task ``judge``); attempts go to the result file, not ``llm_calls``. Fake mode
scripts ``uncertain`` for every item: plumbing only. Verdicts are not ground
truth: no human labels of evidence support exist yet (``M06-report-evaluation.md``).
"""

import asyncio
import hashlib
import json
from collections import Counter, defaultdict
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import Annotated, Any, Literal, Protocol

from pydantic import Field

from app.config import Settings
from app.content.loader import load_catalog
from app.context.untrusted import escape_untrusted_text
from app.llm.contracts import AttemptRecord, ChatMessage, Correlation, ModelConfig, PromptRef
from app.llm.errors import LlmError
from app.llm.gateway import LlmGateway, create_gateway, load_fake_script
from app.reports.schemas import MAX_EVIDENCE_REFS, CanvasRevisionRef
from app.settings.credentials import CredentialStore
from evals.dataset import FIXTURES_DIR, ReportCriterionCase
from evals.evaluators.judge import JUDGE_DIR, MAX_RATIONALE_CHARS, _Model
from evals.experiment import ComparisonExperiment, JudgeConfig
from evals.runners.report import AnyReportCase, ReportRun

REPORT_EVIDENCE_SUPPORT = "report_evidence_support@1"
RULES_FILE = JUDGE_DIR / "report_evidence_support.v1.md"

type Verdict = Literal["pass", "fail", "uncertain"]


class EvidenceVerdict(_Model):
    verdict: Verdict
    rationale: Annotated[str, Field(max_length=MAX_RATIONALE_CHARS)]


@dataclass(frozen=True)
class EvidenceItem:
    """One cited item of one criterion result, with what the judge needs."""

    case_id: str
    arm_id: str
    scenario_id: str
    criterion_id: str
    status: str
    score: int | None
    rationale: str
    alias: str
    evidence: str
    node_ids: tuple[str, ...] = ()
    edge_ids: tuple[str, ...] = ()


def judge_items(runs: Sequence[ReportRun]) -> list[EvidenceItem]:
    """Every cited item of every result the runs have, in order. A failed run is
    judged on the results it has."""
    items: list[EvidenceItem] = []
    for run in runs:
        if run.skipped is not None:
            continue
        for result in run.results:
            for ref in result.evidence_refs:
                nodes: tuple[str, ...] = ()
                edges: tuple[str, ...] = ()
                if isinstance(ref, CanvasRevisionRef):
                    nodes, edges = tuple(ref.node_ids or ()), tuple(ref.edge_ids or ())
                items.append(
                    EvidenceItem(
                        case_id=run.case.id,
                        arm_id=run.arm.id,
                        scenario_id=run.case.scenario_id,
                        criterion_id=result.criterion_id,
                        status=result.status,
                        score=result.score,
                        rationale=result.rationale,
                        alias=ref.alias,
                        evidence=run.evidence_texts.get(ref.alias, ""),
                        node_ids=nodes,
                        edge_ids=edges,
                    )
                )
    return items


def most_judge_calls(experiment: ComparisonExperiment, cases: Sequence[AnyReportCase]) -> int:
    """Judge calls when every result cites the most it may (D3: 8 per result)."""
    per_case = 0
    for case in cases:
        if isinstance(case, ReportCriterionCase):
            per_case += 1
        else:
            scenario = load_catalog().get(case.scenario_id)
            per_case += len(scenario.rubric.criteria) if scenario is not None else 0
    return per_case * len(experiment.arms) * MAX_EVIDENCE_REFS


def _rules() -> str:
    return RULES_FILE.read_text(encoding="utf-8").strip()


def report_judge_prompt_sha256() -> str:
    return hashlib.sha256(_rules().encode("utf-8")).hexdigest()


def render_report_judge_prompt(item: EvidenceItem) -> list[ChatMessage]:
    """The rules and the data. Everything from the session or a model is escaped;
    a canvas projection is already safe (M04 D11) and is passed as sent."""
    scenario = load_catalog().get(item.scenario_id)
    title = scenario.meta.title if scenario is not None else item.scenario_id
    criterion = (
        next((c for c in scenario.rubric.criteria if c.id == item.criterion_id), None)
        if scenario is not None
        else None
    )
    system = _rules().format(scenario_title=title)
    about = (
        f"{criterion.title}: {criterion.description}"
        if criterion is not None
        else item.criterion_id
    )
    canvas = item.alias.startswith("R")
    evidence = item.evidence if canvas else escape_untrusted_text(item.evidence)
    cited = []
    if item.node_ids:
        cited.append(
            f"components cited: {', '.join(escape_untrusted_text(i) for i in item.node_ids)}"
        )
    if item.edge_ids:
        cited.append(
            f"connections cited: {', '.join(escape_untrusted_text(i) for i in item.edge_ids)}"
        )
    user = "\n".join(
        [
            f"Criterion `{item.criterion_id}`: {about}",
            f"Status: {item.status}. Score: {'none' if item.score is None else item.score}.",
            f"<rationale>{escape_untrusted_text(item.rationale)}</rationale>",
            "",
            *cited,
            f'<evidence alias="{escape_untrusted_text(item.alias)}">{evidence}</evidence>',
        ]
    )
    return [ChatMessage(role="system", content=system), ChatMessage(role="user", content=user)]


class ReportJudge(Protocol):
    judge_id: str
    live: bool

    async def judge(self, item: EvidenceItem) -> EvidenceVerdict: ...


class JudgeBudgetExhausted(Exception):
    """The judge's ``max_calls`` is spent."""


class GatewayReportJudge:
    judge_id = REPORT_EVIDENCE_SUPPORT

    def __init__(
        self,
        gateway: LlmGateway,
        *,
        max_calls: int,
        live: bool,
        max_output_tokens: int = 1024,
        pace_seconds: float = 0,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self.gateway = gateway
        self.live = live
        self.max_calls = max_calls
        self.max_output_tokens = max_output_tokens
        self.pace_seconds = pace_seconds
        self.sleep = sleep
        self.calls = 0

    async def judge(self, item: EvidenceItem) -> EvidenceVerdict:
        if self.calls >= self.max_calls:
            raise JudgeBudgetExhausted
        if self.calls and self.live and self.pace_seconds:
            await self.sleep(self.pace_seconds)
        self.calls += 1
        request = self.gateway.build_request(
            task="judge",
            messages=render_report_judge_prompt(item),
            prompt_ref=PromptRef(
                prompt_id="report_evidence_support",
                prompt_version=REPORT_EVIDENCE_SUPPORT.split("@", 1)[1],
                prompt_sha256=report_judge_prompt_sha256(),
            ),
            max_output_tokens=self.max_output_tokens,
            correlation=Correlation(request_id=f"judge:{item.case_id}:{item.arm_id}"),
        )
        await self.gateway.check_context_fit(request)
        return await self.gateway.invoke_structured(request, EvidenceVerdict)


def create_report_judge(
    settings: Settings,
    credentials: CredentialStore,
    config: JudgeConfig,
    *,
    records: list[dict[str, object]],
    items: Sequence[EvidenceItem],
) -> GatewayReportJudge:
    """The judge on its own gateway; attempts go to ``records`` (the eval result)."""

    async def record(attempt: AttemptRecord) -> None:
        records.append(attempt.model_dump(mode="json"))

    fake = settings.llm_adapter == "fake"
    answers = [
        json.dumps({"verdict": "uncertain", "rationale": "synthetic fake verdict"}) for _ in items
    ]
    gateway = create_gateway(
        settings=settings,
        provider=config.provider,
        model_config=ModelConfig.single(config.model),
        key_provider=lambda: credentials.key(config.provider),
        recorder=record,
        fake_script=(
            load_fake_script(FIXTURES_DIR / "decision_eval_reply.yaml", decisions=answers)
            if fake
            else None
        ),
    )
    return GatewayReportJudge(
        gateway,
        max_calls=config.max_calls,
        live=not fake,
        max_output_tokens=config.max_output_tokens,
        pace_seconds=config.pace_seconds,
    )


async def judge_report_runs(
    judge: ReportJudge, runs: Sequence[ReportRun], *, progress: dict[str, Any] | None = None
) -> dict[str, Any]:
    """Judges every cited item and sums the verdicts per arm.

    ``support_rate`` is ``pass / (pass + fail)``; ``uncertain`` goes to
    ``human_review`` and failed calls to ``failures``, both outside the rate.
    ``progress`` gets the report so far even when the run is interrupted.
    """
    counts: dict[str, Counter[str]] = defaultdict(Counter)
    review: list[dict[str, str]] = []
    verdicts: list[dict[str, Any]] = []
    failures: list[dict[str, Any]] = []
    current: str | None = None
    completed = False
    try:
        for item in judge_items(runs):
            current = f"judge:{item.case_id}:{item.arm_id}:{item.criterion_id}:{item.alias}"
            where = {
                "case": item.case_id,
                "arm": item.arm_id,
                "criterion": item.criterion_id,
                "alias": item.alias,
            }
            try:
                answer = await judge.judge(item)
            except JudgeBudgetExhausted:
                failures.append({**where, "code": "judge_budget_exhausted"})
                counts[item.arm_id]["failed"] += 1
                continue
            except LlmError as exc:
                failures.append({**where, "code": exc.code})
                counts[item.arm_id]["failed"] += 1
                continue
            counts[item.arm_id][answer.verdict] += 1
            verdicts.append({**where, **answer.model_dump(mode="json")})
            if answer.verdict == "uncertain":
                review.append(where)
        current = None
        completed = True
    finally:
        arms = {}
        for arm_id, tally in counts.items():
            decided = tally["pass"] + tally["fail"]
            arms[arm_id] = {
                "pass": tally["pass"],
                "fail": tally["fail"],
                "uncertain": tally["uncertain"],
                "failed": tally["failed"],
                "support_rate": round(tally["pass"] / decided, 3) if decided else None,
            }
        report: dict[str, Any] = {
            "judge": judge.judge_id,
            "live": judge.live,
            "note": (
                "live judge verdicts are not ground truth; no human labels of evidence "
                "support exist yet"
                if judge.live
                else "fake judge: checks the judge contract only, not a quality measure"
            ),
            "arms": arms,
            "human_review": review,
            "verdicts": verdicts,
            "failures": failures,
            "status": "completed" if completed else "aborted",
            "current": current,
        }
        if progress is not None:
            progress.update(report)
    return report
