"""The frozen evidence of a report job and its aliases (M06 D5, A5, A22; REA-37)."""

import hashlib
import uuid

import pytest
from sqlalchemy import select, update

from app.canvas import service as canvas_service
from app.config import Settings
from app.interview.models import InterviewSession, SessionConstraint
from app.reports import service
from app.reports.evidence import (
    EvidenceRefError,
    ResolvedMessage,
    ResolvedRevision,
    load_evidence,
    resolve_alias,
    validate_ref,
)
from app.reports.models import ReportJob
from app.reports.schemas import CanvasRevisionRef, MessageRef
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


async def request(maker: Maker, settings: Settings, session_id: uuid.UUID) -> ReportJob:
    return await service.request_report(
        maker,
        settings=fake_mode(settings),
        credentials=CredentialStore({}),
        session_id=session_id,
    )


def canvas_ref(
    alias: str, nodes: tuple[str, ...] | None = None, edges: tuple[str, ...] | None = None
) -> CanvasRevisionRef:
    return CanvasRevisionRef(kind="canvas_revision", alias=alias, node_ids=nodes, edge_ids=edges)


async def test_only_completed_turns_are_evidence_in_transcript_order(
    sessionmaker: Maker, test_settings: Settings
) -> None:
    """A5, A22: no message, alias or canvas revision of a failed or cancelled turn."""
    session_id = await new_session(sessionmaker, test_settings)
    one = await add_turn(sessionmaker, session_id, "one")
    await draw(sessionmaker, session_id, "only in the failed turn")
    failed = await add_turn(sessionmaker, session_id, "lost", end="failed")
    await add_turn(sessionmaker, session_id, "stopped", end="cancelled")
    await draw(sessionmaker, session_id, "API")
    two = await add_turn(sessionmaker, session_id, "two")
    await draw(sessionmaker, session_id, "final")
    await finish(sessionmaker, session_id)

    evidence = load_evidence(await request(sessionmaker, test_settings, session_id))

    assert [(m.alias, m.message_id, m.role, m.turn_id) for m in evidence.messages] == [
        ("M1", one.candidate_id, "candidate", one.turn_id),
        ("M2", one.assistant_id, "assistant", one.turn_id),
        ("M3", two.candidate_id, "candidate", two.turn_id),
        ("M4", two.assistant_id, "assistant", two.turn_id),
    ]
    assert [m.sha256 for m in evidence.messages] == [
        hashlib.sha256(text.encode()).hexdigest()
        for text in ("one", "reply to one", "two", "reply to two")
    ]
    assert {m.phase for m in evidence.messages} == {"problem_introduction"}
    assert [(t.turn_id, t.canvas_revision_id) for t in evidence.turns] == [
        (one.turn_id, one.revision_id),
        (two.turn_id, two.revision_id),
    ]
    # R1 (turn one), R2 (the failed turn) is missing, R3 (turn two), R4 (report time).
    assert [(r.alias, r.revision_no) for r in evidence.canvas_revisions] == [
        ("R1", 1),
        ("R3", 3),
        ("R4", 4),
    ]
    assert failed.revision_id not in {r.revision_id for r in evidence.canvas_revisions}
    assert evidence.report_revision_id == evidence.canvas_revisions[-1].revision_id


async def test_the_snapshot_records_the_session_facts(
    sessionmaker: Maker, test_settings: Settings
) -> None:
    session_id = await new_session(sessionmaker, test_settings)
    turn = await add_turn(sessionmaker, session_id, "hello-sentinel")
    async with sessionmaker() as db, db.begin():
        db.add(
            SessionConstraint(
                session_id=session_id,
                constraint_id="regional-outage",
                activated_turn_id=turn.turn_id,
                phase="deep_dive",
            )
        )
        await db.execute(
            update(InterviewSession)
            .where(InterviewSession.id == session_id)
            .values(
                domain_state={
                    "schema_version": "state.v1",
                    "coverage": {"problem_introduction": {"restates-the-problem": "met"}},
                    "hints_used": {"problem_introduction": 2},
                }
            )
        )
    await finish(sessionmaker, session_id)
    job = await request(sessionmaker, test_settings, session_id)
    evidence = load_evidence(job)
    async with sessionmaker() as db:
        row = (
            await db.execute(select(InterviewSession).where(InterviewSession.id == session_id))
        ).scalar_one()

    assert (evidence.schema_version, job.evidence_schema_version) == ("evidence.v1", "evidence.v1")
    assert evidence.session_id == session_id
    assert evidence.completion_kind == "early_finish"
    assert evidence.scenario_content_hash == row.scenario_content_hash
    assert evidence.rubric_version == job.rubric_version == 1
    design: str = row.scenario_snapshot["reference_design_markdown"]
    assert evidence.reference_design_sha256 == hashlib.sha256(design.encode()).hexdigest()
    assert "REFDESIGN-CANARY" not in str(job.evidence_snapshot)  # ids and hashes only
    assert "hello-sentinel" not in str(job.evidence_snapshot)
    assert evidence.coverage == {"problem_introduction": {"restates-the-problem": "met"}}
    assert evidence.hints_used == {"problem_introduction": 2}
    [constraint] = evidence.constraints
    assert (constraint.constraint_id, constraint.phase, constraint.turn_id) == (
        "regional-outage",
        "deep_dive",
        turn.turn_id,
    )
    [transition] = evidence.phase_transitions
    assert (transition.from_phase, transition.to_phase, transition.exit_reason) == (
        "problem_introduction",
        "completed",
        "early_finish",
    )
    assert isinstance(transition.unmet_item_ids, tuple)
    assert (evidence.provider, evidence.quality_model) == ("openai", row.model_config["quality"])
    # The report prompts arrive in T04.
    assert (evidence.prompt_versions, evidence.workflow_version) == ({}, "report@1")


async def test_an_interview_without_turns_still_freezes(
    sessionmaker: Maker, test_settings: Settings
) -> None:
    session_id = await new_session(sessionmaker, test_settings)
    await finish(sessionmaker, session_id)
    evidence = load_evidence(await request(sessionmaker, test_settings, session_id))
    assert evidence.messages == ()
    assert [r.alias for r in evidence.canvas_revisions] == ["R1"]


async def test_no_other_session_appears_in_the_snapshot(
    sessionmaker: Maker, test_settings: Settings
) -> None:
    mine = await new_session(sessionmaker, test_settings)
    other = await new_session(sessionmaker, test_settings)
    own = await add_turn(sessionmaker, mine, "mine")
    foreign = [await add_turn(sessionmaker, other, "theirs")]
    await draw(sessionmaker, other, "theirs")
    foreign.append(await add_turn(sessionmaker, other, "theirs again"))
    for session_id in (mine, other):
        await finish(sessionmaker, session_id)
    await request(sessionmaker, test_settings, other)
    job = await request(sessionmaker, test_settings, mine)

    evidence = load_evidence(job)
    assert [m.message_id for m in evidence.messages] == [own.candidate_id, own.assistant_id]
    stored = str(job.evidence_snapshot)
    assert str(other) not in stored
    for turn in foreign:
        for foreign_id in (turn.turn_id, turn.candidate_id, turn.assistant_id, turn.revision_id):
            assert str(foreign_id) not in stored


# --- aliases ---------------------------------------------------------------------------------


async def test_valid_refs_resolve_to_stored_ids(
    sessionmaker: Maker, test_settings: Settings
) -> None:
    session_id = await new_session(sessionmaker, test_settings)
    await draw(sessionmaker, session_id, "API")
    turn = await add_turn(sessionmaker, session_id, "hello")
    await finish(sessionmaker, session_id)
    job = await request(sessionmaker, test_settings, session_id)
    assert turn.revision_id is not None

    message = ResolvedMessage(turn.candidate_id)
    revision = ResolvedRevision(turn.revision_id, 1)
    assert resolve_alias(job, "M1") == message
    assert resolve_alias(job, "R1") == revision
    async with sessionmaker() as db:
        ref = MessageRef(kind="message", alias="M1")
        assert await validate_ref(db, job, ref) == message
        assert await validate_ref(db, job, canvas_ref("R1")) == revision
        assert await validate_ref(db, job, canvas_ref("R1", ("n1",), ())) == revision


@pytest.mark.parametrize(
    ("ref", "code"),
    [
        (MessageRef(kind="message", alias="M99"), "unknown_alias"),
        (MessageRef(kind="message", alias="m1"), "unknown_alias"),
        (MessageRef(kind="message", alias="R1"), "unknown_alias"),  # the wrong kind
        (canvas_ref("M1"), "unknown_alias"),
        (canvas_ref("R7"), "unknown_alias"),
        (canvas_ref("R1", ("n2",)), "unknown_node_id"),
        (canvas_ref("R1", ("not a node id!",)), "unknown_node_id"),
        (canvas_ref("R1", None, ("e1",)), "unknown_edge_id"),
        (canvas_ref("R1", None, ("not an edge id!",)), "unknown_edge_id"),
    ],
)
async def test_invalid_refs_are_rejected(
    sessionmaker: Maker,
    test_settings: Settings,
    ref: MessageRef | CanvasRevisionRef,
    code: str,
) -> None:
    session_id = await new_session(sessionmaker, test_settings)
    await draw(sessionmaker, session_id, "API")
    await add_turn(sessionmaker, session_id, "hello")
    await finish(sessionmaker, session_id)
    job = await request(sessionmaker, test_settings, session_id)
    async with sessionmaker() as db:
        with pytest.raises(EvidenceRefError) as caught:
            await validate_ref(db, job, ref)
    assert caught.value.code == code
    # The alias and the ids are model output: the error never repeats them.
    assert str(caught.value) == code


async def test_an_alias_of_another_sessions_job_is_rejected(
    sessionmaker: Maker, test_settings: Settings
) -> None:
    """Aliases are per job: M3 exists in the longer interview only, and M1 is each
    job's own first message."""
    short = await request(
        sessionmaker, test_settings, await finished_session(sessionmaker, test_settings, "a")
    )
    long = await request(
        sessionmaker, test_settings, await finished_session(sessionmaker, test_settings, "b", "c")
    )
    assert resolve_alias(long, "M3")
    with pytest.raises(EvidenceRefError, match="unknown_alias"):
        resolve_alias(short, "M3")
    assert resolve_alias(short, "M1") != resolve_alias(long, "M1")


async def test_a_revision_of_another_session_is_rejected(
    sessionmaker: Maker, test_settings: Settings
) -> None:
    """Even if a stored snapshot named one: the revision's owner is checked too."""
    job = await request(
        sessionmaker, test_settings, await finished_session(sessionmaker, test_settings)
    )
    other = await finished_session(sessionmaker, test_settings)
    async with sessionmaker() as db, db.begin():
        foreign = await canvas_service.freeze(db, other, "report_request")
    own = str(load_evidence(job).report_revision_id)

    def swap(value: object) -> object:
        if isinstance(value, dict):
            return {k: swap(v) for k, v in value.items()}
        if isinstance(value, list):
            return [swap(v) for v in value]
        return str(foreign.revision_id) if value == own else value

    tampered = ReportJob(session_id=job.session_id, evidence_snapshot=swap(job.evidence_snapshot))
    async with sessionmaker() as db:
        with pytest.raises(EvidenceRefError, match="revision_not_in_session"):
            await validate_ref(db, tampered, canvas_ref("R1"))
