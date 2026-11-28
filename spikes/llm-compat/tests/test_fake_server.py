"""The loopback OpenAI-compatible server used to count retry attempts."""

import json
import urllib.error
import urllib.request

import pytest

from spike.fake_server import FakeOpenAIServer


def _post(url: str, body: dict[str, object]) -> tuple[int, dict[str, object]]:
    request = urllib.request.Request(  # noqa: S310  # loopback http URL built by the test
        url, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"}
    )
    try:
        with urllib.request.urlopen(request) as response:  # noqa: S310
            return response.status, json.loads(response.read())
    except urllib.error.HTTPError as error:
        return error.code, json.loads(error.read())


def test_listens_on_loopback_only() -> None:
    with FakeOpenAIServer() as server:
        assert server.base_url.startswith("http://127.0.0.1:")
        assert server.base_url.endswith("/v1")


def test_answers_chat_completions_and_counts_them() -> None:
    with FakeOpenAIServer(reply="pong") as server:
        status, body = _post(f"{server.base_url}/chat/completions", {"model": "m", "messages": []})
    assert status == 200
    assert body["choices"][0]["message"]["content"] == "pong"  # type: ignore[index]
    assert body["model"] == "m"
    assert server.attempts == 1


@pytest.mark.parametrize("status", [429, 500, 503])
def test_fails_the_first_n_attempts_then_succeeds(status: int) -> None:
    with FakeOpenAIServer(fail_first=2, fail_status=status) as server:
        url = f"{server.base_url}/chat/completions"
        assert _post(url, {"model": "m"})[0] == status
        assert _post(url, {"model": "m"})[0] == status
        assert _post(url, {"model": "m"})[0] == 200
    assert server.attempts == 3
