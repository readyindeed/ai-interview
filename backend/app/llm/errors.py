"""Errors raised across the AI boundary.

``kind`` tells the caller what to do next:

* ``transient``: may succeed if tried again later (the M01 gateway owns retries).
* ``permanent``: needs user action, such as a different provider or key.
* ``invalid_request``: the request itself is wrong; trying again cannot help.

Messages never contain request content (prompts, candidate text, model output),
because errors end up in logs.
"""

from typing import Any, Literal, get_args

type ErrorKind = Literal["transient", "permanent", "invalid_request"]

_KINDS: frozenset[str] = frozenset(get_args(ErrorKind.__value__))


class LlmError(Exception):
    def __init__(self, message: str, *, kind: ErrorKind) -> None:
        if kind not in _KINDS:
            raise ValueError(f"unknown LlmError kind: {kind!r}")
        super().__init__(message)
        self.kind: ErrorKind = kind

    def __reduce__(self) -> tuple[Any, ...]:
        # Exception's default rebuilds with ``cls(*args)``, which our keyword-only
        # constructors reject. Rebuild from the stored message and attributes instead,
        # so deepcopy and pickle (state copies, checkpoints) keep working.
        return (_rebuild, (type(self), self.args, self.__dict__))


def _rebuild[E: LlmError](cls: type[E], args: tuple[Any, ...], state: dict[str, Any]) -> E:
    error = cls.__new__(cls)
    Exception.__init__(error, *args)
    error.__dict__.update(state)
    return error


class ProviderMismatchError(LlmError):
    """A provider other than the session's was asked for. Never rerouted."""

    def __init__(self, *, expected: str, actual: str) -> None:
        super().__init__(
            f"provider mismatch: the session uses {expected!r}, got {actual!r}",
            kind="permanent",
        )


class AdapterError(LlmError):
    """A failure inside an adapter, already mapped to a ``kind``."""
