"""A loopback OpenAI-compatible chat endpoint that counts attempts.

Used to prove how many HTTP attempts each retry layer makes. It is a real HTTP
server on 127.0.0.1, so the request goes through LiteLLM's and the OpenAI SDK's
own transports, with no patching of their internals.
"""

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import TracebackType
from typing import Any, Self


class FakeOpenAIServer:
    def __init__(self, *, fail_first: int = 0, fail_status: int = 500, reply: str = "ok") -> None:
        self.fail_first = fail_first
        self.fail_status = fail_status
        self.reply = reply
        self._attempts = 0
        self._lock = threading.Lock()
        self._httpd: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    @property
    def attempts(self) -> int:
        with self._lock:
            return self._attempts

    @property
    def base_url(self) -> str:
        if self._httpd is None:
            raise RuntimeError("server not started")
        host, port = self._httpd.server_address[:2]
        return f"http://{host!s}:{port}/v1"

    def _next_status(self) -> int:
        with self._lock:
            self._attempts += 1
            return self.fail_status if self._attempts <= self.fail_first else 200

    def _completion(self, model: str) -> dict[str, Any]:
        return {
            "id": "chatcmpl-spike",
            "object": "chat.completion",
            "created": 0,
            "model": model,
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": self.reply},
                    "finish_reason": "stop",
                }
            ],
            "usage": {"prompt_tokens": 3, "completion_tokens": 1, "total_tokens": 4},
        }

    def __enter__(self) -> Self:
        server = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length) or b"{}")
                status = server._next_status()
                if status == 200:
                    payload = server._completion(str(body.get("model", "")))
                else:
                    payload = {"error": {"message": "spike failure", "type": "server_error"}}
                data = json.dumps(payload).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, format: str, *args: Any) -> None:
                pass  # keep test output clean

        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._thread = threading.Thread(
            target=self._httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
        )
        self._thread.start()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        if self._httpd is not None:
            self._httpd.shutdown()
            self._httpd.server_close()
        if self._thread is not None:
            self._thread.join(timeout=5)
