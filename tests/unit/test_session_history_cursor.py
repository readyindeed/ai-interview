"""The opaque cursor of ``GET /api/sessions`` (REA-88)."""

import base64
import json
import uuid
from datetime import UTC, datetime

import pytest

from app.interview.history import InvalidCursor, decode_cursor, encode_cursor


def b64(value: object) -> str:
    return base64.urlsafe_b64encode(json.dumps(value).encode()).decode().rstrip("=")


def test_round_trip_keeps_the_microseconds_and_the_id() -> None:
    created = datetime(2026, 12, 13, 9, 30, 1, 123456, tzinfo=UTC)
    session_id = uuid.uuid4()
    cursor = encode_cursor(created, session_id)
    assert "=" not in cursor  # safe in a query string as is
    assert decode_cursor(cursor) == (created, session_id)


@pytest.mark.parametrize(
    "cursor",
    [
        "",
        "%%%",
        b64("text"),
        b64({"created_at": "2026-12-13T09:30:00+00:00"}),
        # A naive time could compare wrongly against timestamptz.
        b64({"created_at": "2026-12-13T09:30:00", "id": str(uuid.uuid4())}),
        b64({"created_at": "2026-12-13T09:30:00+00:00", "id": "x"}),
        b64({"created_at": "2026-12-13T09:30:00+00:00", "id": str(uuid.uuid4()), "extra": 1}),
        base64.urlsafe_b64encode(b"\xff\xfe").decode(),
    ],
)
def test_anything_else_is_refused(cursor: str) -> None:
    with pytest.raises(InvalidCursor):
        decode_cursor(cursor)


@pytest.mark.parametrize("garbage", ["!!", "$", " ", "\n", "A", "==", "+", "/", "é"])
def test_a_valid_cursor_with_garbage_appended_is_refused(garbage: str) -> None:
    """The decoder never skips characters it does not know (base64 decoders may)."""
    cursor = encode_cursor(datetime(2026, 12, 13, tzinfo=UTC), uuid.uuid4())
    decode_cursor(cursor)  # the cursor itself is fine
    with pytest.raises(InvalidCursor):
        decode_cursor(cursor + garbage)
    with pytest.raises(InvalidCursor):
        decode_cursor(garbage + cursor)
