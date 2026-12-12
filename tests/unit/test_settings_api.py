"""Provider key routes (REA-51): status only, format checks, CSRF, no echo, no network."""

import io
import json
import logging
from collections.abc import Iterator
from typing import Any

import httpx
import pytest
import structlog
from fastapi import APIRouter, FastAPI, Request

from app.config import Settings
from app.factory import create_app
from app.observability.logging import configure_logging, known_secrets
from app.readiness import ReadinessResult
from tests.conftest import SENTINEL_DATABASE_URL, SENTINEL_SECRET, serve
from tests.outbound_guard import OutboundGuard

ORIGIN = "http://127.0.0.1:8000"
MUTATION = {"Origin": ORIGIN, "X-App-Request": "1"}
PUT_KEY = "SENTINEL-put-key-0123456789abcdefABCDEF"
ENV_KEY = "sk-SENTINEL-env-openai-0123456789abcd"
ENV_BASETEN_KEY = "SENTINEL-env-baseten-0123456789abcdef"

logger = structlog.stdlib.get_logger(__name__)


@pytest.fixture(autouse=True)
def _clean_registry() -> Iterator[None]:
    known_secrets.clear()
    yield
    known_secrets.clear()


async def _ready() -> ReadinessResult:
    return ReadinessResult(ready=True)


def _settings(**update: Any) -> Settings:
    return Settings(database_url=SENTINEL_DATABASE_URL, **update)


def _app(settings: Settings) -> FastAPI:
    return create_app(settings, readiness_check=_ready)


def _key_url(provider: str = "openai") -> str:
    return f"/api/settings/providers/{provider}/key"


async def _put(client: httpx.AsyncClient, key: Any, provider: str = "openai") -> httpx.Response:
    return await client.put(_key_url(provider), json={"api_key": key}, headers=MUTATION)


def _by_provider(response: httpx.Response) -> dict[str, dict[str, Any]]:
    assert response.status_code == 200
    return {item["provider"]: item for item in response.json()}


def _assert_error(response: httpx.Response, status: int, code: str) -> None:
    assert response.status_code == status
    assert response.json()["error"]["code"] == code


# --- GET status -----------------------------------------------------------------------


async def test_status_without_keys() -> None:
    async with serve(_app(_settings(llm_adapter="fake"))) as client:
        response = await client.get("/api/settings/providers")
    assert response.json() == [
        {
            "provider": "openai",
            "key_configured": False,
            "key_required": False,  # fake mode never calls a provider (REA-86)
            "key_source": None,
            "models": {
                "fast": "gpt-5.4-mini",
                "balanced": "gpt-5.4-mini",
                "quality": "gpt-5.4-mini",
            },
            "capability_status": None,
        },
        {
            "provider": "baseten",
            "key_configured": False,
            "key_required": False,  # fake mode never calls a provider (REA-86)
            "key_source": None,
            "models": {
                "fast": "deepseek-ai/DeepSeek-V4.1-Flash-1017",
                "balanced": "deepseek-ai/DeepSeek-V4.1-Flash-1017",
                "quality": "deepseek-ai/DeepSeek-V4.1-Flash-1017",
            },
            "capability_status": None,
        },
    ]


async def test_status_reports_env_keys_and_the_capability_of_both_models() -> None:
    settings = _settings(openai_api_key=ENV_KEY, baseten_api_key=ENV_BASETEN_KEY)
    async with serve(_app(settings)) as client:
        status = _by_provider(await client.get("/api/settings/providers"))
    assert status["openai"]["key_source"] == "env"
    assert status["openai"]["key_configured"] is True
    # M07 A1 (was ``verified``): the worst status among the required capabilities.
    assert status["openai"]["capability_status"] == "unverified"
    assert status["baseten"]["key_source"] == "env"
    assert status["baseten"]["capability_status"] == "unverified"  # REA-76
    # REA-86: real mode needs a key before a session can start.
    assert status["openai"]["key_required"] is True
    assert status["baseten"]["key_required"] is True


async def test_baseten_without_a_model_reports_no_models() -> None:
    async with serve(_app(_settings(baseten_model=None))) as client:
        status = _by_provider(await client.get("/api/settings/providers"))
    assert status["baseten"]["models"] is None
    assert status["baseten"]["capability_status"] is None


async def test_baseten_model_is_reported_when_configured() -> None:
    async with serve(_app(_settings(baseten_model="org/model-x"))) as client:
        status = _by_provider(await client.get("/api/settings/providers"))
    assert status["baseten"]["models"] == {
        "fast": "org/model-x",
        "balanced": "org/model-x",
        "quality": "org/model-x",
    }


# --- PUT and DELETE --------------------------------------------------------------------


async def test_put_key_is_reported_as_memory_and_delete_falls_back_to_env() -> None:
    async with serve(_app(_settings(openai_api_key=ENV_KEY, llm_adapter="fake"))) as client:
        put = await _put(client, PUT_KEY)
        after_put = _by_provider(await client.get("/api/settings/providers"))
        delete = await client.delete(_key_url(), headers=MUTATION)
        after_delete = _by_provider(await client.get("/api/settings/providers"))
    assert put.status_code == 204 and put.content == b""
    assert after_put["openai"]["key_source"] == "memory"
    assert delete.status_code == 204 and delete.content == b""
    assert after_delete["openai"]["key_source"] == "env"


async def test_a_new_app_instance_forgets_the_memory_key() -> None:
    settings = _settings(openai_api_key=ENV_KEY, llm_adapter="fake")
    async with serve(_app(settings)) as client:
        assert (await _put(client, PUT_KEY)).status_code == 204
    async with serve(_app(settings)) as client:
        status = _by_provider(await client.get("/api/settings/providers"))
    assert status["openai"]["key_source"] == "env"
    no_env = _settings(llm_adapter="fake")
    async with serve(_app(no_env)) as client:
        status = _by_provider(await client.get("/api/settings/providers"))
    assert status["openai"]["key_source"] is None


async def test_the_gateway_key_provider_sees_the_put_key() -> None:
    app = _app(_settings(llm_adapter="fake"))
    async with serve(app) as client:
        await _put(client, PUT_KEY, provider="baseten")
        assert app.state.credentials.key_provider("baseten")() == PUT_KEY


@pytest.mark.parametrize("method", ["put", "delete"])
async def test_unknown_provider_is_404_without_echo(method: str) -> None:
    async with serve(_app(_settings(llm_adapter="fake"))) as client:
        if method == "put":
            response = await _put(client, PUT_KEY, provider="anthropic-xyz")
        else:
            response = await client.delete(_key_url("anthropic-xyz"), headers=MUTATION)
    _assert_error(response, 404, "unknown_provider")
    assert "anthropic-xyz" not in response.text
    assert PUT_KEY not in response.text


INVALID_KEYS = {
    "too_short": "SENTINEL-short-19ch",  # 19 characters
    "too_long": "SENTINEL-long-" + "x" * 499,  # 513 characters
    "inner_space": "SENTINEL-has space-0123456789",
    "trailing_newline": "SENTINEL-newline-0123456789\n",
    # REA-116: the characters a copy-paste or a CRLF file leaves behind.
    "trailing_carriage_return": "SENTINEL-return-0123456789\r",
    "trailing_crlf": "SENTINEL-crlf-0123456789abc\r\n",
    "nul": "SENTINEL-nul-0123456789abcd\x00",
    "tab": "SENTINEL-tab\t-0123456789abcdef",
    "non_ascii": "SENTINEL-nonascii-ü-0123456789",
    "control_char": "SENTINEL-ctrl-\x07-0123456789ab",
}


def test_invalid_key_lengths_are_what_they_claim() -> None:
    assert len(INVALID_KEYS["too_short"]) == 19
    assert len(INVALID_KEYS["too_long"]) == 513


@pytest.mark.parametrize("name", INVALID_KEYS)
async def test_invalid_key_format_is_422_without_echo(
    name: str, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    key = INVALID_KEYS[name]
    async with serve(_app(_settings(llm_adapter="fake"))) as client:
        response = await _put(client, key)
        status = _by_provider(await client.get("/api/settings/providers"))
    _assert_error(response, 422, "invalid_api_key_format")
    assert "SENTINEL" not in response.text
    assert "SENTINEL" not in caplog.text
    assert status["openai"]["key_source"] is None


@pytest.mark.parametrize("boundary", [20, 512])
async def test_boundary_lengths_are_accepted(boundary: int) -> None:
    key = ("SENTINEL-" + "k" * 600)[:boundary]
    async with serve(_app(_settings(llm_adapter="fake"))) as client:
        assert (await _put(client, key)).status_code == 204


@pytest.mark.parametrize(
    "body",
    [{}, {"api_key": 12345678901234567890}, {"api_key": None}, {"key": PUT_KEY}, [PUT_KEY]],
)
async def test_malformed_bodies_are_422_without_echo(body: Any) -> None:
    async with serve(_app(_settings(llm_adapter="fake"))) as client:
        response = await client.put(_key_url(), json=body, headers=MUTATION)
    assert response.status_code == 422
    assert PUT_KEY not in response.text
    assert "12345678901234567890" not in response.text


async def test_extra_fields_are_rejected() -> None:
    async with serve(_app(_settings(llm_adapter="fake"))) as client:
        response = await client.put(
            _key_url(), json={"api_key": PUT_KEY, "persist": True}, headers=MUTATION
        )
    assert response.status_code == 422
    assert PUT_KEY not in response.text


# --- CSRF (M00 D7) -----------------------------------------------------------------------


@pytest.mark.parametrize(
    "headers",
    [
        {"Origin": ORIGIN},
        {"X-App-Request": "1"},
        {"Origin": "http://evil.example", "X-App-Request": "1"},
    ],
    ids=["no_app_request_header", "no_origin", "bad_origin"],
)
@pytest.mark.parametrize("method", ["PUT", "DELETE"])
async def test_unsafe_routes_reject_missing_csrf_headers(
    method: str, headers: dict[str, str]
) -> None:
    app = _app(_settings(llm_adapter="fake"))
    async with serve(app) as client:
        response = await client.request(
            method, _key_url(), json={"api_key": PUT_KEY}, headers=headers
        )
        status = _by_provider(await client.get("/api/settings/providers"))
    assert response.status_code == 403
    assert response.json()["error"]["code"] in {"csrf_rejected", "forbidden_origin"}
    assert status["openai"]["key_source"] is None


# --- No network ---------------------------------------------------------------------------


async def test_put_and_get_make_no_outbound_connection(no_outbound: OutboundGuard) -> None:
    async with serve(_app(_settings())) as client:  # the litellm adapter, not fake
        assert (await _put(client, PUT_KEY)).status_code == 204
        status = _by_provider(await client.get("/api/settings/providers"))
    assert status["openai"]["capability_status"] == "unverified"  # M07 A1 (was verified)


# --- Sentinel: the key never comes back, in responses or logs --------------------------------


def _probe_app(settings: Settings) -> FastAPI:
    """The real app plus a route that logs and raises with the keys in plain text."""
    app = _app(settings)
    router = APIRouter()

    @router.get("/test-only/leak")
    async def leak(request: Request) -> None:
        store = request.app.state.credentials
        logger.info("key_probe", note=f"memory={store.key('openai')} env={ENV_BASETEN_KEY}")
        logging.getLogger("app.test").warning("stdlib %s", store.key("openai"))
        try:
            raise ConnectionError(f"provider said: bad key {store.key('openai')}")
        except ConnectionError as inner:
            raise RuntimeError(f"failed with {ENV_BASETEN_KEY} and {SENTINEL_SECRET}") from inner

    app.include_router(router, prefix="/api")
    return app


@pytest.mark.parametrize("env", ["production", "development"])
async def test_sentinel_keys_never_reach_responses_or_logs(env: str) -> None:
    settings = _settings(
        env=env, log_level="DEBUG", openai_api_key=ENV_KEY, baseten_api_key=ENV_BASETEN_KEY
    )
    app = _probe_app(settings)
    stream = io.StringIO()
    configure_logging(settings, stream=stream)
    bodies: list[str] = []
    async with serve(app) as client:
        for response in [
            await client.get("/api/settings/providers"),
            await _put(client, PUT_KEY),
            await client.get("/api/settings/providers"),
            await client.get("/api/test-only/leak"),
            await _put(client, PUT_KEY + " "),  # invalid: 422
            await client.delete(_key_url(), headers=MUTATION),
            await client.get("/api/settings/providers"),
        ]:
            bodies.append(response.text + json.dumps(dict(response.headers)))
    output = stream.getvalue()
    assert "RuntimeError" in output and "ConnectionError" in output, "the probe logged"
    for secret in (PUT_KEY, ENV_KEY, ENV_BASETEN_KEY, SENTINEL_SECRET, SENTINEL_DATABASE_URL):
        assert all(secret not in body for body in bodies), secret
        assert secret not in output, secret
        # No prefix either: a status shows only whether a key is configured.
        assert all(secret[:12] not in body for body in bodies), secret


def test_the_app_registers_its_settings_secrets_at_creation() -> None:
    _app(_settings(openai_api_key=ENV_KEY))
    assert {SENTINEL_DATABASE_URL, SENTINEL_SECRET, ENV_KEY} <= known_secrets.values()
