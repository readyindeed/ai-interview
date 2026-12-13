"""Application factory: builds a FastAPI app from explicit settings and dependencies.

Kept separate from ``app.main`` so that importing the factory (as tests do)
never reads the process environment.
"""

import asyncio
from collections.abc import AsyncIterator, Callable
from contextlib import AsyncExitStack, asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path

import httpx
import structlog
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.api import health, scenarios
from app.api.errors import install_error_handlers
from app.api.frontend import install_frontend
from app.canvas import api as canvas_api
from app.config import Settings
from app.content.lessons import load_lessons
from app.content.loader import CONTENT_DIR, ScenarioContentError, load_catalog
from app.content.prompts import PROMPTS_DIR, PromptManifestError, default_registry, load_registry
from app.interview import router as interview_router
from app.interview.service import sweep_running_turns
from app.llm.capabilities import (
    CAPABILITIES_DIR,
    CapabilityFileError,
    default_capability_registry,
    load_capability_registry,
)
from app.llm.contracts import ModelConfig
from app.llm.discovery import ModelDiscoveryService
from app.llm.gateway import (
    AttemptRecorder,
    AttemptTracer,
    GatewayFactory,
    LlmGateway,
    ScriptBook,
    create_gateway,
    load_fake_script,
)
from app.observability import debug_router, inspector_router
from app.observability.debug_traces import DebugTracing, prune_debug_traces
from app.observability.logging import configure_logging, register_settings_secrets
from app.observability.middleware import RequestIdMiddleware
from app.persistence.database import build_engine, build_sessionmaker, safe_url
from app.persistence.readiness import DatabaseReadiness, read_script_head
from app.readiness import ReadinessCheck
from app.reports import router as reports_router
from app.reports.checkpointer import open_checkpointer
from app.reports.events import JobEvents
from app.reports.graph import ReportGraph, compile_report_graph, delete_thread
from app.reports.runner import ReportRunner
from app.reports.service import interrupt_jobs, threads_to_delete
from app.security.headers import SecurityHeadersMiddleware
from app.security.host import HostMiddleware
from app.security.origin import OriginMiddleware
from app.settings import router as settings_router
from app.settings.credentials import CredentialStore

logger = structlog.stdlib.get_logger(__name__)

API_PREFIX = "/api"

# The sweep shares the readiness budget: a database that does not answer within
# it is reported by /api/ready instead of holding up startup.
STARTUP_SWEEP_TIMEOUT_SECONDS = 2.0


async def _sweep_stale_turns(sessionmaker: async_sessionmaker[AsyncSession]) -> None:
    """D6: a turn still ``running`` from an earlier process can never finish.

    Best effort (user decision on REA-59, 2026-11-29): if the database cannot be
    reached, log and start anyway. A stale turn then keeps its session busy
    (``turn_in_progress``) until the next startup sweeps it.
    """
    try:
        async with asyncio.timeout(STARTUP_SWEEP_TIMEOUT_SECONDS):
            swept = await sweep_running_turns(sessionmaker)
    except Exception as exc:
        # The type only: driver messages can quote connection details.
        logger.warning("startup_sweep_failed", error_type=type(exc).__name__)
        return
    logger.info("startup_sweep_done", failed_turns=swept)


async def _sweep_report_jobs(sessionmaker: async_sessionmaker[AsyncSession]) -> None:
    """M06 D14: a report job ``pending`` or ``running`` in an earlier process has no
    task any more. It becomes ``interrupted``; only the user resumes it.

    Best effort, like the turn sweep: if it fails, such a job stays ``running`` and
    cannot be resumed until a later startup sweeps it.
    """
    try:
        async with asyncio.timeout(STARTUP_SWEEP_TIMEOUT_SECONDS):
            swept = await interrupt_jobs(sessionmaker)
    except Exception as exc:
        logger.warning("report_startup_sweep_failed", error_type=type(exc).__name__)
        return
    for job_id in swept:
        logger.info("report_job_interrupted", report_job_id=str(job_id), reason="startup")
    logger.info("report_startup_sweep_done", interrupted_jobs=len(swept))


async def _sweep_report_threads(
    sessionmaker: async_sessionmaker[AsyncSession], graph: ReportGraph
) -> None:
    """REA-146: deletes the checkpoint threads no resume can use, those of completed
    jobs and of failed jobs that cannot be resumed (``threads_to_delete``).

    A completed job deletes its own thread; this catches a delete that failed or was
    cut by a shutdown. Best effort, with the sweep's budget: what is left waits for
    the next startup.
    """
    try:
        async with asyncio.timeout(STARTUP_SWEEP_TIMEOUT_SECONDS):
            thread_ids = await threads_to_delete(sessionmaker)
            for thread_id in thread_ids:
                await delete_thread(graph, thread_id)
    except Exception as exc:
        logger.warning("report_checkpoint_sweep_failed", error_type=type(exc).__name__)
        return
    logger.info("report_checkpoint_sweep_done", deleted_threads=len(thread_ids))


async def _prune_debug_traces(sessionmaker: async_sessionmaker[AsyncSession]) -> None:
    """M03 D11: debug traces older than 30 days go, once per startup.

    Best effort, like the sweep, with the same budget: a database that is down
    leaves the rows for the next startup and does not hold this one up.
    """
    try:
        async with asyncio.timeout(STARTUP_SWEEP_TIMEOUT_SECONDS):
            deleted = await prune_debug_traces(sessionmaker, now=datetime.now(UTC))
    except Exception as exc:
        logger.warning("debug_traces_prune_failed", error_type=type(exc).__name__)
        return
    logger.info("debug_traces_pruned", deleted=deleted)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Owns startup and shutdown, including the one database engine per process.

    The app never runs migrations itself; ``alembic upgrade head`` does that
    before the app starts. Readiness reports when the two are out of step.
    """
    settings: Settings = app.state.settings
    logger.info("app_startup", env=settings.env)

    # Content first: an invalid scenario stops startup before anything else
    # is built (M01 D3). The files are small, but reading them still happens
    # off the event loop.
    content_dir: Path = app.state.content_dir
    # Lessons follow the scenarios they belong to (REA-83); a lesson error is a
    # ScenarioContentError too.
    try:
        catalog = await asyncio.to_thread(load_catalog, content_dir)
        lessons = await asyncio.to_thread(load_lessons, content_dir, catalog)
    except ScenarioContentError as exc:
        logger.error("content_load_failed", error=str(exc))
        raise
    app.state.scenarios = catalog
    app.state.lessons = lessons
    logger.info("content_loaded", scenarios=[s.meta.id for s in catalog.all()])

    # Prompts next (M03 D2): the manifest, the lock and the files must agree, or
    # the app does not start (``prompt_manifest_invalid``). The messages name
    # files and versions only, never prompt text.
    try:
        prompts = await asyncio.to_thread(load_registry, app.state.prompts_dir)
        # The calls render from the app's own root: load (and check) it here as
        # well, off the event loop, so the first turn reads no files.
        await asyncio.to_thread(default_registry)
    except PromptManifestError as exc:
        logger.error(exc.code, problems=exc.problems)
        raise
    app.state.prompts = prompts
    logger.info("prompts_loaded", versions=prompts.versions())

    # Capability records (M07 D4): an invalid file stops startup, before any call
    # reads them. The calls read the app's own files (``default_capability_registry``).
    try:
        await asyncio.to_thread(load_capability_registry, app.state.capabilities_dir)
        await asyncio.to_thread(default_capability_registry)
    except CapabilityFileError as exc:
        logger.error("capability_records_invalid", error=str(exc))
        raise

    # REA-86: a fake script (fake mode only, checked by Settings) is loaded here,
    # so a broken fixture stops startup instead of failing the first turn.
    if settings.fake_script is not None:
        try:
            book = await asyncio.to_thread(load_fake_script, settings.fake_script)
        except Exception as exc:
            logger.error("fake_script_load_failed", error_type=type(exc).__name__)
            raise
        app.state.fake_script_book = book
        logger.warning("fake_script_loaded", streams=len(book))

    # Creating the engine does not connect, so startup works while the
    # database is still down; /api/ready reports it instead.
    engine = build_engine(settings)
    logger.info("database_engine_created", url=safe_url(engine.url))
    app.state.engine = engine
    app.state.sessionmaker = build_sessionmaker(engine)
    await _sweep_stale_turns(app.state.sessionmaker)
    await _prune_debug_traces(app.state.sessionmaker)
    # Before any job can start: nothing of an earlier process is still running.
    await _sweep_report_jobs(app.state.sessionmaker)
    uses_database_readiness = app.state.readiness_check is None
    if uses_database_readiness:
        app.state.readiness_check = DatabaseReadiness(engine, read_script_head())
    try:
        async with AsyncExitStack() as stack:
            # M06 D13: the checkpointer's own psycopg pool. Opening does not wait for
            # the database. Its tables come from ``migrate``, never from here.
            checkpointer = await stack.enter_async_context(open_checkpointer(settings))
            runner = ReportRunner(
                app.state.sessionmaker,
                gateway_factory=app.state.gateway_factory,
                graph=compile_report_graph(checkpointer),
                events=app.state.report_events,
            )
            app.state.report_runner = runner
            await _sweep_report_threads(app.state.sessionmaker, runner.graph)
            try:
                yield
            finally:
                # Jobs first: they still write to both pools.
                await runner.shutdown()
                del app.state.report_runner
    finally:
        await engine.dispose()
        del app.state.engine
        del app.state.sessionmaker
        del app.state.scenarios
        del app.state.prompts
        if uses_database_readiness:
            app.state.readiness_check = None  # it holds the disposed engine
        logger.info("database_engine_disposed")
        logger.info("app_shutdown")


def default_gateway_factory(
    settings: Settings,
    credentials: CredentialStore,
    fake_book: Callable[[], ScriptBook | None] = lambda: None,
) -> GatewayFactory:
    """One gateway per turn attempt, for the session's provider and frozen models (D9).

    The key is read from ``credentials`` on every provider call, so a key
    entered after the session was created is used by its next turn. In fake
    mode, ``fake_book`` returns the ``APP_FAKE_SCRIPT`` book once the lifespan
    has loaded it (REA-86); without one, every turn gets the demo answer.
    """

    def build(
        provider: str,
        model_config: ModelConfig,
        recorder: AttemptRecorder,
        tracer: AttemptTracer | None,
    ) -> LlmGateway:
        return create_gateway(
            settings=settings,
            provider=provider,
            model_config=model_config,
            key_provider=credentials.key_provider(provider),
            recorder=recorder,
            fake_script=fake_book(),
            tracer=tracer,
        )

    return build


def create_app(
    settings: Settings,
    *,
    readiness_check: ReadinessCheck | None = None,
    content_dir: Path = CONTENT_DIR,
    gateway_factory: GatewayFactory | None = None,
    prompts_dir: Path = PROMPTS_DIR,
    capabilities_dir: Path = CAPABILITIES_DIR,
    discovery_transport: httpx.AsyncBaseTransport | None = None,
) -> FastAPI:
    """Builds the app. Without ``readiness_check``, the lifespan installs the
    database check; tests pass their own to stay independent of PostgreSQL.
    ``content_dir`` holds ``scenarios/`` and ``lessons/``; the lifespan loads it, so building the
    app reads no files. ``gateway_factory`` replaces the default
    (``create_gateway``); tests pass one that plays scripted fake streams.
    ``prompts_dir`` is the prompt root the lifespan validates; the calls always
    render from the app's own root (``app.content.prompts.default_registry``),
    so tests use it only to prove that an invalid root stops startup.
    ``capabilities_dir`` is the same for the capability records (M07 D4).
    ``discovery_transport`` replaces the network for model discovery in tests."""
    configure_logging(settings)
    # Before anything can log: the database URL, its password and the env keys
    # are scrubbed from every log line from here on (REA-108).
    register_settings_secrets(settings)
    app = FastAPI(
        title="AI Interview Platform",
        lifespan=lifespan,
        # The built-in docs pages load remote assets, and no schema endpoint is
        # part of the M00 HTTP contract.
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app.state.settings = settings
    app.state.readiness_check = readiness_check
    app.state.content_dir = content_dir
    app.state.prompts_dir = prompts_dir
    app.state.capabilities_dir = capabilities_dir
    # UI keys live here, in this app instance's memory only (M01-T03).
    app.state.credentials = CredentialStore(
        {"openai": settings.openai_api_key, "baseten": settings.baseten_api_key}
    )

    # M07 D6: the in-memory model lists, per provider; gone at restart.
    app.state.discovery = ModelDiscoveryService(
        settings, app.state.credentials, transport=discovery_transport
    )

    # M03 D11: off at every start, never persisted; turns read it once each.
    app.state.debug_tracing = DebugTracing()

    app.state.fake_script_book = None  # set by the lifespan when APP_FAKE_SCRIPT is given
    app.state.gateway_factory = gateway_factory or default_gateway_factory(
        settings, app.state.credentials, lambda: app.state.fake_script_book
    )

    # M06 A12: live events of report jobs, in this process (the runner publishes).
    app.state.report_events = JobEvents()

    install_error_handlers(app)
    interview_router.install_error_handler(app)
    reports_router.install_error_handler(app)
    app.include_router(health.router, prefix=API_PREFIX)
    app.include_router(scenarios.router, prefix=API_PREFIX)
    app.include_router(settings_router.router, prefix=API_PREFIX)
    app.include_router(interview_router.router, prefix=API_PREFIX)
    app.include_router(canvas_api.router, prefix=API_PREFIX)
    app.include_router(reports_router.router, prefix=API_PREFIX)
    app.include_router(debug_router.router, prefix=API_PREFIX)
    app.include_router(inspector_router.router, prefix=API_PREFIX)
    if settings.static_dir is not None:
        install_frontend(app, settings.static_dir)
    # Each add_middleware call wraps the ones before it, so the last one added is
    # the outermost. Resulting order, outermost first (see app.security):
    #   security headers -> request ID/logging -> Host -> Origin/CSRF -> app
    # Headers are outermost so every response carries them, including the 500
    # that RequestIdMiddleware sends; the checks run with request_id bound.
    app.add_middleware(OriginMiddleware, allowed_origins=settings.allowed_origins)
    app.add_middleware(HostMiddleware, allowed_hosts=settings.allowed_hosts)
    app.add_middleware(RequestIdMiddleware)
    app.add_middleware(SecurityHeadersMiddleware)
    return app
