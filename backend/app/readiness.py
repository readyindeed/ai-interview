"""Readiness port: answers whether the app can serve real traffic.

The production implementation is ``app.persistence.readiness.DatabaseReadiness``.
Tests can inject any other ``ReadinessCheck`` through ``create_app``.
"""

from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True, slots=True)
class ReadinessResult:
    ready: bool
    reason: str | None = None  # for logs only; never sent to clients


class ReadinessCheck(Protocol):
    async def __call__(self) -> ReadinessResult: ...
