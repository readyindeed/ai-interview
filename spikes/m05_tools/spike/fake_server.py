"""A loopback OpenAI-compatible ``/chat/completions`` endpoint, non-streamed.

It answers each request with the next scripted body and records the JSON
LiteLLM sent. It is a real HTTP server on 127.0.0.1, so requests go through
LiteLLM's own transport with nothing patched. It proves LiteLLM's side of the
contract only; what a provider does needs the paid smoke.

``load_fixture`` reads the T06 fixtures (``fixtures/*.json``): hand-built chat
completions in OpenAI's wire format, which the Baseten Model API also uses.
"""

import copy
import json
import threading
from functools import cache
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import TracebackType
from typing import Any, Self

FIXTURES_DIR = Path(__file__).resolve().parents[1] / "fixtures"
FIXTURE_NAMES = ("tool_call", "decision", "mixed", "malformed_arguments", "two_tool_calls")


@cache
def _read_fixture(name: str) -> dict[str, Any]:
    if name not in FIXTURE_NAMES:
        raise KeyError(name)
    data: dict[str, Any] = json.loads((FIXTURES_DIR / f"{name}.json").read_text(encoding="utf-8"))
    return data


def load_fixture(name: str) -> dict[str, Any]:
    """A fresh copy of one fixture, safe to change."""
    return copy.deepcopy(_read_fixture(name))


class FakeServer:
    def __init__(
        self,
        *bodies: dict[str, Any],
        status: int = 200,
        error_body: dict[str, Any] | None = None,
    ) -> None:
        self._bodies = list(bodies)
        self._status = status
        self._error_body = error_body or {"error": {"message": "spike failure"}}
        self._lock = threading.Lock()
        self.requests: list[dict[str, Any]] = []
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    @property
    def api_base(self) -> str:
        if self._server is None:
            raise RuntimeError("the server is not running")
        host, port = self._server.server_address[:2]
        return f"http://{host!s}:{port}/v1"

    def _answer(self, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        with self._lock:
            self.requests.append(body)
            if self._status != 200:
                return self._status, self._error_body
            if not self._bodies:
                return 500, {"error": {"message": "no scripted reply left"}}
            return 200, self._bodies.pop(0)

    def __enter__(self) -> Self:
        server = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length", "0"))
                request = json.loads(self.rfile.read(length) or b"{}")
                status, reply = server._answer(request)
                payload = json.dumps(reply).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, format: str, *args: Any) -> None:
                return

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        if self._server is None or self._thread is None:
            return
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=5)
