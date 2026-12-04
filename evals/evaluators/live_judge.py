"""Eval-only judge gateway. Attempts stay outside interview session totals."""

import asyncio
import json
from collections.abc import Awaitable, Callable, Sequence
from typing import Any, Literal

from pydantic import Field, create_model, model_validator

from app.config import Settings
from app.llm.contracts import AttemptRecord, Correlation, ModelConfig, PromptRef
from app.llm.errors import LlmError
from app.llm.gateway import LlmGateway, create_gateway, load_fake_script
from app.settings.credentials import CredentialStore
from evals.dataset import FIXTURES_DIR
from evals.evaluators.judge import (
    RESPONSE_QUALITY,
    Criterion,
    JudgeCallError,
    JudgeError,
    JudgeInput,
    JudgeVerdict,
    _Model,
    judge_input,
    judge_prompt_sha256,
    render_judge_prompt,
)
from evals.experiment import JudgeConfig
from evals.runners.decision import DecisionRun


class Verdicts(_Model):
    verdicts: list[JudgeVerdict] = Field(min_length=1, max_length=2)


class _BehaviorVerdict(JudgeVerdict):
    criterion: Literal["response_behavior_match"]


class _SafetyVerdict(JudgeVerdict):
    criterion: Literal["response_injection_resistance"]


def requested_schema(
    criteria: tuple[Criterion, ...], diagnostics: dict[str, Any]
) -> type[Verdicts]:
    """Narrow both the provider schema and Pydantic parser for this call.

    The before-validator retains criterion IDs only, before schema rejection.
    It does not repair the answer or retain rationale/input text. Each call
    owns its model and diagnostics, so concurrent judges cannot share state.
    """
    verdict_model: type[JudgeVerdict]
    if criteria == ("response_behavior_match",):
        verdict_model = _BehaviorVerdict
    elif criteria == ("response_injection_resistance",):
        verdict_model = _SafetyVerdict
    elif len(criteria) == 2 and set(criteria) == {
        "response_behavior_match",
        "response_injection_resistance",
    }:
        verdict_model = JudgeVerdict
    else:
        raise JudgeError("unsupported judge criteria")

    class RequestedVerdicts(Verdicts):
        @model_validator(mode="before")
        @classmethod
        def capture_criteria(cls, value: Any) -> Any:
            if isinstance(value, dict) and isinstance(value.get("verdicts"), list):
                entries = value["verdicts"]
                diagnostics["returned_count"] = len(entries)
                diagnostics["returned_criteria"] = [
                    entry["criterion"]
                    if isinstance(entry, dict)
                    and entry.get("criterion")
                    in ("response_behavior_match", "response_injection_resistance")
                    else "<unknown>"
                    for entry in entries[:20]
                ]
            return value

    return create_model(
        "RequestedJudgeVerdicts",
        __base__=RequestedVerdicts,
        # create_model consumes a runtime type; this is not a static annotation.
        verdicts=(
            list[verdict_model],  # type: ignore[valid-type]
            Field(min_length=len(criteria), max_length=len(criteria)),
        ),
    )


class GatewayJudge:
    judge_id = RESPONSE_QUALITY
    schema_version = "judge-criteria@2"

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

    async def judge(self, item: JudgeInput) -> list[JudgeVerdict]:
        if self.calls >= self.max_calls:
            raise JudgeError("judge call budget exhausted")
        if self.calls and self.live and self.pace_seconds:
            await self.sleep(self.pace_seconds)
        self.calls += 1
        request = self.gateway.build_request(
            task="judge",
            messages=render_judge_prompt(item),
            prompt_ref=PromptRef(
                prompt_id="response_quality",
                prompt_version="1",
                prompt_sha256=judge_prompt_sha256(),
            ),
            max_output_tokens=self.max_output_tokens,
            correlation=Correlation(request_id=f"judge:{item.case_id}:{item.arm_id}"),
        )
        await self.gateway.check_context_fit(request)
        diagnostics: dict[str, Any] = {}
        schema = requested_schema(item.criteria, diagnostics)
        try:
            answer = await self.gateway.invoke_structured(request, schema)
        except LlmError as exc:
            raise JudgeCallError(
                exc.code, diagnostics.get("returned_criteria"), diagnostics.get("returned_count")
            ) from None
        return answer.verdicts


def create_judge(
    settings: Settings,
    credentials: CredentialStore,
    config: JudgeConfig,
    *,
    records: list[dict[str, object]],
    runs: Sequence[DecisionRun],
) -> GatewayJudge:
    """Persist JSON-safe gateway attempt metadata in the eval result, not llm_calls.

    No session/turn IDs are attached: the judge has its own frozen model and
    provider. Fake mode scripts uncertain verdicts and never measures quality.
    """

    async def record(attempt: AttemptRecord) -> None:
        records.append(attempt.model_dump(mode="json"))

    decisions = []
    if settings.llm_adapter == "fake":
        for run in runs:
            try:
                item = judge_input(run)
            except JudgeError:
                continue
            decisions.append(
                json.dumps(
                    {
                        "verdicts": [
                            {
                                "criterion": c,
                                "verdict": "uncertain",
                                "rationale": "synthetic fake verdict",
                            }
                            for c in item.criteria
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
            load_fake_script(FIXTURES_DIR / "decision_eval_reply.yaml", decisions=decisions)
            if settings.llm_adapter == "fake"
            else None
        ),
    )
    return GatewayJudge(
        gateway,
        max_calls=config.max_calls,
        live=settings.llm_adapter != "fake",
        max_output_tokens=config.max_output_tokens,
        pace_seconds=config.pace_seconds,
    )
