#!/usr/bin/env bash
# scripts/check-migrations.sh on a database that already holds checkpoint tables
# and rows (M06-T02). Needs the container from scripts/test-db.sh; uses its own
# database there, which it creates and drops.
#
#   spikes/m06_checkpointer/check-migrations.sh      (from the repository root)
set -euo pipefail

cd "$(dirname "$0")/../.."
unset VIRTUAL_ENV

CONTAINER="ready-indeed-test-db"
DB="m06_checkpointer_migrations"
export APP_DATABASE_URL="postgresql+asyncpg://app_test:app_test@127.0.0.1:55432/${DB}"

db_exec() { docker exec "$CONTAINER" "$@"; }
drop() { db_exec psql -qU app_test -d app_test -c "DROP DATABASE IF EXISTS ${DB} WITH (FORCE)"; }
# Schema and rows of the checkpoint tables, without pg_dump's random session key.
dump() {
  db_exec pg_dump -U app_test -d "$DB" --table='checkpoint*' |
    grep -v -E '^\\(un)?restrict '
}

drop
trap drop EXIT
db_exec psql -qU app_test -d app_test -c "CREATE DATABASE ${DB}"

echo "spike: alembic upgrade head, then setup() and one run (the A16 order)"
uv run alembic upgrade head
(cd spikes/m06_checkpointer && uv run --locked python -m spike.setup_checkpointer)
(cd spikes/m06_checkpointer && uv run --locked python -m spike.roundtrip typed >/dev/null)
before="$(dump)"
rows="$(db_exec psql -tAU app_test -d "$DB" -c 'SELECT count(*) FROM checkpoints')"
[ "$rows" -gt 0 ] || { echo "spike: no checkpoint rows to protect" >&2; exit 1; }

scripts/check-migrations.sh

after="$(dump)"
[ "$before" = "$after" ] || { echo "spike: Alembic changed the checkpoint tables" >&2; exit 1; }
echo "spike: ok, checkpoint tables unchanged (${rows} checkpoint rows)"
