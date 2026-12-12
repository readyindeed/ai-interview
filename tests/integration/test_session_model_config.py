"""``POST /api/sessions`` with ``model_config`` (M07 D7, A2, A5; REA-77).

Real PostgreSQL; the provider's model list is an ``httpx.MockTransport``, so no
test reaches a provider. Capabilities come from the capability records and
LiteLLM's bundled map (offline), except where a test replaces them to get a
``known_incompatible`` model, which no V1 record holds.
"""

import uuid
from typing import Any

import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings
from app.factory import create_app
from app.interview import service
from app.interview.models import InterviewSession
from app.llm.contracts import ModelCapabilities
from tests.conftest import serve
from tests.content_fixtures import SCENARIO_ID
from tests.integration.interview_fixtures import fake_mode

MUTATION = {"Origin": "http://127.0.0.1:8000", "X-App-Request": "1"}
KEY = "SENTINEL-session-models-key-0123456789abcdef"
BASETEN_DEFAULT = "deepseek-ai/DeepSeek-V4.1-Flash-1017"
LISTED = {
    "openai": ["gpt-5.4-mini", "gpt-5.4"],
    "baseten": [BASETEN_DEFAULT, "zai-org/GLM-5"],
}


def _provider_lists(request: httpx.Request) -> httpx.Response:
    provider = "openai" if request.url.host == "api.openai.com" else "baseten"
    return httpx.Response(
        200, json={"object": "list", "data": [{"id": m} for m in LISTED[provider]]}
    )


def _live(settings: Settings) -> Settings:
    """The litellm adapter with both keys from the environment; nothing is called."""
    return Settings(
        database_url=settings.database_url,
        openai_api_key=SecretStr(KEY),
        baseten_api_key=SecretStr(KEY),
    )


def _app(settings: Settings) -> Any:
    return create_app(settings, discovery_transport=httpx.MockTransport(_provider_lists))


async def _create(
    client: httpx.AsyncClient, provider: str, model_config: dict[str, str] | None = None
) -> httpx.Response:
    body: dict[str, Any] = {"scenario_id": SCENARIO_ID, "provider": provider}
    if model_config is not None:
        body["model_config"] = model_config
    return await client.post("/api/sessions", json=body, headers=MUTATION)


async def _discover(client: httpx.AsyncClient, provider: str) -> None:
    response = await client.post(
        f"/api/settings/providers/{provider}/models/discover", headers=MUTATION
    )
    assert response.status_code == 200, response.text


def _refused(response: httpx.Response) -> tuple[int, str]:
    return response.status_code, response.json()["error"]["code"]


async def _stored(
    sessionmaker: async_sessionmaker[AsyncSession], session_id: str
) -> dict[str, Any]:
    async with sessionmaker() as db:
        row = (
            await db.execute(
                select(InterviewSession).where(InterviewSession.id == uuid.UUID(session_id))
            )
        ).scalar_one()
    stored: dict[str, Any] = row.model_config
    return stored


# --- Defaults ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("provider", "default"), [("openai", "gpt-5.4-mini"), ("baseten", BASETEN_DEFAULT)]
)
async def test_defaults_apply_when_model_config_is_omitted(
    sessionmaker: async_sessionmaker[AsyncSession],
    test_settings: Settings,
    provider: str,
    default: str,
) -> None:
    async with serve(_app(_live(test_settings))) as client:
        created = await _create(client, provider)
        assert created.status_code == 201, created.text
        body = created.json()
        read = await client.get(f"/api/sessions/{body['id']}")
    assert body["model_config"] == {"fast": default, "balanced": default, "quality": default}
    # Nothing is verified in V1: the session runs on unverified or unknown
    # capabilities and says so (D5).
    assert body["capability_warnings"]
    assert read.json()["session"]["capability_warnings"] == body["capability_warnings"]

    stored = await _stored(sessionmaker, body["id"])
    assert stored["schema_version"] == 2
    snapshot = stored["capability_snapshot"]
    assert snapshot["litellm_version"] == "1.111.0"
    assert snapshot["warnings"] == body["capability_warnings"]
    assert snapshot["profiles"]["fast"] == {
        "model": default,
        "capabilities": {
            "tool_calling": "unverified",
            "structured_output": "unverified",
            "tools_with_structured_output": "unverified",
        },
    }
    assert set(snapshot["profiles"]["balanced"]["capabilities"]) == {"streaming"}
    assert set(snapshot["profiles"]["quality"]["capabilities"]) == {"structured_output"}


async def test_fake_mode_stores_an_unchecked_snapshot(
    sessionmaker: async_sessionmaker[AsyncSession], test_settings: Settings
) -> None:
    async with serve(_app(fake_mode(test_settings))) as client:
        created = await _create(client, "openai")
    assert created.status_code == 201
    assert created.json()["capability_warnings"] == []
    snapshot = (await _stored(sessionmaker, created.json()["id"]))["capability_snapshot"]
    assert snapshot["litellm_version"] is None
    assert {p: s["capabilities"] for p, s in snapshot["profiles"].items()} == {
        "fast": {},
        "balanced": {},
        "quality": {},
    }


# --- Discovered models ----------------------------------------------------------------------------


async def test_a_discovered_unverified_model_is_accepted_with_a_stored_warning(
    sessionmaker: async_sessionmaker[AsyncSession], test_settings: Settings
) -> None:
    async with serve(_app(_live(test_settings))) as client:
        await _discover(client, "openai")
        created = await _create(client, "openai", {"quality": "gpt-5.4"})
    assert created.status_code == 201, created.text
    body = created.json()
    # Missing fields use the provider's default model (D7).
    assert body["model_config"] == {
        "fast": "gpt-5.4-mini",
        "balanced": "gpt-5.4-mini",
        "quality": "gpt-5.4",
    }
    assert any(w.startswith("Quality (gpt-5.4):") for w in body["capability_warnings"])
    stored = await _stored(sessionmaker, body["id"])
    assert stored["capability_snapshot"]["profiles"]["quality"]["model"] == "gpt-5.4"
    assert stored["quality"] == "gpt-5.4"


async def test_an_undiscovered_model_is_refused(
    sessionmaker: async_sessionmaker[AsyncSession], test_settings: Settings
) -> None:
    async with serve(_app(_live(test_settings))) as client:
        before = await _create(client, "openai", {"fast": "gpt-5.4"})  # discovery not run
        await _discover(client, "openai")
        unknown = await _create(client, "openai", {"fast": "gpt-9-imaginary"})
    assert _refused(before) == (422, "model_not_discovered")
    assert _refused(unknown) == (422, "model_not_discovered")


async def test_mixed_providers_are_refused(
    sessionmaker: async_sessionmaker[AsyncSession], test_settings: Settings
) -> None:
    async with serve(_app(_live(test_settings))) as client:
        await _discover(client, "baseten")
        # A Baseten model in an OpenAI session: only the session provider's list counts.
        listed_elsewhere = await _create(client, "openai", {"balanced": "zai-org/GLM-5"})
        # A LiteLLM provider prefix routes elsewhere: refused, never stripped (D1).
        prefixed = await _create(client, "baseten", {"fast": f"openai/{'gpt-5.4-mini'}"})
        vertex = await _create(client, "openai", {"quality": "vertex_ai/gemini-pro"})
    assert _refused(listed_elsewhere) == (422, "model_not_discovered")
    assert _refused(prefixed) == (422, "provider_not_supported")
    assert _refused(vertex) == (422, "provider_not_supported")


@pytest.mark.parametrize(
    "model_config",
    [
        {"fast": ""},
        {"fast": "has space"},
        {"fast": "a/b/c"},
        {"fast": "x" * 129},
        {"fast": 3},
        {"other": "gpt-5.4"},
    ],
)
async def test_a_malformed_model_config_is_a_validation_error(
    sessionmaker: async_sessionmaker[AsyncSession],
    test_settings: Settings,
    model_config: dict[str, Any],
) -> None:
    async with serve(_app(_live(test_settings))) as client:
        response = await _create(client, "openai", model_config)
    assert _refused(response) == (422, "validation_error")


async def test_a_known_incompatible_model_is_refused_and_nothing_is_stored(
    sessionmaker: async_sessionmaker[AsyncSession],
    test_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No V1 record is ``known_incompatible``, so the lookup is replaced for one model."""
    real = service.model_capabilities

    def lookup(settings: Settings, provider: str, model: str) -> ModelCapabilities | None:
        if model == "gpt-5.4":
            return ModelCapabilities(streaming="known_incompatible")
        return real(settings, provider, model)

    monkeypatch.setattr(service, "model_capabilities", lookup)
    async with serve(_app(_live(test_settings))) as client:
        await _discover(client, "openai")
        # Streaming is the Balanced profile's requirement only (D5).
        refused = await _create(client, "openai", {"balanced": "gpt-5.4"})
        accepted = await _create(client, "openai", {"quality": "gpt-5.4"})
    assert _refused(refused) == (422, "model_capability_missing")
    assert accepted.status_code == 201
    async with sessionmaker() as db:
        rows = (await db.execute(select(InterviewSession))).scalars().all()
    assert [r.id for r in rows] == [uuid.UUID(accepted.json()["id"])]


# --- Old rows ---------------------------------------------------------------------------------


async def test_a_v1_model_config_stays_readable(
    sessionmaker: async_sessionmaker[AsyncSession], test_settings: Settings
) -> None:
    """A5: a session stored before REA-77 has no schema version and no snapshot."""
    async with serve(_app(fake_mode(test_settings))) as client:
        created = await _create(client, "openai")
        session_id = created.json()["id"]
        async with sessionmaker() as db, db.begin():
            row = await db.get(InterviewSession, uuid.UUID(session_id))
            assert row is not None
            row.model_config = {"fast": "m", "balanced": "m", "quality": "m"}
        read = await client.get(f"/api/sessions/{session_id}")
    assert read.status_code == 200
    session = read.json()["session"]
    assert session["model_config"] == {"fast": "m", "balanced": "m", "quality": "m"}
    assert session["capability_warnings"] == []
    config = await service.load_llm_config(sessionmaker, uuid.UUID(session_id))
    assert config.model_config.balanced == "m"
