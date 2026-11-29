"""Provider keys never reach PostgreSQL (REA-51), checked against the real migrated schema.

Today no settings route writes to the database; this test keeps it that way
as later tasks add tables. It reads every row of every table in the schema
as text after the key went through PUT, GET, an error and DELETE.
"""

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.config import Settings
from app.factory import create_app
from tests.conftest import serve

PUT_KEY = "SENTINEL-db-put-key-0123456789abcdefgh"
ENV_KEY = "SENTINEL-db-env-key-0123456789abcdefgh"
MUTATION = {"Origin": "http://127.0.0.1:8000", "X-App-Request": "1"}


async def _all_rows_as_text(engine: AsyncEngine) -> list[str]:
    async with engine.connect() as connection:
        tables = (
            await connection.execute(
                text(
                    "SELECT quote_ident(table_schema) || '.' || quote_ident(table_name)"
                    " FROM information_schema.tables"
                    " WHERE table_type = 'BASE TABLE'"
                    " AND table_schema NOT IN ('pg_catalog', 'information_schema')"
                )
            )
        ).scalars()
        rows: list[str] = []
        for table in list(tables):
            result = await connection.execute(text(f"SELECT t::text FROM {table} AS t"))  # noqa: S608
            rows.extend(result.scalars())
    return rows


async def test_keys_are_absent_from_every_database_row(
    test_settings: Settings, engine: AsyncEngine
) -> None:
    settings = Settings(
        database_url=test_settings.database_url,
        openai_api_key=ENV_KEY,  # type: ignore[arg-type]
    )
    async with serve(create_app(settings)) as client:
        put = await client.put(
            "/api/settings/providers/baseten/key", json={"api_key": PUT_KEY}, headers=MUTATION
        )
        status = await client.get("/api/settings/providers")
        ready = await client.get("/api/ready")
        delete = await client.delete("/api/settings/providers/baseten/key", headers=MUTATION)
    assert (put.status_code, status.status_code, ready.status_code) == (204, 200, 200)
    assert delete.status_code == 204

    rows = await _all_rows_as_text(engine)
    assert rows, "the migrated schema has at least the Alembic version row"
    for row in rows:
        assert PUT_KEY not in row
        assert ENV_KEY not in row
