"""Canvas REST routes (M04 D8, D14; REA-41).

* ``GET /sessions/{id}/canvas``: the draft as ``{version, schema_version,
  semantic_graph, layout}`` with a strong ``ETag: "<version>"``. A session that
  never saved reads as the empty graph at version 0, without writing (M00 D6).
* ``PUT /sessions/{id}/canvas`` with ``If-Match: "<version>"``: replaces the
  whole draft with one compare-and-set; ``200 {version}`` and the new ``ETag``.
* ``GET /sessions/{id}/canvas/revisions/{revision_id}``: one frozen revision.

**Why ``ETag`` / ``If-Match``.** The editor autosaves. Two tabs, or a save that
arrives after a newer one, must never overwrite newer state silently. The
client sends the version it last saw; the server writes only if the draft is
still at that version, else answers 412 with the current ``ETag`` so the client
can load or deliberately overwrite (D9). Alternatives not taken: last write
wins (loses edits) and a version field in the body (the HTTP headers are the
standard place, and 412/428 have standard meanings).

**PUT error order** (approved on REA-41): 413 ``payload_too_large`` →
428 ``precondition_required`` → 422 ``invalid_canvas_graph`` → inside the
transaction 404 ``not_found`` → 409 ``session_completed`` → 412
``stale_canvas_write``. Cheap checks run first, and no row is locked for a body
that cannot be stored. 412 needs the current version, so it comes last.

**The body is read and parsed here**, not by FastAPI. FastAPI would parse
first and answer the generic ``validation_error``; here the size is checked
while the bytes arrive (``Content-Length`` can be absent or wrong), and every
body failure is ``invalid_canvas_graph`` with ``error.details`` (D8).

**Privacy (D14).** Error details hold paths and codes only. The one log line,
``canvas_saved``, holds counts and sizes, never labels or the body.

**No inference.** This module imports nothing from ``app.llm``
(``tests/unit/test_canvas_boundary.py``). M00 D7 (Origin, ``X-App-Request``,
JSON content type) is enforced by ``OriginMiddleware`` before a route runs.
"""

import json
import re
import uuid
from typing import Any, NoReturn

import structlog
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.api.errors import ErrorBody, ErrorDetailEntry, error_response
from app.canvas import service
from app.canvas.repository import StaleCanvasWrite
from app.canvas.schemas import (
    SCHEMA_VERSION,
    CanvasErrorDetail,
    CanvasLayoutV1,
    CanvasValidationError,
    SemanticGraphV1,
    validate_canvas,
)

logger = structlog.stdlib.get_logger(__name__)

router = APIRouter(tags=["canvas"])

# D8: 256 KiB. A body of exactly this size is accepted.
MAX_BODY_BYTES = 256 * 1024

# A strong ETag of a version: the quotes are part of the value. ASCII digits
# only and no leading zero, so each version has exactly one spelling.
_STRONG_ETAG = re.compile(r'"(0|[1-9][0-9]*)"')

_BODY_FIELDS = ("schema_version", "semantic_graph", "layout")

_ERRORS: dict[int | str, dict[str, Any]] = {
    status: {"model": ErrorBody} for status in (404, 409, 412, 413, 422, 428)
}


def _document(graph: SemanticGraphV1, layout: CanvasLayoutV1) -> dict[str, Any]:
    """Graph and layout as JSON. Unset optional fields (``None``) are left out, so
    a GET returns what the PUT sent; the loaded document is a valid PUT body."""
    return {
        "semantic_graph": graph.model_dump(mode="json", exclude_none=True),
        "layout": layout.model_dump(mode="json", exclude_none=True),
    }


def etag(version: int) -> str:
    return f'"{version}"'


def expected_version(if_match: str) -> int | None:
    """The version a strong ``If-Match`` names, or ``None`` when it names none.

    ``*``, weak ETags (``W/"3"``), lists and anything malformed give ``None``:
    an exact comparison with the current ``"<version>"`` would never match them,
    so the PUT answers 412 (D8).
    """
    match = _STRONG_ETAG.fullmatch(if_match)
    return None if match is None else int(match.group(1))


def _reject_constant(name: str) -> NoReturn:
    # ``json.loads`` takes NaN and Infinity by default; RFC 8259 JSON does not.
    raise ValueError("non-standard JSON constant")


def _invalid(path: str, code: str) -> CanvasValidationError:
    return CanvasValidationError([CanvasErrorDetail(path=path, code=code)])


def _load_json(raw: bytes) -> object:
    """The parsed body, or ``CanvasValidationError`` ``("", "invalid_json")``.

    The error is raised outside the ``except`` block, so it carries no
    ``__context__`` (the decoder's message can quote the body).
    """
    try:
        return json.loads(raw.decode("utf-8"), parse_constant=_reject_constant)
    except UnicodeDecodeError, ValueError, RecursionError:
        # ValueError includes JSONDecodeError (also for a UTF-8 BOM). RecursionError:
        # deeply nested arrays fit easily in 256 KiB. Where the parser gives up
        # depends on the platform (CPython 3.14 bounds recursion by the C stack);
        # a nesting it does parse is then refused by the checks below.
        pass
    raise _invalid("", "invalid_json")


def parse_canvas_body(raw: bytes) -> tuple[SemanticGraphV1, CanvasLayoutV1]:
    """The PUT body ``{schema_version, semantic_graph, layout}``, validated.

    Raises ``CanvasValidationError`` whose details use the T01 paths and codes,
    plus the body's own (approved on REA-41): ``("", "invalid_json")``,
    ``("", "invalid_type")`` for a non-object, ``missing_field`` at the field
    name, ``("*", "unknown_field")`` (the name could be candidate text) and
    ``unsupported_schema_version`` for a top-level version other than the integer 1.
    """
    data = _load_json(raw)
    if not isinstance(data, dict):
        raise _invalid("", "invalid_type")

    details: list[CanvasErrorDetail] = [
        CanvasErrorDetail(path="*", code="unknown_field") for key in data if key not in _BODY_FIELDS
    ]
    details += [
        CanvasErrorDetail(path=name, code="missing_field")
        for name in _BODY_FIELDS
        if name not in data
    ]
    version = data.get("schema_version")
    if "schema_version" in data and (type(version) is not int or version != SCHEMA_VERSION):
        details.append(CanvasErrorDetail(path="schema_version", code="unsupported_schema_version"))
    if "semantic_graph" in data and "layout" in data:
        try:
            graph, layout = validate_canvas(data["semantic_graph"], data["layout"])
        except CanvasValidationError as exc:
            details.extend(exc.details)
        else:
            if not details:
                return graph, layout
    raise CanvasValidationError(details)


async def _read_limited(request: Request) -> bytes | None:
    """The request body, or ``None`` once it is over ``MAX_BODY_BYTES``.

    A declared ``Content-Length`` over the limit is refused without reading.
    The bytes are counted as they arrive anyway: the header may be missing
    (chunked) or smaller than the body.
    """
    declared = request.headers.get("content-length", "").strip()
    if declared.isascii() and declared.isdigit() and int(declared) > MAX_BODY_BYTES:
        return None
    chunks: list[bytes] = []
    size = 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > MAX_BODY_BYTES:
            return None
        chunks.append(chunk)
    return b"".join(chunks)


def _sessionmaker(request: Request) -> async_sessionmaker[AsyncSession]:
    maker: async_sessionmaker[AsyncSession] = request.app.state.sessionmaker
    return maker


def _not_found() -> JSONResponse:
    return error_response(404, "not_found", "Not Found")


@router.get("/sessions/{session_id}/canvas", responses=_ERRORS)
async def get_canvas(session_id: uuid.UUID, request: Request) -> JSONResponse:
    async with _sessionmaker(request)() as db:
        try:
            draft = await service.read_draft(db, session_id)
        except service.CanvasSessionNotFound:
            return _not_found()
    return JSONResponse(
        {
            "version": draft.version,
            "schema_version": draft.schema_version,
            **_document(draft.semantic_graph, draft.layout),
        },
        headers={"ETag": etag(draft.version)},
    )


@router.put("/sessions/{session_id}/canvas", responses=_ERRORS)
async def put_canvas(session_id: uuid.UUID, request: Request) -> JSONResponse:
    raw = await _read_limited(request)
    if raw is None:
        return error_response(413, "payload_too_large", "The canvas is larger than 256 KiB.")

    if_match = request.headers.getlist("if-match")
    if not if_match:
        return error_response(
            428, "precondition_required", "If-Match with the canvas ETag is required."
        )
    # Several If-Match lines are a list, which never equals one strong ETag.
    expected = expected_version(if_match[0]) if len(if_match) == 1 else None

    try:
        graph, layout = parse_canvas_body(raw)
    except CanvasValidationError as exc:
        return error_response(
            422,
            "invalid_canvas_graph",
            "The canvas is not valid.",
            details=[ErrorDetailEntry(path=d.path, code=d.code) for d in exc.details],
        )

    try:
        async with _sessionmaker(request)() as db, db.begin():
            result = await service.save_draft(db, session_id, expected, graph, layout)
    except service.CanvasSessionNotFound:
        return _not_found()
    except service.CanvasSessionCompleted:
        return error_response(409, "session_completed", "This session has ended.")

    if isinstance(result, StaleCanvasWrite):
        response = error_response(
            412, "stale_canvas_write", "The canvas changed since it was loaded."
        )
        response.headers["ETag"] = etag(result.current_version)
        return response

    # D14: counts and sizes only, after the commit.
    logger.info(
        "canvas_saved",
        session_id=str(session_id),
        version=result,
        node_count=len(graph.nodes),
        edge_count=len(graph.edges),
        bytes=len(raw),
    )
    return JSONResponse({"version": result}, headers={"ETag": etag(result)})


@router.get("/sessions/{session_id}/canvas/revisions/{revision_id}", responses=_ERRORS)
async def get_canvas_revision(
    session_id: uuid.UUID, revision_id: uuid.UUID, request: Request
) -> JSONResponse:
    async with _sessionmaker(request)() as db:
        revision = await service.read_revision(db, session_id, revision_id)
    if revision is None:
        return _not_found()
    return JSONResponse(
        {
            "id": str(revision.id),
            "revision_no": revision.revision_no,
            "reason": revision.reason,
            "created_at": revision.created_at.isoformat(),
            **_document(revision.semantic_graph, revision.layout),
        }
    )
