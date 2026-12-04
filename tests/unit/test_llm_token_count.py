"""Local token counting and model windows for the context budget (M03 D8, D9, A3).

``litellm_common`` is the only module that calls LiteLLM: ``count_message_tokens``
(``litellm.token_counter``, never a provider count endpoint) and
``model_window`` (``litellm.get_model_info``). The adapters prefix the model as
for a call; the gateway checks the model is one of the session's; the fake
adapter answers without LiteLLM (fake mode never imports it).

The numbers for the two default models come from the local model map pinned
with litellm 1.111.0. A LiteLLM upgrade that changes them fails here on purpose:
the D8 budget reads them.
"""

import pytest

from app.llm.adapters import litellm_common
from app.llm.adapters.baseten import BasetenAdapter
from app.llm.adapters.openai import OpenAIAdapter
from app.llm.contracts import ChatMessage, ModelConfig, ModelWindow, TokenCount
from app.llm.errors import AdapterError, LlmError
from app.llm.fake import FAKE_MODEL_WINDOW, FakeLlmAdapter, FakeStream
from app.llm.gateway import LlmGateway
from tests.outbound_guard import OutboundGuard

OPENAI_MODEL = "openai/gpt-5.4-mini"
DEEPSEEK_MODEL = "baseten/deepseek-ai/DeepSeek-V4.1-Flash-1017"
GLM_MODEL = "baseten/zai-org/GLM-5"  # no HF tokenizer in LiteLLM: tiktoken fallback

MESSAGES = [
    ChatMessage(role="system", content="You are a system design interviewer."),
    ChatMessage(role="user", content="We need 100 million short links a month."),
    ChatMessage(role="assistant", content="How many redirects per second?"),
]


def _no_key() -> str | None:
    return None


# --- litellm_common -------------------------------------------------------------------


def test_counting_is_local_and_makes_no_network_call(no_outbound: OutboundGuard) -> None:
    for model, provider in ((OPENAI_MODEL, "openai"), (DEEPSEEK_MODEL, "baseten")):
        count = litellm_common.count_message_tokens(model, MESSAGES, provider=provider)
        assert count.tokens > 0
        assert count.estimator == "litellm_local"
    no_outbound.assert_no_blocked_attempts()


def test_the_rendered_messages_are_counted_with_role_overhead() -> None:
    text = "".join(message.content for message in MESSAGES)
    whole = litellm_common.count_message_tokens(OPENAI_MODEL, MESSAGES, provider="openai")
    raw = litellm_common.count_message_tokens(
        OPENAI_MODEL, [ChatMessage(role="user", content=text)], provider="openai"
    )
    assert whole.tokens > raw.tokens  # three messages carry more overhead than one


@pytest.mark.parametrize(
    ("model", "provider", "fallback"),
    [
        # OpenAI models are counted with OpenAI's own tiktoken encoding: no fallback.
        (OPENAI_MODEL, "openai", False),
        ("openai/not-a-real-model", "openai", False),
        # LiteLLM bundles the DeepSeek tokenizer: no fallback.
        (DEEPSEEK_MODEL, "baseten", False),
        # No tokenizer for GLM: LiteLLM falls back to tiktoken. Recorded, not an error.
        (GLM_MODEL, "baseten", True),
    ],
)
def test_tokenizer_fallback_is_detected(model: str, provider: str, fallback: bool) -> None:
    count = litellm_common.count_message_tokens(model, MESSAGES, provider=provider)
    assert count.tokenizer_fallback is fallback
    assert count.tokens > 0


def test_a_failing_count_is_internal_error_without_request_content(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def broken(**_: object) -> int:
        raise RuntimeError("tokenizer broke on: secret candidate text")

    monkeypatch.setattr(litellm_common.litellm, "token_counter", broken)
    with pytest.raises(AdapterError) as raised:
        litellm_common.count_message_tokens(OPENAI_MODEL, MESSAGES, provider="openai")
    assert raised.value.code == "internal_error"
    assert "secret" not in str(raised.value)


def test_model_window_of_the_default_models() -> None:
    assert litellm_common.model_window(OPENAI_MODEL) == ModelWindow(
        max_input_tokens=272_000, max_output_tokens=128_000
    )
    assert litellm_common.model_window(DEEPSEEK_MODEL) == ModelWindow(
        max_input_tokens=1_048_576, max_output_tokens=262_144
    )


def test_model_window_is_unknown_for_a_model_the_map_does_not_know() -> None:
    assert litellm_common.model_window("openai/not-a-real-model") == ModelWindow()


def test_model_window_without_max_input_tokens_reports_it_unknown() -> None:
    # Reported in REA-24: the pinned map has no max_input_tokens for some Baseten models.
    assert litellm_common.model_window(GLM_MODEL).max_input_tokens is None


# --- Adapters --------------------------------------------------------------------------


def test_the_adapters_count_and_look_up_their_prefixed_model() -> None:
    openai = OpenAIAdapter(key_provider=_no_key)
    baseten = BasetenAdapter(key_provider=_no_key)
    assert openai.count_tokens("gpt-5.4-mini", MESSAGES) == (
        litellm_common.count_message_tokens(OPENAI_MODEL, MESSAGES, provider="openai")
    )
    assert baseten.count_tokens("zai-org/GLM-5", MESSAGES).tokenizer_fallback is True
    assert openai.model_window("gpt-5.4-mini").max_input_tokens == 272_000
    assert baseten.model_window("deepseek-ai/DeepSeek-V4.1-Flash-1017").max_input_tokens == (
        1_048_576
    )


# --- Fake adapter ----------------------------------------------------------------------


def test_the_fake_counts_deterministically_and_says_it_is_a_fake() -> None:
    fake = FakeLlmAdapter("openai", script=[])
    first = fake.count_tokens("any-model", MESSAGES)
    assert first == fake.count_tokens("any-model", MESSAGES)
    assert first.estimator == "fake"
    assert first.tokenizer_fallback is False
    # ceil(chars / 4) plus 4 per message.
    expected = sum(-(-len(m.content) // 4) + 4 for m in MESSAGES)
    assert first.tokens == expected


def test_the_fake_window_is_scripted_with_a_default() -> None:
    assert FakeLlmAdapter("openai", script=[]).model_window("m") == FAKE_MODEL_WINDOW
    assert ModelWindow(max_input_tokens=128_000, max_output_tokens=16_384) == FAKE_MODEL_WINDOW
    unknown = FakeLlmAdapter("openai", script=[], window=ModelWindow())
    assert unknown.model_window("m") == ModelWindow()


# --- Gateway ---------------------------------------------------------------------------

CONFIG = ModelConfig(fast="fast-model", balanced="balanced-model", quality="quality-model")


def _gateway() -> LlmGateway:
    return LlmGateway(
        "openai", FakeLlmAdapter("openai", script=[FakeStream.ok("x")]), model_config=CONFIG
    )


def test_the_gateway_counts_and_looks_up_the_sessions_models() -> None:
    gateway = _gateway()
    count = gateway.count_input_tokens(model="fast-model", messages=MESSAGES)
    assert isinstance(count, TokenCount)
    assert count.estimator == "fake"
    assert gateway.model_window("balanced-model") == FAKE_MODEL_WINDOW


@pytest.mark.parametrize("model", ["another-model", ""])
def test_the_gateway_refuses_a_model_outside_the_session(model: str) -> None:
    gateway = _gateway()
    with pytest.raises(LlmError) as counted:
        gateway.count_input_tokens(model=model, messages=MESSAGES)
    with pytest.raises(LlmError) as looked_up:
        gateway.model_window(model)
    assert counted.value.code == looked_up.value.code == "internal_error"
