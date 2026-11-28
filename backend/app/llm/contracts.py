"""Provider-neutral request and result shapes for one LLM call.

Kept deliberately small: M01 extends them (usage, streaming events) when those
are first needed. The models are frozen, so a request cannot be re-pointed at
another provider or model after it is built.
"""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

type Role = Literal["system", "user", "assistant"]
type FinishReason = Literal["stop", "length", "error"]


class _Contract(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class ChatMessage(_Contract):
    role: Role
    content: str


class LlmRequest(_Contract):
    provider: str = Field(min_length=1)
    model: str = Field(min_length=1)
    messages: list[ChatMessage] = Field(min_length=1)


class LlmResult(_Contract):
    provider: str = Field(min_length=1)
    model: str = Field(min_length=1)
    text: str
    finish_reason: FinishReason
