"""Content edits never change a stored session (REA-83, M07 D8).

Sessions are created from a copy of the current content, one per scenario. Then
every file of every scenario, and every lesson, is edited in that copy and the
catalog is loaded again. The stored ``scenario_snapshot`` (as PostgreSQL returns
its text) and ``scenario_content_hash`` must be byte-identical to what was
stored at creation, while the reloaded content really differs.
"""

import uuid
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings
from app.content.lessons import load_lessons
from app.content.loader import SCENARIO_FILES, load_catalog
from app.interview import service
from app.settings.credentials import CredentialStore
from tests.content_fixtures import copy_content
from tests.integration.interview_fixtures import fake_mode

type Maker = async_sessionmaker[AsyncSession]

EDIT = "\n# Edited after the sessions started (REA-83 immutability test)\n"


async def _stored(sessionmaker: Maker, session_id: uuid.UUID) -> tuple[str, str]:
    async with sessionmaker() as db:
        row = (
            await db.execute(
                text(
                    "SELECT scenario_snapshot::text, scenario_content_hash"
                    " FROM interview_sessions WHERE id = :id"
                ),
                {"id": session_id},
            )
        ).one()
    return str(row[0]), str(row[1])


def _append(path: Path, addition: str) -> None:
    # Bytes, so the edit is the same on every platform.
    path.write_bytes(path.read_bytes() + addition.encode("utf-8"))


async def test_stored_snapshots_are_byte_identical_after_content_edits(
    sessionmaker: Maker, test_settings: Settings, tmp_path: Path
) -> None:
    root = copy_content(tmp_path)
    catalog = load_catalog(root)
    load_lessons(root, catalog)

    created: dict[str, uuid.UUID] = {}
    for scenario in catalog.all():
        session = await service.create_session(
            sessionmaker,
            catalog=catalog,
            settings=fake_mode(test_settings),
            credentials=CredentialStore({}),
            scenario_id=scenario.meta.id,
            provider="openai",
        )
        created[scenario.meta.id] = session.id
    before = {sid: await _stored(sessionmaker, session_id) for sid, session_id in created.items()}

    # Edit every file of every scenario and every lesson. YAML gets a comment,
    # so it stays valid; a rubric weight changes too, so a scored field moves.
    for scenario in catalog.all():
        folder = root / "scenarios" / scenario.meta.id
        for name in sorted(SCENARIO_FILES):
            _append(folder / name, EDIT)
        rubric = folder / "rubric.yaml"
        rubric.write_bytes(rubric.read_bytes().replace(b"    weight: 2\n", b"    weight: 5\n", 1))
    for lesson in (root / "lessons").iterdir():
        _append(lesson, EDIT)

    edited = load_catalog(root)
    load_lessons(root, edited)
    for scenario in catalog.all():
        reloaded = edited.get(scenario.meta.id)
        assert reloaded is not None
        assert reloaded.content_hash != scenario.content_hash
        assert reloaded.problem_markdown != scenario.problem_markdown

    for scenario_id, session_id in created.items():
        snapshot_text, content_hash = await _stored(sessionmaker, session_id)
        assert (snapshot_text, content_hash) == before[scenario_id]
        assert "Edited after the sessions started" not in snapshot_text
        assert content_hash == catalog.get(scenario_id).content_hash  # type: ignore[union-attr]
