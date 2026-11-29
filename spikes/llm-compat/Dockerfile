# syntax=docker/dockerfile:1@sha256:572cebbc2b15e6f84c077742952674889cb63cd5e9b80abdffcbe587b6f19183
# Runs the LiteLLM import probes inside a container (REA-107). Build it from the
# repository root through run-contained-probes.sh, which starts the container
# with --network none. The build itself downloads packages; the probe run
# has no network at all, only loopback.
#
# The build frontend and both images are pinned by digest (the multi-architecture index), so a rebuild
# of the same commit gets the same Python patch and system packages; the
# lockfile does not cover those. Resolved on 2026-11-29. To update, run
# `docker buildx imagetools inspect <image:tag>` and record the run in the
# findings document.
FROM python:3.14.10-slim-trixie@sha256:f57c4c23b985d95deea5bc5249e2f9c8a512b4cc9d5d3fd31900cbd2f5f0a604
COPY --from=ghcr.io/astral-sh/uv:0.13.9@sha256:d3b601f0c7b118bc1753febf7c41cc80981df678445e0254284eecf84db79a7d /uv /bin/
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=0
WORKDIR /repo
# The spike resolves the app itself (`ai-interview = { path = "../.." }`).
COPY pyproject.toml uv.lock README.md LICENSE ./
COPY backend/ ./backend/
COPY spikes/llm-compat/ ./spikes/llm-compat/
WORKDIR /repo/spikes/llm-compat
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked
# The marker says which containment to expect. It proves nothing alone: the
# probes also check that no interface except loopback is up (spike/containment.py).
ENV PATH="/repo/spikes/llm-compat/.venv/bin:$PATH" \
    PYTHONDONTWRITEBYTECODE=1 \
    SPIKE_CONTAINMENT=docker-network-none
CMD ["pytest", "-v", "-s", "-p", "no:cacheprovider", "tests/test_containment.py", "tests/test_imports.py"]
