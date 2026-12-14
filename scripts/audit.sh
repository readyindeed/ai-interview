#!/usr/bin/env bash
# Release audit (M07 Technical Decisions D11; REA-99 commands, REA-102 gate).
#
#   scripts/audit.sh
#
# Runs in the `audit` CI job and by hand. It is not part of scripts/ci-local.sh,
# whose checks are deterministic: this one asks advisory databases that change
# over time. Needs uv, and `npm ci` in frontend/ (the npm license check reads
# node_modules). No keys, no database, no Docker.
#
# The tools run as pinned temporary installs (uvx, npx), not as project
# dependencies. Downloading them, and querying the PyPI/OSV and npm advisory
# services, are build-time network uses, not runtime data flows of the app
# (SECURITY.md). No project data is sent: only package names and versions.
#
# The gate is the runtime dependency tree; dev tools are not shipped.
#   1. Python advisories: pip-audit fails on ANY finding not ignored below. It
#      reports no severity, so this is stricter than "high or critical". The
#      only ignored IDs are the four orjson 3.13.0 advisories accepted in M06 A19
#      (no fixed release; recorded in docs/development/third-party-licenses.md),
#      and only while orjson==3.13.0 is the exported version.
#   2. Python licenses: scripts/check_licenses.py, D11 allowlist plus the
#      normalizations and exceptions recorded in
#      docs/development/third-party-licenses.md (generic classifiers such as
#      "BSD License" never pass by themselves).
#   3. npm advisories: high or critical fail.
#   4. npm licenses: the D11 allowlist; the app's own unpublished package skipped.
set -euo pipefail

cd "$(dirname "$0")/.."

workdir="$(mktemp -d)"
trap 'rm -rf "$workdir"' EXIT

step() { echo; echo "audit: ==> $*"; }

step "1/4 Python advisories (pip-audit, runtime tree)"
uv export --locked --no-dev --no-hashes --no-emit-project --format requirements.txt \
  --quiet --output-file "${workdir}/requirements.txt"
# M06 A19 accepted these four advisories for orjson 3.13.0 only. They are ignored
# only while the exported runtime tree pins exactly that version; any other orjson
# (or none) is audited without them, so a lock change is evaluated afresh.
ignore_args=()
if grep -Eq '^orjson==3\.13\.0([[:space:]]|;|$)' "${workdir}/requirements.txt"; then
  ignore_args=(
    --ignore-vuln PYSEC-2026-4403
    --ignore-vuln PYSEC-2026-4404
    --ignore-vuln PYSEC-2026-4405
    --ignore-vuln PYSEC-2026-4406
  )
  echo "audit: orjson 3.13.0 is locked; its four M06 A19 advisories are accepted"
else
  echo "audit: orjson is not locked at the reviewed 3.13.0; the M06 A19 acceptance does not apply"
fi
# ${arr[@]+...}: an empty array under `set -u` fails in bash before 4.4 (macOS).
uvx pip-audit==2.10.1 -r "${workdir}/requirements.txt" --disable-pip --no-deps \
  ${ignore_args[@]+"${ignore_args[@]}"}

step "2/4 Python licenses (pip-licenses, runtime-only environment)"
# A separate environment with the runtime packages only; the dev .venv stays as it is.
UV_PROJECT_ENVIRONMENT="${workdir}/runtime-venv" uv sync --locked --no-dev --no-install-project --quiet
python_bin="${workdir}/runtime-venv/bin/python"
[ -x "$python_bin" ] || python_bin="${workdir}/runtime-venv/Scripts/python.exe"  # Windows
uvx pip-licenses==6.0.1 --python "$python_bin" --from=mixed --format=json \
  --output-file "${workdir}/licenses.json"
uv run --no-sync python scripts/check_licenses.py "${workdir}/licenses.json"

step "3/4 npm advisories (production dependencies, high or critical fail)"
(cd frontend && npm audit --omit=dev --audit-level=high)

step "4/4 npm licenses (production dependencies)"
(cd frontend && npx --yes license-checker-rseidelsohn@5.0.1 --production --excludePrivatePackages \
  --onlyAllow "MIT;BSD-2-Clause;BSD-3-Clause;Apache-2.0;ISC;PSF-2.0;MPL-2.0" --summary)

echo
echo "audit: all checks passed"
