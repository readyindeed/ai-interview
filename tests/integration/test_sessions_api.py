"""``POST /api/sessions`` and ``GET /api/sessions/{id}`` (REA-59, M01 D7)."""

import uuid

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings
from app.factory import create_app
from app.interview import service
from tests.conftest import serve
from tests.content_fixtures import SCENARIO_ID
from tests.integration.interview_fixtures import fake_mode

MUTATION = {"Origin": "http://127.0.0.1:8000", "X-App-Request": "1"}
SESSION_FIELDS = {
    "id",
    "scenario_id",
    "scenario_version",
    "provider",
    "model_config",
    # M07 D7 (REA-77), additive: unverified or unknown capabilities of the session.
    "capability_warnings",
    "status",
    "state_version",
    "created_at",
}


async def test_create_and_read_a_session(
    sessionmaker: async_sessionmaker[AsyncSession], test_settings: Settings
) -> None:
    async with serve(create_app(fake_mode(test_settings))) as client:
        created = await client.post(
            "/api/sessions",
            json={"scenario_id": SCENARIO_ID, "provider": "openai"},
            headers=MUTATION,
        )
        assert created.status_code == 201
        body = created.json()
        assert set(body) == SESSION_FIELDS
        assert body["scenario_id"] == SCENARIO_ID
        assert body["provider"] == "openai"
        assert body["status"] == "active"
        assert body["state_version"] == 1
        assert body["model_config"]["balanced"] == "gpt-5.4-mini"

        session_id = uuid.UUID(body["id"])
        begun = await service.begin_turn(
            sessionmaker, session_id=session_id, client_turn_id=uuid.uuid4(), content="hello"
        )
        await service.complete_turn(
            sessionmaker,
            turn_id=begun.turn.id,
            attempt=begun.turn.attempt_count,
            expected_state_version=begun.state_version,
            content="welcome",
        )

        read = await client.get(f"/api/sessions/{session_id}")
    assert read.status_code == 200
    view = read.json()
    assert set(view) == {"session", "messages", "turns", "usage_totals"}
    assert view["session"]["state_version"] == 2
    assert [(m["role"], m["content"]) for m in view["messages"]] == [
        ("candidate", "hello"),
        ("assistant", "welcome"),
    ]
    assert set(view["messages"][0]) == {"id", "turn_id", "role", "content", "created_at"}
    assert view["turns"] == [
        {
            "id": str(begun.turn.id),
            "seq": 1,
            "client_turn_id": str(begun.turn.client_turn_id),
            "status": "completed",
            "attempt_count": 1,
            "error_code": None,
            # M04 D10, additive: the revision frozen at the turn's start (REA-68).
            "canvas_revision_id": str(begun.turn.canvas_revision_id),
        }
    ]
    assert begun.turn.canvas_revision_id is not None
    # No calls yet: nothing used, and nothing unknown (REA-74).
    assert view["usage_totals"] == {
        "input_tokens": 0,
        "output_tokens": 0,
        "cached_input_tokens": 0,
        "estimated_cost_usd": 0.0,
        "incomplete": False,
    }
    # The snapshot (with the reference design) is never part of the response.
    assert "REFDESIGN-CANARY" not in read.text


async def _post(settings: Settings, body: object) -> tuple[int, dict[str, object]]:
    async with serve(create_app(settings)) as client:
        response = await client.post("/api/sessions", json=body, headers=MUTATION)
    return response.status_code, response.json()


async def test_create_session_errors(
    sessionmaker: async_sessionmaker[AsyncSession], test_settings: Settings
) -> None:
    fake = fake_mode(test_settings)
    cases = [
        (fake, {"scenario_id": "nope", "provider": "openai"}, 404, "scenario_not_found"),
        (fake, {"scenario_id": SCENARIO_ID, "provider": "anthropic"}, 422, "validation_error"),
        (fake, {"scenario_id": SCENARIO_ID}, 422, "validation_error"),
        (
            fake,
            {"scenario_id": SCENARIO_ID, "provider": "openai", "extra": 1},
            422,
            "validation_error",
        ),
        (
            test_settings,
            {"scenario_id": SCENARIO_ID, "provider": "openai"},
            409,
            "provider_key_missing",
        ),
        (
            fake_mode(test_settings, baseten_model=None),
            {"scenario_id": SCENARIO_ID, "provider": "baseten"},
            409,
            "model_not_configured",
        ),
    ]
    for settings, body, status, code in cases:
        got_status, got_body = await _post(settings, body)
        assert (got_status, got_body["error"]["code"]) == (status, code), body  # type: ignore[index]


async def test_create_session_needs_the_csrf_header(
    sessionmaker: async_sessionmaker[AsyncSession], test_settings: Settings
) -> None:
    async with serve(create_app(fake_mode(test_settings))) as client:
        response = await client.post(
            "/api/sessions", json={"scenario_id": SCENARIO_ID, "provider": "openai"}
        )
    assert response.status_code == 403


async def test_unknown_or_malformed_session_id(
    sessionmaker: async_sessionmaker[AsyncSession], test_settings: Settings
) -> None:
    async with serve(create_app(fake_mode(test_settings))) as client:
        unknown = await client.get(f"/api/sessions/{uuid.uuid4()}")
        malformed = await client.get("/api/sessions/not-a-uuid")
    assert unknown.status_code == 404
    assert unknown.json()["error"]["code"] == "session_not_found"
    assert malformed.status_code == 422
    assert malformed.json()["error"]["code"] == "validation_error"


async def test_startup_sweep_runs_in_the_lifespan(
    sessionmaker: async_sessionmaker[AsyncSession], test_settings: Settings
) -> None:
    settings = fake_mode(test_settings)
    async with serve(create_app(settings)) as client:
        created = await client.post(
            "/api/sessions",
            json={"scenario_id": SCENARIO_ID, "provider": "openai"},
            headers=MUTATION,
        )
    session_id = uuid.UUID(created.json()["id"])
    await service.begin_turn(
        sessionmaker, session_id=session_id, client_turn_id=uuid.uuid4(), content="hi"
    )

    async with serve(create_app(settings)) as client:  # a "restart"
        view = (await client.get(f"/api/sessions/{session_id}")).json()
    assert [(t["status"], t["error_code"]) for t in view["turns"]] == [
        ("failed", "process_restarted")
    ]
