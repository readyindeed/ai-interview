"""The discovery routes (M07 D6; REA-77): status codes, CSRF, cache clearing, no outbound.

The provider is an ``httpx.MockTransport`` given to ``create_app``; the
``no_outbound`` guard blocks every real connection, so a request that slipped
past the transport would fail the test.
"""

from collections.abc import Callable
from typing import Any

import httpx
import pytest
from fastapi import FastAPI

from app.config import Settings
from app.factory import create_app
from app.readiness import ReadinessResult
from tests.conftest import SENTINEL_DATABASE_URL, serve
from tests.outbound_guard import OutboundGuard

ORIGIN = "http://127.0.0.1:8000"
MUTATION = {"Origin": ORIGIN, "X-App-Request": "1"}
KEY = "SENTINEL-discovery-api-key-0123456789abcdef"
HOSTS = {"openai": "api.openai.com", "baseten": "inference.baseten.co"}
PROVIDERS = sorted(HOSTS)


async def _ready() -> ReadinessResult:
    return ReadinessResult(ready=True)


class Provider:
    def __init__(self, respond: Callable[[httpx.Request], httpx.Response] | None = None) -> None:
        self.requests: list[httpx.Request] = []
        self._respond = respond or (
            lambda request: httpx.Response(
                200, json={"object": "list", "data": [{"id": "chat-model-a"}]}
            )
        )

    def transport(self) -> httpx.MockTransport:
        def handle(request: httpx.Request) -> httpx.Response:
            self.requests.append(request)
            return self._respond(request)

        return httpx.MockTransport(handle)


def _app(provider: Provider, **update: Any) -> FastAPI:
    settings = Settings(database_url=SENTINEL_DATABASE_URL, **update)
    return create_app(settings, readiness_check=_ready, discovery_transport=provider.transport())


def _discover(provider: str) -> str:
    return f"/api/settings/providers/{provider}/models/discover"


def _models(provider: str) -> str:
    return f"/api/settings/providers/{provider}/models"


async def _put_key(client: httpx.AsyncClient, provider: str) -> None:
    response = await client.put(
        f"/api/settings/providers/{provider}/key", json={"api_key": KEY}, headers=MUTATION
    )
    assert response.status_code == 204


@pytest.mark.parametrize("name", PROVIDERS)
async def test_discover_contacts_only_the_selected_providers_host(
    name: str, no_outbound: OutboundGuard
) -> None:
    provider = Provider()
    async with serve(_app(provider)) as client:
        await _put_key(client, name)
        response = await client.post(_discover(name), headers=MUTATION)
    assert response.status_code == 200
    assert {r.url.host for r in provider.requests} == {HOSTS[name]}
    assert no_outbound.blocked == []
    body = response.json()
    assert set(body) == {"provider", "discovered_at", "models", "warnings"}
    assert body["provider"] == name
    assert [m["model_id"] for m in body["models"]] == ["chat-model-a"]
    assert set(body["models"][0]) == {
        "model_id",
        "display_name",
        "max_input_tokens",
        "max_output_tokens",
        "capabilities",
        "eligible",
        "warnings",
    }
    assert KEY not in response.text


@pytest.mark.parametrize("name", PROVIDERS)
async def test_get_reads_the_cache_and_makes_no_outbound_call(
    name: str, no_outbound: OutboundGuard
) -> None:
    provider = Provider()
    async with serve(_app(provider)) as client:
        await _put_key(client, name)
        before = await client.get(_models(name))
        discovered = await client.post(_discover(name), headers=MUTATION)
        count = len(provider.requests)
        after = await client.get(_models(name))
    assert before.status_code == 404
    assert before.json()["error"]["code"] == "discovery_not_run"
    assert after.status_code == 200
    assert after.json() == discovered.json()
    assert len(provider.requests) == count  # GET made no request
    assert no_outbound.blocked == []


@pytest.mark.parametrize("name", PROVIDERS)
@pytest.mark.parametrize("change", ["put", "delete"])
async def test_changing_or_deleting_the_key_clears_that_providers_cache(
    name: str, change: str
) -> None:
    other = next(p for p in PROVIDERS if p != name)
    async with serve(_app(Provider())) as client:
        for p in PROVIDERS:
            await _put_key(client, p)
            assert (await client.post(_discover(p), headers=MUTATION)).status_code == 200
        if change == "put":
            await _put_key(client, name)
        else:
            response = await client.delete(f"/api/settings/providers/{name}/key", headers=MUTATION)
            assert response.status_code == 204
        assert (await client.get(_models(name))).status_code == 404
        assert (await client.get(_models(other))).status_code == 200


async def test_no_key_is_409_and_makes_no_request() -> None:
    provider = Provider()
    async with serve(_app(provider)) as client:
        response = await client.post(_discover("openai"), headers=MUTATION)
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "provider_key_missing"
    assert provider.requests == []


@pytest.mark.parametrize(
    ("status", "body", "code"),
    [
        (401, {}, "provider_auth_failed"),
        (403, {}, "provider_permission_denied"),
        (429, {"error": {"code": "insufficient_quota"}}, "provider_quota_exhausted"),
        (500, {}, "discovery_failed"),
    ],
)
async def test_provider_failures_are_502_with_their_code(
    status: int, body: dict[str, Any], code: str
) -> None:
    provider = Provider(lambda request: httpx.Response(status, json=body))
    async with serve(_app(provider)) as client:
        await _put_key(client, "openai")
        response = await client.post(_discover("openai"), headers=MUTATION)
        cached = await client.get(_models("openai"))
    assert response.status_code == 502
    assert response.json()["error"]["code"] == code
    assert cached.status_code == 404  # a failure caches nothing
    assert KEY not in response.text


async def test_unknown_provider_is_404() -> None:
    async with serve(_app(Provider())) as client:
        post = await client.post(_discover("gemini"), headers=MUTATION)
        get = await client.get(_models("gemini"))
    assert (post.status_code, post.json()["error"]["code"]) == (404, "unknown_provider")
    assert (get.status_code, get.json()["error"]["code"]) == (404, "unknown_provider")


async def test_discover_needs_the_csrf_header() -> None:
    provider = Provider()
    async with serve(_app(provider)) as client:
        await _put_key(client, "openai")
        response = await client.post(_discover("openai"), headers={"Origin": ORIGIN})
    assert response.status_code == 403
    assert provider.requests == []


async def test_fake_mode_discovery_needs_no_key_and_no_request(
    no_outbound: OutboundGuard,
) -> None:
    provider = Provider()
    async with serve(_app(provider, llm_adapter="fake")) as client:
        response = await client.post(_discover("openai"), headers=MUTATION)
    assert response.status_code == 200
    assert [m["model_id"] for m in response.json()["models"]] == ["gpt-5.4-mini"]
    assert provider.requests == []
    assert no_outbound.blocked == []
