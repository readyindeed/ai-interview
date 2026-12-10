"""A tool result as the text of its tool message (M05 D5).

The envelope keys and the trimming rule were approved on 2026-12-09 (REA-32).

Shape, compact JSON, UTF-8, with optional keys only when they apply:

    {"ok":true,"data_trust":"untrusted_candidate_content","truncated":true,"result":{...}}
    {"ok":false,"error":{"code":"...","message":"..."}}

The text is at most ``MAX_TOOL_RESULT_BYTES`` bytes of UTF-8. A larger success is
trimmed, never cut mid-value: while it does not fit, the last item of the list
with the most items is removed (ties: the first such list in document order),
and ``truncated: true`` is set; it is also set when the tool trimmed the
result itself (``ToolSuccess.truncated``, REA-56). Only lists reached through
objects are trimmed; the items of a list are kept whole, so a path or a cycle is either
complete or absent. If nothing is left to trim and the result still does not
fit, or it holds a value JSON cannot carry (NaN, infinity), the text is a
``tool_failed`` failure instead. Each removal re-encodes the result, which is
cheap because every tool bounds its own output (D7-D9).

**No raw ``<``, ``>`` or ``&``** (decided 2026-12-10, REA-80, after the REA-27
review). Results can echo candidate text, such as canvas labels. The text
writes these three characters as the JSON escapes ``\\u003c``, ``\\u003e`` and
``\\u0026``, as the canvas projection does (M04 D11), so a label can never
look like a tag in the model's input. They occur only inside JSON strings, so
replacing them keeps the JSON valid and its value unchanged. The byte cap
counts the escaped text (``encoded_size`` uses the same encoder).
"""

import json
from dataclasses import dataclass
from typing import Any, Final

from app.interview.tools.contracts import ToolErrorCode, ToolFailure, ToolResult, ToolSuccess

MAX_TOOL_RESULT_BYTES: Final = 4096
DATA_TRUST_UNTRUSTED: Final = "untrusted_candidate_content"
RESULT_TOO_LARGE: Final = "result_too_large"
RESULT_NOT_SERIALIZABLE: Final = "result_not_serializable"


@dataclass(frozen=True)
class SerializedToolResult:
    text: str
    # False when the text is a failure: the tool's own, or the serializer's.
    ok: bool
    # UTF-8 bytes of ``text``; ``result_bytes`` and ``truncated`` feed
    # ``tool_executions.result_meta`` (D11).
    byte_count: int
    truncated: bool


def serialize_tool_result(result: ToolResult) -> SerializedToolResult:
    if isinstance(result, ToolFailure):
        return _encode_failure(result)
    try:
        # A deep copy that also refuses NaN and infinity; the input stays unchanged.
        body = json.loads(_dump(result.result))
    except ValueError:
        return _encode_failure(ToolFailure.of(ToolErrorCode.TOOL_FAILED, RESULT_NOT_SERIALIZABLE))
    truncated = result.truncated
    while True:
        envelope: dict[str, Any] = {"ok": True}
        if result.contains_candidate_content:
            envelope["data_trust"] = DATA_TRUST_UNTRUSTED
        if truncated:
            envelope["truncated"] = True
        envelope["result"] = body
        text = _dump(envelope)
        size = len(text.encode("utf-8"))
        if size <= MAX_TOOL_RESULT_BYTES:
            return SerializedToolResult(text=text, ok=True, byte_count=size, truncated=truncated)
        longest = _longest_list(body)
        if longest is None:
            return _encode_failure(ToolFailure.of(ToolErrorCode.TOOL_FAILED, RESULT_TOO_LARGE))
        longest.pop()
        truncated = True


_ESCAPES: Final = str.maketrans({"<": "\\u003c", ">": "\\u003e", "&": "\\u0026"})


def _dump(value: Any) -> str:
    text = json.dumps(value, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    return text.translate(_ESCAPES)


def _encode_failure(failure: ToolFailure) -> SerializedToolResult:
    text = _dump(failure.model_dump(mode="json"))
    return SerializedToolResult(
        text=text, ok=False, byte_count=len(text.encode("utf-8")), truncated=False
    )


def encoded_size(result: ToolSuccess) -> int:
    """UTF-8 bytes of ``result``'s text if nothing were trimmed; a tool's fitting measure."""
    envelope: dict[str, Any] = {"ok": True}
    if result.contains_candidate_content:
        envelope["data_trust"] = DATA_TRUST_UNTRUSTED
    if result.truncated:
        envelope["truncated"] = True
    envelope["result"] = result.result
    return len(_dump(envelope).encode("utf-8"))


def _longest_list(node: Any) -> list[Any] | None:
    """The non-empty list with the most items reached through objects only; the first on ties."""
    best: list[Any] | None = None
    for candidate in _lists(node):
        if candidate and (best is None or len(candidate) > len(best)):
            best = candidate
    return best


def _lists(node: Any) -> list[list[Any]]:
    """Lists reached through objects only, in document order (depth first)."""
    found: list[list[Any]] = []
    if isinstance(node, dict):
        for value in node.values():
            if isinstance(value, list):
                found.append(value)
            else:
                found.extend(_lists(value))
    return found
