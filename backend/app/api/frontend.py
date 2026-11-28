"""Serving the built React frontend from ``APP_STATIC_DIR`` (D6).

- ``/assets/*`` comes from ``StaticFiles``. A missing asset is a JSON 404, so a
  stale hashed bundle fails loudly instead of loading HTML as JavaScript.
- Any other GET or HEAD outside ``/api`` serves the matching file from the
  static dir (for example ``/favicon.svg``), or ``index.html`` for client-side
  routes.
- ``/api/*`` always wins. An unknown API path, and any non-GET request that no
  route matches, stays the JSON 404.

The fallback is installed as the router's ``default`` handler, which runs only
when no route matched. No catch-all route exists, so the route table still
shows only the API.
"""

from pathlib import Path

import structlog
from fastapi import FastAPI
from starlette.responses import FileResponse
from starlette.staticfiles import StaticFiles
from starlette.types import ASGIApp, Receive, Scope, Send

logger = structlog.stdlib.get_logger(__name__)

INDEX_FILE = "index.html"
ASSETS_PATH = "/assets"
API_PREFIX = "/api"


def _is_api_path(path: str) -> bool:
    return path == API_PREFIX or path.startswith(API_PREFIX + "/")


class SpaFallback:
    """Serves a real file from the static dir, or ``index.html``; otherwise ``not_found``."""

    def __init__(self, static_dir: Path, not_found: ASGIApp) -> None:
        self.root = static_dir.resolve()
        self.index = self.root / INDEX_FILE
        self.not_found = not_found

    def _file_for(self, path: str) -> Path:
        """The file to serve for ``path``; ``index.html`` unless a real file matches.

        The resolved path must stay inside the static dir, which also stops
        ``..`` segments and symlinks that point elsewhere.
        """
        relative = path.lstrip("/")
        if relative:
            candidate = (self.root / relative).resolve()
            if candidate.is_relative_to(self.root) and candidate.is_file():
                return candidate
        return self.index

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if (
            scope["type"] != "http"
            or scope["method"] not in {"GET", "HEAD"}
            or _is_api_path(scope["path"])
        ):
            await self.not_found(scope, receive, send)
            return
        await FileResponse(self._file_for(scope["path"]))(scope, receive, send)


def install_frontend(app: FastAPI, static_dir: Path) -> bool:
    """Serve the frontend if ``static_dir`` holds ``index.html``. Returns whether it did."""
    if not (static_dir / INDEX_FILE).is_file():
        logger.warning("static_dir_without_index", static_dir=str(static_dir))
        return False
    assets = static_dir / ASSETS_PATH.lstrip("/")
    if assets.is_dir():
        app.mount(ASSETS_PATH, StaticFiles(directory=assets), name="assets")
    app.router.default = SpaFallback(static_dir, not_found=app.router.default)
    return True
