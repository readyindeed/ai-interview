"""The per-turn-attempt tool budget (M05 D1; ARCHITECTURE §7).

* An **iteration** is one decision-model response that carries at least one tool call.
* A **tool call** is every requested invocation, rejected, malformed and duplicate
  ones included.

The limits are constants, not settings: no dynamic budget and no per-scenario
override. A ``ToolBudget`` lives for one turn attempt; a user retry of a failed
turn starts with a new one.

Derived, not a separate limit: a turn attempt makes at most 4 decision calls (3
tool iterations and 1 finalization, D13) and 1 response call. Gateway retries
and summary calls do not count here; they are recorded in ``llm_calls``.
"""

from typing import Final

MAX_TOOL_ITERATIONS: Final = 3
MAX_TOOL_CALLS: Final = 5


class ToolBudget:
    """Counters and duplicate keys of one turn attempt. Never goes past a limit."""

    def __init__(self) -> None:
        self._iterations_used = 0
        self._calls_used = 0
        self._seen_keys: set[str] = set()

    @property
    def iterations_used(self) -> int:
        return self._iterations_used

    @property
    def calls_used(self) -> int:
        return self._calls_used

    @property
    def tools_available(self) -> bool:
        """Whether the next decision step may offer tools; otherwise it is the finalization."""
        return self._iterations_used < MAX_TOOL_ITERATIONS and self._calls_used < MAX_TOOL_CALLS

    def start_iteration(self) -> bool:
        """Count a response with tool calls; ``False`` (and no count) past the limit."""
        if self._iterations_used >= MAX_TOOL_ITERATIONS:
            return False
        self._iterations_used += 1
        return True

    def take_call(self) -> bool:
        """Count one requested call; ``False`` (and no count) when the budget is spent."""
        if self._calls_used >= MAX_TOOL_CALLS:
            return False
        self._calls_used += 1
        return True

    def is_repeat(self, key: str) -> bool:
        """Whether ``key`` (``specs.duplicate_key``) was seen before; remembers it."""
        if key in self._seen_keys:
            return True
        self._seen_keys.add(key)
        return False
