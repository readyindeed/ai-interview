"""Redaction sweep across the V1 surface, keyless (M07 D11, A13; REA-99).

Per V1 provider, two synthetic sentinel keys are loaded the way the app loads real
ones: one from the settings (as from ``.env``), one entered through the key route
(memory). The fake mode never sends a key anywhere, so the sweep makes them leak on
purpose where a provider or a library could echo one: the scripted provider errors
and an unhandled exception (chained) quote them. Then, with debug tracing on:

* a turn fails (provider error), its retry fails (unhandled exception), the next
  retry completes, and a later turn is cancelled by a client disconnect;
* the eval session runner plays the full ``session/smoke`` case (every phase, the
  tools, finish and report) with the memory key loaded;
* a report job fails on an unhandled exception that quotes the keys; its LangGraph
  checkpoint thread is swept while it exists.

The sentinels must be absent from stdout (the app's log output), every HTTP body
(error bodies, SSE events, inspector, settings, traces), and every row of every
table, the checkpoint tables (outside Alembic, read directly) included.

M07a adds a ``KeyCase`` each for ``anthropic`` and ``gemini`` (REA-61, REA-69).
"""

import asyncio
import uuid
from collections.abc import AsyncGenerator, Iterable
from dataclasses import dataclass, field

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.config import Settings
from app.content.loader import load_catalog
from app.factory import create_app
from app.llm.contracts import (
    AdapterStreamEvent,
    LlmRequest,
    ModelConfig,
    StructuredOutput,
    StructuredResult,
    TextDelta,
    Usage,
)
from app.llm.errors import AdapterError
from app.llm.fake import FakeLlmAdapter, FakePause, FakeStream
from app.llm.gateway import AttemptRecorder, AttemptTracer, LlmGateway
from app.settings.credentials import CredentialStore
from evals.dataset import SessionCase, load_cases
from evals.experiment import EXPERIMENTS_DIR, REPO_ROOT, ComparisonExperiment, load_experiment
from evals.runners.session import run_session_case
from tests.conftest import serve
from tests.integration.interview_fixtures import clear_interview_tables, fake_mode
from tests.integration.report_fixtures import MUTATION, Maker, finished_session, set_session
from tests.integration.test_report_runner import checkpoint_rows, settled, wait_for
from tests.integration.test_turns_api import (
    _stream_then_disconnect,
    _wait_until_not_running,
    new_session,
    parse_sse,
    post_retry,
    post_turn,
)
from tests.report_eval_fixtures import CRITERIA
from tests.report_graph_fixtures import ReportModel

SMOKE_CASES = REPO_ROOT / "evals/datasets/session/smoke/dev/cases.jsonl"
SMOKE_EXPERIMENT = EXPERIMENTS_DIR / "m07_session_smoke.yaml"
USAGE = Usage(input_tokens=10, output_tokens=5, total_tokens=15)


@dataclass(frozen=True)
class KeyCase:
    """One provider's synthetic keys: never real credentials."""

    provider: str
    settings_field: str
    env_key: str  # loaded from the settings, as from .env
    memory_key: str  # entered through PUT /api/settings/providers/{provider}/key

    @property
    def sentinels(self) -> tuple[str, str]:
        return (self.env_key, self.memory_key)


KEY_CASES = [
    # The shape of an OpenAI project key: also caught by the sk- pattern.
    KeyCase(
        "openai",
        "openai_api_key",
        "sk-proj-SWEEPenvSENTINEL0000000000aa",
        "sk-proj-SWEEPmemSENTINEL0000000000bb",
    ),
    # No known pattern: only the exact-value scrubbing of loaded secrets catches it.
    KeyCase(
        "baseten",
        "baseten_api_key",
        "SENTINEL-baseten-env-sweep-key-0001",
        "SENTINEL-baseten-mem-sweep-key-0002",
    ),
]


def _leak(case: KeyCase) -> str:
    """Error text as a careless provider or library might write it."""
    return f"invalid key {case.env_key} (header Authorization: Bearer {case.memory_key})"


class LeakyStream(FakeLlmAdapter):
    """Decides normally, then its stream raises an unhandled exception quoting the
    keys, chained to a second one that does too."""

    def __init__(self, provider: str, message: str) -> None:
        super().__init__(provider, script=[])
        self._message = message

    async def stream(self, request: LlmRequest) -> AsyncGenerator[AdapterStreamEvent]:
        try:
            raise ValueError(f"cause: {self._message}")
        except ValueError as cause:
            raise RuntimeError(f"library failure: {self._message}") from cause
        yield TextDelta(text="unreachable")  # pragma: no cover  # makes this a generator


@dataclass
class TurnGateways:
    """Each turn attempt plays the next adapter."""

    queue: list[FakeLlmAdapter]
    built: int = 0

    def __call__(
        self,
        provider: str,
        model_config: ModelConfig,
        recorder: AttemptRecorder,
        tracer: AttemptTracer | None = None,
    ) -> LlmGateway:
        self.built += 1
        return LlmGateway(
            provider, self.queue.pop(0), model_config=model_config, recorder=recorder, tracer=tracer
        )


class LeakyReportModel(ReportModel):
    """The report fake on the session's provider. The call for ``crash`` raises an
    unhandled exception quoting the keys, chained, as a failing library might."""

    def __init__(self, provider: str, *, crash: str, message: str) -> None:
        super().__init__()
        self._provider = provider
        self._crash = crash
        self._message = message

    async def complete_structured(
        self, request: LlmRequest, output: StructuredOutput
    ) -> StructuredResult:
        if self._name(request) == self._crash:
            try:
                raise ValueError(f"cause: {self._message}")
            except ValueError as cause:
                raise RuntimeError(f"library failure: {self._message}") from cause
        return await super().complete_structured(request, output)


@dataclass
class ReportGateways:
    model: ReportModel

    def __call__(
        self,
        provider: str,
        model_config: ModelConfig,
        recorder: AttemptRecorder,
        tracer: AttemptTracer | None = None,
    ) -> LlmGateway:
        return LlmGateway(provider, self.model, model_config=model_config, recorder=recorder)


@dataclass
class Collected:
    """Every HTTP body the sweep saw, with what it was."""

    bodies: list[tuple[str, str]] = field(default_factory=list)

    def add(self, label: str, response: httpx.Response) -> httpx.Response:
        self.bodies.append((label, response.text))
        return response


def _assert_absent(case: KeyCase, label: str, haystack: str | bytes) -> None:
    for sentinel in case.sentinels:
        needle: str | bytes = sentinel.encode() if isinstance(haystack, bytes) else sentinel
        assert needle not in haystack, f"{case.provider} sentinel in {label}"


async def _all_tables(maker: Maker) -> list[str]:
    async with maker() as db:
        rows = await db.execute(
            text("SELECT tablename FROM pg_tables WHERE schemaname = 'public' ORDER BY tablename")
        )
        return [str(name) for name in rows.scalars()]


async def _sweep_database(maker: Maker, case: KeyCase) -> dict[str, int]:
    """Every value of every row of every table, bytea (checkpoint blobs) as bytes."""
    counts: dict[str, int] = {}
    async with maker() as db:
        for table in await _all_tables(maker):
            # Table names come from pg_tables, never from input.
            result = await db.execute(text(f'SELECT * FROM "{table}"'))  # noqa: S608
            rows = result.all()
            counts[table] = len(rows)
            for row in rows:
                for value in row:
                    if isinstance(value, bytes | bytearray | memoryview):
                        _assert_absent(case, f"table {table}", bytes(value))
                    elif value is not None:
                        _assert_absent(case, f"table {table}", str(value))
    return counts


def _ids(cases: Iterable[KeyCase]) -> list[str]:
    return [c.provider for c in cases]


CHECKPOINT_TABLES = ("checkpoints", "checkpoint_blobs", "checkpoint_writes")


@pytest.fixture(autouse=True)
async def _empty_tables(engine: AsyncEngine) -> None:
    """The sweep reads whole tables: start without rows other tests left."""
    await clear_interview_tables(engine)
    async with engine.begin() as connection:
        await connection.execute(text(f"TRUNCATE {', '.join(CHECKPOINT_TABLES)}"))


@pytest.fixture(params=KEY_CASES, ids=_ids(KEY_CASES))
def case(request: pytest.FixtureRequest) -> KeyCase:
    value: KeyCase = request.param
    return value


def _settings(test_settings: Settings, case: KeyCase) -> Settings:
    return fake_mode(test_settings, **{case.settings_field: case.env_key})


async def _enter_memory_key(client: httpx.AsyncClient, seen: Collected, case: KeyCase) -> None:
    # A malformed key first: its 422 body must not quote the value.
    bad = seen.add(
        "malformed key PUT",
        await client.put(
            f"/api/settings/providers/{case.provider}/key",
            json={"api_key": f"{case.memory_key} \n"},
            headers=MUTATION,
        ),
    )
    assert bad.status_code == 422
    put = seen.add(
        "key PUT",
        await client.put(
            f"/api/settings/providers/{case.provider}/key",
            json={"api_key": case.memory_key},
            headers=MUTATION,
        ),
    )
    assert put.status_code == 204


async def _turns(app: FastAPI, client: httpx.AsyncClient, seen: Collected, case: KeyCase) -> None:
    """A provider error, an unhandled exception, a completed retry and a cancellation."""
    tracing = seen.add(
        "tracing PUT",
        await client.put("/api/settings/debug-tracing", json={"enabled": True}, headers=MUTATION),
    )
    assert tracing.json() == {"enabled": True}
    session_id = await new_session(client, case.provider)

    first = seen.add("turn: provider error", await post_turn(client, session_id))
    events = parse_sse(first.text)
    assert events[-1].event == "error"
    turn_id = events[0].payload["turn_id"]

    crashed = seen.add("retry: exception", await post_retry(client, session_id, turn_id))
    assert parse_sse(crashed.text)[-1].event == "error"

    done = seen.add("retry: completed", await post_retry(client, session_id, turn_id))
    assert parse_sse(done.text)[-1].event == "turn_completed"

    received = await _stream_then_disconnect(
        app,
        f"/api/sessions/{session_id}/turns",
        {"client_turn_id": str(uuid.uuid4()), "content": "please wait"},
    )
    seen.bodies.append(("turn: disconnected", received.decode()))
    cancelled_id = parse_sse(received.decode())[0].payload["turn_id"]
    turn = await _wait_until_not_running(app.state.sessionmaker, cancelled_id)
    assert (turn.status, turn.error_code) == ("cancelled", "cancelled_by_client")

    seen.add(
        "finish", await client.post(f"/api/sessions/{session_id}/finish", json={}, headers=MUTATION)
    )
    for path in (
        f"/api/sessions/{session_id}",
        f"/api/sessions/{session_id}/state",
        "/api/sessions",
        f"/api/inspector/sessions/{session_id}/executions",
        f"/api/debug-traces?session_id={session_id}",
        "/api/settings/providers",
        "/api/settings/debug-tracing",
    ):
        response = seen.add(f"GET {path}", await client.get(path))
        assert response.status_code == 200, (path, response.text)
    tree = (await client.get(f"/api/inspector/sessions/{session_id}/executions")).json()
    for turn_node in tree["turns"]:
        for call in turn_node["calls"]:
            seen.add("inspector call", await client.get(f"/api/inspector/executions/{call['id']}"))


def _turn_adapters(case: KeyCase) -> list[FakeLlmAdapter]:
    provider_error = AdapterError(_leak(case), code="provider_auth_failed")
    slow = FakeStream((TextDelta(text="Hello"), FakePause(30), TextDelta(text="never")))
    return [
        FakeLlmAdapter(case.provider, script=[], structured=[provider_error]),
        LeakyStream(case.provider, _leak(case)),
        FakeLlmAdapter(case.provider, script=[FakeStream.ok("Please go on.", usage=USAGE)]),
        FakeLlmAdapter(case.provider, script=[slow]),
    ]


async def _smoke_session(maker: Maker, settings: Settings, case: KeyCase) -> None:
    """The full fake session: every phase, the tools, finish and report, traced."""
    (smoke,) = [c for c in load_cases(SMOKE_CASES, SessionCase) if c.id == "url-shortener-smoke"]
    experiment = load_experiment(SMOKE_EXPERIMENT)
    assert isinstance(experiment, ComparisonExperiment)
    credentials = CredentialStore({})
    credentials.set_memory_key(case.provider, case.memory_key)
    run = await run_session_case(
        maker,
        settings=settings,
        credentials=credentials,
        catalog=load_catalog(),
        experiment=experiment,
        case=smoke,
        arm=experiment.arms[0],
    )
    assert run.report.outcome == "completed"


async def _report(
    maker: Maker, settings: Settings, test_settings: Settings, seen: Collected, case: KeyCase
) -> dict[str, int]:
    """A report job fails on an unhandled exception that quotes the keys. Its
    checkpoint thread stays until the next startup, so the tables are swept while it
    exists. (The completed report comes from the smoke session.)"""
    model = LeakyReportModel(case.provider, crash=CRITERIA[-1], message=_leak(case))
    session_id = await finished_session(maker, test_settings)
    await set_session(maker, session_id, provider=case.provider)
    app = create_app(settings, gateway_factory=ReportGateways(model))
    async with serve(app) as client:
        await _enter_memory_key(client, seen, case)
        requested = seen.add(
            "report request",
            await client.post(f"/api/sessions/{session_id}/report-jobs", json={}, headers=MUTATION),
        )
        assert requested.status_code == 202, requested.text
        job_id = requested.json()["job"]["id"]
        failed = await wait_for(maker, job_id, "failed", "completed")
        assert (failed.status, failed.error_code) == ("failed", "internal_error")
        await settled(app)
        assert await checkpoint_rows(maker, failed.thread_id) > 0
        counts = await _sweep_database(maker, case)  # the thread is still there
        for path in (
            f"/api/report-jobs/{job_id}/events",  # SSE: replays the end state and closes
            f"/api/report-jobs/{job_id}",
            f"/api/sessions/{session_id}/report-job",
            "/api/reports?scenario_id=url-shortener",
            f"/api/inspector/report-jobs/{job_id}",
            f"/api/inspector/sessions/{session_id}/executions",
        ):
            response = seen.add(f"GET {path}", await client.get(path))
            assert response.status_code == 200, (path, response.text)
    return counts


async def test_sentinel_keys_never_leave_through_logs_bodies_or_tables(
    sessionmaker: Maker,
    test_settings: Settings,
    capfd: pytest.CaptureFixture[str],
    case: KeyCase,
) -> None:
    settings = _settings(test_settings, case)
    seen = Collected()

    gateways = TurnGateways(_turn_adapters(case))
    app = create_app(settings, gateway_factory=gateways)
    async with serve(app) as client:
        await _enter_memory_key(client, seen, case)
        await _turns(app, client, seen, case)
    assert gateways.queue == []  # every scripted failure was played

    await _smoke_session(sessionmaker, settings, case)
    during_report = await _report(sessionmaker, settings, test_settings, seen, case)
    at_end = await _sweep_database(sessionmaker, case)

    # The sweep saw what it is meant to see.
    for table in ("llm_calls", "debug_traces", "report_jobs", "feedback_reports"):
        assert at_end[table] > 0, table
    assert during_report["checkpoints"] > 0
    assert during_report["checkpoint_blobs"] + during_report["checkpoint_writes"] > 0
    labels = [label for label, _ in seen.bodies]
    assert {"turn: provider error", "retry: exception", "turn: disconnected"} <= set(labels)
    assert any(label.endswith("/events") for label in labels)

    for label, body in seen.bodies:
        _assert_absent(case, label, body)

    await asyncio.sleep(0)  # let any pending log line be written
    out, err = capfd.readouterr()
    # The unhandled exceptions reached the log, by type only (gateway: ``from None``).
    assert '"event": "llm_adapter_unexpected_error"' in out
    assert '"error_type": "RuntimeError"' in out
    assert "library failure" not in out
    _assert_absent(case, "stdout", out)
    _assert_absent(case, "stderr", err)
