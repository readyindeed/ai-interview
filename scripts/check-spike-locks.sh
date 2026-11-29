#!/usr/bin/env bash
# Fail if any spike lockfile is out of date (REA-34).
#
#   scripts/check-spike-locks.sh
#
# Spikes depend on the app as a path dependency, so a change to the app's
# dependencies makes their uv.lock stale without touching the spike itself.
# `uv lock --check` resolves again (it reads the package index, like any
# install step) and fails if the lockfile would change. Fix with `uv lock`
# inside the spike directory and review the diff.
set -euo pipefail

cd "$(dirname "$0")/.."

shopt -s nullglob
locks=(spikes/*/uv.lock)
if [ "${#locks[@]}" -eq 0 ]; then
  echo "check-spike-locks: no spike lockfiles"
  exit 0
fi

for lock in "${locks[@]}"; do
  dir="$(dirname "$lock")"
  echo "check-spike-locks: $dir"
  uv lock --check --directory "$dir"
done
