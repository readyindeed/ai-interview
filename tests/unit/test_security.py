"""Local access controls (M00 Technical Decisions D6, D7): Host, Origin, CSRF and headers.

Every case runs in both environments unless it is about the difference between
them. The mutation route exists only in these tests; production has none in M00.
"""

import json
import logging
from collections.abc import AsyncIterator, Iterable, Iterator
from typing import Any

import httpx
import pytest
from fastapi import APIRouter, FastAPI, Request
from fastapi.routing import APIRoute

from app.config import Environment, Settings
from app.factory import create_app
from app.readiness import ReadinessResult
from tests.conftest import SENTINEL_DATABASE_URL, serve

ECHO_PATH = "/api/__test__/echo"
FAIL_PATH = "/api/__test__/fail"

CSP = (
    "default-src 'self'; img-src 'self' data:; style-src 'self'; "
    "frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
)
SECURITY_HEADERS = {
    "x-content-type-options": "nosniff",
    "referrer-policy": "no-referrer",
    "content-security-policy": CSP,
}

PRODUCTION_ORIGIN = "http://127.0.0.1:8000"
DEV_ORIGIN = "http://127.0.0.1:5173"
FOREIGN_ORIGIN = "http://evil.example"

ENVIRONMENTS: list[Environment] = ["production", "development"]


async def _ready() -> ReadinessResult:
    return ReadinessResult(ready=True)


def _app(env: Environment) -> FastAPI:
    """The production app plus the test-only routes."""
    settings = Settings(env=env, database_url=SENTINEL_DATABASE_URL)  # type: ignore[arg-type]
    app = create_app(settings, readiness_check=_ready)
    router = APIRouter()

    @router.post("/__test__/echo")
    async def echo(request: Request) -> Any:
        body = await request.body()
        return await request.json() if body else {"empty": True}

    @router.get("/__test__/fail")
    async def fail() -> None:
        raise RuntimeError("internal detail")

    app.include_router(router, prefix="/api")
    return app


@pytest.fixture(params=ENVIRONMENTS)
def env(request: pytest.FixtureRequest) -> Environment:
    value: Environment = request.param
    return value


@pytest.fixture
async def client(env: Environment) -> AsyncIterator[httpx.AsyncClient]:
    async with serve(_app(env)) as c:
        yield c


def _mutation_headers(origin: str = PRODUCTION_ORIGIN) -> dict[str, str]:
    return {"Origin": origin, "X-App-Request": "1"}


def _assert_error(response: httpx.Response, status: int, code: str) -> None:
    assert response.status_code == status
    assert response.headers["content-type"] == "application/json"
    assert response.json()["error"]["code"] == code
    assert set(response.json()["error"]) == {"code", "message"}


def _security_events(caplog: pytest.LogCaptureFixture) -> list[dict[str, Any]]:
    return [
        r.msg
        for r in caplog.records
        if isinstance(r.msg, dict) and r.msg.get("event") == "security_rejected"
    ]


# --- Allowed ----------------------------------------------------------------------


async def test_get_without_origin_is_allowed(client: httpx.AsyncClient) -> None:
    """Direct navigation, curl and healthchecks send no Origin."""
    response = await client.get("/api/health")
    assert response.status_code == 200


async def test_same_origin_get_is_allowed(client: httpx.AsyncClient) -> None:
    response = await client.get("/api/health", headers={"Origin": PRODUCTION_ORIGIN})
    assert response.status_code == 200


@pytest.mark.parametrize("host", ["127.0.0.1:8000", "localhost:8000", "LOCALHOST", "127.0.0.1"])
async def test_allowed_hosts_pass_with_any_port_and_case(
    client: httpx.AsyncClient, host: str
) -> None:
    response = await client.get("/api/health", headers={"Host": host})
    assert response.status_code == 200


@pytest.mark.parametrize("method", ["HEAD", "OPTIONS"])
async def test_head_and_options_without_origin_pass_the_checks(
    client: httpx.AsyncClient, method: str
) -> None:
    # They reach the router, which has no handler for them (and no CORS).
    response = await client.request(method, "/api/health")
    assert response.status_code == 405


@pytest.mark.parametrize(
    "content_type", ["application/json", "application/json; charset=utf-8", "Application/JSON"]
)
async def test_post_with_allowed_origin_header_and_json_is_allowed(
    client: httpx.AsyncClient, content_type: str
) -> None:
    response = await client.post(
        ECHO_PATH,
        content=b'{"hello": "world"}',
        headers={**_mutation_headers(), "Content-Type": content_type},
    )
    assert response.status_code == 200
    assert response.json() == {"hello": "world"}


async def test_post_without_body_needs_no_content_type(client: httpx.AsyncClient) -> None:
    response = await client.post(ECHO_PATH, headers=_mutation_headers())
    assert response.status_code == 200
    assert response.json() == {"empty": True}


async def test_vite_dev_proxy_request_is_allowed_in_development() -> None:
    """Exactly what the Vite proxy forwards: its own Host and the browser's Origin."""
    async with serve(_app("development")) as client:
        response = await client.post(
            ECHO_PATH,
            json={"via": "vite"},
            headers={"Host": "127.0.0.1:5173", **_mutation_headers(DEV_ORIGIN)},
        )
    assert response.status_code == 200
    assert response.json() == {"via": "vite"}


# --- Rejected: Host ----------------------------------------------------------------


@pytest.mark.parametrize(
    "host",
    ["evil.example", "evil.example:8000", "127.0.0.2", "localhost.evil.example", "[::1]:8000"],
)
async def test_wrong_host_is_rejected_with_400(client: httpx.AsyncClient, host: str) -> None:
    response = await client.get("/api/health", headers={"Host": host})
    _assert_error(response, 400, "invalid_host")


async def _call_with_raw_headers(
    app: FastAPI, headers: list[tuple[bytes, bytes]]
) -> tuple[int, httpx.Headers, Any]:
    """Call the ASGI app directly: HTTP clients cannot send a request without a
    Host header, and some merge repeated ones."""
    messages: list[dict[str, Any]] = []
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": "/api/health",
        "raw_path": b"/api/health",
        "query_string": b"",
        "headers": headers,
        "server": ("127.0.0.1", 8000),
        "client": ("127.0.0.1", 50000),
        "root_path": "",
    }

    async def receive() -> dict[str, Any]:
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message: dict[str, Any]) -> None:
        messages.append(message)

    await app(scope, receive, send)
    start, *bodies = messages
    response_headers = httpx.Headers([(k.decode(), v.decode()) for k, v in start["headers"]])
    body = b"".join(m.get("body", b"") for m in bodies)
    return start["status"], response_headers, json.loads(body)


@pytest.mark.parametrize(
    ("headers", "reason"),
    [
        pytest.param([], "host_missing", id="missing"),
        pytest.param([(b"host", b"")], "host_missing", id="empty"),
        pytest.param(
            [(b"host", b"127.0.0.1:8000"), (b"host", b"evil.example")],
            "host_repeated",
            id="repeated-different",
        ),
        pytest.param(
            [(b"host", b"127.0.0.1:8000"), (b"host", b"127.0.0.1:8000")],
            "host_repeated",
            id="repeated-same",
        ),
    ],
)
async def test_missing_or_repeated_host_is_rejected_with_400(
    env: Environment,
    caplog: pytest.LogCaptureFixture,
    headers: list[tuple[bytes, bytes]],
    reason: str,
) -> None:
    caplog.set_level(logging.WARNING)
    status, response_headers, body = await _call_with_raw_headers(_app(env), headers)
    assert status == 400
    assert response_headers["content-type"] == "application/json"
    assert body["error"]["code"] == "invalid_host"
    for name, value in SECURITY_HEADERS.items():
        assert response_headers.get_list(name) == [value], name
    [event] = _security_events(caplog)
    assert (event["code"], event["reason"]) == ("invalid_host", reason)
    assert event["request_id"] == response_headers["x-request-id"]


# --- Rejected: Origin ------------------------------------------------------------


@pytest.mark.parametrize("origin", [FOREIGN_ORIGIN, "null", "http://127.0.0.1:8001"])
async def test_foreign_origin_on_get_is_rejected(client: httpx.AsyncClient, origin: str) -> None:
    response = await client.get("/api/health", headers={"Origin": origin})
    _assert_error(response, 403, "forbidden_origin")


@pytest.mark.parametrize("origin", [FOREIGN_ORIGIN, "null"])
async def test_foreign_origin_on_post_is_rejected(client: httpx.AsyncClient, origin: str) -> None:
    response = await client.post(ECHO_PATH, json={}, headers=_mutation_headers(origin))
    _assert_error(response, 403, "forbidden_origin")


async def test_dev_origin_is_rejected_in_production() -> None:
    async with serve(_app("production")) as client:
        response = await client.post(ECHO_PATH, json={}, headers=_mutation_headers(DEV_ORIGIN))
    _assert_error(response, 403, "forbidden_origin")


async def test_dev_origin_is_allowed_in_development() -> None:
    async with serve(_app("development")) as client:
        response = await client.post(ECHO_PATH, json={}, headers=_mutation_headers(DEV_ORIGIN))
    assert response.status_code == 200


async def test_repeated_origin_headers_are_rejected(client: httpx.AsyncClient) -> None:
    headers = [("Origin", PRODUCTION_ORIGIN), ("Origin", FOREIGN_ORIGIN)]
    response = await client.get("/api/health", headers=headers)
    _assert_error(response, 403, "forbidden_origin")


# --- Rejected: CSRF ----------------------------------------------------------------


async def test_post_without_origin_is_rejected(client: httpx.AsyncClient) -> None:
    response = await client.post(ECHO_PATH, json={}, headers={"X-App-Request": "1"})
    _assert_error(response, 403, "csrf_rejected")


@pytest.mark.parametrize("value", [None, "0", "true", ""])
async def test_post_without_app_request_header_is_rejected(
    client: httpx.AsyncClient, value: str | None
) -> None:
    headers = {"Origin": PRODUCTION_ORIGIN}
    if value is not None:
        headers["X-App-Request"] = value
    response = await client.post(ECHO_PATH, json={}, headers=headers)
    _assert_error(response, 403, "csrf_rejected")


@pytest.mark.parametrize(
    "content_type",
    [
        "text/plain",  # a simple request: a cross-site form can send it without preflight
        "application/x-www-form-urlencoded",
        "multipart/form-data; boundary=x",
        "application/jsonp",
        None,
    ],
)
async def test_post_with_a_non_json_body_is_rejected(
    client: httpx.AsyncClient, content_type: str | None
) -> None:
    headers = _mutation_headers()
    if content_type is not None:
        headers["Content-Type"] = content_type
    response = await client.post(ECHO_PATH, content=b'{"a": 1}', headers=headers)
    _assert_error(response, 403, "csrf_rejected")


async def test_chunked_body_counts_as_a_body(client: httpx.AsyncClient) -> None:
    async def chunks() -> AsyncIterator[bytes]:
        yield b'{"a": 1}'

    response = await client.post(
        ECHO_PATH, content=chunks(), headers={**_mutation_headers(), "Content-Type": "text/plain"}
    )
    _assert_error(response, 403, "csrf_rejected")


@pytest.mark.parametrize("method", ["PUT", "PATCH", "DELETE", "PROPFIND"])
async def test_every_non_safe_method_needs_the_csrf_checks(
    client: httpx.AsyncClient, method: str
) -> None:
    response = await client.request(method, ECHO_PATH, json={})
    _assert_error(response, 403, "csrf_rejected")


async def test_wrong_method_with_valid_csrf_headers_reaches_the_router(
    client: httpx.AsyncClient,
) -> None:
    response = await client.put(ECHO_PATH, json={}, headers=_mutation_headers())
    _assert_error(response, 405, "method_not_allowed")


# --- Logging --------------------------------------------------------------------


async def test_rejections_are_logged_with_reason_and_request_id(
    client: httpx.AsyncClient, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.WARNING)
    await client.get("/api/health", headers={"Host": "evil.example", "X-Request-ID": "r-host"})
    await client.get("/api/health", headers={"Origin": FOREIGN_ORIGIN, "X-Request-ID": "r-orig"})
    await client.post(
        ECHO_PATH,
        content=b"x",
        headers={
            **_mutation_headers(),
            "Content-Type": "text/plain",
            "Cookie": "session=SECRET-COOKIE",
            "X-Request-ID": "r-csrf",
        },
    )
    events = _security_events(caplog)
    assert [(e["code"], e["reason"], e["request_id"]) for e in events] == [
        ("invalid_host", "host_not_allowed", "r-host"),
        ("forbidden_origin", "origin_not_allowed", "r-orig"),
        ("csrf_rejected", "content_type_not_json", "r-csrf"),
    ]
    assert events[0]["host"] == "evil.example"
    assert events[1]["origin"] == FOREIGN_ORIGIN
    # Only Host and Origin values are logged, never other headers.
    assert "SECRET-COOKIE" not in caplog.text
    assert all(
        set(e)
        <= {
            "event",
            "code",
            "reason",
            "method",
            "path",
            "host",
            "origin",
            "request_id",
            "logger",
            "log_level",
            "level",
            "timestamp",
        }
        for e in events
    )


async def test_long_origin_is_truncated_in_the_log(
    client: httpx.AsyncClient, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.WARNING)
    origin = "http://" + "a" * 5000 + ".example"
    await client.get("/api/health", headers={"Origin": origin})
    [event] = _security_events(caplog)
    assert len(event["origin"]) <= 200


# --- Security headers ------------------------------------------------------------


def _assert_security_headers(response: httpx.Response) -> None:
    for name, value in SECURITY_HEADERS.items():
        assert response.headers.get_list(name) == [value], name


@pytest.mark.parametrize(
    ("method", "path", "headers", "status"),
    [
        pytest.param("GET", "/api/health", {}, 200, id="200"),
        pytest.param("GET", "/api/health", {"Host": "evil.example"}, 400, id="400-host"),
        pytest.param("GET", "/api/health", {"Origin": FOREIGN_ORIGIN}, 403, id="403-origin"),
        pytest.param("POST", ECHO_PATH, {}, 403, id="403-csrf"),
        pytest.param("GET", "/api/nope", {}, 404, id="404"),
        pytest.param("POST", "/api/health", _mutation_headers(), 405, id="405"),
        pytest.param("GET", FAIL_PATH, {}, 500, id="500"),
    ],
)
async def test_every_response_carries_the_security_headers(
    client: httpx.AsyncClient, method: str, path: str, headers: dict[str, str], status: int
) -> None:
    response = await client.request(method, path, headers=headers)
    assert response.status_code == status
    _assert_security_headers(response)
    assert "X-Request-ID" in response.headers


async def test_csp_is_exactly_the_d7_string(client: httpx.AsyncClient) -> None:
    response = await client.get("/api/health")
    assert response.headers["content-security-policy"] == CSP


async def test_route_cannot_weaken_the_security_headers(env: Environment) -> None:
    app = _app(env)

    @app.get("/api/__test__/weak")
    async def weak() -> Any:
        from fastapi.responses import JSONResponse

        return JSONResponse({}, headers={"Content-Security-Policy": "default-src *"})

    async with serve(app) as client:
        response = await client.get("/api/__test__/weak")
    _assert_security_headers(response)


# --- Production surface ------------------------------------------------------------


def _api_routes(routes: Iterable[Any], prefix: str = "") -> Iterator[tuple[str, str]]:
    """Every ``(method, path)`` the app serves.

    Since FastAPI 0.165, ``app.routes`` holds a wrapper per included router, not
    the ``APIRoute`` objects; the wrapper keeps the router in ``original_router``
    and the prefix in ``include_context``. Walking only ``APIRoute`` instances
    at the top level would see nothing.
    """
    for route in routes:
        if isinstance(route, APIRoute):
            for method in route.methods:
                yield method, prefix + route.path
        elif hasattr(route, "original_router"):
            inner_prefix = prefix + route.include_context.prefix
            yield from _api_routes(route.original_router.routes, inner_prefix)


# The only state-changing routes, and only with the D7 checks (M01-T03 contract).
APPROVED_MUTATIONS = {
    ("PUT", "/api/settings/providers/{provider}/key"),
    ("DELETE", "/api/settings/providers/{provider}/key"),
    ("POST", "/api/sessions"),  # M01 D7, REA-59
    ("POST", "/api/sessions/{session_id}/turns"),  # M01 D7, REA-66
    ("POST", "/api/sessions/{session_id}/turns/{turn_id}/retry"),  # M01 D7, REA-66
    ("POST", "/api/sessions/{session_id}/pause"),  # M02 D12, REA-17
    ("POST", "/api/sessions/{session_id}/resume"),  # M02 D12, REA-17
    ("POST", "/api/sessions/{session_id}/finish"),  # M02 D12, REA-17
    ("PUT", "/api/settings/debug-tracing"),  # M03 D12, REA-46
    ("DELETE", "/api/debug-traces"),  # M03 D12, REA-46
    ("PUT", "/api/sessions/{session_id}/canvas"),  # M04 D8, REA-41
    ("POST", "/api/sessions/{session_id}/report-jobs"),  # M06 D8, REA-37
    ("POST", "/api/report-jobs/{job_id}/resume"),  # M06 D8, REA-64
    ("POST", "/api/settings/providers/{provider}/models/discover"),  # M07 D6, REA-77
}


@pytest.mark.parametrize("env_name", ENVIRONMENTS)
def test_production_app_has_only_the_approved_mutation_routes(env_name: Environment) -> None:
    settings = Settings(env=env_name, database_url=SENTINEL_DATABASE_URL)  # type: ignore[arg-type]
    routes = set(_api_routes(create_app(settings).routes))
    assert ("GET", "/api/health") in routes, "the walk must see the real routes"
    mutations = {(m, p) for m, p in routes if m not in {"GET", "HEAD"}}
    assert mutations == APPROVED_MUTATIONS
    assert not any("__test__" in path for _, path in routes)


# --- Route matrix (M07 D11, REA-99) -------------------------------------------------
#
# Every route of the production app, enumerated at collection time with the walk
# above (routers under prefixes and the SSE endpoint included), so a new route
# cannot escape. ``test_production_app_has_only_the_approved_mutation_routes``
# pins the mutation list itself. Every rejection here comes from the middleware,
# before any handler or database, so the app needs no database.

PLACEHOLDER_ID = "00000000-0000-4000-8000-000000000099"


def _production_routes() -> list[tuple[str, str]]:
    settings = Settings(env="production", database_url=SENTINEL_DATABASE_URL)  # type: ignore[arg-type]
    return sorted(set(_api_routes(create_app(settings).routes)))


def _fill(path: str) -> str:
    parts = []
    for segment in path.split("/"):
        if segment == "{provider}":
            parts.append("openai")
        elif segment.startswith("{") and segment.endswith("}"):
            parts.append(PLACEHOLDER_ID)
        else:
            parts.append(segment)
    return "/".join(parts)


ALL_ROUTES = _production_routes()
MUTATION_ROUTES = [(m, p) for m, p in ALL_ROUTES if m not in {"GET", "HEAD", "OPTIONS"}]
READ_ROUTES = [(m, p) for m, p in ALL_ROUTES if m == "GET"]
# Paths outside /api: the SPA fallback and static assets go through the same middleware.
NON_API_PATHS = [("GET", "/"), ("GET", "/index.html"), ("GET", "/assets/app.js")]


def _ids(routes: Iterable[tuple[str, str]]) -> list[str]:
    return [f"{m} {p}" for m, p in routes]


def test_the_matrix_sees_every_kind_of_route() -> None:
    """The walk reaches prefixed routers, the SSE stream and every M07 route."""
    assert set(MUTATION_ROUTES) == APPROVED_MUTATIONS
    for route in [
        ("GET", "/api/report-jobs/{job_id}/events"),  # SSE (M06)
        ("GET", "/api/sessions"),  # session history (REA-88)
        ("GET", "/api/inspector/sessions/{session_id}/executions"),  # REA-93
        ("GET", "/api/inspector/executions/{execution_id}"),
        ("GET", "/api/inspector/report-jobs/{job_id}"),
        ("GET", "/api/settings/providers/{provider}/models"),  # REA-77
        ("POST", "/api/settings/providers/{provider}/models/discover"),
    ]:
        assert route in ALL_ROUTES, route


# (headers to send, expected status, expected code)
CSRF_CASES = [
    pytest.param(
        {"Origin": FOREIGN_ORIGIN, "X-App-Request": "1"}, 403, "forbidden_origin", id="foreign"
    ),
    pytest.param({"Origin": "null", "X-App-Request": "1"}, 403, "forbidden_origin", id="null"),
    pytest.param({"X-App-Request": "1"}, 403, "csrf_rejected", id="no-origin"),
    pytest.param({"Origin": PRODUCTION_ORIGIN}, 403, "csrf_rejected", id="no-app-request"),
    pytest.param(
        {**_mutation_headers(), "Content-Type": "text/plain"},
        403,
        "csrf_rejected",
        id="non-json-body",
    ),
]


@pytest.mark.parametrize(("method", "path"), MUTATION_ROUTES, ids=_ids(MUTATION_ROUTES))
@pytest.mark.parametrize(("headers", "status", "code"), CSRF_CASES)
async def test_every_mutation_route_rejects_each_csrf_failure(
    client: httpx.AsyncClient,
    method: str,
    path: str,
    headers: dict[str, str],
    status: int,
    code: str,
) -> None:
    body = b'{"a": 1}'
    send = {"Content-Type": "application/json", **headers}
    response = await client.request(method, _fill(path), content=body, headers=send)
    _assert_error(response, status, code)
    _assert_security_headers(response)


@pytest.mark.parametrize(
    ("method", "path"),
    [*ALL_ROUTES, *NON_API_PATHS],
    ids=_ids([*ALL_ROUTES, *NON_API_PATHS]),
)
@pytest.mark.parametrize("host", ["evil.example", "evil.example:8000"])
async def test_every_route_rejects_a_foreign_host(
    client: httpx.AsyncClient, method: str, path: str, host: str
) -> None:
    """Valid Origin and CSRF headers do not help: the Host check runs first."""
    headers = {"Host": host, **_mutation_headers(), "Content-Type": "application/json"}
    response = await client.request(method, _fill(path), content=b"{}", headers=headers)
    _assert_error(response, 400, "invalid_host")
    _assert_security_headers(response)


@pytest.mark.parametrize(
    ("method", "path"), [*READ_ROUTES, *NON_API_PATHS], ids=_ids([*READ_ROUTES, *NON_API_PATHS])
)
@pytest.mark.parametrize("origin", [FOREIGN_ORIGIN, "null"])
async def test_every_read_route_rejects_a_foreign_or_null_origin(
    client: httpx.AsyncClient, method: str, path: str, origin: str
) -> None:
    response = await client.request(method, _fill(path), headers={"Origin": origin})
    _assert_error(response, 403, "forbidden_origin")
    _assert_security_headers(response)
