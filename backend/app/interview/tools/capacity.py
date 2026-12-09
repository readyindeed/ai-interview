"""``estimate_capacity``: check a candidate's numbers (M05 D5, D7, D12; REA-49).

A pure function from the parsed ``EstimateCapacityArguments`` (T01) to a
``ToolSuccess``. No I/O and no session, database or network access. Invalid
arguments never reach it: ``screen_tool_call`` refuses them first with
``invalid_arguments``.

Formulas (SI units, 86,400 s per day):

| Output | Formula | Unit |
|---|---|---|
| ``avg_read_qps`` | DAU * reads per user per day / 86400 | ``req/s`` |
| ``avg_write_qps`` | DAU * writes per user per day / 86400 | ``req/s`` |
| ``peak_read_qps``, ``peak_write_qps`` | average * peak-to-average ratio | ``req/s`` |
| ``storage_bytes_per_day`` | DAU * writes * write payload * replication | ``bytes/day`` |
| ``total_storage_bytes`` | storage per day * retention days | ``bytes`` |
| ``ingress_bytes_per_sec`` | average write QPS * write payload | ``bytes/s`` |
| ``egress_bytes_per_sec`` | average read QPS * read response | ``bytes/s`` |

``replication_factor`` null means 1 and ``peak_to_average_ratio`` null means 2.0.
Every other input except ``daily_active_users`` may be null (REA-32): an output
that needs a null input is left out, and the null inputs are listed in
``missing_inputs``, which is always present (``[]`` when nothing is missing).

Arithmetic, approved on 2026-12-09 (REA-49):

* Exact. Each input becomes a ``Fraction`` of the decimal the model wrote
  (``Fraction(str(0.1)) == 1/10``), so binary floating point never shifts a
  tie. Derived outputs use the exact values, never the rounded ones.
* Rounded once at the end, to 4 significant figures, half up, as by hand.
* ``value`` is always a float in the JSON (``11570.0``, ``1e+26``). The largest
  valid inputs give about 3.65e30, far inside the float range.

The ``formula`` strings are fixed per output; eval cases may compare them. The
D12 timeout (200 ms) is applied by the T07 executor; this code never awaits, so
an asyncio timeout could not interrupt it, but the D7 bounds keep it to a few
dozen exact operations.
"""

import math
from collections.abc import Mapping
from dataclasses import dataclass
from fractions import Fraction
from types import MappingProxyType
from typing import Final

from pydantic import JsonValue

from app.interview.tools.contracts import ToolSuccess
from app.interview.tools.specs import EstimateCapacityArguments

SECONDS_PER_DAY: Final = 86_400
SIGNIFICANT_FIGURES: Final = 4
DEFAULT_REPLICATION_FACTOR: Final = 1
DEFAULT_PEAK_TO_AVERAGE_RATIO: Final = Fraction(2)

# The inputs that may be missing, in argument order. ``replication_factor`` and
# ``peak_to_average_ratio`` have defaults, so they are never missing.
NULLABLE_INPUTS: Final = (
    "reads_per_user_per_day",
    "writes_per_user_per_day",
    "avg_read_response_bytes",
    "avg_write_payload_bytes",
    "retention_days",
)


@dataclass(frozen=True)
class _Output:
    unit: str
    formula: str


# In result order.
OUTPUTS: Final[Mapping[str, _Output]] = MappingProxyType(
    {
        "avg_read_qps": _Output("req/s", "daily_active_users * reads_per_user_per_day / 86400"),
        "avg_write_qps": _Output("req/s", "daily_active_users * writes_per_user_per_day / 86400"),
        "peak_read_qps": _Output("req/s", "avg_read_qps * peak_to_average_ratio"),
        "peak_write_qps": _Output("req/s", "avg_write_qps * peak_to_average_ratio"),
        "storage_bytes_per_day": _Output(
            "bytes/day",
            "daily_active_users * writes_per_user_per_day * avg_write_payload_bytes"
            " * replication_factor",
        ),
        "total_storage_bytes": _Output("bytes", "storage_bytes_per_day * retention_days"),
        "ingress_bytes_per_sec": _Output("bytes/s", "avg_write_qps * avg_write_payload_bytes"),
        "egress_bytes_per_sec": _Output("bytes/s", "avg_read_qps * avg_read_response_bytes"),
    }
)


def estimate_capacity(arguments: EstimateCapacityArguments) -> ToolSuccess:
    """The outputs whose inputs are all present, and the inputs that are missing.

    Never fails: with every optional input null, the result holds only
    ``missing_inputs``.
    """
    users = Fraction(arguments.daily_active_users)
    reads = _exact(arguments.reads_per_user_per_day)
    writes = _exact(arguments.writes_per_user_per_day)
    read_bytes = _exact(arguments.avg_read_response_bytes)
    write_bytes = _exact(arguments.avg_write_payload_bytes)
    retention_days = _exact(arguments.retention_days)
    replication = _exact(arguments.replication_factor)
    if replication is None:
        replication = Fraction(DEFAULT_REPLICATION_FACTOR)
    peak_ratio = _exact(arguments.peak_to_average_ratio)
    if peak_ratio is None:
        peak_ratio = DEFAULT_PEAK_TO_AVERAGE_RATIO

    exact: dict[str, Fraction] = {}
    if reads is not None:
        avg_read_qps = users * reads / SECONDS_PER_DAY
        exact["avg_read_qps"] = avg_read_qps
        exact["peak_read_qps"] = avg_read_qps * peak_ratio
        if read_bytes is not None:
            exact["egress_bytes_per_sec"] = avg_read_qps * read_bytes
    if writes is not None:
        avg_write_qps = users * writes / SECONDS_PER_DAY
        exact["avg_write_qps"] = avg_write_qps
        exact["peak_write_qps"] = avg_write_qps * peak_ratio
        if write_bytes is not None:
            storage_bytes_per_day = users * writes * write_bytes * replication
            exact["storage_bytes_per_day"] = storage_bytes_per_day
            exact["ingress_bytes_per_sec"] = avg_write_qps * write_bytes
            if retention_days is not None:
                exact["total_storage_bytes"] = storage_bytes_per_day * retention_days

    result: dict[str, JsonValue] = {}
    for name, output in OUTPUTS.items():
        if name in exact:
            result[name] = {
                "value": float(round_to_significant_figures(exact[name])),
                "unit": output.unit,
                "formula": output.formula,
            }
    result["missing_inputs"] = [
        name for name in NULLABLE_INPUTS if getattr(arguments, name) is None
    ]
    return ToolSuccess(result=result)


def round_to_significant_figures(value: Fraction, figures: int = SIGNIFICANT_FIGURES) -> Fraction:
    """``value`` (zero or positive) rounded to ``figures`` significant figures, half up.

    Exact: 99,995/10 gives 10,000 and 12,345 gives 12,350.
    """
    if value < 0:
        raise ValueError("value must not be negative")
    if value == 0:
        return value
    exponent = _decimal_exponent(value)
    scale = Fraction(10) ** (figures - 1 - exponent)
    return Fraction(math.floor(value * scale + Fraction(1, 2))) / scale


def _decimal_exponent(value: Fraction) -> int:
    """``e`` with ``10**e <= value < 10**(e + 1)``, for a positive ``value``.

    With ``a`` digits in the numerator and ``b`` in the denominator, the value
    lies strictly between ``10**(a - b - 1)`` and ``10**(a - b + 1)``, so ``e``
    is ``a - b`` or one less.
    """
    exponent = len(str(value.numerator)) - len(str(value.denominator))
    if value < Fraction(10) ** exponent:
        exponent -= 1
    return exponent


def _exact(value: float | None) -> Fraction | None:
    """The decimal the model wrote, exactly; ``str`` is the shortest round-trip form."""
    if value is None:
        return None
    return Fraction(str(value))
