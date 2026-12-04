"""A loopback stand-in for OpenAI's chat completions endpoint, for LiteLLM tests.

It answers ``POST /v1/chat/completions`` with scripted replies, one per request,
and counts the requests. It binds to 127.0.0.1 only, so the ``no_outbound``
guard lets it through. Nothing here is real provider behaviour beyond the wire
format: see M01-T09 (REA-39) for what real providers measured.
"""

import json
import threading
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import TracebackType
from typing import Any, Self


@dataclass(frozen=True)
class Reply:
    status: int = 200
    headers: dict[str, str] = field(default_factory=dict)
    # SSE ``data:`` payloads for a streamed 200; a JSON body for an error, or for a
    # 200 that answers a non-streamed call (``completion_body``).
    chunks: tuple[dict[str, Any], ...] = ()
    body: dict[str, Any] | None = None


def text_chunk(text: str, *, finish: str | None = None) -> dict[str, Any]:
    return {
        "id": "chatcmpl-test",
        "object": "chat.completion.chunk",
        "created": 1,
        "model": "gpt-5.4-mini-2026-03-17",
        "choices": [{"index": 0, "delta": {"content": text}, "finish_reason": finish}],
    }


def finish_chunk(reason: str = "stop") -> dict[str, Any]:
    return {
        "id": "chatcmpl-test",
        "object": "chat.completion.chunk",
        "created": 1,
        "model": "gpt-5.4-mini-2026-03-17",
        "choices": [{"index": 0, "delta": {}, "finish_reason": reason}],
    }


def usage_chunk(prompt: int, completion: int) -> dict[str, Any]:
    return {
        "id": "chatcmpl-test",
        "object": "chat.completion.chunk",
        "created": 1,
        "model": "gpt-5.4-mini-2026-03-17",
        "choices": [],
        "usage": {
            "prompt_tokens": prompt,
            "completion_tokens": completion,
            "total_tokens": prompt + completion,
        },
    }


def completion_body(
    content: str | None,
    *,
    usage: dict[str, int] | None = None,
    finish_reason: str = "stop",
    refusal: str | None = None,
) -> dict[str, Any]:
    """A non-streamed chat completion, as OpenAI's wire format has it.

    OpenAI always sends ``refusal`` (``null`` unless the model refused)."""
    body: dict[str, Any] = {
        "id": "chatcmpl-test",
        "object": "chat.completion",
        "created": 1,
        "model": "gpt-5.4-mini-2026-03-17",
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": content, "refusal": refusal},
                "finish_reason": finish_reason,
            }
        ],
    }
    if usage is not None:
        body["usage"] = usage
    return body


def error_reply(status: int, code: str, headers: dict[str, str] | None = None) -> Reply:
    return Reply(
        status=status,
        headers=headers or {},
        body={"error": {"message": f"scripted {code}", "type": code, "code": code}},
    )


# REA-123: the sentence GPT-5.x sends with a 400 when the output budget cannot
# fit one visible token (seen in the REA-36 run). LiteLLM 1.111.0 matches it
# (``is_output_token_limit_error``) and replaces the 400 with a made-up answer.
OUTPUT_LIMIT_MESSAGE = (
    "Could not finish the message because max_tokens or model output limit was reached. "
    "Please try again with higher max_tokens."
)


def output_limit_reply() -> Reply:
    """OpenAI's 400 for an output budget that cannot fit one visible token."""
    return Reply(
        status=400,
        body={
            "error": {
                "message": OUTPUT_LIMIT_MESSAGE,
                "type": "invalid_request_error",
                "param": None,
                "code": None,
            }
        },
    )


class FakeOpenAI:
    def __init__(self, *replies: Reply) -> None:
        self._replies = list(replies)
        self.requests: list[dict[str, Any]] = []
        self._lock = threading.Lock()
        self._server: ThreadingHTTPServer | None = None

    @property
    def api_base(self) -> str:
        assert self._server is not None
        return f"http://127.0.0.1:{self._server.server_address[1]}/v1"

    def _next(self, body: dict[str, Any]) -> Reply:
        with self._lock:
            self.requests.append(body)
            if not self._replies:
                return error_reply(500, "script_exhausted")
            return self._replies.pop(0)

    def __enter__(self) -> Self:
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length", "0"))
                reply = fake._next(json.loads(self.rfile.read(length) or b"{}"))
                if reply.status != 200 or reply.body is not None:
                    payload = json.dumps(reply.body or {}).encode()
                    self.send_response(reply.status)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(payload)))
                    for name, value in reply.headers.items():
                        self.send_header(name, value)
                    self.end_headers()
                    self.wfile.write(payload)
                    return
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                for chunk in reply.chunks:
                    self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode())
                self.wfile.write(b"data: [DONE]\n\n")

            def log_message(self, format: str, *args: Any) -> None:
                pass

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self._server.serve_forever, daemon=True).start()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        assert self._server is not None
        self._server.shutdown()
        self._server.server_close()
