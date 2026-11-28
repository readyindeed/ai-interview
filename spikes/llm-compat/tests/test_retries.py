"""Check 6: how many HTTP attempts each retry layer makes.

The requests go to a real loopback HTTP server that fails the first attempt, so
every layer (LangChain tenacity, LiteLLM ``num_retries``, the OpenAI SDK's own
``max_retries``) runs its real code. The "control" tests turn one layer on and
prove that the counter does see retries.
"""

from typing import Any

import litellm
import pytest
from langchain_core.messages import HumanMessage
from langchain_litellm import ChatLiteLLM

from spike.fake_server import FakeOpenAIServer

MESSAGES = [{"role": "user", "content": "hi"}]
FAKE_KEY = "sk-spike-not-a-real-key"  # the loopback server ignores it


async def _litellm_attempts(server: FakeOpenAIServer, **retry_args: Any) -> tuple[int, str]:
    try:
        await litellm.acompletion(
            model="openai/spike-model",
            api_base=server.base_url,
            api_key=FAKE_KEY,
            messages=MESSAGES,
            **retry_args,
        )
        outcome = "success"
    except Exception as exc:
        outcome = type(exc).__name__
    print(f"EVIDENCE litellm {retry_args} -> attempts={server.attempts} outcome={outcome}")
    return server.attempts, outcome


async def _chat_attempts(
    server: FakeOpenAIServer, tenacity_retries: int, **model_kwargs: Any
) -> int:
    """``tenacity_retries`` is ChatLiteLLM's own ``max_retries`` field; ``model_kwargs``
    go to ``litellm.acompletion`` unchanged (so ``max_retries`` there is the SDK's)."""
    chat = ChatLiteLLM(
        model="openai/spike-model",
        api_base=server.base_url,
        api_key=FAKE_KEY,
        max_retries=tenacity_retries,
        model_kwargs=model_kwargs,
    )
    try:
        await chat.ainvoke([HumanMessage(content="hi")])
        outcome = "success"
    except Exception as exc:
        outcome = type(exc).__name__
    print(
        f"EVIDENCE ChatLiteLLM(max_retries={tenacity_retries}, model_kwargs={model_kwargs})"
        f" -> attempts={server.attempts} outcome={outcome}"
    )
    return server.attempts


# --- The configuration D10 requires: exactly one attempt -------------------


@pytest.mark.parametrize("status", [429, 500, 503])
async def test_litellm_with_both_retry_settings_off_makes_one_attempt(status: int) -> None:
    with FakeOpenAIServer(fail_first=1, fail_status=status) as server:
        attempts, outcome = await _litellm_attempts(server, num_retries=0, max_retries=0)
    assert attempts == 1
    assert outcome != "success"


@pytest.mark.parametrize("status", [429, 500, 503])
async def test_chat_litellm_with_every_layer_off_makes_one_attempt(status: int) -> None:
    with FakeOpenAIServer(fail_first=1, fail_status=status) as server:
        attempts = await _chat_attempts(server, 0, num_retries=0, max_retries=0)
    assert attempts == 1


# --- Controls: each layer, alone, does retry -------------------------------


async def test_control_litellm_num_retries_retries() -> None:
    with FakeOpenAIServer(fail_first=1) as server:
        attempts, outcome = await _litellm_attempts(server, num_retries=1, max_retries=0)
    assert (attempts, outcome) == (2, "success")


async def test_control_chat_litellm_tenacity_retries() -> None:
    """LangChain's ``max_retries`` is passed to tenacity as ``stop_after_attempt``:
    it counts attempts, not retries, so 2 means one retry. Uses 429, because the
    tenacity layer retries only some error types (next test)."""
    with FakeOpenAIServer(fail_first=1, fail_status=429) as server:
        attempts = await _chat_attempts(server, 2, num_retries=0, max_retries=0)
    assert attempts == 2


@pytest.mark.parametrize("status", [500, 503])
async def test_chat_litellm_tenacity_does_not_retry_server_errors(status: int) -> None:
    """Records an inconsistency: tenacity retries litellm Timeout, APIConnectionError,
    RateLimitError and the APIError base, but not InternalServerError (500) or
    ServiceUnavailableError (503). LiteLLM's own layer does retry 500."""
    with FakeOpenAIServer(fail_first=1, fail_status=status) as server:
        attempts = await _chat_attempts(server, 2, num_retries=0, max_retries=0)
    assert attempts == 1


# --- What happens when only one setting is given ---------------------------


async def test_litellm_num_retries_alone_makes_one_attempt() -> None:
    """Observed: an explicit ``num_retries=0`` also stops the OpenAI SDK layer.

    (The spike first expected the SDK to retry here; it does not in 1.110.2 or 1.111.0.
    D10 still sets both, so a change in this coupling cannot reintroduce retries.)
    """
    with FakeOpenAIServer(fail_first=5) as server:
        attempts, _ = await _litellm_attempts(server, num_retries=0)
    assert attempts == 1


async def test_litellm_defaults_retry() -> None:
    """Records the defaults: ``litellm.acompletion`` without retry settings retries."""
    with FakeOpenAIServer(fail_first=10) as server:
        attempts, _ = await _litellm_attempts(server)
    assert attempts > 1


async def test_chat_litellm_defaults_retry() -> None:
    """Records the defaults: ``ChatLiteLLM()`` without settings retries."""
    with FakeOpenAIServer(fail_first=10) as server:
        chat = ChatLiteLLM(model="openai/spike-model", api_base=server.base_url, api_key=FAKE_KEY)
        print(f"EVIDENCE ChatLiteLLM default max_retries={chat.max_retries}")
        with pytest.raises(Exception):  # noqa: B017  # outcome is not the point
            await chat.ainvoke([HumanMessage(content="hi")])
        print(f"EVIDENCE ChatLiteLLM defaults -> attempts={server.attempts}")
    assert server.attempts > 1
