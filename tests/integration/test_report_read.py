"""``GET /api/sessions/{id}/report`` with its evidence resolved (M06 D8; REA-73).

A report is produced end to end by the real job with a scripted fake model. The
read resolves every evidence alias, server-side, to stored rows: a quotation is
always a stored message, never model text.
"""

import json
import uuid
from typing import Any

import pytest
from sqlalchemy import delete, select, update

from app.canvas.repository import CanvasRevisionRow
from app.config import Settings
from app.interview.models import Message, PhaseTransition
from app.interview.service import StoredDataError
from app.llm.fake import FakeStructured
from app.reports import read
from tests.conftest import serve
from tests.integration.report_fixtures import Maker, add_turn, draw, finish, new_session
from tests.integration.test_report_runner import Models, app_for, request, wait_for
from tests.report_eval_fixtures import CRITERIA
from tests.report_graph_fixtures import SYNTHESIS, ReportModel, criterion_answer

# A sentence the candidate never wrote. The model "quotes" it in a rationale.
INVENTED = "I would shard the links table by user id"
SAID = "I would start with requirements and a simple key-value store."


def invented_quote_answer() -> FakeStructured:
    answer = criterion_answer("architecture", 3)
    answer["rationale"] = f'The candidate said "{INVENTED}", which is solid.'
    answer["evidence_refs"] = [
        {"kind": "message", "alias": "M1"},
        {"kind": "canvas_revision", "alias": "R1", "node_ids": ["n1"], "edge_ids": None},
    ]
    return FakeStructured(json.dumps(answer))


async def reported_session(maker: Maker, settings: Settings) -> tuple[uuid.UUID, Models]:
    session_id = await new_session(maker, settings)
    await draw(maker, session_id, "API gateway")
    await add_turn(maker, session_id, SAID)
    await finish(maker, session_id)
    models = Models(ReportModel(entries={"architecture": invented_quote_answer()}))
    return session_id, models


async def stored_messages(maker: Maker, session_id: uuid.UUID) -> dict[str, Message]:
    async with maker() as db:
        rows = (await db.execute(select(Message).where(Message.session_id == session_id))).scalars()
        return {str(m.id): m for m in rows}


async def stored_revisions(maker: Maker, session_id: uuid.UUID) -> dict[str, CanvasRevisionRow]:
    async with maker() as db:
        query = select(CanvasRevisionRow).where(CanvasRevisionRow.session_id == session_id)
        return {str(r.id): r for r in (await db.execute(query)).scalars()}


def all_evidence(report: dict[str, Any]) -> list[dict[str, Any]]:
    found = [item for c in report["criteria"] for item in c["evidence"]]
    for kind in ("strengths", "weaknesses", "recommendations"):
        found += [item for s in report["synthesis"][kind] for item in s["evidence"]]
    return found


async def test_every_evidence_ref_resolves_to_stored_content(
    sessionmaker: Maker, test_settings: Settings
) -> None:
    session_id, models = await reported_session(sessionmaker, test_settings)
    async with serve(app_for(test_settings, models)) as client:
        job_id = (await request(client, session_id)).json()["job"]["id"]
        assert (await wait_for(sessionmaker, job_id, "completed", "failed")).status == "completed"
        response = await client.get(f"/api/sessions/{session_id}/report")
    assert response.status_code == 200
    report = response.json()["report"]
    messages = await stored_messages(sessionmaker, session_id)
    revisions = await stored_revisions(sessionmaker, session_id)

    evidence = all_evidence(report)
    assert {item["kind"] for item in evidence} == {"message", "canvas_revision"}
    for item in evidence:
        if item["kind"] == "message":
            assert set(item) == {"kind", "alias", "message_id", "role", "content"}
            stored = messages[item["message_id"]]
            assert (item["role"], item["content"]) == (stored.role, stored.content)
        else:
            assert set(item) == {
                "kind",
                "alias",
                "revision_id",
                "revision_no",
                "node_ids",
                "edge_ids",
            }
            stored_revision = revisions[item["revision_id"]]
            assert item["revision_no"] == stored_revision.revision_no
            assert item["alias"] == f"R{stored_revision.revision_no}"

    [architecture] = [c for c in report["criteria"] if c["criterion_id"] == "architecture"]
    assert architecture["title"]
    assert [(e["kind"], e["alias"]) for e in architecture["evidence"]] == [
        ("message", "M1"),
        ("canvas_revision", "R1"),
    ]
    assert architecture["evidence"][0]["content"] == SAID
    assert architecture["evidence"][1]["node_ids"] == ["n1"]
    # The strength cites M1 too (``SYNTHESIS``): resolved the same way.
    assert report["synthesis"]["strengths"][0]["text"] == SYNTHESIS["strengths"][0]["text"]
    assert report["synthesis"]["strengths"][0]["evidence"][0]["content"] == SAID


async def test_a_quote_never_comes_from_model_output(
    sessionmaker: Maker, test_settings: Settings
) -> None:
    session_id, models = await reported_session(sessionmaker, test_settings)
    async with serve(app_for(test_settings, models)) as client:
        job_id = (await request(client, session_id)).json()["job"]["id"]
        await wait_for(sessionmaker, job_id, "completed", "failed")
        report = (await client.get(f"/api/sessions/{session_id}/report")).json()["report"]
    [architecture] = [c for c in report["criteria"] if c["criterion_id"] == "architecture"]
    assert INVENTED in architecture["rationale"]  # the model's text, shown as its rationale
    stored = {m.content for m in (await stored_messages(sessionmaker, session_id)).values()}
    for item in all_evidence(report):
        if item["kind"] == "message":
            assert INVENTED not in item["content"]
            assert item["content"] in stored


async def test_the_report_carries_versions_usage_and_coverage_labels(
    sessionmaker: Maker, test_settings: Settings
) -> None:
    session_id, models = await reported_session(sessionmaker, test_settings)
    async with serve(app_for(test_settings, models)) as client:
        job = (await request(client, session_id)).json()["job"]
        await wait_for(sessionmaker, job["id"], "completed", "failed")
        report = (await client.get(f"/api/sessions/{session_id}/report")).json()["report"]
        view = (await client.get(f"/api/report-jobs/{job['id']}")).json()["job"]
    assert report["versions"] == {
        "rubric_version": job["rubric_version"],
        "prompt_versions": job["prompt_versions"],
        "workflow_version": "report@1",
        "provider": "openai",
        "quality_model": job["quality_model"],
        "app_version": report["app_version"],
    }
    # Unknown usage is ``null`` and marked, never zero (M01); the same totals as the job.
    assert report["usage_totals"] == view["usage_totals"]
    assert set(report["usage_totals"]) >= {"input_tokens", "estimated_cost_usd", "incomplete"}
    # Coverage is its own section, with the checklist labels to show it.
    labels = report["coverage"]["checklist_labels"]
    assert labels and all(isinstance(v, str) and v for v in labels.values())
    for items in report["coverage"]["coverage"].values():
        assert set(items) <= set(labels)
    assert {c["criterion_id"] for c in report["criteria"]} == set(CRITERIA)


async def test_coverage_shows_each_phase_active_time_or_null_when_unknown(
    sessionmaker: Maker, test_settings: Settings
) -> None:
    """REA-144: each phase exit carries the stored active time of that phase;
    a row written before ``0010`` has ``null`` (shown as "unknown"). It is read
    from ``phase_transitions`` and never enters a score."""
    session_id, models = await reported_session(sessionmaker, test_settings)
    async with serve(app_for(test_settings, models)) as client:
        job = (await request(client, session_id)).json()["job"]
        await wait_for(sessionmaker, job["id"], "completed", "failed")
        before = (await client.get(f"/api/sessions/{session_id}/report")).json()["report"]

        for stored in (451_250, None):
            async with sessionmaker() as db, db.begin():
                await db.execute(
                    update(PhaseTransition)
                    .where(PhaseTransition.session_id == session_id)
                    .values(active_ms=stored)
                )
            report = (await client.get(f"/api/sessions/{session_id}/report")).json()["report"]
            assert report["coverage"]["phase_transitions"] == [
                {
                    "from_phase": "problem_introduction",
                    "to_phase": "completed",
                    "exit_reason": "early_finish",
                    "unmet_item_ids": ["restates-the-problem"],
                    "active_ms": stored,
                }
            ]
            # Timing is not a score: nothing else in the report changes.
            assert report["overall_score"] == before["overall_score"]
            assert report["phase_scores"] == before["phase_scores"]


async def test_a_phase_exit_without_its_transition_row_is_stored_data_gone_wrong(
    sessionmaker: Maker, test_settings: Settings
) -> None:
    """A missing row is not "unknown": that is only a ``NULL`` value (REA-144)."""
    session_id, models = await reported_session(sessionmaker, test_settings)
    async with serve(app_for(test_settings, models)) as client:
        job = (await request(client, session_id)).json()["job"]
        await wait_for(sessionmaker, job["id"], "completed", "failed")
    async with sessionmaker() as db, db.begin():
        await db.execute(delete(PhaseTransition).where(PhaseTransition.session_id == session_id))
    with pytest.raises(StoredDataError):
        await read.read_report(sessionmaker, session_id)
