"""The single retry policy of the gateway (M01 D10).

Only the gateway retries, and only before the first text delta. Adapters and
LiteLLM never retry (``num_retries=0``, ``max_retries=0``), so retries do not
stack.

Mechanism: exponential backoff with **full jitter**. Retry ``n`` waits a random
time between 0 and ``min(cap, base * factor ** (n - 1))``: up to 1 s, then up to
2 s. Spreading the wait at random keeps many clients from hitting a recovering
provider at the same moment. A provider's ``Retry-After`` replaces the random
wait, capped at 20 s. No retry starts if it would end more than 30 s after the
first attempt started.
"""

from collections.abc import Callable
from dataclasses import dataclass

from app.llm.errors import LlmError


@dataclass(frozen=True)
class RetryPolicy:
    max_retries: int = 2
    base_seconds: float = 1.0
    factor: float = 2.0
    cap_seconds: float = 8.0
    retry_after_cap_seconds: float = 20.0
    total_seconds: float = 30.0

    def next_delay(
        self, retry_number: int, error: LlmError, *, elapsed: float, rand: Callable[[], float]
    ) -> float | None:
        """Seconds to wait before retry ``retry_number`` (1-based), or None to give up.

        ``elapsed`` is the time since the first attempt started; ``rand``
        returns a number in [0, 1].
        """
        if not error.transient or retry_number > self.max_retries:
            return None
        if error.retry_after is not None:
            delay = min(error.retry_after, self.retry_after_cap_seconds)
        else:
            ceiling = min(self.cap_seconds, self.base_seconds * self.factor ** (retry_number - 1))
            delay = rand() * ceiling
        if elapsed + delay > self.total_seconds:
            return None
        return delay
