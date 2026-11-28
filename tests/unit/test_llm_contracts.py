"""Shape of the AI boundary contracts and errors (``app.llm.contracts`` / ``errors``)."""

import copy
import pickle
from collections.abc import Callable

import pytest
from pydantic import ValidationError

from app.llm.contracts import ChatMessage, LlmRequest, LlmResult
from app.llm.errors import AdapterError, LlmError, ProviderMismatchError


def _request() -> LlmRequest:
    return LlmRequest(
        provider="fake",
        model="fake-model",
        messages=[ChatMessage(role="user", content="hello")],
    )


@pytest.mark.parametrize("role", ["system", "user", "assistant"])
def test_chat_message_accepts_the_three_roles(role: str) -> None:
    assert ChatMessage(role=role, content="x").role == role  # type: ignore[arg-type]


@pytest.mark.parametrize("role", ["tool", "developer", "USER", ""])
def test_chat_message_rejects_other_roles(role: str) -> None:
    with pytest.raises(ValidationError):
        ChatMessage(role=role, content="x")  # type: ignore[arg-type]


@pytest.mark.parametrize("finish_reason", ["stop", "length", "error"])
def test_result_accepts_the_three_finish_reasons(finish_reason: str) -> None:
    result = LlmResult(provider="fake", model="m", text="t", finish_reason=finish_reason)  # type: ignore[arg-type]
    assert result.finish_reason == finish_reason


def test_result_rejects_unknown_finish_reason() -> None:
    with pytest.raises(ValidationError):
        LlmResult(provider="fake", model="m", text="t", finish_reason="tool_calls")  # type: ignore[arg-type]


@pytest.mark.parametrize("field", ["provider", "model"])
def test_request_requires_non_empty_provider_and_model(field: str) -> None:
    values = {"provider": "fake", "model": "m", "messages": [ChatMessage(role="user", content="x")]}
    values[field] = ""
    with pytest.raises(ValidationError):
        LlmRequest.model_validate(values)


def test_request_requires_at_least_one_message() -> None:
    with pytest.raises(ValidationError):
        LlmRequest(provider="fake", model="m", messages=[])


def test_contracts_are_frozen() -> None:
    request = _request()
    with pytest.raises(ValidationError):
        request.model = "other-model"  # type: ignore[misc]
    with pytest.raises(ValidationError):
        request.messages[0].content = "changed"  # type: ignore[misc]
    result = LlmResult(provider="fake", model="m", text="t", finish_reason="stop")
    with pytest.raises(ValidationError):
        result.text = "changed"  # type: ignore[misc]


def test_contracts_reject_unknown_fields() -> None:
    with pytest.raises(ValidationError):
        LlmResult.model_validate(
            {"provider": "fake", "model": "m", "text": "t", "finish_reason": "stop", "usage": {}}
        )


@pytest.mark.parametrize("kind", ["transient", "permanent", "invalid_request"])
def test_llm_error_carries_its_kind(kind: str) -> None:
    error = LlmError("safe message", kind=kind)  # type: ignore[arg-type]
    assert error.kind == kind
    assert str(error) == "safe message"


def test_llm_error_rejects_an_unknown_kind() -> None:
    with pytest.raises(ValueError, match="kind"):
        LlmError("safe message", kind="sometimes")  # type: ignore[arg-type]


def test_provider_mismatch_is_a_permanent_llm_error() -> None:
    error = ProviderMismatchError(expected="openai", actual="fake")
    assert isinstance(error, LlmError)
    assert error.kind == "permanent"
    assert "openai" in str(error)
    assert "fake" in str(error)


@pytest.mark.parametrize("kind", ["transient", "permanent", "invalid_request"])
def test_adapter_error_is_an_llm_error_of_any_kind(kind: str) -> None:
    error = AdapterError("upstream said no", kind=kind)  # type: ignore[arg-type]
    assert isinstance(error, LlmError)
    assert error.kind == kind


@pytest.mark.parametrize(
    "error",
    [
        LlmError("safe message", kind="transient"),
        AdapterError("upstream said no", kind="invalid_request"),
        ProviderMismatchError(expected="openai", actual="fake"),
    ],
    ids=["llm", "adapter", "mismatch"],
)
@pytest.mark.parametrize(
    "roundtrip",
    [copy.deepcopy, lambda e: pickle.loads(pickle.dumps(e))],  # noqa: S301  # own objects
    ids=["deepcopy", "pickle"],
)
def test_errors_survive_copy_and_pickle(
    error: LlmError, roundtrip: Callable[[LlmError], LlmError]
) -> None:
    """State copies and checkpoints must not turn an LlmError into a TypeError."""
    copied = roundtrip(error)
    assert type(copied) is type(error)
    assert copied.kind == error.kind
    assert str(copied) == str(error)
