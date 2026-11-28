"""Check 2: an offline LiteLLM completion with ``mock_response``."""

import litellm

MESSAGES = [{"role": "user", "content": "Design a URL shortener."}]


async def test_mock_completion_returns_the_mocked_text_and_usage() -> None:
    response = await litellm.acompletion(
        model="openai/gpt-4o-mini",
        messages=MESSAGES,
        mock_response="Let us start with requirements.",
        num_retries=0,
    )
    usage = response.usage.model_dump()
    print(f"EVIDENCE litellm mock usage: {usage}")
    print(f"EVIDENCE litellm mock finish_reason: {response.choices[0].finish_reason}")
    assert response.choices[0].message.content == "Let us start with requirements."
    assert response.choices[0].finish_reason == "stop"
    for field in ("prompt_tokens", "completion_tokens", "total_tokens"):
        assert isinstance(usage[field], int)


async def test_mock_streaming_yields_the_text_in_order() -> None:
    text = "one two three four"
    stream = await litellm.acompletion(
        model="openai/gpt-4o-mini",
        messages=MESSAGES,
        mock_response=text,
        stream=True,
        num_retries=0,
    )
    pieces = [chunk.choices[0].delta.content or "" async for chunk in stream]
    print(f"EVIDENCE litellm mock stream pieces: {pieces}")
    assert "".join(pieces) == text
