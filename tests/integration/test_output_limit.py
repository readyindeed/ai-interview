"""GPT-5's output-limit 400 in ``llm_calls`` (REA-123, M03 D13, amendment A13), keyless.

OpenAI rejects a chat call with a 400 when the output budget cannot fit one
visible token. LiteLLM 1.111.0 replaces that 400 with a made-up answer: a
``length`` finish and, for a non-streamed call, its own local prompt count as
usage. The calls here go through the real gateway, OpenAI adapter, LiteLLM and
OpenAI SDK to a loopback server that answers with the 400, and the gateway's
attempts are written by the real recorder. The rows must show unknown usage,
cost and model, a null estimate error ratio, and the truncation code the user
already knows (``decision_truncated``, ``response_truncated``, retryable).
"""

import functools
import uuid

import pytest
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

import app.interview.models  # noqa: F401  # registers the tables llm_calls refers to
from app.llm.adapters.litellm_common import count_message_tokens
from app.llm.adapters.openai import OpenAIAdapter
from app.llm.contracts import (
    ChatMessage,
    Correlation,
    LlmRequest,
    ModelConfig,
    PromptRef,
    Task,
)
from app.llm.errors import LlmError
from app.llm.gateway import LlmGateway
from app.observability.llm_calls import record_llm_call
from app.observability.models import LlmCall
from tests.fake_openai import FakeOpenAI, output_limit_reply

type Maker = async_sessionmaker[AsyncSession]

FAKE_KEY = "sk-test-not-a-real-key-0000000000"  # synthetic
MODEL = "gpt-5.4-mini"
MESSAGES = [ChatMessage(role="user", content="Design a URL shortener for 100M users a day.")]


class Answer(BaseModel):
    model_config = ConfigDict(extra="forbid")

    word: str


async def _no_sleep(_: float) -> None:
    return None


def _gateway(sessionmaker: Maker) -> LlmGateway:
    return LlmGateway(
        "openai",
        OpenAIAdapter(key_provider=lambda: FAKE_KEY),
        model_config=ModelConfig.single(MODEL),
        recorder=functools.partial(record_llm_call, sessionmaker),
        sleep=_no_sleep,
    )


def _estimate() -> int:
    """The same local count LiteLLM puts in its made-up usage."""
    return count_message_tokens(f"openai/{MODEL}", MESSAGES, provider="openai").tokens


async def _rows(sessionmaker: Maker, request_id: str) -> list[LlmCall]:
    async with sessionmaker() as db:
        query = select(LlmCall).where(LlmCall.request_id == request_id)
        return list((await db.execute(query)).scalars())


def _request(gateway: LlmGateway, task: Task, request_id: str) -> LlmRequest:
    return gateway.build_request(
        task=task,
        messages=MESSAGES,
        prompt_ref=PromptRef(prompt_id=task, prompt_version=f"{task}@1", prompt_sha256="0" * 64),
        correlation=Correlation(request_id=request_id),
        context_meta={"policy_version": f"{task}-context@1", "estimated_input_tokens": _estimate()},
    )


@pytest.mark.parametrize(
    ("task", "code"),
    [
        ("decision", "decision_truncated"),
        ("summary", "decision_truncated"),
        ("response", "response_truncated"),
    ],
)
async def test_the_output_limit_400_is_recorded_with_unknown_usage(
    sessionmaker: Maker, monkeypatch: pytest.MonkeyPatch, task: Task, code: str
) -> None:
    request_id = f"rea-123-{uuid.uuid4()}"
    with FakeOpenAI(output_limit_reply()) as server:
        monkeypatch.setattr("app.llm.adapters.openai.OPENAI_API_BASE", server.api_base)
        gateway = _gateway(sessionmaker)
        request = _request(gateway, task, request_id)
        with pytest.raises(LlmError) as raised:
            if task == "response":
                [event async for event in gateway.stream(request)]
            else:
                await gateway.invoke_structured(request, Answer)

    assert len(server.requests) == 1, "one attempt, never retried automatically"
    assert (raised.value.code, raised.value.retryable) == (code, True)
    (row,) = await _rows(sessionmaker, request_id)
    assert (row.task, row.status, row.error_code) == (task, "failed", code)
    # Unknown, never LiteLLM's local count and never zero (D13).
    usage = (row.input_tokens, row.output_tokens, row.total_tokens, row.cached_input_tokens)
    assert usage == (None, None, None, None)
    assert row.reasoning_tokens is None
    assert (row.estimated_cost_usd, row.pricing_source) == (None, None)
    # LiteLLM's answer names the requested model, not the provider's.
    assert row.model_reported is None
    assert row.context_meta is not None
    assert row.context_meta["estimated_input_tokens"] == _estimate()
    assert row.context_meta["estimate_error_ratio"] is None
