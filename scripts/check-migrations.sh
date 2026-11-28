#!/usr/bin/env bash
# Migration round trip (M00-T10, CI job "migrations"):
#
#   APP_DATABASE_URL=<url of an empty, disposable database> scripts/check-migrations.sh
#
# upgrade head -> upgrade head again (must be a no-op) -> downgrade base ->
# upgrade head -> `alembic current` must equal `alembic heads`.
#
# It downgrades to base, which drops every table the migrations own: point it
# only at a throwaway database such as the one from scripts/test-db.sh, never at
# your own. The URL is never printed.
set -euo pipefail

cd "$(dirname "$0")/.."

[ -n "${APP_DATABASE_URL:-}" ] || { echo "migrations: APP_DATABASE_URL is not set" >&2; exit 1; }

alembic() { uv run alembic "$@"; }

# Prints only the revision ids of `alembic current` or `alembic heads`, without
# "(head)" markers. alembic logs to stderr, which stays visible.
#
# Always call it as a plain assignment, `x="$(revisions current)"`: then a
# failing alembic fails the script through `set -e`. Inside a test such as
# `[ -z "$(revisions current)" ]` the failure would be lost, and its empty
# output would pass as "at base".
revisions() {
  local output
  output="$(alembic "$1")" || {
    echo "migrations: alembic $1 failed" >&2
    return 1
  }
  printf '%s\n' "$output" | awk '/^[0-9A-Za-z_]+( |$)/ {print $1}' | sort
}

echo "migrations: 1/5 upgrade head"
alembic upgrade head

echo "migrations: 2/5 upgrade head again (no-op)"
before="$(revisions current)"
alembic upgrade head
after="$(revisions current)"
[ "$after" = "$before" ] || { echo "migrations: second upgrade changed the revision" >&2; exit 1; }

echo "migrations: 3/5 downgrade base"
alembic downgrade base
at_base="$(revisions current)"
[ -z "$at_base" ] || { echo "migrations: downgrade base left a revision" >&2; exit 1; }

echo "migrations: 4/5 upgrade head"
alembic upgrade head

echo "migrations: 5/5 current equals head"
heads="$(revisions heads)"
current="$(revisions current)"
[ -n "$heads" ] || { echo "migrations: no head revision found" >&2; exit 1; }
if [ "$current" != "$heads" ]; then
  echo "migrations: current revision '${current}' is not head '${heads}'" >&2
  exit 1
fi
echo "migrations: ok (at ${current})"
