"""Uniform JSON error bodies: ``{"error": {"code": ..., "message": ...}}``.

Responses never contain stack traces, exception text, input values or settings.

M04 D8 (REA-41) adds an optional ``details`` list of ``{path, code}`` pairs,
used by the canvas PUT's ``invalid_canvas_graph``. It is left out of the JSON
when a route does not set it, so every other error body is unchanged.
"""

import re
from collections.abc import Sequence
from http import HTTPStatus

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from starlette.exceptions import HTTPException as StarletteHTTPException


class ErrorDetailEntry(BaseModel):
    """Where a request failed and why. Never holds a submitted value."""

    path: str
    code: str


class ErrorDetail(BaseModel):
    code: str
    message: str
    details: list[ErrorDetailEntry] | None = None


class ErrorBody(BaseModel):
    error: ErrorDetail


def error_response(
    status_code: int,
    code: str,
    message: str,
    *,
    details: Sequence[ErrorDetailEntry] | None = None,
) -> JSONResponse:
    error = ErrorDetail(
        code=code, message=message, details=None if details is None else list(details)
    )
    # ``exclude_none``: no ``"details": null`` on the errors that have none.
    return JSONResponse(
        ErrorBody(error=error).model_dump(exclude_none=True), status_code=status_code
    )


def _status_code_name(status_code: int) -> str:
    """404 -> "not_found", 405 -> "method_not_allowed"."""
    try:
        phrase = HTTPStatus(status_code).phrase
    except ValueError:
        return "http_error"
    return re.sub(r"[^a-z0-9]+", "_", phrase.lower()).strip("_")


async def _http_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    if not isinstance(exc, StarletteHTTPException):  # registered only for this type
        return await _unhandled_exception_handler(request, exc)
    if exc.status_code >= 500:
        return error_response(exc.status_code, "internal_error", "Internal server error.")
    # Details are set by our own code (or are Starlette's status phrases), never user input.
    message = exc.detail if isinstance(exc.detail, str) else HTTPStatus(exc.status_code).phrase
    response = error_response(exc.status_code, _status_code_name(exc.status_code), message)
    if exc.headers:
        response.headers.update(exc.headers)
    return response


async def _validation_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    # Pydantic error lists can echo the submitted values, so none of them is returned.
    return error_response(422, "validation_error", "Request validation failed.")


async def _unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    # Normally unreached: RequestIdMiddleware logs and answers unhandled errors first.
    return error_response(500, "internal_error", "Internal server error.")


def install_error_handlers(app: FastAPI) -> None:
    app.add_exception_handler(StarletteHTTPException, _http_exception_handler)
    app.add_exception_handler(RequestValidationError, _validation_exception_handler)
    app.add_exception_handler(Exception, _unhandled_exception_handler)
