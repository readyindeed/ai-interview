#!/usr/bin/env bash
# Runs the LiteLLM import probes inside a container without network (REA-107).
#
# Works the same on Linux, Windows (Git Bash with Docker Desktop) and macOS. The
# image build downloads packages; the probe run uses `--network none`, so the
# only interface is loopback. Extra arguments replace the default pytest
# command, for example: run-contained-probes.sh pytest -v tests/test_imports.py
set -euo pipefail

repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
image="ready-indeed-llm-spike:local"

docker build --file "$repo_root/spikes/llm-compat/Dockerfile" --tag "$image" "$repo_root"

# Negative check, on every run: the same image started WITH a network must be
# refused. Only the containment check runs here (python -m spike.containment),
# never a probe, so nothing tries to reach the network.
if refusal="$(docker run --rm "$image" python -m spike.containment 2>&1)"; then
  echo "FAIL: the containment check accepted a container with a network: $refusal" >&2
  exit 1
fi
case "$refusal" in
  *"network interfaces up besides loopback"*)
    echo "ok: a container with a network is refused ($refusal)" ;;
  *)
    echo "FAIL: unexpected answer from the containment check: $refusal" >&2
    exit 1 ;;
esac

docker run --rm --network none "$image" "$@"
