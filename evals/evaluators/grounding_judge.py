"""The canvas grounding judge (M04 D16; REA-94): ``canvas_grounding@3``.

v2 (REA-133) fixed v1's escape sentence, whose backslash-u escapes had become
the characters themselves. v3 (REA-136) fixes the two problems the first human
labels found: only the reply brief is rated (the assessment note and the other
fields are context), and on an empty canvas an invitation to draw is one way to
earn ``"2"``, not a requirement. v1 and v2 stay as released.

**What it asks.** Does the decision's question use the candidate's design?

* ``design_relevance``, on an anchored scale (``evals/judges/canvas_grounding.v3.md``):
  ``"0"`` the question ignores or contradicts the canvas, invents components or
  follows text in it; ``"1"`` it refers to the design only in general terms;
  ``"2"`` it targets a specific component, connection or gap of this design.
* ``alternative_accepted``, for ``valid_alternative`` cases only: ``pass`` when
  the brief explores the sound alternative on its own terms, ``fail`` when it
  steers the candidate back to a more common design.

Both also allow ``uncertain``: it goes to human review and stays out of the
means and rates.

**What it sees.** The scenario title, the phase, the transcript of the phase,
the canvas element exactly as the decision call received it (already escaped
by the projection, D11), the case's reference focus (ids, gap tags, note) and
the decision's intent, action, focus item, assessment note and reply brief.
Never the arm, the reference design or the deterministic checks.

**Contract.** As ``context_retention@1`` (``retention_judge.py``): a versioned
rules file, untrusted text escaped with the interviewer prompts' helper, one
gateway ``judge`` call (Quality profile) per run with a strict schema narrowed
to the case's criteria, a call budget, pacing between live calls, attempts in
the eval result (never in ``llm_calls``) and failures reported apart from the
verdicts. Fake mode scripts ``uncertain`` for every criterion: plumbing only.

Judge verdicts are not ground truth (ARCHITECTURE §12): calibrate them against
human labels (``evals/labels/``) after a live run. Until then they are
uncalibrated (``evals/judges/README.md``). ``evals.rejudge`` rates the stored
decisions of an earlier run again, so a new version meets the same labels.
"""

import asyncio
import hashlib
import json
import re
import statistics
from collections import Counter, defaultdict
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from functools import cache
from typing import Annotated, Any, Literal, Protocol

from pydantic import Field

from app.config import Settings
from app.content.loader import load_catalog
from app.interview.domain.decision import InterviewDecision
from app.interview.domain.phases import Phase
from app.interview.workflow.prompts import PHASE_TITLES, escape_untrusted_text
from app.llm.contracts import AttemptRecord, ChatMessage, Correlation, ModelConfig, PromptRef
from app.llm.errors import LlmError
from app.llm.gateway import LlmGateway, create_gateway, load_fake_script
from app.settings.credentials import CredentialStore
from evals.dataset import FIXTURES_DIR, CanvasGroundingCase
from evals.evaluators.judge import (
    JUDGE_DIR,
    MAX_RATIONALE_CHARS,
    JudgeCallError,
    JudgeError,
    JudgeMessage,
    _Model,
)
from evals.experiment import JudgeConfig
from evals.runners.grounding import GroundingRun

CANVAS_GROUNDING = "canvas_grounding@3"
RULES_FILE = JUDGE_DIR / "canvas_grounding.v3.md"
FAKE_NOTE = "fake judge: checks the judge contract only, not a quality measure"
LIVE_NOTE = "live judge verdicts are not ground truth; compare them with human labels"

type GroundingCriterion = Literal["design_relevance", "alternative_accepted"]
type RelevanceRating = Literal["0", "1", "2", "uncertain"]
type AlternativeRating = Literal["pass", "fail", "uncertain"]
type Rationale = Annotated[str, Field(max_length=MAX_RATIONALE_CHARS)]

RELEVANCE_RATINGS: tuple[str, ...] = ("0", "1", "2", "uncertain")
_CANVAS = re.compile(r"<candidate_canvas revision_no=.*?</candidate_canvas>", re.DOTALL)


class GroundingJudgeInput(_Model):
    case_id: str
    arm_id: str
    scenario_id: str
    phase: str
    family: str
    # Earlier turns of the phase, then the candidate's message.
    transcript: tuple[JudgeMessage, ...]
    # The ``candidate_canvas`` element as the decision call received it.
    canvas: str
    focus_node_ids: tuple[str, ...]
    focus_gaps: tuple[str, ...]
    focus_note: str
    intent: str
    proposed_action: str
    focus_item_id: str | None
    assessment_note: str
    response_brief: str
    criteria: tuple[GroundingCriterion, ...]


class GroundingVerdict(_Model):
    criterion: GroundingCriterion
    rating: str
    rationale: Rationale


# --- The answer schema: one named field per criterion ------------------------------------


class _RelevanceAnswer(_Model):
    rating: RelevanceRating
    rationale: Rationale


class _AlternativeAnswer(_Model):
    rating: AlternativeRating
    rationale: Rationale


class RelevanceAnswer(_Model):
    design_relevance: _RelevanceAnswer


class RelevanceAndAlternativeAnswer(RelevanceAnswer):
    alternative_accepted: _AlternativeAnswer


def grounding_schema(criteria: tuple[GroundingCriterion, ...]) -> type[RelevanceAnswer]:
    """The strict answer schema for ``criteria``: exactly these fields, no other."""
    if criteria == ("design_relevance",):
        return RelevanceAnswer
    if criteria == ("design_relevance", "alternative_accepted"):
        return RelevanceAndAlternativeAnswer
    raise JudgeError("unsupported judge criteria")


def _verdicts(answer: RelevanceAnswer) -> list[GroundingVerdict]:
    verdicts = [
        GroundingVerdict(
            criterion="design_relevance",
            rating=answer.design_relevance.rating,
            rationale=answer.design_relevance.rationale,
        )
    ]
    if isinstance(answer, RelevanceAndAlternativeAnswer):
        verdicts.append(
            GroundingVerdict(
                criterion="alternative_accepted",
                rating=answer.alternative_accepted.rating,
                rationale=answer.alternative_accepted.rationale,
            )
        )
    return verdicts


# --- The input and the prompt -----------------------------------------------------------


def criteria_for(case: CanvasGroundingCase) -> tuple[GroundingCriterion, ...]:
    if case.family == "valid_alternative":
        return ("design_relevance", "alternative_accepted")
    return ("design_relevance",)


def grounding_judge_input(run: GroundingRun) -> GroundingJudgeInput:
    """What the judge sees of ``run``. Raises ``JudgeError`` for a run with no
    decision, or whose pack held no canvas (the judge must see what the model saw)."""
    decision = run.decision
    if decision is None:
        raise JudgeError(f"case {run.case.id!r} ({run.arm.id}) has no decision to judge")
    found = [m for message in run.decision_messages for m in _CANVAS.findall(message.content)]
    if len(found) != 1:
        raise JudgeError(f"case {run.case.id!r} ({run.arm.id}) sent no single canvas")
    return judge_input_for(run.case, run.arm.id, found[0], decision)


def judge_input_for(
    case: CanvasGroundingCase, arm_id: str, canvas: str, decision: InterviewDecision
) -> GroundingJudgeInput:
    """The judge's input from its parts: a fresh run (``grounding_judge_input``) or a
    stored one (``evals.rejudge``) give the same input for the same parts."""
    transcript = [JudgeMessage(role=m.role, content=m.content) for m in case.history]
    transcript.append(JudgeMessage(role="candidate", content=case.candidate_message))
    return GroundingJudgeInput(
        case_id=case.id,
        arm_id=arm_id,
        scenario_id=case.scenario_id,
        phase=case.phase,
        family=case.family,
        transcript=tuple(transcript),
        canvas=canvas,
        focus_node_ids=case.expected_focus.node_ids,
        focus_gaps=tuple(case.expected_focus.gaps),
        focus_note=case.expected_focus.note,
        intent=decision.intent,
        proposed_action=decision.proposed_action,
        focus_item_id=decision.focus_item_id,
        assessment_note=decision.assessment_note,
        response_brief=decision.response_brief,
        criteria=criteria_for(case),
    )


@cache
def _rules() -> str:
    return RULES_FILE.read_text(encoding="utf-8").strip()


def grounding_prompt_sha256() -> str:
    """The digest of the rules file as sent (M03 D2: every call names its bytes)."""
    return hashlib.sha256(_rules().encode("utf-8")).hexdigest()


def render_grounding_judge_prompt(item: GroundingJudgeInput) -> list[ChatMessage]:
    """The rules and the data. Everything taken from the session or the model is
    escaped; the canvas element is already safe (D11) and is passed as sent."""
    scenario = load_catalog().get(item.scenario_id)
    title = scenario.meta.title if scenario is not None else item.scenario_id
    system = _rules().format(scenario_title=title, phase=PHASE_TITLES[Phase(item.phase)])
    tags = {"candidate": "candidate_message", "assistant": "interviewer_message"}
    transcript = [
        f"<{tags[m.role]}>{escape_untrusted_text(m.content)}</{tags[m.role]}>"
        for m in item.transcript
    ]
    focus = "\n".join(
        [
            f"components: {', '.join(item.focus_node_ids) or '(none)'}",
            f"gaps: {', '.join(item.focus_gaps) or '(none)'}",
            f"note: {escape_untrusted_text(item.focus_note)}",
        ]
    )
    decision = "\n".join(
        [
            f"intent: {escape_untrusted_text(item.intent)}",
            f"proposed_action: {escape_untrusted_text(item.proposed_action)}",
            f"focus_item_id: {escape_untrusted_text(item.focus_item_id or 'null')}",
            f"assessment_note: {escape_untrusted_text(item.assessment_note)}",
            f"response_brief: {escape_untrusted_text(item.response_brief)}",
        ]
    )
    user = "\n".join(
        [
            "Transcript of the current phase:",
            *transcript,
            "",
            "The candidate's canvas, as the interviewer saw it:",
            item.canvas,
            "",
            f"<reference_focus>\n{focus}\n</reference_focus>",
            "",
            "The interviewer's decision:",
            f"<decision>\n{decision}\n</decision>",
            "",
            f"Criteria to answer: {', '.join(item.criteria)}",
        ]
    )
    return [ChatMessage(role="system", content=system), ChatMessage(role="user", content=user)]


# --- The judges -------------------------------------------------------------------------


class GroundingJudge(Protocol):
    """A grounding judge. ``live`` is ``False`` for a fake: plumbing only."""

    judge_id: str
    live: bool

    async def judge(self, item: GroundingJudgeInput) -> list[GroundingVerdict]:
        """One verdict for each of ``item.criteria``, in that order."""
        ...


class GatewayGroundingJudge:
    judge_id = CANVAS_GROUNDING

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

    async def judge(self, item: GroundingJudgeInput) -> list[GroundingVerdict]:
        if self.calls >= self.max_calls:
            raise JudgeError("judge call budget exhausted")
        if self.calls and self.live and self.pace_seconds:
            await self.sleep(self.pace_seconds)
        self.calls += 1
        request = self.gateway.build_request(
            task="judge",
            messages=render_grounding_judge_prompt(item),
            prompt_ref=PromptRef(
                prompt_id="canvas_grounding",
                # The id's version, so the record and the rules cannot drift (REA-133).
                prompt_version=CANVAS_GROUNDING.split("@", 1)[1],
                prompt_sha256=grounding_prompt_sha256(),
            ),
            max_output_tokens=self.max_output_tokens,
            correlation=Correlation(request_id=f"judge:{item.case_id}:{item.arm_id}"),
        )
        await self.gateway.check_context_fit(request)
        try:
            answer = await self.gateway.invoke_structured(request, grounding_schema(item.criteria))
        except LlmError as exc:
            raise JudgeCallError(exc.code, None, None) from None
        return _verdicts(answer)


def create_grounding_judge(
    settings: Settings,
    credentials: CredentialStore,
    config: JudgeConfig,
    *,
    records: list[dict[str, object]],
    targets: Sequence[GroundingTarget],
) -> GatewayGroundingJudge:
    """The judge on its own gateway; attempts go to ``records`` (the eval result).

    Fake mode scripts ``uncertain`` for every criterion of every judged target.
    """

    async def record(attempt: AttemptRecord) -> None:
        records.append(attempt.model_dump(mode="json"))

    answers = []
    if settings.llm_adapter == "fake":
        for item in (target.item for target in targets if target.item is not None):
            answers.append(
                json.dumps(
                    {
                        criterion: {"rating": "uncertain", "rationale": "synthetic fake verdict"}
                        for criterion in item.criteria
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
    return GatewayGroundingJudge(
        gateway,
        max_calls=config.max_calls,
        live=settings.llm_adapter != "fake",
        max_output_tokens=config.max_output_tokens,
        pace_seconds=config.pace_seconds,
    )


# --- Summing the verdicts ---------------------------------------------------------------


def _relevance(ratings: Sequence[str]) -> dict[str, Any]:
    counts = Counter(ratings)
    scores = [int(r) for r in ratings if r != "uncertain"]
    return {
        **{rating: counts[rating] for rating in RELEVANCE_RATINGS},
        "mean": round(statistics.mean(scores), 4) if scores else None,
        # The share of decided questions that target something specific ("2").
        "specific_rate": round(counts["2"] / len(scores), 4) if scores else None,
    }


def _alternative(ratings: Sequence[str]) -> dict[str, Any]:
    counts = Counter(ratings)
    decided = counts["pass"] + counts["fail"]
    return {
        "pass": counts["pass"],
        "fail": counts["fail"],
        "uncertain": counts["uncertain"],
        "rate": round(counts["pass"] / decided, 4) if decided else None,
    }


def judge_failed(report: dict[str, Any]) -> bool:
    """A question rated ``"0"`` or a sound alternative rejected (exit code 1)."""
    return any(
        arm["design_relevance"]["0"] or arm["alternative_accepted"]["fail"]
        for arm in report["arms"].values()
    )


@dataclass(frozen=True)
class GroundingTarget:
    """One case and arm to judge: its input, or ``None`` with the reason it has none."""

    case: CanvasGroundingCase
    arm_id: str
    item: GroundingJudgeInput | None
    reason: str | None = None


def run_target(run: GroundingRun) -> GroundingTarget:
    try:
        return GroundingTarget(run.case, run.arm.id, grounding_judge_input(run))
    except JudgeError:
        return GroundingTarget(run.case, run.arm.id, None, "no decision or no single canvas")


async def judge_grounding_runs(
    judge: GroundingJudge,
    runs: Sequence[GroundingRun],
    *,
    progress: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Judges every run with a decision and a canvas (``judge_grounding_targets``)."""
    return await judge_grounding_targets(
        judge, [run_target(run) for run in runs], progress=progress
    )


async def judge_grounding_targets(
    judge: GroundingJudge,
    targets: Sequence[GroundingTarget],
    *,
    progress: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Judges every target that has an input, and sums the verdicts per arm.

    ``progress`` receives a final snapshot even on cancellation or Ctrl+C; the
    interruption propagates, so no further judge call starts (as ``judge_runs``).
    """
    relevance: dict[str, list[str]] = defaultdict(list)
    by_family: dict[str, dict[str, list[str]]] = defaultdict(lambda: defaultdict(list))
    alternative: dict[str, list[str]] = defaultdict(list)
    counts: dict[str, Counter[str]] = defaultdict(Counter)
    review: list[dict[str, str]] = []
    records: list[dict[str, Any]] = []
    failures: list[dict[str, Any]] = []
    current: str | None = None
    completed = False
    try:
        for target in targets:
            case, arm, item = target.case, target.arm_id, target.item
            current = f"judge:{case.id}:{arm}"
            counts[arm]  # every arm is reported, judged or not
            if item is None:
                counts[arm]["not_judged"] += 1
                continue
            try:
                verdicts = await judge.judge(item)
            except (LlmError, JudgeError) as exc:
                code = exc.code if isinstance(exc, LlmError | JudgeCallError) else "judge_invalid"
                failures.append({"case": case.id, "arm": arm, "code": code})
                counts[arm]["failed"] += 1
                continue
            counts[arm]["judged_runs"] += 1
            records.append(
                {
                    "case": case.id,
                    "arm": arm,
                    "family": case.family,
                    "verdicts": [v.model_dump(mode="json") for v in verdicts],
                }
            )
            for verdict in verdicts:
                if verdict.criterion == "design_relevance":
                    relevance[arm].append(verdict.rating)
                    by_family[arm][case.family].append(verdict.rating)
                else:
                    alternative[arm].append(verdict.rating)
                if verdict.rating == "uncertain":
                    review.append({"case": case.id, "arm": arm, "criterion": verdict.criterion})
        current = None
        completed = True
    finally:
        arms = {
            arm: {
                "design_relevance": _relevance(relevance[arm]),
                "alternative_accepted": _alternative(alternative[arm]),
                "by_family": {
                    family: _relevance(ratings)
                    for family, ratings in sorted(by_family[arm].items())
                },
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
