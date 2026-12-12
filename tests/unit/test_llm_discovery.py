"""Model discovery (M07 D6; REA-77), with fixture responses and no network.

Every behaviour test is parameterized per provider (``CASES``): M07a adds a case
for ``anthropic`` and ``gemini`` instead of new test code. The provider is
answered by ``httpx.MockTransport``, which records each request it gets.
"""

import json
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from app.config import Settings
from app.llm.contracts import ModelCapabilities, ModelWindow
from app.llm.discovery import (
    CACHE_TTL_SECONDS,
    DISCOVERY_TIMEOUT_SECONDS,
    MAX_PAGES,
    MODEL_LIST_URLS,
    DiscoveryError,
    ModelDiscoveryService,
)
from app.llm.gateway import ModelMetadata
from app.settings.credentials import CredentialStore
from tests.conftest import SENTINEL_DATABASE_URL

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "discovery"
KEY = "SENTINEL-discovery-key-0123456789abcdef"


@dataclass(frozen=True)
class Case:
    provider: str
    host: str
    default_model: str
    # The visible models of the two fixture pages, sorted.
    visible: tuple[str, ...]
    # What a non-auth failure gives: an error code, or the default model only (D6, S5).
    falls_back_to_default: bool


CASES = [
    Case(
        "openai",
        "api.openai.com",
        "gpt-5.4-mini",
        ("gpt-5.4", "gpt-5.4-mini"),
        falls_back_to_default=False,
    ),
    Case(
        "baseten",
        "inference.baseten.co",
        "deepseek-ai/DeepSeek-V4.1-Flash-1017",
        ("deepseek-ai/DeepSeek-V4.1-Flash-1017", "zai-org/GLM-5"),
        falls_back_to_default=True,
    ),
]
IDS = [case.provider for case in CASES]


def _page(case: Case, n: int) -> dict[str, Any]:
    data: dict[str, Any] = json.loads(
        (FIXTURES / f"{case.provider}_page{n}.json").read_text(encoding="utf-8")
    )
    return data


@dataclass
class Provider:
    """A scripted provider: one handler per request, in order; records every request."""

    handlers: list[Callable[[httpx.Request], httpx.Response]]
    requests: list[httpx.Request] = field(default_factory=list)

    def transport(self) -> httpx.MockTransport:
        def handle(request: httpx.Request) -> httpx.Response:
            self.requests.append(request)
            return self.handlers[min(len(self.requests), len(self.handlers)) - 1](request)

        return httpx.MockTransport(handle)


def _json(body: dict[str, Any], status: int = 200) -> Callable[[httpx.Request], httpx.Response]:
    return lambda request: httpx.Response(status, json=body)


def _paged(case: Case) -> Provider:
    return Provider([_json(_page(case, 1)), _json(_page(case, 2))])


def _all_unverified() -> ModelCapabilities:
    return ModelCapabilities(
        structured_output="unverified",
        tool_calling="unverified",
        tools_with_structured_output="unknown",
        streaming="unverified",
    )


def _describe(
    overrides: dict[str, ModelMetadata] | None = None,
) -> Callable[[str, str], ModelMetadata | None]:
    def describe(provider: str, model: str) -> ModelMetadata | None:
        if overrides and model in overrides:
            return overrides[model]
        return ModelMetadata(
            capabilities=_all_unverified(),
            window=ModelWindow(max_input_tokens=1000, max_output_tokens=100),
            mode=None,
        )

    return describe


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def _settings(**update: Any) -> Settings:
    return Settings(database_url=SENTINEL_DATABASE_URL, **update)


def _service(
    provider: Provider | None,
    *,
    settings: Settings | None = None,
    key: str | None = KEY,
    describe: Callable[[str, str], ModelMetadata | None] | None = None,
    clock: Clock | None = None,
) -> ModelDiscoveryService:
    store = CredentialStore({})
    if key is not None:
        for p in ("openai", "baseten"):
            store.set_memory_key(p, key)
    return ModelDiscoveryService(
        settings or _settings(),
        store,
        transport=provider.transport() if provider is not None else None,
        describe=describe or _describe(),
        clock=clock or Clock(),
    )


# --- Listing --------------------------------------------------------------------------------


@pytest.mark.parametrize("case", CASES, ids=IDS)
async def test_lists_every_page_from_the_providers_host_only(case: Case) -> None:
    provider = _paged(case)
    result = await _service(provider).discover(case.provider)

    assert [m.model_id for m in result.models] == list(case.visible)
    assert len(provider.requests) == 2
    for request in provider.requests:
        assert request.url.host == case.host
        assert request.url.scheme == "https"
        assert str(request.url.copy_with(params=None)) == MODEL_LIST_URLS[case.provider]
        assert request.headers["authorization"] == f"Bearer {KEY}"
        assert request.method == "GET"
        assert request.content == b""  # never any interview content
    # Pagination: the OpenAI list convention, the last id of the previous page.
    assert "after" not in provider.requests[0].url.params
    first_page_last = _page(case, 1)["data"][-1]["id"]
    assert provider.requests[1].url.params["after"] == first_page_last


@pytest.mark.parametrize("case", CASES, ids=IDS)
async def test_one_page_without_has_more_is_one_request(case: Case) -> None:
    provider = Provider([_json(_page(case, 2))])
    result = await _service(provider).discover(case.provider)
    assert len(provider.requests) == 1
    assert len(result.models) == 1


@pytest.mark.parametrize("case", CASES, ids=IDS)
async def test_stops_after_the_page_cap_with_a_warning(case: Case) -> None:
    def endless(request: httpx.Request) -> httpx.Response:
        n = len(provider.requests)
        return httpx.Response(
            200, json={"object": "list", "data": [{"id": f"chat-model-{n}"}], "has_more": True}
        )

    provider = Provider([endless])
    result = await _service(provider).discover(case.provider)
    assert len(provider.requests) == MAX_PAGES == 10
    assert len(result.models) == MAX_PAGES
    assert any("10 pages" in warning for warning in result.warnings)


# --- Hide rules and the merge -----------------------------------------------------------------


@pytest.mark.parametrize("case", CASES, ids=IDS)
async def test_non_chat_models_are_hidden_by_name_and_by_litellm_mode(case: Case) -> None:
    chat_by_name_only = case.visible[0]
    describe = _describe(
        {
            chat_by_name_only: ModelMetadata(
                capabilities=_all_unverified(), window=ModelWindow(), mode="embedding"
            )
        }
    )
    result = await _service(_paged(case), describe=describe).discover(case.provider)
    shown = [m.model_id for m in result.models]
    assert chat_by_name_only not in shown  # hidden by its LiteLLM mode
    for hidden in ("embedding", "image", "tts", "whisper", "transcribe", "realtime", "moderation"):
        assert not any(hidden in m for m in shown)


@pytest.mark.parametrize("case", CASES, ids=IDS)
async def test_a_known_incompatible_model_is_hidden_and_an_optional_gap_only_warns(
    case: Case,
) -> None:
    broken, partial = case.visible
    describe = _describe(
        {
            broken: ModelMetadata(
                capabilities=_all_unverified().model_copy(
                    update={"structured_output": "known_incompatible"}
                ),
                window=ModelWindow(),
                mode="chat",
            ),
            partial: ModelMetadata(
                capabilities=_all_unverified().model_copy(
                    update={
                        "parallel_tool_calls": "known_incompatible",
                        "warnings": ("LiteLLM's model map says streaming is not supported",),
                    }
                ),
                window=ModelWindow(),
                mode="chat",
            ),
        }
    )
    result = await _service(_paged(case), describe=describe).discover(case.provider)
    (shown,) = result.models
    assert shown.model_id == partial
    assert shown.eligible is True
    assert shown.capabilities["parallel_tool_calls"] == "known_incompatible"
    assert shown.warnings == ["LiteLLM's model map says streaming is not supported"]


@pytest.mark.parametrize("case", CASES, ids=IDS)
async def test_each_item_merges_litellm_metadata(case: Case) -> None:
    describe = _describe(
        {
            case.default_model: ModelMetadata(
                capabilities=_all_unverified(),
                window=ModelWindow(max_input_tokens=272_000, max_output_tokens=128_000),
                mode="chat",
            )
        }
    )
    result = await _service(_paged(case), describe=describe).discover(case.provider)
    item = next(m for m in result.models if m.model_id == case.default_model)
    assert item.model_dump() == {
        "model_id": case.default_model,
        "display_name": case.default_model,
        "max_input_tokens": 272_000,
        "max_output_tokens": 128_000,
        "capabilities": {
            "structured_output": "unverified",
            "tool_calling": "unverified",
            "tools_with_structured_output": "unknown",
            "streaming": "unverified",
            "streaming_usage": "unknown",
            "cost_known": "unknown",
            "parallel_tool_calls": "unknown",
        },
        "eligible": True,
        "warnings": [],
    }


@pytest.mark.parametrize("case", CASES, ids=IDS)
async def test_the_real_litellm_merge_runs_offline(case: Case) -> None:
    """The default describe reads the capability records and LiteLLM's bundled map."""
    store = CredentialStore({})
    store.set_memory_key(case.provider, KEY)
    service = ModelDiscoveryService(_settings(), store, transport=_paged(case).transport())
    result = await service.discover(case.provider)
    item = next(m for m in result.models if m.model_id == case.default_model)
    # The seeded records (REA-77) and the A1 reading: never verified, never refused.
    assert item.capabilities["structured_output"] == "unverified"
    assert item.capabilities["tools_with_structured_output"] == "unverified"
    assert item.max_input_tokens is not None


# --- Errors: one attempt, mapped codes ---------------------------------------------------------


AUTH_ERRORS = [
    (401, {"error": {"code": "invalid_api_key"}}, "provider_auth_failed"),
    (403, {"error": {"code": "forbidden"}}, "provider_permission_denied"),
    (429, {"error": {"code": "insufficient_quota"}}, "provider_quota_exhausted"),
]


@pytest.mark.parametrize("case", CASES, ids=IDS)
@pytest.mark.parametrize(("status", "body", "code"), AUTH_ERRORS, ids=["401", "403", "quota"])
async def test_key_problems_are_permanent_errors_for_every_provider(
    case: Case, status: int, body: dict[str, Any], code: str
) -> None:
    provider = Provider([_json(body, status)])
    with pytest.raises(DiscoveryError) as raised:
        await _service(provider).discover(case.provider)
    assert raised.value.code == code
    assert len(provider.requests) == 1  # one attempt, never retried
    assert KEY not in str(raised.value)


def _timeout(request: httpx.Request) -> httpx.Response:
    raise httpx.ReadTimeout("timed out", request=request)


def _refused(request: httpx.Request) -> httpx.Response:
    raise httpx.ConnectError("refused", request=request)


OTHER_FAILURES: list[tuple[str, Callable[[httpx.Request], httpx.Response]]] = [
    ("timeout", _timeout),
    ("connect", _refused),
    ("server-error", _json({"error": {}}, 500)),
    ("rate-limited", _json({"error": {"code": "rate_limit_exceeded"}}, 429)),
    ("not-found", _json({}, 404)),
    ("not-json", lambda request: httpx.Response(200, text="<html>")),
    ("wrong-shape", _json({"models": []})),
]


@pytest.mark.parametrize("case", CASES, ids=IDS)
@pytest.mark.parametrize(("name", "handler"), OTHER_FAILURES, ids=[n for n, _ in OTHER_FAILURES])
async def test_other_failures_are_discovery_failed_or_the_baseten_default(
    case: Case, name: str, handler: Callable[[httpx.Request], httpx.Response]
) -> None:
    provider = Provider([handler])
    service = _service(provider)
    if case.falls_back_to_default:
        result = await service.discover(case.provider)
        assert [m.model_id for m in result.models] == [case.default_model]
        assert len(result.warnings) == 1
        assert "configured model" in result.warnings[0]
    else:
        with pytest.raises(DiscoveryError) as raised:
            await service.discover(case.provider)
        assert raised.value.code == "discovery_failed"
    assert len(provider.requests) == 1  # one attempt


def test_the_request_timeout_and_the_client_options() -> None:
    assert DISCOVERY_TIMEOUT_SECONDS == 10.0
    client = _service(None)._client()
    assert client.trust_env is False
    assert client.timeout == httpx.Timeout(10.0)


@pytest.mark.parametrize("case", CASES, ids=IDS)
async def test_no_key_is_refused_before_any_request(case: Case) -> None:
    provider = _paged(case)
    with pytest.raises(DiscoveryError) as raised:
        await _service(provider, key=None).discover(case.provider)
    assert raised.value.code == "provider_key_missing"
    assert provider.requests == []


@pytest.mark.parametrize("case", CASES, ids=IDS)
async def test_an_env_key_is_used_when_no_ui_key_is_set(case: Case) -> None:
    provider = _paged(case)
    store = CredentialStore({case.provider: SecretStr(KEY)})
    service = ModelDiscoveryService(
        _settings(), store, transport=provider.transport(), describe=_describe()
    )
    await service.discover(case.provider)
    assert provider.requests[0].headers["authorization"] == f"Bearer {KEY}"


# --- Fake mode --------------------------------------------------------------------------------


@pytest.mark.parametrize("case", CASES, ids=IDS)
async def test_fake_mode_lists_the_default_model_without_any_request(case: Case) -> None:
    provider = _paged(case)
    result = await _service(provider, settings=_settings(llm_adapter="fake"), key=None).discover(
        case.provider
    )
    assert provider.requests == []
    assert [m.model_id for m in result.models] == [case.default_model]
    assert result.models[0].capabilities == {}
    assert any("Fake mode" in w for w in result.warnings)


# --- Cache ------------------------------------------------------------------------------------


@pytest.mark.parametrize("case", CASES, ids=IDS)
async def test_the_cache_holds_one_hour_per_provider_and_can_be_cleared(case: Case) -> None:
    clock = Clock()
    service = _service(_paged(case), clock=clock)
    assert service.cached(case.provider) is None
    result = await service.discover(case.provider)
    assert service.cached(case.provider) == result
    assert service.is_discovered(case.provider, case.default_model)
    assert not service.is_discovered(case.provider, "never-listed")
    other = "baseten" if case.provider == "openai" else "openai"
    assert service.cached(other) is None
    assert not service.is_discovered(other, case.default_model)

    clock.now += CACHE_TTL_SECONDS - 1
    assert service.cached(case.provider) == result
    clock.now += 1
    assert service.cached(case.provider) is None  # expired: as if never run

    await service.discover(case.provider)
    service.clear(case.provider)
    assert service.cached(case.provider) is None


def test_the_baseten_list_url_is_the_adapters_base() -> None:
    from app.llm.adapters.baseten import BASETEN_API_BASE

    assert MODEL_LIST_URLS["baseten"] == f"{BASETEN_API_BASE}/models"
    assert MODEL_LIST_URLS["openai"] == "https://api.openai.com/v1/models"
    assert CACHE_TTL_SECONDS == 3600


@pytest.mark.parametrize("case", CASES, ids=IDS)
async def test_a_key_change_during_discovery_keeps_its_result_out_of_the_cache(
    case: Case,
) -> None:
    """A list read with the old key must not outlive the key (D6)."""
    service: ModelDiscoveryService

    def answer_then_change_key(request: httpx.Request) -> httpx.Response:
        service.clear(case.provider)  # what PUT or DELETE of the key does
        return httpx.Response(200, json=_page(case, 2))

    service = _service(Provider([answer_then_change_key]))
    result = await service.discover(case.provider)
    assert result.models  # the caller still gets its answer
    assert service.cached(case.provider) is None
