"""Report evaluation against the real schema (REA-47): loading a job's evidence and
recording its calls. Keyless."""

import json
import uuid

import pytest
from sqlalchemy import delete, select, update

from app.config import Settings
from app.interview.models import Message
from app.llm.contracts import ModelConfig
from app.llm.errors import LlmError
from app.llm.fake import FakeLlmAdapter, FakeStructured
from app.llm.gateway import LlmGateway
from app.observability.llm_calls import report_job_usage_totals, session_usage_totals
from app.observability.models import LlmCall
from app.reports import service
from app.reports.errors import ReportRunError
from app.reports.evaluation import evaluate_criterion, report_correlation, report_recorder
from app.reports.evidence import ReportInput, load_report_input
from app.reports.models import ReportJob
from app.settings.credentials import CredentialStore
from tests.integration.interview_fixtures import fake_mode
from tests.integration.report_fixtures import (
    Maker,
    add_turn,
    draw,
    finish,
    finished_session,
    new_session,
)

CRITERION = "capacity"


async def request(maker: Maker, settings: Settings, session_id: uuid.UUID) -> ReportJob:
    return await service.request_report(
        maker,
        settings=fake_mode(settings),
        credentials=CredentialStore({}),
        session_id=session_id,
    )


async def load(maker: Maker, job: ReportJob) -> ReportInput:
    async with maker() as db:
        return await load_report_input(db, job)


def answer(alias: str = "M1") -> str:
    return json.dumps(
        {
            "criterion_id": CRITERION,
            "rationale": "Estimates the write rate.",
            "status": "scored",
            "score": 3,
            "evidence_refs": [{"kind": "message", "alias": alias}],
        }
    )


# --- loading ----------------------------------------------------------------------------------


async def test_the_input_is_the_frozen_evidence_with_its_text(
    sessionmaker: Maker, test_settings: Settings
) -> None:
    session_id = await new_session(sessionmaker, test_settings)
    await draw(sessionmaker, session_id, "first")
    await add_turn(sessionmaker, session_id, "one")
    await draw(sessionmaker, session_id, "failed only")
    await add_turn(sessionmaker, session_id, "lost", end="failed")
    await draw(sessionmaker, session_id, "second")
    await add_turn(sessionmaker, session_id, "two")
    await draw(sessionmaker, session_id, "final")
    await finish(sessionmaker, session_id)
    given = await load(sessionmaker, await request(sessionmaker, test_settings, session_id))

    assert [(m.alias, m.role, m.content) for m in given.transcript] == [
        ("M1", "candidate", "one"),
        ("M2", "assistant", "reply to one"),
        ("M3", "candidate", "two"),
        ("M4", "assistant", "reply to two"),
    ]
    assert [
        (c.alias, c.revision.semantic_graph.nodes[0].label, c.is_final) for c in given.canvases
    ] == [("R3", "second", False), ("R4", "final", True)]
    assert [c.alias for c in given.omitted_canvases] == ["R1"]
    assert given.scenario.scenario_id == "url-shortener"


@pytest.mark.parametrize("index", [0, 1])
async def test_a_changed_message_fails_the_integrity_check(
    sessionmaker: Maker, test_settings: Settings, index: int
) -> None:
    session_id = await finished_session(sessionmaker, test_settings, "one")
    job = await request(sessionmaker, test_settings, session_id)
    given = await load(sessionmaker, job)
    changed = given.evidence.messages[index].message_id
    async with sessionmaker() as db, db.begin():
        await db.execute(update(Message).where(Message.id == changed).values(content="tampered"))
    with pytest.raises(ReportRunError) as raised:
        await load(sessionmaker, job)
    assert (raised.value.code, raised.value.retryable) == ("evidence_integrity_failed", False)


async def test_a_missing_message_fails_the_integrity_check(
    sessionmaker: Maker, test_settings: Settings
) -> None:
    session_id = await finished_session(sessionmaker, test_settings, "one")
    job = await request(sessionmaker, test_settings, session_id)
    given = await load(sessionmaker, job)
    missing = given.evidence.messages[-1].message_id
    async with sessionmaker() as db, db.begin():
        await db.execute(delete(Message).where(Message.id == missing))
    with pytest.raises(ReportRunError, match="evidence_integrity_failed"):
        await load(sessionmaker, job)


async def test_a_job_records_the_prompt_versions(
    sessionmaker: Maker, test_settings: Settings
) -> None:
    session_id = await finished_session(sessionmaker, test_settings)
    job = await request(sessionmaker, test_settings, session_id)
    given = await load(sessionmaker, job)
    versions = {
        "report_criterion_eval": "report_criterion_eval@1",
        "report_single_pass_eval": "report_single_pass_eval@1",
        "report_synthesis": "report_synthesis@1",
    }
    assert job.prompt_versions == given.evidence.prompt_versions == versions


# --- the recorded calls -----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("entry", "error", "stored"),
    [
        (FakeStructured(answer()), None, ("succeeded", None)),
        # The call worked; what it answered does not hold.
        (FakeStructured(answer("M99")), ReportRunError, ("succeeded", None)),
        (FakeStructured("{"), LlmError, ("failed", "decision_invalid")),
        (FakeStructured("{", finish_reason="length"), LlmError, ("failed", "decision_truncated")),
        (FakeStructured("", refused=True), LlmError, ("failed", "decision_refused")),
    ],
)
async def test_every_call_is_recorded_with_its_job(
    sessionmaker: Maker,
    test_settings: Settings,
    entry: FakeStructured,
    error: type[Exception] | None,
    stored: tuple[str, str | None],
) -> None:
    session_id = await finished_session(sessionmaker, test_settings)
    job = await request(sessionmaker, test_settings, session_id)
    given = await load(sessionmaker, job)
    execution_id = uuid.uuid4()
    gateway = LlmGateway(
        "openai",
        FakeLlmAdapter("openai", script=[], structured=[entry]),
        model_config=ModelConfig.single("m"),
        recorder=report_recorder(sessionmaker),
    )
    call = evaluate_criterion(
        gateway,
        given,
        CRITERION,
        correlation=report_correlation(
            session_id=session_id, job_id=job.id, parent_execution_id=execution_id
        ),
    )
    if error is None:
        await call
    else:
        with pytest.raises(error):
            await call

    async with sessionmaker() as db:
        [row] = (await db.execute(select(LlmCall))).scalars()
    assert (row.status, row.error_code) == stored
    assert (row.task, row.profile) == ("report_criterion_eval", "quality")
    assert (row.prompt_id, row.prompt_version) == (
        "report_criterion_eval",
        "report_criterion_eval@1",
    )
    assert (row.session_id, row.report_job_id, row.parent_execution_id, row.turn_id) == (
        session_id,
        job.id,
        execution_id,
        None,
    )
    assert row.context_meta is not None
    # The usage is unknown here, so both totals must see the call.
    assert (await report_job_usage_totals(sessionmaker, job.id)).incomplete
    assert (await session_usage_totals(sessionmaker, session_id)).incomplete
