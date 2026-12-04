"""Outbound-connection guard, copied from spikes/m01-baseten-eligibility.

Originally from spikes/llm-compat.

Patches ``socket.socket.connect`` / ``connect_ex`` and ``socket.getaddrinfo`` /
``gethostbyname`` / ``gethostbyname_ex``. Only loopback destinations and Unix
sockets pass. Everything else is recorded and refused with ``OutboundBlocked``
before any packet (including a DNS query) leaves the process.

It is a regression check, not a sandbox. It does not see sockets opened in C or
Rust (for example libpq inside psycopg, or LiteLLM's cost-map fetch since
1.111.0), raw UDP ``sendto`` or subprocesses. ``spike/recorder.py`` covers the
proxy-aware part of that gap.
"""

import ipaddress
import socket
from types import TracebackType
from typing import Any, Self


class OutboundBlocked(OSError):
    """A refused non-loopback destination.

    An ``OSError`` on purpose: libraries then take the same fallback path as on
    a machine without network. Swallowing it hides nothing, because every
    attempt is recorded and the test fails at teardown.
    """


def _is_loopback_host(host: Any) -> bool:
    if host is None:  # getaddrinfo(None, port) means the local host
        return True
    if isinstance(host, bytes):
        host = host.decode("ascii", "replace")
    if not isinstance(host, str):
        return False
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host.split("%", 1)[0]).is_loopback
    except ValueError:
        return False


class OutboundGuard:
    def __init__(self) -> None:
        self.attempts: list[str] = []
        self._saved: dict[tuple[Any, str], Any] = {}

    @property
    def installed(self) -> bool:
        return bool(self._saved)

    def _refuse(self, what: str) -> None:
        self.attempts.append(what)
        raise OutboundBlocked(f"blocked outbound {what}")

    def install(self) -> None:
        if self.installed:
            raise RuntimeError("guard already installed")
        guard = self
        real_connect = socket.socket.connect
        real_connect_ex = socket.socket.connect_ex
        real_getaddrinfo = socket.getaddrinfo
        real_gethostbyname = socket.gethostbyname
        real_gethostbyname_ex = socket.gethostbyname_ex

        def check_address(sock: socket.socket, address: Any) -> None:
            if sock.family == getattr(socket, "AF_UNIX", None):
                return
            host, port = (address[0], address[1]) if isinstance(address, tuple) else (address, "")
            if not _is_loopback_host(host):
                guard._refuse(f"connect {host}:{port}")

        def connect(sock: socket.socket, address: Any) -> None:
            check_address(sock, address)
            real_connect(sock, address)

        def connect_ex(sock: socket.socket, address: Any) -> int:
            check_address(sock, address)
            return real_connect_ex(sock, address)

        def getaddrinfo(host: Any, *args: Any, **kwargs: Any) -> Any:
            if not _is_loopback_host(host):
                guard._refuse(f"resolve {host}")
            return real_getaddrinfo(host, *args, **kwargs)

        def gethostbyname(host: str) -> str:
            if not _is_loopback_host(host):
                guard._refuse(f"resolve {host}")
            return real_gethostbyname(host)

        def gethostbyname_ex(host: str) -> Any:
            if not _is_loopback_host(host):
                guard._refuse(f"resolve {host}")
            return real_gethostbyname_ex(host)

        for owner, name, replacement in (
            (socket.socket, "connect", connect),
            (socket.socket, "connect_ex", connect_ex),
            (socket, "getaddrinfo", getaddrinfo),
            (socket, "gethostbyname", gethostbyname),
            (socket, "gethostbyname_ex", gethostbyname_ex),
        ):
            self._saved[(owner, name)] = getattr(owner, name)
            setattr(owner, name, replacement)

    def uninstall(self) -> None:
        for (owner, name), original in self._saved.items():
            setattr(owner, name, original)
        self._saved.clear()

    def __enter__(self) -> Self:
        self.install()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.uninstall()
