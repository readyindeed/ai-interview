"""``GET /api/sessions``: the session history list (M07-T05, REA-88).

History is a UI list only (M07 A11): it returns the issue's fields and nothing
else (no messages, no canvas, no keys), and no other session's data ever enters
a session's AI context.
"""

import uuid
from datetime import UTC, datetime, timedelta

import httpx

from app.config import Settings
from app.content.loader import load_catalog
from app.factory import create_app
from app.llm.fake import FakeStructured
from tests.conftest import serve
from tests.content_fixtures import SCENARIO_ID
from tests.integration.interview_fixtures import fake_mode
from tests.integration.report_fixtures import (
    MUTATION,
    Maker,
    add_turn,
    draw,
    finished_session,
    new_session,
    set_session,
)
from tests.integration.test_decision_first_api import adapter
from tests.integration.test_report_history import Queue, prompts_of, report_for
from tests.integration.test_report_runner import Models, app_for
from tests.integration.test_turn_commit import decision
from tests.integration.test_turns_api import post_turn

ITEM_FIELDS = {
    "id",
    "scenario_id",
    "scenario_title",
    "provider",
    "status",
    "current_phase",
    "completion_kind",
    "created_at",
    "updated_at",
    "report_status",
    "usage_totals",
}
KEY_SENTINEL = "sk-SENTINELHISTORY0000000000000000"
MESSAGE_SENTINEL = "SENTINEL-history-message-5c1e"
LABEL_SENTINEL = "SENTINEL-history-label-9a07"
T0 = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)


def scenario_title() -> str:
    scenario = load_catalog().get(SCENARIO_ID)
    assert scenario is not None
    return scenario.meta.title


async def list_sessions(client: httpx.AsyncClient, **params: object) -> httpx.Response:
    return await client.get("/api/sessions", params=params)


async def created_at(maker: Maker, session_id: uuid.UUID, minutes: int) -> None:
    """Fixes the creation time, so the order does not depend on the clock."""
    await set_session(maker, session_id, created_at=T0 + timedelta(minutes=minutes))


async def test_lists_only_the_issue_fields_newest_first(
    sessionmaker: Maker, test_settings: Settings
) -> None:
    older = await finished_session(sessionmaker, test_settings, MESSAGE_SENTINEL)
    await draw(sessionmaker, older, LABEL_SENTINEL)
    newer = await new_session(sessionmaker, test_settings)
    await created_at(sessionmaker, older, 0)
    await created_at(sessionmaker, newer, 1)
    turn_model = adapter(FakeStructured.of(decision()))
    app = create_app(fake_mode(test_settings), gateway_factory=Queue([turn_model]))
    async with serve(app) as client:
        key = "/api/settings/providers/openai/key"
        assert (
            await client.put(key, json={"api_key": KEY_SENTINEL}, headers=MUTATION)
        ).status_code == 204
        assert (await post_turn(client, newer)).status_code == 200
        listed = await list_sessions(client)
        details = {str(s): (await client.get(f"/api/sessions/{s}")).json() for s in (older, newer)}

    assert listed.status_code == 200
    body = listed.json()
    assert set(body) == {"items", "next_cursor"}
    assert body["next_cursor"] is None
    items = body["items"]
    assert [item["id"] for item in items] == [str(newer), str(older)]
    for item in items:
        assert set(item) == ITEM_FIELDS
        # The same sums as the session's own view (M01 D13).
        assert item["usage_totals"] == details[item["id"]]["usage_totals"]
        assert item["scenario_id"] == SCENARIO_ID
        assert item["scenario_title"] == scenario_title()
        assert item["provider"] == "openai"
        assert item["report_status"] is None
    first, second = items
    assert (first["status"], first["completion_kind"]) == ("active", None)
    assert first["current_phase"] == "problem_introduction"
    assert first["usage_totals"]["input_tokens"] > 0  # the turn's calls are counted
    assert (second["status"], second["completion_kind"]) == ("completed", "early_finish")
    assert second["created_at"].startswith("2026-12-01T09:00:00")
    # No messages, canvas, snapshot or key: only the fields above.
    for absent in (MESSAGE_SENTINEL, LABEL_SENTINEL, KEY_SENTINEL, "REFDESIGN-CANARY"):
        assert absent not in listed.text


async def test_pages_with_an_opaque_cursor(sessionmaker: Maker, test_settings: Settings) -> None:
    ids = [await new_session(sessionmaker, test_settings) for _ in range(3)]
    # Two sessions share their creation time: the id breaks the tie.
    for session_id, minutes in zip(ids, (0, 1, 1), strict=True):
        await created_at(sessionmaker, session_id, minutes)
    tied = sorted(ids[1:], key=lambda s: s.hex, reverse=True)
    expected = [str(s) for s in [*tied, ids[0]]]

    async with serve(create_app(fake_mode(test_settings))) as client:
        page1 = (await list_sessions(client, limit=2)).json()
        page2 = (await list_sessions(client, limit=2, cursor=page1["next_cursor"])).json()
        everything = (await list_sessions(client, limit=50)).json()

    assert [i["id"] for i in page1["items"]] == expected[:2]
    assert isinstance(page1["next_cursor"], str)
    assert [i["id"] for i in page2["items"]] == expected[2:]
    assert page2["next_cursor"] is None
    assert [i["id"] for i in everything["items"]] == expected


async def test_default_limit_is_twenty(sessionmaker: Maker, test_settings: Settings) -> None:
    for _ in range(21):
        await new_session(sessionmaker, test_settings)
    async with serve(create_app(fake_mode(test_settings))) as client:
        body = (await list_sessions(client)).json()
    assert len(body["items"]) == 20
    assert body["next_cursor"] is not None


async def test_refuses_a_bad_limit_or_cursor(sessionmaker: Maker, test_settings: Settings) -> None:
    async with serve(create_app(fake_mode(test_settings))) as client:
        empty = await list_sessions(client)
        refused = [
            await list_sessions(client, **params)
            for params in (
                {"limit": 0},
                {"limit": 51},
                {"limit": "many"},
                {"cursor": "not-a-cursor"},
                {"cursor": ""},
                # Valid base64url, but not a cursor.
                {"cursor": "eyJhIjogMX0"},
            )
        ]
    assert (empty.status_code, empty.json()) == (200, {"items": [], "next_cursor": None})
    for response in refused:
        assert response.status_code == 422, response.text
        assert response.json()["error"]["code"] == "validation_error"


async def test_report_status_is_the_latest_job(
    sessionmaker: Maker, test_settings: Settings
) -> None:
    reported = await finished_session(sessionmaker, test_settings)
    async with serve(app_for(test_settings, Models())) as client:
        await report_for(client, sessionmaker, reported)
        items = (await list_sessions(client)).json()["items"]
    assert [(i["id"], i["report_status"]) for i in items] == [(str(reported), "completed")]


async def test_no_other_session_reaches_an_ai_context(
    sessionmaker: Maker, test_settings: Settings
) -> None:
    """A session's turn sees nothing of another session, also after the history
    list was read (M07 A11: history is a UI list only)."""
    other = await new_session(sessionmaker, test_settings)
    await add_turn(sessionmaker, other, MESSAGE_SENTINEL)
    await draw(sessionmaker, other, LABEL_SENTINEL)
    turn_model = adapter(FakeStructured.of(decision()))
    app = create_app(fake_mode(test_settings), gateway_factory=Queue([turn_model]))
    async with serve(app) as client:
        listed = await list_sessions(client)
        assert listed.status_code == 200
        created = await client.post(
            "/api/sessions",
            json={"scenario_id": SCENARIO_ID, "provider": "openai"},
            headers=MUTATION,
        )
        session_id = uuid.UUID(created.json()["id"])
        turn = await post_turn(client, session_id, "OWN-MESSAGE: I would start with users.")
        assert turn.status_code == 200 and "turn_completed" in turn.text

    sent = prompts_of(turn_model)
    assert "OWN-MESSAGE" in sent  # the check can see the session's own data
    assert MESSAGE_SENTINEL not in sent
    assert LABEL_SENTINEL not in sent
    assert str(other) not in sent


def test_the_page_shape_is_in_the_openapi_schema(test_settings: Settings) -> None:
    """The app serves no ``/openapi.json``, but the generated schema documents the
    contract for developers."""
    schema = create_app(fake_mode(test_settings)).openapi()
    ok = schema["paths"]["/api/sessions"]["get"]["responses"]["200"]
    assert ok["content"]["application/json"]["schema"] == {
        "$ref": "#/components/schemas/SessionListPage"
    }
    item = schema["components"]["schemas"]["SessionListItem"]
    assert set(item["properties"]) == ITEM_FIELDS
