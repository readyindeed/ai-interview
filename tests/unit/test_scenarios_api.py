"""Scenario and lesson routes, and content loading at startup (M01 D3/D7, REA-25,
REA-83)."""

import logging
import re
from pathlib import Path

import pytest

from app.config import Settings
from app.content.lessons import LessonContentError, load_lessons
from app.content.loader import CONTENT_DIR, ScenarioContentError, load_catalog, load_scenario
from app.factory import create_app
from app.readiness import ReadinessResult
from tests.conftest import serve
from tests.content_fixtures import SCENARIO_ID, copy_content, scenario_folder


async def _ready() -> ReadinessResult:
    return ReadinessResult(ready=True)


async def test_list_scenarios(settings: Settings) -> None:
    catalog = load_catalog(CONTENT_DIR)
    async with serve(create_app(settings, readiness_check=_ready)) as client:
        response = await client.get("/api/scenarios")
    assert response.status_code == 200
    assert response.json() == [
        {
            "id": scenario.meta.id,
            "title": scenario.meta.title,
            "version": scenario.meta.version,
            "summary": scenario.meta.summary,
        }
        for scenario in catalog.all()
    ]


async def test_get_scenario_returns_only_the_problem(settings: Settings) -> None:
    scenario = load_scenario(CONTENT_DIR / "scenarios" / SCENARIO_ID)
    async with serve(create_app(settings, readiness_check=_ready)) as client:
        response = await client.get(f"/api/scenarios/{SCENARIO_ID}")
    assert response.status_code == 200
    assert response.json() == {
        "id": SCENARIO_ID,
        "title": scenario.meta.title,
        "version": scenario.meta.version,
        "problem_markdown": scenario.problem_markdown,
    }
    assert scenario.reference_canary not in response.text
    assert scenario.knowledge_markdown not in response.text


@pytest.mark.parametrize("scenario_id", ["no-such-scenario", "URL-SHORTENER", "url-shortener-"])
async def test_unknown_scenario_is_404(settings: Settings, scenario_id: str) -> None:
    async with serve(create_app(settings, readiness_check=_ready)) as client:
        response = await client.get(f"/api/scenarios/{scenario_id}")
    assert response.status_code == 404
    assert response.headers["content-type"] == "application/json"
    assert response.json() == {
        "error": {"code": "scenario_not_found", "message": "Scenario not found."}
    }
    assert scenario_id not in response.text  # input is never echoed


async def test_get_lesson_returns_the_lesson_only(settings: Settings) -> None:
    scenarios = load_catalog(CONTENT_DIR)
    lessons = load_lessons(CONTENT_DIR, scenarios)
    async with serve(create_app(settings, readiness_check=_ready)) as client:
        for scenario in scenarios.all():
            lesson = lessons.for_scenario(scenario.meta.id)
            assert lesson is not None
            response = await client.get(f"/api/scenarios/{scenario.meta.id}/lesson")
            assert response.status_code == 200
            assert response.json() == {
                "id": lesson.meta.id,
                "scenario_id": scenario.meta.id,
                "version": lesson.meta.version,
                "title": lesson.meta.title,
                "markdown": lesson.markdown,
            }
            assert scenario.reference_canary not in response.text
            assert scenario.knowledge_markdown not in response.text


@pytest.mark.parametrize("scenario_id", ["no-such-scenario", "URL-SHORTENER"])
async def test_lesson_of_an_unknown_scenario_is_404(settings: Settings, scenario_id: str) -> None:
    async with serve(create_app(settings, readiness_check=_ready)) as client:
        response = await client.get(f"/api/scenarios/{scenario_id}/lesson")
    assert response.status_code == 404
    assert response.json() == {
        "error": {"code": "scenario_not_found", "message": "Scenario not found."}
    }
    assert scenario_id not in response.text


async def test_invalid_lesson_fails_startup_with_a_clear_log_line(
    settings: Settings, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.ERROR)
    root = copy_content(tmp_path)
    (root / "lessons" / f"{SCENARIO_ID}.md").unlink()
    app = create_app(settings, readiness_check=_ready, content_dir=root)

    with pytest.raises(LessonContentError):
        async with serve(app):
            pass

    [record] = [
        r
        for r in caplog.records
        if isinstance(r.msg, dict) and r.msg.get("event") == "content_load_failed"
    ]
    assert f"no lesson for scenario {SCENARIO_ID!r}" in record.msg["error"]  # type: ignore[index]


async def test_app_serves_the_injected_content_dir(settings: Settings, tmp_path: Path) -> None:
    root = copy_content(tmp_path)
    path = scenario_folder(root) / "scenario.yaml"
    path.write_text(
        path.read_text(encoding="utf-8").replace("Design a URL Shortener", "Edited title"),
        encoding="utf-8",
    )
    app = create_app(settings, readiness_check=_ready, content_dir=root)
    async with serve(app) as client:
        response = await client.get("/api/scenarios")
    titles = {s["id"]: s["title"] for s in response.json()}
    assert titles[SCENARIO_ID] == "Edited title"


async def test_invalid_scenario_fails_startup_with_a_clear_log_line(
    settings: Settings, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.ERROR)
    root = copy_content(tmp_path)
    (scenario_folder(root) / "hints.yaml").unlink()
    app = create_app(settings, readiness_check=_ready, content_dir=root)

    with pytest.raises(ScenarioContentError):
        async with serve(app):
            pass

    [record] = [
        r
        for r in caplog.records
        if isinstance(r.msg, dict) and r.msg.get("event") == "content_load_failed"
    ]
    assert SCENARIO_ID in record.msg["error"]  # type: ignore[index]
    assert "hints.yaml" in record.msg["error"]  # type: ignore[index]


async def test_content_is_not_read_before_startup(settings: Settings, tmp_path: Path) -> None:
    """Pitfall from REA-25: building the app reads no files; the lifespan does."""
    app = create_app(settings, readiness_check=_ready, content_dir=tmp_path / "missing")
    assert not hasattr(app.state, "scenarios")
    with pytest.raises(ScenarioContentError):
        async with serve(app):
            pass


def test_runtime_image_copies_the_content() -> None:
    dockerfile = (CONTENT_DIR.parent / "Dockerfile").read_text(encoding="utf-8")
    runtime = dockerfile.split("AS runtime", 1)[1]
    assert re.search(r"^COPY\s+content/?\s+/app/content/?\s*$", runtime, re.MULTILINE)
    dockerignore = (CONTENT_DIR.parent / ".dockerignore").read_text(encoding="utf-8")
    ignored = {line.strip().strip("/") for line in dockerignore.splitlines()}
    assert not {"content", "content/scenarios", "content/**"} & ignored
