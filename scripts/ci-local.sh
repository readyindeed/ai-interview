#!/usr/bin/env bash
# Local equivalent of the CI checks (M00-T10): backend, migrations, evals-keyless
# (REA-97) and frontend, in sequence, against the disposable test database from
# scripts/test-db.sh.
#
#   scripts/ci-local.sh
#
# Stops at the first failing check. The Compose smoke test and the browser test
# need Docker builds and are separate: scripts/compose-smoke.sh and
# scripts/e2e-smoke.sh. Like CI, this needs no provider keys and makes no paid
# calls; downloads happen only while installing dependencies (uv sync, npm ci).
#
# If the test database was not running, it is started here and stopped again at
# the end. `npm ci` reinstalls frontend/node_modules from the lockfile.
set -euo pipefail

cd "$(dirname "$0")/.."
ROOT="$(pwd)"

started_db=""
current=""

finish() {
  local status=$?
  if [ -n "$started_db" ]; then
    bash "$ROOT/scripts/test-db.sh" stop >/dev/null || true
  fi
  if [ "$status" -eq 0 ]; then
    echo "ci-local: all checks passed"
  else
    echo "ci-local: FAILED at: ${current}" >&2
  fi
  exit "$status"
}
trap finish EXIT

current="check whether the test database is already running"
was_running="$(docker ps -q --filter "name=^ready-indeed-test-db$")"

check() {
  current="$*"
  echo
  echo "ci-local: ==> $*"
  "$@"
}

current="start the test database"
if [ -z "$was_running" ]; then started_db=1; fi
url="$(bash scripts/test-db.sh start | sed -n 's/^ *export APP_TEST_DATABASE_URL=//p')"
[ -n "$url" ] || { echo "ci-local: could not read the test database URL" >&2; exit 1; }

echo "ci-local: --- backend"
check uv sync --locked
check bash scripts/check-spike-locks.sh
check uv run ruff check
check uv run ruff format --check
check uv run mypy
check uv run pytest tests/unit
check env APP_TEST_DATABASE_URL="$url" uv run pytest tests/integration

echo "ci-local: --- migrations"
check env APP_DATABASE_URL="$url" bash scripts/check-migrations.sh

# check-migrations.sh ends at head, so the fake run has its schema. Its result
# goes to a temporary folder, not to evals/results/.
echo "ci-local: --- evals-keyless"
check uv run python -m evals validate
evals_results="$(mktemp -d)"
check env APP_DATABASE_URL="$url" uv run python -m evals run evals/experiments/m01_baseline.yaml --results-dir "$evals_results"
rm -rf "$evals_results"

echo "ci-local: --- frontend"
cd frontend
check npm ci
check npm run lint
check npm run format:check
check npm run typecheck
check npm test
check npm run build
