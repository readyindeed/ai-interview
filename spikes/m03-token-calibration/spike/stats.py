"""Error ratio, summary statistics and the margin rule (REA-36).

**Ratio (M03 D13).** ``r = estimated_input_tokens / actual input_tokens``.
``r < 1`` means the local estimate counted too few tokens. Unknown actual
usage gives an unknown ratio, never zero.

**Required margin.** The budget is ``(W - R) * (1 - m)`` *estimated* tokens. The
provider counts ``estimated / r`` tokens for the same input, so the request
stays within the window when ``(1 - m) / r ≤ 1``, i.e. ``m ≥ 1 - r``. Over all
measured packs: ``m ≥ 1 - min(r)``, or 0 when the estimate never undercounted.

**Which packs count (decided for REA-36 on 2026-12-04, S7).** Only packs whose
estimate is at least half their input budget. The margin protects the case
where the window binds, so the pack is close to it. A structured call adds a
fixed number of schema tokens the estimate does not see; in a small pack that
fixed amount pulls the ratio far down, in a pack near the window it is
negligible. The fixed amount is reported apart (``residual tokens``), not
folded into the margin.

**Recommendation (a proposal, not a decision).** The required margin plus a
buffer of 5 percentage points for packs unlike the synthetic set, rounded up to
a multiple of 5. With fewer than ``MIN_CASES`` known near-budget ratios (one per
task) there is no recommendation: the evidence is insufficient.
"""

import math
import statistics
from collections.abc import Iterable
from dataclasses import dataclass

BUFFER_PERCENT = 5
MIN_CASES = 3  # one near-budget pack per budgeted task
NEAR_BUDGET_FRACTION = 0.5


def error_ratio(*, estimated: int, actual: int | None) -> float | None:
    if actual is None or actual <= 0:
        return None
    return estimated / actual


@dataclass(frozen=True)
class Summary:
    count: int
    unknown: int
    min: float | None
    median: float | None
    max: float | None


def summarize(ratios: Iterable[float | None]) -> Summary:
    values = list(ratios)
    known = [r for r in values if r is not None]
    if not known:
        return Summary(0, len(values), None, None, None)
    return Summary(
        len(known), len(values) - len(known), min(known), statistics.median(known), max(known)
    )


def near_budget(rows: Iterable[tuple[int, int, float | None]]) -> list[float | None]:
    """The ratios of ``(estimated, input_budget, ratio)`` rows at least half their budget."""
    return [
        ratio for estimated, budget, ratio in rows if estimated >= budget * NEAR_BUDGET_FRACTION
    ]


def required_margin(ratios: Iterable[float | None]) -> float | None:
    known = [r for r in ratios if r is not None]
    if not known:
        return None
    return max(0.0, 1 - min(known))


def recommended_margin_percent(ratios: Iterable[float | None]) -> int | None:
    known = [r for r in ratios if r is not None]
    if len(known) < MIN_CASES:
        return None
    needed = max(0.0, 1 - min(known))
    # Round the percentage before ceil, so 0.12 * 100 = 12.000000000000002 stays 12.
    percent = round(needed * 100, 6) + BUFFER_PERCENT
    return math.ceil(percent / 5) * 5
