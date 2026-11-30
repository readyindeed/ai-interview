#!/usr/bin/env bash
# Browser smoke test (M00-T10): start the Compose smoke project, run the
# Playwright spec in frontend/e2e/ against it, then tear the project down.
#
#   scripts/e2e-smoke.sh
#
# Needs `npm ci` in frontend/ and the Chromium browser
# (`npx playwright install chromium`; CI adds `--with-deps`). The stack uses the
# same settings as scripts/compose-smoke.sh (scripts/lib/smoke-stack.sh), so
# the smoke project is always removed with `down -v` on exit, and its logs are
# printed when anything fails. On top of them, scripts/lib/compose.e2e.yaml runs
# the app with the scripted fake adapter (REA-86): no provider key, no paid call.
set -euo pipefail

cd "$(dirname "$0")/.."

SMOKE_COMPOSE_FILES=(-f compose.yaml -f scripts/lib/compose.e2e.yaml)
# shellcheck source=lib/smoke-stack.sh
. scripts/lib/smoke-stack.sh

step "1/3 build and start (up --build -d --wait)"
compose up --build -d --wait
wait_for_ready

step "2/3 Playwright against ${BASE}"
(cd frontend && E2E_BASE_URL="$BASE" npx playwright test)

step "3/3 tear down (down -v for the smoke project only)"
