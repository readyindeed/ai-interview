# syntax=docker/dockerfile:1
# Multi-stage image (M00 Technical Decisions D11). Stages:
#   frontend-build  builds frontend/dist with Node
#   builder         installs the Python environment with uv (no dev group)
#   dev             builder plus the dev group, for compose.dev.yaml only
#   runtime         the image Compose runs: no uv, no Node, non-root

# --- 1. Frontend ---------------------------------------------------------------
FROM node:26-trixie-slim AS frontend-build
WORKDIR /frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN --mount=type=cache,target=/root/.npm npm ci --no-audit --no-fund
COPY frontend/ ./
RUN npm run build

# --- 2. Python environment ----------------------------------------------------
# The builder and the runtime use the same base image, so the interpreter path
# recorded in .venv is valid in both.
FROM python:3.14-slim-trixie AS builder
COPY --from=ghcr.io/astral-sh/uv:0.13.9 /uv /uvx /bin/
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=0
WORKDIR /app
# Dependencies first, in their own layer: it is rebuilt only when the lockfile changes.
RUN --mount=type=cache,target=/root/.cache/uv \
    --mount=type=bind,source=uv.lock,target=uv.lock \
    --mount=type=bind,source=pyproject.toml,target=pyproject.toml \
    uv sync --locked --no-dev --no-install-project
# The project itself, installed editable: app.persistence finds the Alembic
# scripts next to the package (backend/migrations), so the source tree stays.
COPY pyproject.toml uv.lock README.md LICENSE alembic.ini ./
COPY backend/ ./backend/
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-dev

# --- 3. Development (compose.dev.yaml only) -------------------------------------
FROM builder AS dev
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked
ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1
EXPOSE 8000
# compose.dev.yaml sets the uvicorn command, with --reload.

# --- 4. Runtime (last, so a plain `docker build .` builds it) ---------------------
FROM python:3.14-slim-trixie AS runtime
RUN groupadd --system --gid 10001 app \
 && useradd --system --gid 10001 --uid 10001 --no-create-home --shell /usr/sbin/nologin app
WORKDIR /app
# Owned by root and read-only for the app user.
COPY --from=builder /app/.venv /app/.venv
COPY --from=builder /app/backend /app/backend
COPY --from=builder /app/alembic.ini /app/alembic.ini
# Scenario content, loaded at startup (M01 D3). app.content.loader finds it
# next to backend/, as in the repository.
COPY content/ /app/content/
COPY --from=frontend-build /frontend/dist /app/static
ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    APP_STATIC_DIR=/app/static
USER app
EXPOSE 8000
# 0.0.0.0 inside the container only; Compose publishes the port on 127.0.0.1.
# --timeout-graceful-shutdown: uvicorn waits for open streams before the lifespan
# shutdown, and a report progress stream stays open while its job runs. After 5 s
# they are cancelled, so the report runner's 10 s grace still fits inside Compose's
# 20 s stop grace period (REA-73).
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log", "--timeout-graceful-shutdown", "5"]
