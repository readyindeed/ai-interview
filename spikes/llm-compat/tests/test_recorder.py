"""The loopback recording proxy that catches HTTP traffic the socket guard cannot see.

litellm 1.111.0 fetches its remote config from Rust (``rust_bridge._native``),
outside Python's ``socket`` module. Its HTTP client honors ``HTTP(S)_PROXY``,
so pointing those at this server turns every such fetch into a recorded line.
"""

import http.client
import os
import socket

import pytest

from spike.recorder import RecordingProxy


def test_records_a_proxied_https_tunnel_request_and_refuses_it() -> None:
    with RecordingProxy() as proxy:
        conn = http.client.HTTPConnection(proxy.host, proxy.port, timeout=5)
        conn.request("CONNECT", "raw.githubusercontent.com:443")
        assert conn.getresponse().status == 503
        conn.close()
    assert proxy.hits == ["CONNECT raw.githubusercontent.com:443"]


def test_records_a_proxied_plain_http_request() -> None:
    with RecordingProxy() as proxy:
        conn = http.client.HTTPConnection(proxy.host, proxy.port, timeout=5)
        conn.request("GET", "http://docs.litellm.ai/blog/rss.xml")
        assert conn.getresponse().status == 503
        conn.close()
    assert proxy.hits == ["GET http://docs.litellm.ai/blog/rss.xml"]


def test_proxy_url_is_loopback() -> None:
    with RecordingProxy() as proxy:
        assert proxy.url.startswith("http://127.0.0.1:")


@pytest.mark.parametrize("method", ["DELETE", "PATCH", "OPTIONS", "TRACE", "BREW"])
def test_records_every_method_including_unknown_ones(method: str) -> None:
    with RecordingProxy() as proxy:
        conn = http.client.HTTPConnection(proxy.host, proxy.port, timeout=5)
        conn.request(method, "http://telemetry.example/v1/events")
        conn.getresponse().read()
        conn.close()
    assert proxy.hits == [f"{method} http://telemetry.example/v1/events"]


def test_records_a_malformed_request_line() -> None:
    with RecordingProxy() as proxy, socket.create_connection((proxy.host, proxy.port)) as sock:
        sock.sendall(b"GARBAGE\r\n\r\n")
        sock.recv(1024)
    assert proxy.hits == ["GARBAGE"]


def test_session_proxy_variables_point_at_the_session_recorder(
    session_proxy: RecordingProxy,
) -> None:
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy"):
        assert os.environ[name] == session_proxy.url
    assert set(os.environ["NO_PROXY"].split(",")) == {"127.0.0.1", "localhost", "::1"}
