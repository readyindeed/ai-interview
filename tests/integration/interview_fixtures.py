"""Shared setup for interview persistence tests against the real schema (REA-59)."""

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.config import Settings

INTERVIEW_TABLES = (
    "criterion_results",
    "feedback_reports",
    "report_jobs",
    "tool_executions",
    "session_constraints",
    "canvas_revisions",
    "canvas_drafts",
    "debug_traces",
    "phase_summaries",
    "llm_calls",
    "phase_transitions",
    "messages",
    "turns",
    "interview_sessions",
)


async def clear_interview_tables(engine: AsyncEngine) -> None:
    async with engine.begin() as connection:
        await connection.execute(text(f"TRUNCATE {', '.join(INTERVIEW_TABLES)} CASCADE"))


def fake_mode(settings: Settings, **overrides: object) -> Settings:
    """The test settings in ``fake`` adapter mode (no key needed, D15)."""
    values: dict[str, object] = {"database_url": settings.database_url, "llm_adapter": "fake"}
    values.update(overrides)
    return Settings(**values)  # type: ignore[arg-type]
