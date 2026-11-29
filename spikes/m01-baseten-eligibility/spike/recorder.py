"""A loopback HTTP proxy that records every request and forwards none.

Copied from spikes/llm-compat.

The socket guard (``spike/guard.py``) only sees Python sockets. Since 1.111.0,
LiteLLM fetches its remote config from Rust, which the guard cannot see. That
Rust HTTP client honors ``HTTP_PROXY`` / ``HTTPS_PROXY``, so with those set to
this server, a fetch shows up here as ``CONNECT host:443`` (HTTPS) or
``GET http://...`` (plain HTTP). Every request line is recorded, whatever the
method, even an unknown or malformed one. Nothing is forwarded: known methods
get a 503, anything else the standard error reply.

Limit: a client that ignores proxy variables is not seen. This spike has no
OS-level containment (spikes/llm-compat has ``spike/containment.py`` for its
import probes); here every test runs with the D10 offline variables set, so
LiteLLM never tries its remote fetch.
"""

import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import TracebackType
from typing import Self

PROXY_VARIABLES = (
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "ALL_PROXY",
    "http_proxy",
    "https_proxy",
    "all_proxy",
)
NO_PROXY_HOSTS = "127.0.0.1,localhost,::1"


class RecordingProxy:
    def __init__(self) -> None:
        self._hits: list[str] = []
        self._lock = threading.Lock()
        self._httpd: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    @property
    def hits(self) -> list[str]:
        with self._lock:
            return list(self._hits)

    def clear(self) -> None:
        with self._lock:
            self._hits.clear()

    @property
    def host(self) -> str:
        if self._httpd is None:
            raise RuntimeError("proxy not started")
        return str(self._httpd.server_address[0])

    @property
    def port(self) -> int:
        if self._httpd is None:
            raise RuntimeError("proxy not started")
        return int(self._httpd.server_address[1])

    @property
    def url(self) -> str:
        return f"http://{self.host}:{self.port}"

    def proxy_env(self) -> dict[str, str]:
        """Variables that send proxy-aware HTTP clients here, except for loopback."""
        env = dict.fromkeys(PROXY_VARIABLES, self.url)
        env["NO_PROXY"] = env["no_proxy"] = NO_PROXY_HOSTS
        return env

    def __enter__(self) -> Self:
        recorder = self

        class Handler(BaseHTTPRequestHandler):
            def parse_request(self) -> bool:
                # Record here, before method dispatch: an unknown method or a
                # malformed line gets an error reply, but is still recorded.
                line = self.raw_requestline.decode("latin-1").strip()
                with recorder._lock:
                    recorder._hits.append(" ".join(line.split(" ")[:2]))
                return super().parse_request()

            def _refuse(self) -> None:
                self.send_response(503)
                self.send_header("Content-Length", "0")
                self.end_headers()

            do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = _refuse
            do_HEAD = do_OPTIONS = do_TRACE = do_CONNECT = _refuse

            def log_message(self, format: str, *args: object) -> None:
                pass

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
