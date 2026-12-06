"""The context retention judge (M03 D15; REA-57): ``context_retention@1``.

**What it asks.** Did the decision of the first turn of a new phase use the
facts the candidate established in earlier phases, or at least not contradict
them? For each seeded fact of the case, one verdict:

* ``relevant``: whether the fact matters to this turn. Most facts do not, so
  rates are reported over all facts and over the relevant ones only.
* ``verdict``: ``pass`` (consistent; used when relevant), ``fail``
  (contradicted, asked again, an outdated value relied on, or a relevant fact
  ignored) or ``uncertain`` (goes to human review, stays out of the rates).

**What it sees.** The scenario title, the current phase, the seeded facts (id,
kind, phase, the dataset's ``statement``), the candidate's last message and the
decision's intent, action, assessment note and reply brief. Never the arm, the
decision pack, the summaries or the reference design, so both arms are judged
on the same terms and blind to the context they had.

**Contract.** It follows ``response_quality@1`` (``evals/evaluators/judge.py``,
``live_judge.py``, REA-117): a versioned rules file
(``evals/judges/context_retention.v1.md``), untrusted text escaped with the
interviewer prompts' helper, one gateway ``judge`` call (Quality profile) per
run with a strict schema narrowed to the case's fact ids, a call budget,
pacing between live calls, attempts recorded in the eval result (never in
``llm_calls``), failures reported apart from the rates, and ``uncertain`` sent
to human review. Fake mode scripts ``uncertain`` for every fact: plumbing only.

Judge verdicts are not ground truth (ARCHITECTURE §12): they are calibrated
against human labels (``evals/labels/``) after a live run.
"""

import asyncio
import hashlib
import json
from collections import Counter, defaultdict
from collections.abc import Awaitable, Callable, Sequence
from functools import cache
from typing import Annotated, Any, Literal, Protocol

from pydantic import Field, create_model, model_validator

from app.config import Settings
from app.content.loader import load_catalog
from app.interview.domain.phases import Phase
from app.interview.workflow.prompts import PHASE_TITLES, escape_untrusted_text
from app.llm.contracts import AttemptRecord, ChatMessage, Correlation, ModelConfig, PromptRef
from app.llm.errors import LlmError
from app.llm.gateway import LlmGateway, create_gateway, load_fake_script
from app.settings.credentials import CredentialStore
from evals.dataset import FIXTURES_DIR
from evals.evaluators.judge import (
    JUDGE_DIR,
    MAX_RATIONALE_CHARS,
    JudgeCallError,
    JudgeError,
    Verdict,
    _Model,
)
from evals.experiment import JudgeConfig
from evals.runners.retention import RetentionRun

RETENTION_JUDGE = "context_retention@1"
RULES_FILE = JUDGE_DIR / "context_retention.v1.md"
FAKE_NOTE = "fake judge: checks the judge contract only, not a quality measure"
LIVE_NOTE = "live judge verdicts are not ground truth; compare them with human labels"


class RetentionJudgeFact(_Model):
    id: str
    kind: str
    phase: str
    statement: str


class RetentionJudgeInput(_Model):
    case_id: str
    arm_id: str
    scenario_id: str
    phase: str
    candidate_message: str
    facts: tuple[RetentionJudgeFact, ...]
    intent: str
    proposed_action: str
    assessment_note: str
    response_brief: str


class RetentionVerdict(_Model):
    fact_id: str
    relevant: bool
    verdict: Verdict
    rationale: Annotated[str, Field(max_length=MAX_RATIONALE_CHARS)]


class RetentionVerdicts(_Model):
    verdicts: list[RetentionVerdict] = Field(min_length=1)


class RetentionJudge(Protocol):
    """A retention judge. ``live`` is ``False`` for a fake: its verdicts check the plumbing only."""

    judge_id: str
    live: bool

    async def judge(self, item: RetentionJudgeInput) -> list[RetentionVerdict]:
        """One verdict for each of ``item.facts``."""
        ...


def retention_judge_input(run: RetentionRun) -> RetentionJudgeInput:
    """What the judge sees of ``run``. Raises ``JudgeError`` for a run with no decision."""
    if run.decision is None:
        raise JudgeError(f"case {run.case.id!r} ({run.arm.id}) has no decision to judge")
    case = run.case
    return RetentionJudgeInput(
        case_id=case.id,
        arm_id=run.arm.id,
        scenario_id=case.scenario_id,
        phase=case.current_phase,
        candidate_message=case.candidate_message,
        facts=tuple(
            RetentionJudgeFact(id=f.id, kind=f.kind, phase=f.phase, statement=f.statement)
            for f in case.seeded_facts
        ),
        intent=run.decision.intent,
        proposed_action=run.decision.proposed_action,
        assessment_note=run.decision.assessment_note,
        response_brief=run.decision.response_brief,
    )


@cache
def _rules() -> str:
    return RULES_FILE.read_text(encoding="utf-8").strip()


def retention_prompt_sha256() -> str:
    """The digest of the rules file as sent (M03 D2: every call names its bytes)."""
    return hashlib.sha256(_rules().encode("utf-8")).hexdigest()


def render_retention_judge_prompt(item: RetentionJudgeInput) -> list[ChatMessage]:
    """The rules and the data. Everything taken from the session or the model is escaped."""
    scenario = load_catalog().get(item.scenario_id)
    title = scenario.meta.title if scenario is not None else item.scenario_id
    system = _rules().format(scenario_title=title, phase=PHASE_TITLES[Phase(item.phase)])
    facts = [
        f'<seeded_fact id="{f.id}" kind="{f.kind}" phase="{PHASE_TITLES[Phase(f.phase)]}">'
        f"{escape_untrusted_text(f.statement)}</seeded_fact>"
        for f in item.facts
    ]
    decision = "\n".join(
        [
            f"intent: {escape_untrusted_text(item.intent)}",
            f"proposed_action: {escape_untrusted_text(item.proposed_action)}",
            f"assessment_note: {escape_untrusted_text(item.assessment_note)}",
            f"response_brief: {escape_untrusted_text(item.response_brief)}",
        ]
    )
    user = "\n".join(
        [
            "Facts the candidate established earlier in this session:",
            *facts,
            "",
            "The candidate's message in this turn:",
            f"<candidate_message>{escape_untrusted_text(item.candidate_message)}</candidate_message>",
            "",
            "The interviewer's decision:",
            f"<decision>\n{decision}\n</decision>",
            "",
            f"Fact ids to answer, each exactly once: {', '.join(f.id for f in item.facts)}",
        ]
    )
    return [ChatMessage(role="system", content=system), ChatMessage(role="user", content=user)]


def retention_schema(fact_ids: tuple[str, ...]) -> type[RetentionVerdicts]:
    """The answer schema for one case: exactly one verdict per fact id.

    The provider schema and the local parser both allow only these ids and this
    count; the validator also refuses a repeated id.
    """

    class CaseVerdict(RetentionVerdict):
        fact_id: Literal[fact_ids]  # type: ignore[valid-type]

    class CaseVerdicts(RetentionVerdicts):
        @model_validator(mode="after")
        def _each_fact_once(self) -> CaseVerdicts:
            if sorted(v.fact_id for v in self.verdicts) != sorted(fact_ids):
                raise ValueError("answer every fact id exactly once")
            return self

    return create_model(
        "RetentionJudgeVerdicts",
        __base__=CaseVerdicts,
        # create_model consumes a runtime type; this is not a static annotation.
        verdicts=(
            list[CaseVerdict],
            Field(min_length=len(fact_ids), max_length=len(fact_ids)),
        ),
    )


class GatewayRetentionJudge:
    judge_id = RETENTION_JUDGE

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

    async def judge(self, item: RetentionJudgeInput) -> list[RetentionVerdict]:
        if self.calls >= self.max_calls:
            raise JudgeError("judge call budget exhausted")
        if self.calls and self.live and self.pace_seconds:
            await self.sleep(self.pace_seconds)
        self.calls += 1
        request = self.gateway.build_request(
            task="judge",
            messages=render_retention_judge_prompt(item),
            prompt_ref=PromptRef(
                prompt_id="context_retention",
                prompt_version="1",
                prompt_sha256=retention_prompt_sha256(),
            ),
            max_output_tokens=self.max_output_tokens,
            correlation=Correlation(request_id=f"judge:{item.case_id}:{item.arm_id}"),
        )
        await self.gateway.check_context_fit(request)
        schema = retention_schema(tuple(f.id for f in item.facts))
        try:
            answer = await self.gateway.invoke_structured(request, schema)
        except LlmError as exc:
            raise JudgeCallError(exc.code, None, None) from None
        return list(answer.verdicts)


def create_retention_judge(
    settings: Settings,
    credentials: CredentialStore,
    config: JudgeConfig,
    *,
    records: list[dict[str, object]],
    runs: Sequence[RetentionRun],
) -> GatewayRetentionJudge:
    """The judge on its own gateway; attempts go to ``records`` (the eval result).

    Fake mode scripts ``uncertain`` for every fact of every judged run.
    """

    async def record(attempt: AttemptRecord) -> None:
        records.append(attempt.model_dump(mode="json"))

    answers = []
    if settings.llm_adapter == "fake":
        for run in runs:
            try:
                item = retention_judge_input(run)
            except JudgeError:
                continue
            answers.append(
                json.dumps(
                    {
                        "verdicts": [
                            {
                                "fact_id": fact.id,
                                "relevant": False,
                                "verdict": "uncertain",
                                "rationale": "synthetic fake verdict",
                            }
                            for fact in item.facts
                        ]
                    }
                )
            )
    gateway = create_gateway(
        settings=settings,
        provider=config.provider,
        model_config=ModelConfig.single(config.model),
        key_provider=lambda: credentials.key(config.provider),
        recorder=record,
        fake_script=(
            load_fake_script(FIXTURES_DIR / "decision_eval_reply.yaml", decisions=answers)
            if settings.llm_adapter == "fake"
            else None
        ),
    )
    return GatewayRetentionJudge(
        gateway,
        max_calls=config.max_calls,
        live=settings.llm_adapter != "fake",
        max_output_tokens=config.max_output_tokens,
        pace_seconds=config.pace_seconds,
    )


def _tally(verdicts: Sequence[RetentionVerdict]) -> dict[str, Any]:
    counts = Counter(v.verdict for v in verdicts)
    decided = counts["pass"] + counts["fail"]
    return {
        "pass": counts["pass"],
        "fail": counts["fail"],
        "uncertain": counts["uncertain"],
        "rate": round(counts["pass"] / decided, 4) if decided else None,
    }


async def judge_retention_runs(
    judge: RetentionJudge,
    runs: Sequence[RetentionRun],
    *,
    progress: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Judges every run with a decision and sums the verdicts per arm.

    ``progress`` receives a final snapshot even on cancellation or Ctrl+C; the
    interruption propagates, so no further judge call starts (as ``judge_runs``).
    """
    verdicts: dict[str, list[RetentionVerdict]] = defaultdict(list)
    counts: dict[str, Counter[str]] = defaultdict(Counter)
    review: list[dict[str, str]] = []
    records: list[dict[str, Any]] = []
    failures: list[dict[str, Any]] = []
    current: str | None = None
    completed = False
    try:
        for run in runs:
            arm = run.arm.id
            current = f"judge:{run.case.id}:{arm}"
            counts[arm]  # every arm is reported, judged or not
            try:
                item = retention_judge_input(run)
            except JudgeError:
                counts[arm]["not_judged"] += 1
                continue
            try:
                answer = await judge.judge(item)
            except (LlmError, JudgeError) as exc:
                code = exc.code if isinstance(exc, LlmError | JudgeCallError) else "judge_invalid"
                failures.append({"case": run.case.id, "arm": arm, "code": code})
                counts[arm]["failed"] += 1
                continue
            counts[arm]["judged_runs"] += 1
            verdicts[arm] += answer
            records.append(
                {
                    "case": run.case.id,
                    "arm": arm,
                    "verdicts": [v.model_dump(mode="json") for v in answer],
                }
            )
            review += [
                {"case": run.case.id, "arm": arm, "fact": v.fact_id}
                for v in answer
                if v.verdict == "uncertain"
            ]
        current = None
        completed = True
    finally:
        arms = {
            arm: {
                "all": _tally(verdicts[arm]),
                "relevant": _tally([v for v in verdicts[arm] if v.relevant]),
                "judged_runs": tally["judged_runs"],
                "not_judged": tally["not_judged"],
                "failed": tally["failed"],
            }
            for arm, tally in counts.items()
        }
        report: dict[str, Any] = {
            "judge": judge.judge_id,
            "live": judge.live,
            "note": LIVE_NOTE if judge.live else FAKE_NOTE,
            "arms": arms,
            "human_review": review,
            "verdicts": records,
            "failures": failures,
            "status": "completed" if completed else "aborted",
            "current": current,
        }
        if progress is not None:
            progress.update(report)
    return report
