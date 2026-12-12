"""Call pacing inside one report run, for live eval runs only (REA-145).

**Why.** Baseten's tier for this project allows 15 requests a minute. The
experiment's ``pace_seconds`` waits between two runs, not between the calls of
one run. A ``parallel`` report run starts up to 3 criterion calls at once (M06
A18), a ``single_pass`` run makes 2 calls one after the other. Without pacing,
rate-limit retries (429) would hit the parallel arm only: more latency, more
failed runs, and a biased comparison (in the M02 live runs, a third to a half
of the attempts were 429s).

**Mechanism.** The report graph bounds its criterion calls with the semaphore in
``ReportDeps.slots`` (``app.reports.graph``). A live eval run with
``call_pace_seconds`` swaps it for ``PacedSlots``: still at most 3 calls at
once, as in the app, and each call starts at least ``call_pace_seconds`` (4 s
for 15 a minute) after the previous one. The app, the gateway and the graph are
unchanged; the app never imports ``evals``.

**What it does not pace.** Only criterion calls go through the slots. The
synthesis starts after the last criterion call has answered, and a
``single_pass`` run makes its two calls one after the other, so neither can
start a burst. Gateway retries keep their own backoff and ``Retry-After``
(``app.llm.retry``). A run's ``job_ms`` includes the pacing waits, so the
per-call latency of each task is the comparable measure.
"""

import asyncio
import time
from collections.abc import Awaitable, Callable
from typing import Literal


class PacedSlots(asyncio.Semaphore):
    """A semaphore whose acquisitions are at least ``pace_seconds`` apart."""

    def __init__(
        self,
        value: int,
        *,
        pace_seconds: float,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        if pace_seconds < 0:
            raise ValueError("pace_seconds must not be negative")
        super().__init__(value)
        self._pace = pace_seconds
        self._clock = clock
        self._sleep = sleep
        self._last_start: float | None = None
        # One waiter at a time measures its wait from the start before it.
        self._start_lock = asyncio.Lock()

    async def acquire(self) -> Literal[True]:
        await super().acquire()
        try:
            async with self._start_lock:
                if self._last_start is not None:
                    wait = self._last_start + self._pace - self._clock()
                    if wait > 0:
                        await self._sleep(wait)
                self._last_start = self._clock()
        except BaseException:
            # Cancelled while waiting for its turn: the slot goes back.
            self.release()
            raise
        return True
