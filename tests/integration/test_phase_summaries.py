"""Phase summaries against real PostgreSQL, keyless (M03 D5, D6, D7, A4, A6; REA-20).

``ensure_phase_summaries`` summarizes every completed phase that has no summary
yet, in phase order: one structured call (task ``summary``) over the raw
messages of that phase's completed turns, the facts validated against them,
one ``phase_summaries`` row in its own transaction. Every call runs on the fake
adapter; its ``llm_calls`` rows are written by the real recorder.
"""

import asyncio
import functools
import json
import uuid
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
import structlog
from sqlalchemy import func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings
from app.content.loader import CONTENT_DIR, ScenarioCatalog, load_catalog
from app.context.summaries import PhaseSummaryRow, transcript_sha256
from app.interview import phase_summaries, service
from app.interview.domain.phases import INTERVIEW_PHASE_ORDER, Phase
from app.interview.models import InterviewSession, Message, PhaseTransition, Turn
from app.interview.phase_summaries import ensure_phase_summaries
from app.llm.contracts import Correlation, LlmRequest, ModelCapabilities, ModelConfig
from app.llm.errors import LlmError, ProviderMismatchError
from app.llm.fake import FakeLlmAdapter, FakeStructured
from app.llm.gateway import LlmGateway
from app.observability.llm_calls import record_llm_call
from app.observability.models import LlmCall
from app.settings.credentials import CredentialStore
from evals.dataset import ContextRetentionCase, load_cases
from tests.content_fixtures import SCENARIO_ID
from tests.integration.interview_fixtures import fake_mode

type Maker = async_sessionmaker[AsyncSession]

REPO_ROOT = Path(__file__).resolve().parents[2]
RETENTION_DEV = REPO_ROOT / "evals/datasets/workflow/context_retention/dev/cases.jsonl"
PHASES = list(INTERVIEW_PHASE_ORDER)
INTRO, REQUIREMENTS, CAPACITY = PHASES[0], PHASES[1], PHASES[2]


@pytest.fixture(scope="module")
def catalog() -> ScenarioCatalog:
    return load_catalog(CONTENT_DIR)


@pytest.fixture(autouse=True)
def _no_cached_loggers(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """A fresh ``phase_summaries`` logger, not cached while these tests run.

    ``configure_logging`` turns ``cache_logger_on_first_use`` on. A logger cached
    then keeps the processor list of that configuration. ``capture_logs`` edits
    the current list in place, so after another ``configure_logging`` (any later
    ``create_app``) a logger cached earlier no longer reaches it. An earlier
    test file can cache the module logger this way (``test_turns_api`` does,
    REA-140), so the tests that read its events get a fresh one. Caching stays
    off here so that no logger cached in this file hides later tests' lines.
    """
    cached = structlog.get_config()["cache_logger_on_first_use"]
    structlog.configure(cache_logger_on_first_use=False)
    monkeypatch.setattr(
        phase_summaries, "logger", structlog.stdlib.get_logger(phase_summaries.__name__)
    )
    yield
    structlog.configure(cache_logger_on_first_use=cached)


# --- Seeding a session's history -------------------------------------------------------


@dataclass
class Seeded:
    session_id: uuid.UUID
    model_config: ModelConfig
    # Per phase: the messages of its completed turns, in order, as (id, role, content).
    messages: dict[Phase, list[tuple[uuid.UUID, str, str]]] = field(default_factory=dict)
    # Per phase: the candidate message of each failed or cancelled turn.
    excluded: dict[Phase, list[uuid.UUID]] = field(default_factory=dict)

    def candidate_ids(self, phase: Phase) -> list[uuid.UUID]:
        return [mid for mid, role, _ in self.messages[phase] if role == "candidate"]

    def all_ids(self, phase: Phase) -> list[uuid.UUID]:
        return [mid for mid, _, _ in self.messages[phase]]


async def new_session(sessionmaker: Maker, settings: Settings, catalog: ScenarioCatalog) -> Seeded:
    row = await service.create_session(
        sessionmaker,
        catalog=catalog,
        settings=fake_mode(settings),
        credentials=CredentialStore({}),
        scenario_id=SCENARIO_ID,
        provider="openai",
    )
    config = await service.load_llm_config(sessionmaker, row.id)
    return Seeded(session_id=row.id, model_config=config.model_config)


async def seed(
    sessionmaker: Maker,
    seeded: Seeded,
    turns: dict[Phase, Sequence[tuple[str, str]]],
    *,
    current: Phase,
    failed: dict[Phase, Sequence[str]] | None = None,
    cancelled: dict[Phase, Sequence[str]] | None = None,
) -> Seeded:
    """Stores completed turns (candidate, reply) per phase, in phase order, and the
    phase transitions up to ``current``. A failed or cancelled turn of a phase is
    stored first, with its candidate message only, as Tx1 leaves it."""
    failed, cancelled = failed or {}, cancelled or {}
    async with sessionmaker() as db, db.begin():
        seq = 0

        def turn(phase: Phase, status: str) -> Turn:
            nonlocal seq
            seq += 1
            row = Turn(
                id=uuid.uuid4(),
                session_id=seeded.session_id,
                seq=seq,
                client_turn_id=uuid.uuid4(),
                status=status,
                workflow_version=service.DECISION_FIRST_WORKFLOW_VERSION,
                phase_at_start=phase.value,
            )
            db.add(row)
            return row

        def message(row: Turn, role: str, content: str) -> uuid.UUID:
            mid = uuid.uuid4()
            db.add(
                Message(
                    id=mid, session_id=seeded.session_id, turn_id=row.id, role=role, content=content
                )
            )
            return mid

        for phase in PHASES[: PHASES.index(current) + 1]:
            for status, texts in (("failed", failed), ("cancelled", cancelled)):
                for content in texts.get(phase, ()):
                    row = turn(phase, status)
                    await db.flush()
                    seeded.excluded.setdefault(phase, []).append(message(row, "candidate", content))
            for candidate, reply in turns.get(phase, ()):
                row = turn(phase, "completed")
                await db.flush()
                seeded.messages.setdefault(phase, []).append(
                    (message(row, "candidate", candidate), "candidate", candidate)
                )
                seeded.messages[phase].append(
                    (message(row, "assistant", reply), "assistant", reply)
                )
            await db.flush()
            if phase is not current:
                db.add(
                    PhaseTransition(
                        session_id=seeded.session_id,
                        turn_id=row.id,
                        from_phase=phase.value,
                        to_phase=PHASES[PHASES.index(phase) + 1].value,
                        exit_reason="coverage_met",
                        unmet_item_ids=[],
                        coverage_snapshot={},
                    )
                )
        await db.execute(
            update(InterviewSession)
            .where(InterviewSession.id == seeded.session_id)
            .values(current_phase=current.value)
        )
    return seeded


def two_turns(phase: Phase) -> list[tuple[str, str]]:
    return [
        (f"First answer in {phase.value}.", f"Reply one in {phase.value}."),
        (f"Second answer in {phase.value}.", f"Reply two in {phase.value}."),
    ]


# --- Gateway and answers -----------------------------------------------------------------


def gateway_for(
    sessionmaker: Maker,
    seeded: Seeded,
    *entries: FakeStructured | LlmError,
    provider: str = "openai",
    **adapter: Any,
) -> tuple[LlmGateway, FakeLlmAdapter]:
    fake = FakeLlmAdapter(provider, script=[], structured=entries, **adapter)
    recorder = functools.partial(record_llm_call, sessionmaker)
    return LlmGateway(provider, fake, model_config=seeded.model_config, recorder=recorder), fake


def answer(*facts: dict[str, Any], text: str = "A summary of the phase.") -> FakeStructured:
    return FakeStructured(
        json.dumps({"schema_version": 1, "summary_text": text, "facts": list(facts)})
    )


def fact(*ids: object, statement: str = "A fact.", kind: str = "constraint") -> dict[str, Any]:
    return {
        "kind": kind,
        "statement": statement,
        "value": None,
        "evidence_message_ids": [str(i) for i in ids],
    }


def correlation(seeded: Seeded) -> Correlation:
    return Correlation(session_id=seeded.session_id, turn_id=None)


async def summary_rows(sessionmaker: Maker, session_id: uuid.UUID) -> list[PhaseSummaryRow]:
    async with sessionmaker() as db:
        rows = await db.execute(
            select(PhaseSummaryRow)
            .where(PhaseSummaryRow.session_id == session_id)
            .order_by(PhaseSummaryRow.created_at)
        )
        return list(rows.scalars().all())


async def llm_calls(sessionmaker: Maker, session_id: uuid.UUID) -> list[LlmCall]:
    async with sessionmaker() as db:
        rows = await db.execute(
            select(LlmCall).where(LlmCall.session_id == session_id).order_by(LlmCall.started_at)
        )
        return list(rows.scalars().all())


def request_text(request: LlmRequest) -> str:
    return "\n".join(m.content for m in request.messages)


def transcript_messages(request: LlmRequest) -> list[tuple[str, str]]:
    return [(m.role, m.content) for m in request.messages if m.role != "system"]


def expected_transcript(seeded: Seeded, phase: Phase) -> list[tuple[str, str]]:
    return [
        ("user", f'<candidate_message id="{mid}">{content}</candidate_message>')
        if role == "candidate"
        else ("assistant", content)
        for mid, role, content in seeded.messages[phase]
    ]


# --- AC1: one row, idempotent -------------------------------------------------------------


async def test_a_completed_phase_gets_exactly_one_summary_and_a_second_run_makes_no_call(
    sessionmaker: Maker, test_settings: Settings, catalog: ScenarioCatalog
) -> None:
    seeded = await new_session(sessionmaker, test_settings, catalog)
    await seed(sessionmaker, seeded, {INTRO: two_turns(INTRO)}, current=REQUIREMENTS)
    first_candidate = seeded.candidate_ids(INTRO)[0]
    gateway, fake = gateway_for(
        sessionmaker, seeded, answer(fact(first_candidate, statement="It shortens links."))
    )

    with structlog.testing.capture_logs() as logs:
        summaries = await ensure_phase_summaries(
            sessionmaker, gateway, session_id=seeded.session_id, correlation=correlation(seeded)
        )

    (row,) = await summary_rows(sessionmaker, seeded.session_id)
    (call,) = await llm_calls(sessionmaker, seeded.session_id)
    assert len(fake.structured_requests) == 1
    assert row.phase == INTRO.value
    assert row.prompt_version == "summary@1"
    assert row.llm_call_id == call.id
    assert (call.task, call.status, call.prompt_version) == ("summary", "succeeded", "summary@1")
    ids = seeded.all_ids(INTRO)
    assert (row.source_first_message_id, row.source_last_message_id) == (ids[0], ids[-1])
    assert row.source_transcript_sha256 == transcript_sha256(
        [(mid, content) for mid, _, content in seeded.messages[INTRO]]
    )
    assert row.content["schema_version"] == 1
    assert row.content["facts"][0]["evidence_message_ids"] == [str(first_candidate)]
    assert [(s.phase, s.content.summary_text) for s in summaries] == [
        (INTRO, "A summary of the phase.")
    ]
    (created,) = [log for log in logs if log["event"] == "phase_summary_created"]
    assert created["facts_kept"] == 1 and created["facts_dropped"] == 0
    assert created["phase"] == INTRO.value
    assert created["llm_call_id"] == str(call.id)

    # Again: nothing to do, no call, no row; the stored summary is returned.
    again = await ensure_phase_summaries(sessionmaker, gateway, session_id=seeded.session_id)
    assert len(fake.structured_requests) == 1
    assert len(await summary_rows(sessionmaker, seeded.session_id)) == 1
    assert len(await llm_calls(sessionmaker, seeded.session_id)) == 1
    assert again == summaries


async def test_no_completed_phase_means_no_call(
    sessionmaker: Maker, test_settings: Settings, catalog: ScenarioCatalog
) -> None:
    seeded = await new_session(sessionmaker, test_settings, catalog)
    await seed(sessionmaker, seeded, {INTRO: two_turns(INTRO)}, current=INTRO)
    gateway, fake = gateway_for(sessionmaker, seeded)
    assert await ensure_phase_summaries(sessionmaker, gateway, session_id=seeded.session_id) == ()
    assert fake.structured_requests == ()


async def test_two_concurrent_runs_store_one_row_and_both_return_it(
    sessionmaker: Maker, test_settings: Settings, catalog: ScenarioCatalog
) -> None:
    """D7: a concurrent insert is a no-op; the loser reuses the stored row."""
    seeded = await new_session(sessionmaker, test_settings, catalog)
    await seed(sessionmaker, seeded, {INTRO: two_turns(INTRO)}, current=REQUIREMENTS)
    gateways = [gateway_for(sessionmaker, seeded, answer(text=f"Run {n}."))[0] for n in range(2)]
    results = await asyncio.gather(
        *(ensure_phase_summaries(sessionmaker, g, session_id=seeded.session_id) for g in gateways)
    )
    (row,) = await summary_rows(sessionmaker, seeded.session_id)
    assert results[0] == results[1]
    assert results[0][0].content.summary_text == row.content["summary_text"]


async def test_completed_phases_are_summarized_in_order_with_the_earlier_facts(
    sessionmaker: Maker, test_settings: Settings, catalog: ScenarioCatalog
) -> None:
    seeded = await new_session(sessionmaker, test_settings, catalog)
    await seed(
        sessionmaker,
        seeded,
        {INTRO: two_turns(INTRO), REQUIREMENTS: two_turns(REQUIREMENTS)},
        current=CAPACITY,
    )
    gateway, fake = gateway_for(
        sessionmaker,
        seeded,
        answer(fact(seeded.candidate_ids(INTRO)[0], statement="INTRO-FACT-41 links never expire.")),
        answer(text="Second."),
    )
    summaries = await ensure_phase_summaries(sessionmaker, gateway, session_id=seeded.session_id)
    assert [s.phase for s in summaries] == [INTRO, REQUIREMENTS]
    first, second = fake.structured_requests
    assert transcript_messages(first[0]) == expected_transcript(seeded, INTRO)
    assert transcript_messages(second[0]) == expected_transcript(seeded, REQUIREMENTS)
    assert "INTRO-FACT-41 links never expire." in second[0].messages[0].content


async def test_a_completed_phase_without_messages_is_skipped_without_a_call(
    sessionmaker: Maker, test_settings: Settings, catalog: ScenarioCatalog
) -> None:
    """Only an early finish can leave one: the phase ended before any turn of it."""
    seeded = await new_session(sessionmaker, test_settings, catalog)
    await seed(sessionmaker, seeded, {INTRO: two_turns(INTRO)}, current=REQUIREMENTS)
    async with sessionmaker() as db, db.begin():
        db.add(
            PhaseTransition(
                session_id=seeded.session_id,
                turn_id=None,
                from_phase=REQUIREMENTS.value,
                to_phase=Phase.COMPLETED.value,
                exit_reason="early_finish",
                unmet_item_ids=[],
                coverage_snapshot={},
            )
        )
    gateway, fake = gateway_for(sessionmaker, seeded, answer())
    with structlog.testing.capture_logs() as logs:
        summaries = await ensure_phase_summaries(
            sessionmaker, gateway, session_id=seeded.session_id
        )
    assert [s.phase for s in summaries] == [INTRO]
    assert len(fake.structured_requests) == 1
    (skipped,) = [log for log in logs if log["event"] == "phase_summary_skipped"]
    assert skipped["phase"] == REQUIREMENTS.value


# --- AC2, AC5: the input is the phase's raw messages of completed turns only --------------


async def test_the_request_holds_only_that_phases_raw_messages_and_no_summary_text(
    sessionmaker: Maker, test_settings: Settings, catalog: ScenarioCatalog
) -> None:
    seeded = await new_session(sessionmaker, test_settings, catalog)
    await seed(
        sessionmaker,
        seeded,
        {
            INTRO: two_turns(INTRO),
            REQUIREMENTS: two_turns(REQUIREMENTS),
            CAPACITY: [("Current phase text, not summarized.", "Current reply.")],
        },
        current=CAPACITY,
    )
    gateway, fake = gateway_for(
        sessionmaker,
        seeded,
        answer(
            fact(seeded.candidate_ids(INTRO)[0], statement="An intro fact."),
            text="SUMMARY-TEXT-CANARY of the introduction.",
        ),
        answer(text="SUMMARY-TEXT-CANARY of the requirements."),
    )
    await ensure_phase_summaries(sessionmaker, gateway, session_id=seeded.session_id)

    _, (second, _) = fake.structured_requests
    rendered = request_text(second)
    # Only the requirements messages, verbatim, as the transcript.
    assert transcript_messages(second) == expected_transcript(seeded, REQUIREMENTS)
    # No text of a stored summary: no summary of summaries (approved for REA-20:
    # the earlier phases' structured facts are an input, D4).
    assert "SUMMARY-TEXT-CANARY" not in rendered
    assert "An intro fact." in rendered
    for phase in (INTRO, CAPACITY):
        for _, _, content in seeded.messages[phase]:
            assert content not in rendered


async def test_messages_of_failed_and_cancelled_turns_are_not_summarized(
    sessionmaker: Maker, test_settings: Settings, catalog: ScenarioCatalog
) -> None:
    seeded = await new_session(sessionmaker, test_settings, catalog)
    await seed(
        sessionmaker,
        seeded,
        {INTRO: two_turns(INTRO)},
        current=REQUIREMENTS,
        failed={INTRO: ["FAILED-TURN-TEXT"]},
        cancelled={INTRO: ["CANCELLED-TURN-TEXT"]},
    )
    gateway, fake = gateway_for(sessionmaker, seeded, answer())
    await ensure_phase_summaries(sessionmaker, gateway, session_id=seeded.session_id)
    ((request, _),) = fake.structured_requests
    rendered = request_text(request)
    assert "FAILED-TURN-TEXT" not in rendered
    assert "CANCELLED-TURN-TEXT" not in rendered
    assert transcript_messages(request) == expected_transcript(seeded, INTRO)
    (row,) = await summary_rows(sessionmaker, seeded.session_id)
    assert row.source_first_message_id == seeded.all_ids(INTRO)[0]


# --- AC3: seeded facts of a synthetic eval case ---------------------------------------------


@pytest.mark.parametrize(
    "case", load_cases(RETENTION_DEV, ContextRetentionCase), ids=lambda c: c.id
)
async def test_seeded_facts_of_a_synthetic_case_are_kept_with_their_evidence(
    case: ContextRetentionCase,
    sessionmaker: Maker,
    test_settings: Settings,
    catalog: ScenarioCatalog,
) -> None:
    seeded = await new_session(sessionmaker, test_settings, catalog)
    turns = {Phase(p.phase): [(t.candidate, t.assistant) for t in p.turns] for p in case.phases}
    await seed(sessionmaker, seeded, turns, current=Phase(case.current_phase))
    answers = [
        FakeStructured(
            case.fake_summary_json(p.phase, [str(i) for i in seeded.candidate_ids(Phase(p.phase))])
        )
        for p in case.phases
    ]
    gateway, _ = gateway_for(sessionmaker, seeded, *answers)
    summaries = {
        s.phase: s
        for s in await ensure_phase_summaries(sessionmaker, gateway, session_id=seeded.session_id)
    }
    for seeded_fact in case.seeded_facts:
        phase = Phase(seeded_fact.phase)
        source = seeded.candidate_ids(phase)[seeded_fact.turn]
        matches = [
            f
            for f in summaries[phase].content.facts
            if f.kind == seeded_fact.kind
            and all(s.casefold() in f.statement.casefold() for s in seeded_fact.must_contain)
        ]
        assert matches, seeded_fact.id
        for match in matches:
            assert source in match.evidence_message_ids, seeded_fact.id
            assert set(match.evidence_message_ids) <= set(seeded.candidate_ids(phase))


# --- AC4: invalid evidence is dropped and counted -------------------------------------------


async def test_facts_citing_another_phase_session_or_an_excluded_turn_are_dropped(
    sessionmaker: Maker, test_settings: Settings, catalog: ScenarioCatalog
) -> None:
    other = await new_session(sessionmaker, test_settings, catalog)
    await seed(sessionmaker, other, {INTRO: two_turns(INTRO)}, current=REQUIREMENTS)
    seeded = await new_session(sessionmaker, test_settings, catalog)
    await seed(
        sessionmaker,
        seeded,
        {INTRO: two_turns(INTRO), REQUIREMENTS: two_turns(REQUIREMENTS)},
        current=CAPACITY,
        failed={REQUIREMENTS: ["Failed."]},
        cancelled={REQUIREMENTS: ["Cancelled."]},
    )
    valid = seeded.candidate_ids(REQUIREMENTS)
    gateway, _ = gateway_for(
        sessionmaker,
        seeded,
        answer(),
        answer(
            fact(valid[0], statement="Kept."),
            fact(seeded.candidate_ids(INTRO)[0], statement="Another phase."),
            fact(other.candidate_ids(INTRO)[0], statement="Another session."),
            fact(seeded.excluded[REQUIREMENTS][0], statement="A failed turn."),
            fact(seeded.excluded[REQUIREMENTS][1], statement="A cancelled turn."),
            fact(seeded.all_ids(REQUIREMENTS)[1], statement="An interviewer message."),
            fact(valid[1], seeded.excluded[REQUIREMENTS][0], statement="Kept, one id removed."),
        ),
    )
    with structlog.testing.capture_logs() as logs:
        summaries = await ensure_phase_summaries(
            sessionmaker, gateway, session_id=seeded.session_id
        )
    requirements = summaries[1].content
    assert [(f.statement, f.evidence_message_ids) for f in requirements.facts] == [
        ("Kept.", (valid[0],)),
        ("Kept, one id removed.", (valid[1],)),
    ]
    created = [log for log in logs if log["event"] == "phase_summary_created"]
    assert [(c["phase"], c["facts_kept"], c["facts_dropped"]) for c in created] == [
        (INTRO.value, 0, 0),
        (REQUIREMENTS.value, 2, 5),
    ]


# --- AC6, AC7: failures leave no row and keep the llm_calls row -----------------------------


@pytest.mark.parametrize(
    ("entry", "code", "retryable", "gateway_code"),
    [
        (FakeStructured("{not json"), "phase_summary_invalid", True, "decision_invalid"),
        (
            LlmError("down", code="provider_unavailable"),
            "phase_summary_failed",
            True,
            "provider_unavailable",
        ),
        (FakeStructured("{}", refused=True), "decision_refused", False, "decision_refused"),
        (
            FakeStructured("{}", finish_reason="content_filter"),
            "content_policy",
            False,
            "content_policy",
        ),
        (
            FakeStructured('{"schema_version": 1, "summ', finish_reason="length"),
            "decision_truncated",
            True,
            "decision_truncated",
        ),
    ],
    ids=["invalid", "transport", "refused", "content_filter", "truncated"],
)
async def test_a_failed_summary_stores_no_row_and_keeps_the_gateway_code_in_llm_calls(
    entry: FakeStructured | LlmError,
    code: str,
    retryable: bool,
    gateway_code: str,
    sessionmaker: Maker,
    test_settings: Settings,
    catalog: ScenarioCatalog,
) -> None:
    seeded = await new_session(sessionmaker, test_settings, catalog)
    await seed(sessionmaker, seeded, {INTRO: two_turns(INTRO)}, current=REQUIREMENTS)
    gateway, _ = gateway_for(sessionmaker, seeded, entry)
    with pytest.raises(LlmError) as raised:
        await ensure_phase_summaries(sessionmaker, gateway, session_id=seeded.session_id)
    assert (raised.value.code, raised.value.retryable) == (code, retryable)
    assert await summary_rows(sessionmaker, seeded.session_id) == []
    (call,) = await llm_calls(sessionmaker, seeded.session_id)
    assert (call.task, call.status, call.error_code) == ("summary", "failed", gateway_code)

    # The retry that follows reuses nothing broken: it makes the summary once.
    retry, _ = gateway_for(sessionmaker, seeded, answer())
    await ensure_phase_summaries(sessionmaker, retry, session_id=seeded.session_id)
    assert len(await summary_rows(sessionmaker, seeded.session_id)) == 1


# --- AC8: no data of another session -------------------------------------------------------


async def test_no_data_of_session_a_enters_session_bs_summary_request(
    sessionmaker: Maker, test_settings: Settings, catalog: ScenarioCatalog
) -> None:
    a = await new_session(sessionmaker, test_settings, catalog)
    await seed(
        sessionmaker,
        a,
        {INTRO: [("SESSION-A-SECRET short links for cats.", "SESSION-A-REPLY")]},
        current=REQUIREMENTS,
    )
    gateway_a, _ = gateway_for(
        sessionmaker,
        a,
        answer(
            fact(a.candidate_ids(INTRO)[0], statement="SESSION-A-FACT cats only."),
            text="SESSION-A-SUMMARY",
        ),
    )
    await ensure_phase_summaries(sessionmaker, gateway_a, session_id=a.session_id)

    b = await new_session(sessionmaker, test_settings, catalog)
    await seed(
        sessionmaker,
        b,
        {INTRO: two_turns(INTRO), REQUIREMENTS: two_turns(REQUIREMENTS)},
        current=CAPACITY,
    )
    gateway_b, fake_b = gateway_for(sessionmaker, b, answer(), answer())
    await ensure_phase_summaries(
        sessionmaker, gateway_b, session_id=b.session_id, correlation=correlation(b)
    )
    for request, _ in fake_b.structured_requests:
        rendered = request_text(request)
        assert "SESSION-A" not in rendered
        for mid in a.all_ids(INTRO):
            assert str(mid) not in rendered
        assert request.correlation.session_id == b.session_id
    assert {r.phase for r in await summary_rows(sessionmaker, b.session_id)} == {
        INTRO.value,
        REQUIREMENTS.value,
    }


# --- AC9: the session's provider, the Fast profile, a capability check ----------------------


async def test_the_summary_uses_the_session_provider_and_the_fast_profile(
    sessionmaker: Maker, test_settings: Settings, catalog: ScenarioCatalog
) -> None:
    seeded = await new_session(sessionmaker, test_settings, catalog)
    seeded.model_config = ModelConfig(fast="fast-model", balanced="balanced-model", quality="q")
    async with sessionmaker() as db, db.begin():
        await db.execute(
            update(InterviewSession)
            .where(InterviewSession.id == seeded.session_id)
            .values(model_config=seeded.model_config.model_dump())
        )
    await seed(sessionmaker, seeded, {INTRO: two_turns(INTRO)}, current=REQUIREMENTS)
    gateway, fake = gateway_for(sessionmaker, seeded, answer())
    await ensure_phase_summaries(sessionmaker, gateway, session_id=seeded.session_id)
    ((request, _),) = fake.structured_requests
    assert (request.provider, request.task, request.profile, request.model) == (
        "openai",
        "summary",
        "fast",
        "fast-model",
    )
    assert request.max_output_tokens == 2048


async def test_a_gateway_for_another_provider_is_refused_before_any_call(
    sessionmaker: Maker, test_settings: Settings, catalog: ScenarioCatalog
) -> None:
    seeded = await new_session(sessionmaker, test_settings, catalog)
    await seed(sessionmaker, seeded, {INTRO: two_turns(INTRO)}, current=REQUIREMENTS)
    gateway, fake = gateway_for(sessionmaker, seeded, answer(), provider="baseten")
    with pytest.raises(ProviderMismatchError):
        await ensure_phase_summaries(sessionmaker, gateway, session_id=seeded.session_id)
    assert fake.structured_requests == ()
    assert await summary_rows(sessionmaker, seeded.session_id) == []


async def test_a_model_without_structured_output_is_a_controlled_error(
    sessionmaker: Maker, test_settings: Settings, catalog: ScenarioCatalog
) -> None:
    seeded = await new_session(sessionmaker, test_settings, catalog)
    await seed(sessionmaker, seeded, {INTRO: two_turns(INTRO)}, current=REQUIREMENTS)
    # M07 A1: ``known_incompatible`` refuses (was ``unsupported`` from the map).
    gateway, fake = gateway_for(
        sessionmaker,
        seeded,
        answer(),
        capabilities=ModelCapabilities(structured_output="known_incompatible"),
    )
    with pytest.raises(LlmError) as raised:
        await ensure_phase_summaries(sessionmaker, gateway, session_id=seeded.session_id)
    assert (raised.value.code, raised.value.retryable) == ("model_capability_missing", False)
    assert fake.structured_requests == ()
    assert await summary_rows(sessionmaker, seeded.session_id) == []
    assert await llm_calls(sessionmaker, seeded.session_id) == []


# --- AC10 and the transaction pitfall --------------------------------------------------------


async def _messages_bytes(sessionmaker: Maker) -> list[tuple[Any, ...]]:
    async with sessionmaker() as db:
        rows = await db.execute(
            text(
                "SELECT id, session_id, turn_id, role, convert_to(content, 'UTF8'), created_at"
                " FROM messages ORDER BY id"
            )
        )
        return [tuple(row) for row in rows]


async def test_the_original_messages_are_byte_identical_after_summarization(
    sessionmaker: Maker, test_settings: Settings, catalog: ScenarioCatalog
) -> None:
    seeded = await new_session(sessionmaker, test_settings, catalog)
    tricky = [("Ünïcode, CRLF\r\nand <tags> & {braces}.", "Reply\twith tab.")]
    await seed(sessionmaker, seeded, {INTRO: tricky, REQUIREMENTS: tricky}, current=CAPACITY)
    before = await _messages_bytes(sessionmaker)
    gateway, _ = gateway_for(sessionmaker, seeded, answer(), answer())
    await ensure_phase_summaries(sessionmaker, gateway, session_id=seeded.session_id)
    assert await _messages_bytes(sessionmaker) == before
    assert len(before) == 4


async def test_no_transaction_is_open_while_the_summary_call_runs(
    sessionmaker: Maker, test_settings: Settings, catalog: ScenarioCatalog
) -> None:
    seeded = await new_session(sessionmaker, test_settings, catalog)
    await seed(sessionmaker, seeded, {INTRO: two_turns(INTRO)}, current=REQUIREMENTS)
    slow = answer()
    slow = FakeStructured(slow.content, pause=1.0)
    gateway, fake = gateway_for(sessionmaker, seeded, slow)
    run = asyncio.create_task(
        ensure_phase_summaries(sessionmaker, gateway, session_id=seeded.session_id)
    )
    # The plan and the pack take far less than this; the call then pauses for 1 s.
    await asyncio.sleep(0.3)
    assert len(fake.structured_requests) == 1, "the summary call should be running by now"
    async with sessionmaker() as db:
        open_transactions = (
            await db.execute(
                select(func.count())
                .select_from(text("pg_stat_activity"))
                .where(
                    text("datname = current_database()"),
                    text("state LIKE 'idle in transaction%'"),
                    text("pid <> pg_backend_pid()"),
                )
            )
        ).scalar_one()
    await run
    assert open_transactions == 0
