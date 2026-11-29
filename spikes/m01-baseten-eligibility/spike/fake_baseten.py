"""A loopback OpenAI-compatible streaming endpoint shaped like the Model API.

It replays one scripted stream per request and records what LiteLLM sent. It is
a real HTTP server on 127.0.0.1, so requests go through LiteLLM's own transport
with no patching of its internals. It proves LiteLLM's side of the contract
only; Baseten's own behavior needs a live run.
"""

import json
import threading
import time
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import TracebackType
from typing import Any, Self


@dataclass(frozen=True)
class ScriptedStream:
    reasoning: list[str] = field(default_factory=list)
    content: list[str] = field(default_factory=list)
    # {"name": str, "arguments": [str, ...]} streamed as one tool call.
    tool_call: dict[str, Any] | None = None
    finish_reason: str = "stop"
    usage: dict[str, Any] | None = None
    # Put usage on the finish chunk (which still has choices) instead of a
    # separate final chunk with ``choices: []``.
    usage_with_choices: bool = False
    first_chunk_delay_s: float = 0.0
    # A non-200 status answers with an OpenAI-style error body instead.
    status: int = 200
    error_message: str = "spike failure"


@dataclass(frozen=True)
class RecordedRequest:
    path: str
    authorization: str | None
    body: dict[str, Any]


def _chunks(script: ScriptedStream, model: str) -> list[dict[str, Any]]:
    base = {"id": "chatcmpl-spike", "object": "chat.completion.chunk", "created": 0}
    base["model"] = model

    def chunk(delta: dict[str, Any], finish: str | None = None) -> dict[str, Any]:
        choice = {"index": 0, "delta": delta, "finish_reason": finish}
        return {**base, "choices": [choice]}

    out = [chunk({"role": "assistant", "content": ""})]
    out += [chunk({"reasoning_content": text}) for text in script.reasoning]
    out += [chunk({"content": text}) for text in script.content]
    if script.tool_call is not None:
        name = script.tool_call["name"]
        for i, part in enumerate(script.tool_call["arguments"]):
            call: dict[str, Any] = {"index": 0, "function": {"arguments": part}}
            if i == 0:
                call.update(id="call_spike", type="function")
                call["function"]["name"] = name
            out.append(chunk({"tool_calls": [call]}))
    finish = chunk({}, script.finish_reason)
    if script.usage is not None and script.usage_with_choices:
        finish["usage"] = script.usage
    out.append(finish)
    if script.usage is not None and not script.usage_with_choices:
        out.append({**base, "choices": [], "usage": script.usage})
    return out


class FakeBasetenServer:
    def __init__(self, script: ScriptedStream) -> None:
        self.script = script
        self._requests: list[RecordedRequest] = []
        self._lock = threading.Lock()
        self._httpd: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    @property
    def requests(self) -> list[RecordedRequest]:
        with self._lock:
            return list(self._requests)

    @property
    def base_url(self) -> str:
        if self._httpd is None:
            raise RuntimeError("server not started")
        host, port = self._httpd.server_address[:2]
        return f"http://{host!s}:{port}/v1"

    def __enter__(self) -> Self:
        server = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length) or b"{}")
                with server._lock:
                    server._requests.append(
                        RecordedRequest(self.path, self.headers.get("Authorization"), body)
                    )
                script = server.script
                if script.status != 200:
                    self._send_error(script)
                    return
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Connection", "close")
                self.end_headers()
                if script.first_chunk_delay_s:
                    time.sleep(script.first_chunk_delay_s)
                for item in _chunks(script, str(body.get("model", ""))):
                    self.wfile.write(b"data: " + json.dumps(item).encode() + b"\n\n")
                    self.wfile.flush()
                self.wfile.write(b"data: [DONE]\n\n")
                self.wfile.flush()
                self.close_connection = True

            def _send_error(self, script: ScriptedStream) -> None:
                payload = {"error": {"message": script.error_message, "type": "spike_error"}}
                data = json.dumps(payload).encode()
                self.send_response(script.status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(data)
                self.close_connection = True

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
