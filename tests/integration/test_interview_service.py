"""Session and turn persistence against real PostgreSQL (REA-59, M01 D4/D6/D7)."""

import asyncio
import uuid
from pathlib import Path

import pytest
from pydantic import SecretStr
from sqlalchemy import func, select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings
from app.content.loader import CONTENT_DIR, ScenarioCatalog, load_catalog
from app.interview import service
from app.interview.models import InterviewSession, Message, Turn
from app.interview.service import InterviewError
from app.settings.credentials import CredentialStore
from tests.content_fixtures import SCENARIO_ID, copy_content, scenario_folder
from tests.integration.interview_fixtures import fake_mode

type Maker = async_sessionmaker[AsyncSession]

ENV_KEY = "sk-test-not-a-real-key-0123456789"


@pytest.fixture(scope="module")
def catalog() -> ScenarioCatalog:
    return load_catalog(CONTENT_DIR)


def _no_keys() -> CredentialStore:
    return CredentialStore({})


async def _new_session(
    sessionmaker: Maker,
    test_settings: Settings,
    catalog: ScenarioCatalog,
    provider: str = "openai",
) -> InterviewSession:
    return await service.create_session(
        sessionmaker,
        catalog=catalog,
        settings=fake_mode(test_settings),
        credentials=_no_keys(),
        scenario_id=SCENARIO_ID,
        provider=provider,
    )


@pytest.fixture
async def interview(
    sessionmaker: Maker, test_settings: Settings, catalog: ScenarioCatalog
) -> InterviewSession:
    return await _new_session(sessionmaker, test_settings, catalog)


async def _count(sessionmaker: Maker, model: type[Message] | type[Turn]) -> int:
    async with sessionmaker() as db:
        return (await db.execute(select(func.count()).select_from(model))).scalar_one()


async def _turn(sessionmaker: Maker, turn_id: uuid.UUID) -> Turn:
    async with sessionmaker() as db:
        return (await db.execute(select(Turn).where(Turn.id == turn_id))).scalar_one()


async def _session_row(sessionmaker: Maker, session_id: uuid.UUID) -> InterviewSession:
    async with sessionmaker() as db:
        return (
            await db.execute(select(InterviewSession).where(InterviewSession.id == session_id))
        ).scalar_one()


async def _roles(sessionmaker: Maker, turn_id: uuid.UUID) -> list[str]:
    async with sessionmaker() as db:
        result = await db.execute(
            select(Message.role).where(Message.turn_id == turn_id).order_by(Message.role.desc())
        )
        return list(result.scalars())


# --- create_session -----------------------------------------------------------


async def test_create_session_snapshots_the_scenario_and_freezes_the_models(
    sessionmaker: Maker, test_settings: Settings, catalog: ScenarioCatalog
) -> None:
    created = await _new_session(sessionmaker, test_settings, catalog)
    stored = await _session_row(sessionmaker, created.id)
    scenario = catalog.get(SCENARIO_ID)
    assert scenario is not None

    assert stored.scenario_id == SCENARIO_ID
    assert stored.scenario_version == scenario.meta.version
    assert stored.scenario_content_hash == scenario.content_hash
    assert stored.snapshot_schema_version == 4  # REA-16, REA-63 (constraints), REA-21 (rubric)
    assert stored.provider == "openai"
    # REA-77 S1: v2 stores the three models and the capability snapshot. In fake
    # mode nothing is checked: empty capabilities, no LiteLLM version.
    model_config = dict(stored.model_config)
    snapshot_config = model_config.pop("capability_snapshot")
    assert model_config == {
        "schema_version": 2,
        "fast": "gpt-5.4-mini",
        "balanced": "gpt-5.4-mini",
        "quality": "gpt-5.4-mini",
    }
    assert snapshot_config["profiles"] == {
        profile: {"model": "gpt-5.4-mini", "capabilities": {}}
        for profile in ("fast", "balanced", "quality")
    }
    assert snapshot_config["warnings"] == []
    assert snapshot_config["litellm_version"] is None
    assert snapshot_config["checked_at"]
    assert stored.status == "active"
    assert stored.state_version == 1
    assert stored.app_version
    snapshot = await service.load_snapshot(sessionmaker, created.id)
    assert snapshot.rubric == scenario.rubric
    assert snapshot.reference_design_markdown == scenario.reference_design_markdown


async def test_content_edit_after_creation_does_not_change_the_snapshot(
    sessionmaker: Maker, test_settings: Settings, tmp_path: Path
) -> None:
    root = copy_content(tmp_path)
    created = await _new_session(sessionmaker, test_settings, load_catalog(root))
    before = await service.load_snapshot(sessionmaker, created.id)

    problem = scenario_folder(root) / "problem.md"
    problem.write_text("Edited after the session started.", encoding="utf-8")
    edited = load_catalog(root).get(SCENARIO_ID)
    assert edited is not None
    assert edited.problem_markdown != before.problem_markdown

    after = await service.load_snapshot(sessionmaker, created.id)
    assert after == before
    assert "Edited after" not in after.problem_markdown


async def test_unknown_scenario_is_rejected(
    sessionmaker: Maker, test_settings: Settings, catalog: ScenarioCatalog
) -> None:
    with pytest.raises(InterviewError) as excinfo:
        await service.create_session(
            sessionmaker,
            catalog=catalog,
            settings=fake_mode(test_settings),
            credentials=_no_keys(),
            scenario_id="no-such-scenario",
            provider="openai",
        )
    assert excinfo.value.code == "scenario_not_found"
    assert await _count(sessionmaker, Turn) == 0


async def test_missing_key_is_rejected_outside_fake_mode(
    sessionmaker: Maker, test_settings: Settings, catalog: ScenarioCatalog
) -> None:
    with pytest.raises(InterviewError) as excinfo:
        await service.create_session(
            sessionmaker,
            catalog=catalog,
            settings=test_settings,  # llm_adapter = litellm
            credentials=_no_keys(),
            scenario_id=SCENARIO_ID,
            provider="openai",
        )
    assert excinfo.value.code == "provider_key_missing"


async def test_configured_key_allows_a_real_provider_session(
    sessionmaker: Maker, test_settings: Settings, catalog: ScenarioCatalog
) -> None:
    created = await service.create_session(
        sessionmaker,
        catalog=catalog,
        settings=test_settings,
        credentials=CredentialStore({"openai": SecretStr(ENV_KEY)}),
        scenario_id=SCENARIO_ID,
        provider="openai",
    )
    assert created.provider == "openai"
    rows = await _session_row(sessionmaker, created.id)
    assert ENV_KEY not in str(rows.model_config)


async def test_baseten_without_a_model_is_not_configured(
    sessionmaker: Maker, test_settings: Settings, catalog: ScenarioCatalog
) -> None:
    with pytest.raises(InterviewError) as excinfo:
        await service.create_session(
            sessionmaker,
            catalog=catalog,
            settings=fake_mode(test_settings, baseten_model=None),
            credentials=_no_keys(),
            scenario_id=SCENARIO_ID,
            provider="baseten",
        )
    assert excinfo.value.code == "model_not_configured"


async def test_baseten_with_a_model_freezes_it(
    sessionmaker: Maker, test_settings: Settings, catalog: ScenarioCatalog
) -> None:
    created = await service.create_session(
        sessionmaker,
        catalog=catalog,
        settings=fake_mode(test_settings, baseten_model="baseten/some-model"),
        credentials=_no_keys(),
        scenario_id=SCENARIO_ID,
        provider="baseten",
    )
    assert created.model_config["balanced"] == "baseten/some-model"


# --- begin_turn and idempotency (D7) ---------------------------------------------


async def test_begin_turn_persists_a_running_turn_and_the_candidate_message(
    sessionmaker: Maker, interview: InterviewSession
) -> None:
    begun = await service.begin_turn(
        sessionmaker, session_id=interview.id, client_turn_id=uuid.uuid4(), content="  Hello  "
    )
    turn = await _turn(sessionmaker, begun.turn.id)
    assert (turn.status, turn.seq, turn.attempt_count) == ("running", 1, 1)
    assert turn.workflow_version == "baseline-single-pass@1"
    assert turn.error_code is None and turn.finished_at is None
    assert begun.candidate.content == "Hello"
    assert await _roles(sessionmaker, turn.id) == ["candidate"]


async def test_begin_turn_on_an_unknown_session(sessionmaker: Maker) -> None:
    with pytest.raises(InterviewError) as excinfo:
        await service.begin_turn(
            sessionmaker, session_id=uuid.uuid4(), client_turn_id=uuid.uuid4(), content="hi"
        )
    assert excinfo.value.code == "session_not_found"


@pytest.mark.parametrize("content", ["", "   ", "x" * 8001])
async def test_begin_turn_rejects_empty_or_too_long_content(
    sessionmaker: Maker, interview: InterviewSession, content: str
) -> None:
    with pytest.raises(InterviewError) as excinfo:
        await service.begin_turn(
            sessionmaker, session_id=interview.id, client_turn_id=uuid.uuid4(), content=content
        )
    assert excinfo.value.code == "validation_error"
    assert await _count(sessionmaker, Turn) == 0


async def test_same_client_turn_id_while_running(
    sessionmaker: Maker, interview: InterviewSession
) -> None:
    client_turn_id = uuid.uuid4()
    await service.begin_turn(
        sessionmaker, session_id=interview.id, client_turn_id=client_turn_id, content="hi"
    )
    with pytest.raises(InterviewError) as excinfo:
        await service.begin_turn(
            sessionmaker, session_id=interview.id, client_turn_id=client_turn_id, content="hi"
        )
    assert excinfo.value.code == "turn_in_progress"
    assert await _count(sessionmaker, Message) == 1  # no second candidate message


async def test_same_client_turn_id_with_different_content(
    sessionmaker: Maker, interview: InterviewSession
) -> None:
    client_turn_id = uuid.uuid4()
    await service.begin_turn(
        sessionmaker, session_id=interview.id, client_turn_id=client_turn_id, content="hi"
    )
    with pytest.raises(InterviewError) as excinfo:
        await service.begin_turn(
            sessionmaker, session_id=interview.id, client_turn_id=client_turn_id, content="other"
        )
    assert excinfo.value.code == "idempotency_conflict"
    assert await _count(sessionmaker, Message) == 1


async def test_same_client_turn_id_after_completion(
    sessionmaker: Maker, interview: InterviewSession
) -> None:
    client_turn_id = uuid.uuid4()
    begun = await service.begin_turn(
        sessionmaker, session_id=interview.id, client_turn_id=client_turn_id, content="hi"
    )
    await service.complete_turn(
        sessionmaker,
        turn_id=begun.turn.id,
        attempt=begun.turn.attempt_count,
        expected_state_version=begun.state_version,
        content="answer",
    )
    with pytest.raises(InterviewError) as excinfo:
        await service.begin_turn(
            sessionmaker, session_id=interview.id, client_turn_id=client_turn_id, content="hi"
        )
    assert excinfo.value.code == "turn_already_completed"
    assert await _count(sessionmaker, Message) == 2


@pytest.mark.parametrize("end", ["fail", "cancel"])
async def test_same_client_turn_id_after_failure_needs_retry(
    sessionmaker: Maker, interview: InterviewSession, end: str
) -> None:
    client_turn_id = uuid.uuid4()
    begun = await service.begin_turn(
        sessionmaker, session_id=interview.id, client_turn_id=client_turn_id, content="hi"
    )
    if end == "fail":
        await service.fail_turn(
            sessionmaker,
            turn_id=begun.turn.id,
            attempt=begun.turn.attempt_count,
            code="provider_timeout",
        )
    else:
        await service.cancel_turn(
            sessionmaker, turn_id=begun.turn.id, attempt=begun.turn.attempt_count
        )
    with pytest.raises(InterviewError) as excinfo:
        await service.begin_turn(
            sessionmaker, session_id=interview.id, client_turn_id=client_turn_id, content="hi"
        )
    assert excinfo.value.code == "turn_retry_required"
    assert await _count(sessionmaker, Message) == 1


async def test_other_turn_running(sessionmaker: Maker, interview: InterviewSession) -> None:
    await service.begin_turn(
        sessionmaker, session_id=interview.id, client_turn_id=uuid.uuid4(), content="first"
    )
    with pytest.raises(InterviewError) as excinfo:
        await service.begin_turn(
            sessionmaker, session_id=interview.id, client_turn_id=uuid.uuid4(), content="second"
        )
    assert excinfo.value.code == "turn_in_progress"
    assert await _count(sessionmaker, Turn) == 1


async def test_turns_are_numbered_per_session(
    sessionmaker: Maker, test_settings: Settings, catalog: ScenarioCatalog
) -> None:
    first = await _new_session(sessionmaker, test_settings, catalog)
    second = await _new_session(sessionmaker, test_settings, catalog)
    seqs = []
    for session_id in (first.id, first.id, second.id):
        begun = await service.begin_turn(
            sessionmaker, session_id=session_id, client_turn_id=uuid.uuid4(), content="hi"
        )
        await service.complete_turn(
            sessionmaker,
            turn_id=begun.turn.id,
            attempt=begun.turn.attempt_count,
            expected_state_version=begun.state_version,
            content="ok",
        )
        seqs.append(begun.turn.seq)
    assert seqs == [1, 2, 1]


async def test_twenty_concurrent_begin_turn_calls_start_exactly_one_turn(
    sessionmaker: Maker, interview: InterviewSession
) -> None:
    async def attempt(index: int) -> str:
        try:
            await service.begin_turn(
                sessionmaker,
                session_id=interview.id,
                client_turn_id=uuid.uuid4(),
                content=f"message {index}",
            )
        except InterviewError as exc:
            return exc.code
        return "started"

    results = await asyncio.gather(*(attempt(i) for i in range(20)))
    assert results.count("started") == 1
    assert results.count("turn_in_progress") == 19
    async with sessionmaker() as db:
        running = await db.execute(
            select(func.count()).select_from(Turn).where(Turn.status == "running")
        )
        assert running.scalar_one() == 1
    assert await _count(sessionmaker, Message) == 1


async def test_twenty_concurrent_duplicates_create_one_candidate_message(
    sessionmaker: Maker, interview: InterviewSession
) -> None:
    client_turn_id = uuid.uuid4()

    async def attempt() -> str:
        try:
            await service.begin_turn(
                sessionmaker, session_id=interview.id, client_turn_id=client_turn_id, content="hi"
            )
        except InterviewError as exc:
            return exc.code
        return "started"

    results = await asyncio.gather(*(attempt() for _ in range(20)))
    assert results.count("started") == 1
    assert set(results) == {"started", "turn_in_progress"}
    assert await _count(sessionmaker, Message) == 1


async def test_the_partial_index_allows_one_running_turn_per_session(
    sessionmaker: Maker, interview: InterviewSession
) -> None:
    """The database itself refuses a second running turn, and the service's
    predicate recognises that violation.

    Scope (REA-111): this checks the predicate only. ``begin_turn`` and
    ``begin_retry`` lock the session row and refuse a running turn before the
    insert, so their ``except IntegrityError`` mapping to ``turn_in_progress`` is
    a defensive fallback that no test reaches today."""
    begun = await service.begin_turn(
        sessionmaker, session_id=interview.id, client_turn_id=uuid.uuid4(), content="hi"
    )
    with pytest.raises(IntegrityError) as excinfo:
        async with sessionmaker() as db, db.begin():
            db.add(
                Turn(
                    session_id=interview.id,
                    seq=2,
                    client_turn_id=uuid.uuid4(),
                    status="running",
                    workflow_version="test",
                )
            )
    assert service.is_running_turn_violation(excinfo.value)
    assert begun.turn.status == "running"


async def test_other_unique_violations_are_not_mistaken_for_a_running_turn(
    sessionmaker: Maker, interview: InterviewSession
) -> None:
    begun = await service.begin_turn(
        sessionmaker, session_id=interview.id, client_turn_id=uuid.uuid4(), content="hi"
    )
    await service.complete_turn(
        sessionmaker,
        turn_id=begun.turn.id,
        attempt=begun.turn.attempt_count,
        expected_state_version=begun.state_version,
        content="ok",
    )
    with pytest.raises(IntegrityError) as excinfo:
        async with sessionmaker() as db, db.begin():
            db.add(
                Turn(
                    session_id=interview.id,
                    seq=1,  # duplicate seq
                    client_turn_id=uuid.uuid4(),
                    status="completed",
                    workflow_version="test",
                )
            )
    assert not service.is_running_turn_violation(excinfo.value)


# --- complete / fail / cancel (D6) ---------------------------------------------------


async def test_complete_turn_writes_the_assistant_message_and_bumps_state_version(
    sessionmaker: Maker, interview: InterviewSession
) -> None:
    begun = await service.begin_turn(
        sessionmaker, session_id=interview.id, client_turn_id=uuid.uuid4(), content="hi"
    )
    completed = await service.complete_turn(
        sessionmaker,
        turn_id=begun.turn.id,
        attempt=begun.turn.attempt_count,
        expected_state_version=begun.state_version,
        content="answer",
    )

    turn = await _turn(sessionmaker, begun.turn.id)
    assert turn.status == "completed"
    assert turn.finished_at is not None
    message = completed.assistant
    assert message.role == "assistant" and message.content == "answer"
    assert await _roles(sessionmaker, turn.id) == ["candidate", "assistant"]
    assert begun.state_version == 1
    assert (await _session_row(sessionmaker, interview.id)).state_version == 2
    assert completed.state_version == 2


async def test_complete_turn_is_a_compare_and_set_on_the_version_tx1_saw(
    sessionmaker: Maker, interview: InterviewSession
) -> None:
    """D7 (M01 review, REA-111): a session changed since Tx1 refuses the commit,
    and nothing of the turn is written."""
    begun = await service.begin_turn(
        sessionmaker, session_id=interview.id, client_turn_id=uuid.uuid4(), content="hi"
    )
    async with sessionmaker() as db, db.begin():
        await db.execute(
            update(InterviewSession)
            .where(InterviewSession.id == interview.id)
            .values(state_version=InterviewSession.state_version + 1)
        )
    with pytest.raises(InterviewError) as excinfo:
        await service.complete_turn(
            sessionmaker,
            turn_id=begun.turn.id,
            attempt=begun.turn.attempt_count,
            expected_state_version=begun.state_version,
            content="answer",
        )
    assert excinfo.value.code == "state_conflict"
    assert await _roles(sessionmaker, begun.turn.id) == ["candidate"]
    assert (await _turn(sessionmaker, begun.turn.id)).status == "running"
    assert (await _session_row(sessionmaker, interview.id)).state_version == 2


@pytest.mark.parametrize(
    ("end", "code"), [("fail", "provider_timeout"), ("cancel", "cancelled_by_client")]
)
async def test_failed_or_cancelled_turn_keeps_only_the_candidate_message(
    sessionmaker: Maker, interview: InterviewSession, end: str, code: str
) -> None:
    begun = await service.begin_turn(
        sessionmaker, session_id=interview.id, client_turn_id=uuid.uuid4(), content="hi"
    )
    if end == "fail":
        await service.fail_turn(
            sessionmaker, turn_id=begun.turn.id, attempt=begun.turn.attempt_count, code=code
        )
    else:
        await service.cancel_turn(
            sessionmaker, turn_id=begun.turn.id, attempt=begun.turn.attempt_count
        )

    turn = await _turn(sessionmaker, begun.turn.id)
    assert turn.status == ("failed" if end == "fail" else "cancelled")
    assert turn.error_code == code
    assert turn.finished_at is not None
    assert await _roles(sessionmaker, turn.id) == ["candidate"]
    assert (await _session_row(sessionmaker, interview.id)).state_version == 1


async def test_a_turn_that_is_no_longer_running_cannot_complete(
    sessionmaker: Maker, interview: InterviewSession
) -> None:
    """For example after the startup sweep marked it failed."""
    begun = await service.begin_turn(
        sessionmaker, session_id=interview.id, client_turn_id=uuid.uuid4(), content="hi"
    )
    await service.fail_turn(
        sessionmaker,
        turn_id=begun.turn.id,
        attempt=begun.turn.attempt_count,
        code="process_restarted",
    )
    with pytest.raises(InterviewError) as excinfo:
        await service.complete_turn(
            sessionmaker,
            turn_id=begun.turn.id,
            attempt=begun.turn.attempt_count,
            expected_state_version=begun.state_version,
            content="late",
        )
    assert excinfo.value.code == "turn_not_running"
    assert await _roles(sessionmaker, begun.turn.id) == ["candidate"]
    assert (await _session_row(sessionmaker, interview.id)).state_version == 1


async def test_fail_turn_leaves_a_finished_turn_alone(
    sessionmaker: Maker, interview: InterviewSession
) -> None:
    begun = await service.begin_turn(
        sessionmaker, session_id=interview.id, client_turn_id=uuid.uuid4(), content="hi"
    )
    await service.complete_turn(
        sessionmaker,
        turn_id=begun.turn.id,
        attempt=begun.turn.attempt_count,
        expected_state_version=begun.state_version,
        content="ok",
    )
    await service.fail_turn(
        sessionmaker, turn_id=begun.turn.id, attempt=begun.turn.attempt_count, code="internal_error"
    )
    turn = await _turn(sessionmaker, begun.turn.id)
    assert (turn.status, turn.error_code) == ("completed", None)


async def test_cancel_write_survives_cancellation_of_the_caller(
    sessionmaker: Maker, interview: InterviewSession
) -> None:
    """D6: the status write runs under ``asyncio.shield``; the caller still sees
    ``CancelledError`` and must re-raise it."""
    begun = await service.begin_turn(
        sessionmaker, session_id=interview.id, client_turn_id=uuid.uuid4(), content="hi"
    )
    task = asyncio.create_task(
        service.cancel_turn(sessionmaker, turn_id=begun.turn.id, attempt=begun.turn.attempt_count)
    )
    await asyncio.sleep(0)  # let the task start its shielded write
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    async with asyncio.timeout(5):
        while (await _turn(sessionmaker, begun.turn.id)).status == "running":  # noqa: ASYNC110  # polls the database, not a local flag
            await asyncio.sleep(0.01)
    turn = await _turn(sessionmaker, begun.turn.id)
    assert (turn.status, turn.error_code) == ("cancelled", "cancelled_by_client")


# --- begin_retry --------------------------------------------------------------------


async def test_retry_reruns_the_latest_failed_turn(
    sessionmaker: Maker, interview: InterviewSession
) -> None:
    begun = await service.begin_turn(
        sessionmaker, session_id=interview.id, client_turn_id=uuid.uuid4(), content="hi"
    )
    await service.fail_turn(
        sessionmaker,
        turn_id=begun.turn.id,
        attempt=begun.turn.attempt_count,
        code="provider_timeout",
    )

    retried = await service.begin_retry(
        sessionmaker, session_id=interview.id, turn_id=begun.turn.id
    )
    turn = await _turn(sessionmaker, begun.turn.id)
    assert (turn.status, turn.attempt_count, turn.error_code, turn.finished_at) == (
        "running",
        2,
        None,
        None,
    )
    assert retried.candidate.id == begun.candidate.id
    assert await _count(sessionmaker, Message) == 1

    await service.complete_turn(
        sessionmaker,
        turn_id=turn.id,
        attempt=2,
        expected_state_version=retried.state_version,
        content="ok",
    )
    assert await _roles(sessionmaker, turn.id) == ["candidate", "assistant"]


async def _retry_code(sessionmaker: Maker, session_id: uuid.UUID, turn_id: uuid.UUID) -> str:
    with pytest.raises(InterviewError) as excinfo:
        await service.begin_retry(sessionmaker, session_id=session_id, turn_id=turn_id)
    return excinfo.value.code


async def test_retry_is_refused_for_running_completed_and_older_turns(
    sessionmaker: Maker, interview: InterviewSession
) -> None:
    """Spec §11 and REA-23: a running turn answers ``turn_in_progress`` and a
    completed one ``turn_already_completed``; only an older failed turn is
    ``turn_not_retryable``."""
    first = await service.begin_turn(
        sessionmaker, session_id=interview.id, client_turn_id=uuid.uuid4(), content="one"
    )
    assert await _retry_code(sessionmaker, interview.id, first.turn.id) == "turn_in_progress"

    await service.fail_turn(
        sessionmaker,
        turn_id=first.turn.id,
        attempt=first.turn.attempt_count,
        code="provider_timeout",
    )
    second = await service.begin_turn(
        sessionmaker, session_id=interview.id, client_turn_id=uuid.uuid4(), content="two"
    )
    await service.complete_turn(
        sessionmaker,
        turn_id=second.turn.id,
        attempt=second.turn.attempt_count,
        expected_state_version=second.state_version,
        content="ok",
    )

    # The failed turn is no longer the latest, and the latest is completed.
    assert await _retry_code(sessionmaker, interview.id, first.turn.id) == "turn_not_retryable"
    assert await _retry_code(sessionmaker, interview.id, second.turn.id) == "turn_already_completed"


async def test_retry_of_a_turn_from_another_session_is_refused(
    sessionmaker: Maker,
    interview: InterviewSession,
    test_settings: Settings,
    catalog: ScenarioCatalog,
) -> None:
    other = await _new_session(sessionmaker, test_settings, catalog)
    begun = await service.begin_turn(
        sessionmaker, session_id=other.id, client_turn_id=uuid.uuid4(), content="hi"
    )
    await service.fail_turn(
        sessionmaker,
        turn_id=begun.turn.id,
        attempt=begun.turn.attempt_count,
        code="provider_timeout",
    )
    assert await _retry_code(sessionmaker, interview.id, begun.turn.id) == "turn_not_retryable"
    assert await _retry_code(sessionmaker, interview.id, uuid.uuid4()) == "turn_not_retryable"


async def test_retry_on_an_unknown_session(sessionmaker: Maker) -> None:
    assert await _retry_code(sessionmaker, uuid.uuid4(), uuid.uuid4()) == "session_not_found"


# --- startup sweep and history ---------------------------------------------------------


async def test_sweep_marks_running_turns_failed(
    sessionmaker: Maker,
    interview: InterviewSession,
    test_settings: Settings,
    catalog: ScenarioCatalog,
) -> None:
    other = await _new_session(sessionmaker, test_settings, catalog)
    running = await service.begin_turn(
        sessionmaker, session_id=interview.id, client_turn_id=uuid.uuid4(), content="hi"
    )
    done = await service.begin_turn(
        sessionmaker, session_id=other.id, client_turn_id=uuid.uuid4(), content="hi"
    )
    await service.complete_turn(
        sessionmaker,
        turn_id=done.turn.id,
        attempt=done.turn.attempt_count,
        expected_state_version=done.state_version,
        content="ok",
    )

    assert await service.sweep_running_turns(sessionmaker) == 1

    swept = await _turn(sessionmaker, running.turn.id)
    assert (swept.status, swept.error_code) == ("failed", "process_restarted")
    assert swept.finished_at is not None
    assert (await _turn(sessionmaker, done.turn.id)).status == "completed"
    # The session is usable again: the swept turn can be retried.
    await service.begin_retry(sessionmaker, session_id=interview.id, turn_id=swept.id)


async def test_history_has_completed_turns_and_the_current_candidate_message(
    sessionmaker: Maker, interview: InterviewSession
) -> None:
    first = await service.begin_turn(
        sessionmaker, session_id=interview.id, client_turn_id=uuid.uuid4(), content="q1"
    )
    await service.complete_turn(
        sessionmaker,
        turn_id=first.turn.id,
        attempt=first.turn.attempt_count,
        expected_state_version=first.state_version,
        content="a1",
    )
    failed = await service.begin_turn(
        sessionmaker, session_id=interview.id, client_turn_id=uuid.uuid4(), content="lost"
    )
    await service.fail_turn(
        sessionmaker,
        turn_id=failed.turn.id,
        attempt=failed.turn.attempt_count,
        code="provider_timeout",
    )
    third = await service.begin_turn(
        sessionmaker, session_id=interview.id, client_turn_id=uuid.uuid4(), content="q3"
    )

    history = await service.load_history(sessionmaker, turn_id=third.turn.id)
    assert [(m.role, m.content) for m in history] == [
        ("candidate", "q1"),
        ("assistant", "a1"),
        ("candidate", "q3"),
    ]


async def test_session_view_lists_turns_and_messages_in_order(
    sessionmaker: Maker, interview: InterviewSession
) -> None:
    first = await service.begin_turn(
        sessionmaker, session_id=interview.id, client_turn_id=uuid.uuid4(), content="q1"
    )
    await service.complete_turn(
        sessionmaker,
        turn_id=first.turn.id,
        attempt=first.turn.attempt_count,
        expected_state_version=first.state_version,
        content="a1",
    )
    second = await service.begin_turn(
        sessionmaker, session_id=interview.id, client_turn_id=uuid.uuid4(), content="q2"
    )
    await service.fail_turn(
        sessionmaker,
        turn_id=second.turn.id,
        attempt=second.turn.attempt_count,
        code="provider_timeout",
    )

    view = await service.get_session_view(sessionmaker, interview.id)
    assert view.session.id == interview.id
    assert [(m.role, m.content) for m in view.messages] == [
        ("candidate", "q1"),
        ("assistant", "a1"),
        ("candidate", "q2"),
    ]
    assert [(t.seq, t.status) for t in view.turns] == [(1, "completed"), (2, "failed")]


async def test_session_view_of_an_unknown_session(sessionmaker: Maker) -> None:
    with pytest.raises(InterviewError) as excinfo:
        await service.get_session_view(sessionmaker, uuid.uuid4())
    assert excinfo.value.code == "session_not_found"


async def test_stored_model_config_is_validated_on_read(
    sessionmaker: Maker, interview: InterviewSession
) -> None:
    async with sessionmaker() as db, db.begin():
        await db.execute(
            update(InterviewSession)
            .where(InterviewSession.id == interview.id)
            .values(model_config={"fast": ""})
        )
    with pytest.raises(ValueError, match="model_config"):
        await service.get_session_view(sessionmaker, interview.id)


# --- schema constraints ---------------------------------------------------------------


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE interview_sessions SET provider = 'anthropic'",
        "UPDATE interview_sessions SET status = 'archived'",
        # M02 (0004_interview_state): phases, lifecycle and counters.
        "UPDATE interview_sessions SET current_phase = 'wrap_up'",
        "UPDATE interview_sessions SET phase_turn_count = -1",
        "UPDATE interview_sessions SET completion_kind = 'aborted'",
        # The lifecycle columns must agree (D2).
        "UPDATE interview_sessions SET status = 'paused'",  # clock still running
        "UPDATE interview_sessions SET status = 'completed', active_since = NULL",
        "UPDATE interview_sessions SET current_phase = 'completed'",
        "UPDATE turns SET phase_at_start = 'completed'",
        "UPDATE turns SET status = 'done'",
        "UPDATE messages SET role = 'system'",
    ],
)
async def test_check_constraints(
    sessionmaker: Maker, interview: InterviewSession, statement: str
) -> None:
    begun = await service.begin_turn(
        sessionmaker, session_id=interview.id, client_turn_id=uuid.uuid4(), content="hi"
    )
    assert begun.turn.id
    with pytest.raises(IntegrityError):
        async with sessionmaker() as db, db.begin():
            await db.execute(text(statement))


async def test_one_message_per_role_and_turn(
    sessionmaker: Maker, interview: InterviewSession
) -> None:
    begun = await service.begin_turn(
        sessionmaker, session_id=interview.id, client_turn_id=uuid.uuid4(), content="hi"
    )
    with pytest.raises(IntegrityError):
        async with sessionmaker() as db, db.begin():
            db.add(
                Message(
                    session_id=interview.id,
                    turn_id=begun.turn.id,
                    role="candidate",
                    content="again",
                )
            )


async def test_a_late_write_from_an_earlier_attempt_cannot_end_the_retry(
    sessionmaker: Maker, interview: InterviewSession
) -> None:
    """Cancellation is best effort: attempt 1 may still finish after a retry began."""
    begun = await service.begin_turn(
        sessionmaker, session_id=interview.id, client_turn_id=uuid.uuid4(), content="hi"
    )
    await service.cancel_turn(sessionmaker, turn_id=begun.turn.id, attempt=1)
    retried = await service.begin_retry(
        sessionmaker, session_id=interview.id, turn_id=begun.turn.id
    )
    assert retried.turn.attempt_count == 2

    with pytest.raises(InterviewError) as excinfo:
        await service.complete_turn(
            sessionmaker,
            turn_id=begun.turn.id,
            attempt=1,
            expected_state_version=begun.state_version,
            content="old",
        )
    assert excinfo.value.code == "turn_not_running"
    await service.fail_turn(sessionmaker, turn_id=begun.turn.id, attempt=1, code="internal_error")
    await service.cancel_turn(sessionmaker, turn_id=begun.turn.id, attempt=1)
    assert (await _turn(sessionmaker, begun.turn.id)).status == "running"

    await service.complete_turn(
        sessionmaker,
        turn_id=begun.turn.id,
        attempt=2,
        expected_state_version=begun.state_version,
        content="new",
    )
    assert await _roles(sessionmaker, begun.turn.id) == ["candidate", "assistant"]


async def test_concurrent_complete_and_retry_do_not_deadlock(
    sessionmaker: Maker, interview: InterviewSession
) -> None:
    """Both lock session then turn; whichever runs second gets a coded refusal."""
    for _ in range(10):
        begun = await service.begin_turn(
            sessionmaker, session_id=interview.id, client_turn_id=uuid.uuid4(), content="hi"
        )
        outcomes = await asyncio.gather(
            service.complete_turn(
                sessionmaker,
                turn_id=begun.turn.id,
                attempt=1,
                expected_state_version=begun.state_version,
                content="ok",
            ),
            service.begin_retry(sessionmaker, session_id=interview.id, turn_id=begun.turn.id),
            return_exceptions=True,
        )
        for outcome in outcomes:
            if isinstance(outcome, BaseException):
                assert isinstance(outcome, InterviewError), repr(outcome)
        assert (await _turn(sessionmaker, begun.turn.id)).status == "completed"


# --- M02 decision-first turns (REA-19) ----------------------------------------------


async def test_begin_turn_records_the_phase_and_the_workflow_version(
    sessionmaker: Maker, interview: InterviewSession
) -> None:
    begun = await service.begin_turn(
        sessionmaker,
        session_id=interview.id,
        client_turn_id=uuid.uuid4(),
        content="hi",
        workflow_version=service.DECISION_FIRST_WORKFLOW_VERSION,
    )
    turn = await _turn(sessionmaker, begun.turn.id)
    assert (turn.phase_at_start, turn.workflow_version) == (
        "problem_introduction",
        "decision-first@6",
    )


async def test_begin_turn_keeps_the_m01_baseline_version_by_default(
    sessionmaker: Maker, interview: InterviewSession
) -> None:
    """The eval runner still runs the baseline for the T08 comparison."""
    begun = await service.begin_turn(
        sessionmaker, session_id=interview.id, client_turn_id=uuid.uuid4(), content="hi"
    )
    assert (await _turn(sessionmaker, begun.turn.id)).workflow_version == "baseline-single-pass@1"


async def test_a_retry_runs_and_records_the_workflow_it_is_given(
    sessionmaker: Maker, interview: InterviewSession
) -> None:
    """Decided on 2026-12-02: a baseline turn retried after M02 runs decision-first
    and says so."""
    begun = await service.begin_turn(
        sessionmaker, session_id=interview.id, client_turn_id=uuid.uuid4(), content="hi"
    )
    await service.fail_turn(sessionmaker, turn_id=begun.turn.id, attempt=1, code="internal_error")
    async with sessionmaker() as db, db.begin():
        await db.execute(update(Turn).where(Turn.id == begun.turn.id).values(phase_at_start=None))

    retried = await service.begin_retry(
        sessionmaker,
        session_id=interview.id,
        turn_id=begun.turn.id,
        workflow_version=service.DECISION_FIRST_WORKFLOW_VERSION,
    )
    assert retried.turn.workflow_version == "decision-first@6"
    assert retried.turn.phase_at_start == "problem_introduction"


async def test_turn_inputs_carry_the_transcript_state_and_the_evidence_ids(
    sessionmaker: Maker, interview: InterviewSession
) -> None:
    first = await service.begin_turn(
        sessionmaker, session_id=interview.id, client_turn_id=uuid.uuid4(), content="one"
    )
    await service.complete_turn(
        sessionmaker,
        turn_id=first.turn.id,
        attempt=1,
        expected_state_version=first.state_version,
        content="reply",
    )
    failed = await service.begin_turn(
        sessionmaker, session_id=interview.id, client_turn_id=uuid.uuid4(), content="lost"
    )
    await service.fail_turn(sessionmaker, turn_id=failed.turn.id, attempt=1, code="internal_error")
    # A candidate message of an earlier phase is never evidence for this one.
    older = await service.begin_turn(
        sessionmaker, session_id=interview.id, client_turn_id=uuid.uuid4(), content="old phase"
    )
    await service.fail_turn(sessionmaker, turn_id=older.turn.id, attempt=1, code="internal_error")
    async with sessionmaker() as db, db.begin():
        await db.execute(
            update(Turn).where(Turn.id == older.turn.id).values(phase_at_start="deep_dive")
        )
    current = await service.begin_turn(
        sessionmaker, session_id=interview.id, client_turn_id=uuid.uuid4(), content="two"
    )

    inputs = await service.load_turn_inputs(sessionmaker, turn_id=current.turn.id)

    assert (inputs.session_id, inputs.turn_id) == (interview.id, current.turn.id)
    assert inputs.candidate_message_id == current.candidate.id
    assert inputs.current_phase == "problem_introduction"
    assert inputs.phase_turn_count == 0
    assert inputs.domain_state.coverage == {}
    assert inputs.scenario.scenario_id == SCENARIO_ID
    # D6: completed turns, then this turn's candidate message. Failed turns are left out.
    assert [(e.role, e.content, e.phase) for e in inputs.transcript] == [
        ("candidate", "one", "problem_introduction"),
        ("assistant", "reply", "problem_introduction"),
        ("candidate", "two", "problem_introduction"),
    ]
    assert inputs.transcript[0].message_id == first.candidate.id
    # Module spec §8 (REA-27): only the candidate messages of the current phase
    # that the decision sees, completed turns and this one. A failed turn's
    # message is never evidence: the model never saw it.
    assert inputs.evidence_message_ids == frozenset(
        {str(first.candidate.id), str(current.candidate.id)}
    )


async def test_turn_inputs_place_m01_turns_in_the_first_phase(
    sessionmaker: Maker, interview: InterviewSession
) -> None:
    """Turns stored before M02 have no ``phase_at_start``; every such session was
    still in its first phase, the migration's default."""
    first = await service.begin_turn(
        sessionmaker, session_id=interview.id, client_turn_id=uuid.uuid4(), content="m01"
    )
    await service.complete_turn(
        sessionmaker,
        turn_id=first.turn.id,
        attempt=1,
        expected_state_version=first.state_version,
        content="reply",
    )
    async with sessionmaker() as db, db.begin():
        await db.execute(update(Turn).where(Turn.id == first.turn.id).values(phase_at_start=None))
    current = await service.begin_turn(
        sessionmaker, session_id=interview.id, client_turn_id=uuid.uuid4(), content="m02"
    )
    inputs = await service.load_turn_inputs(sessionmaker, turn_id=current.turn.id)
    assert [e.phase for e in inputs.transcript] == ["problem_introduction"] * 3
    assert str(first.candidate.id) in inputs.evidence_message_ids
