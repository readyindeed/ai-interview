"""Check 3: ``ChatLiteLLM`` (langchain-litellm) offline, through ``mock_response``.

``mock_response`` is a public LiteLLM call parameter; ``model_kwargs`` passes it
through unchanged. No LangChain or LiteLLM internals are patched.
"""

import pytest
from langchain_core.messages import AIMessage, AIMessageChunk, HumanMessage
from langchain_litellm import ChatLiteLLM
from pydantic import BaseModel

PROMPT = [HumanMessage(content="Design a URL shortener.")]


def _chat(mock_response: str, **model_kwargs: object) -> ChatLiteLLM:
    return ChatLiteLLM(
        model="openai/gpt-4o-mini",
        max_retries=0,
        model_kwargs={"mock_response": mock_response, "num_retries": 0, **model_kwargs},
    )


class Decision(BaseModel):
    action: str
    confidence: float


async def test_ainvoke_returns_the_mocked_message() -> None:
    message = await _chat("Start with requirements.").ainvoke(PROMPT)
    print(f"EVIDENCE ChatLiteLLM.ainvoke usage_metadata: {message.usage_metadata}")
    print(f"EVIDENCE ChatLiteLLM.ainvoke response_metadata: {message.response_metadata}")
    assert isinstance(message, AIMessage)
    assert message.content == "Start with requirements."


async def test_ainvoke_reports_usage_metadata() -> None:
    message = await _chat("ok").ainvoke(PROMPT)
    assert message.usage_metadata is not None
    assert {"input_tokens", "output_tokens", "total_tokens"} <= set(message.usage_metadata)


async def test_astream_yields_chunks_in_order() -> None:
    text = "one two three four"
    chunks = [chunk async for chunk in _chat(text).astream(PROMPT)]
    contents = [str(chunk.content) for chunk in chunks]
    print(f"EVIDENCE ChatLiteLLM.astream chunks: {contents}")
    print(f"EVIDENCE ChatLiteLLM.astream usage chunks: {[c.usage_metadata for c in chunks]}")
    assert all(isinstance(chunk, AIMessageChunk) for chunk in chunks)
    assert len([c for c in contents if c]) > 1, "expected more than one content chunk"
    assert "".join(contents) == text


async def test_structured_output_json_schema_parses_mocked_json() -> None:
    """Exercises LangChain's parsing only: the mock ignores the schema it is sent."""
    chat = _chat('{"action": "ask_clarifying_question", "confidence": 0.75}')
    decision = await chat.with_structured_output(Decision).ainvoke(PROMPT)
    assert decision == Decision(action="ask_clarifying_question", confidence=0.75)


@pytest.mark.parametrize("bad", ['{"action": "x"}', "not json"])
async def test_structured_output_json_schema_rejects_invalid_output(bad: str) -> None:
    with pytest.raises(Exception) as raised:  # recorded below
        await _chat(bad).with_structured_output(Decision).ainvoke(PROMPT)
    print(f"EVIDENCE invalid structured output raises: {type(raised.value).__name__}")


async def test_structured_output_function_calling_parses_a_mocked_tool_call() -> None:
    """``mock_tool_calls`` is LiteLLM's public mock parameter for tool calls."""
    tool_call = {
        "id": "call_spike",
        "type": "function",
        "function": {
            "name": "Decision",
            "arguments": '{"action": "ask_clarifying_question", "confidence": 0.5}',
        },
    }
    chat = _chat("", mock_tool_calls=[tool_call])
    structured = chat.with_structured_output(Decision, method="function_calling")
    decision = await structured.ainvoke(PROMPT)
    assert decision == Decision(action="ask_clarifying_question", confidence=0.5)
