"""Readiness port: answers whether the app can serve real traffic.

M00-T02 ships only the "not configured" default, so readiness can never be
falsely healthy. M00-T03 adds a PostgreSQL + migration check.
"""

from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True, slots=True)
class ReadinessResult:
    ready: bool
    reason: str | None = None  # for logs only; never sent to clients


class ReadinessCheck(Protocol):
    async def __call__(self) -> ReadinessResult: ...


async def persistence_not_configured() -> ReadinessResult:
    return ReadinessResult(ready=False, reason="persistence not configured")
