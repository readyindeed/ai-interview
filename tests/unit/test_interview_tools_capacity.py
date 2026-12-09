"""``estimate_capacity``: the deterministic capacity calculator (M05 D5, D7; REA-49).

Every expected value below is computed by hand from the D7 formulas (SI units,
86,400 s per day), rounded to 4 significant figures, half up. Task decisions
approved on 2026-12-09 (REA-49): exact decimal arithmetic on the values the
model wrote, half-up rounding, ``value`` always a JSON number written as a
float, ``missing_inputs`` always present, fixed symbolic formulas.

The tool is pure: it gets the parsed T01 argument model, so invalid arguments
never reach it. They are refused by ``screen_tool_call`` first, which is the
path the T07 executor takes.
"""

import itertools
import json
import math
from fractions import Fraction
from typing import Any

import pytest

from app.interview.domain.phases import Phase
from app.interview.tools.authorization import ScreenedCall, screen_tool_call
from app.interview.tools.budget import ToolBudget
from app.interview.tools.capacity import estimate_capacity, round_to_significant_figures
from app.interview.tools.contracts import ToolErrorCode, ToolFailure, ToolName, ToolSuccess
from app.interview.tools.serialization import MAX_TOOL_RESULT_BYTES, serialize_tool_result
from app.interview.tools.specs import TOOL_SPECS, EstimateCapacityArguments

TOOL = ToolName.ESTIMATE_CAPACITY

# A realistic estimate; every expected value is worked out in the comments.
BASE: dict[str, Any] = {
    "daily_active_users": 100_000_000,
    "reads_per_user_per_day": 10.0,
    "writes_per_user_per_day": 1.0,
    "avg_read_response_bytes": 2_000,
    "avg_write_payload_bytes": 500,
    "retention_days": 1_825,
    "replication_factor": 3,
    "peak_to_average_ratio": 2.5,
}

OUTPUTS = (
    "avg_read_qps",
    "avg_write_qps",
    "peak_read_qps",
    "peak_write_qps",
    "storage_bytes_per_day",
    "total_storage_bytes",
    "ingress_bytes_per_sec",
    "egress_bytes_per_sec",
)

# Stable strings: eval cases may compare them.
FORMULAS = {
    "avg_read_qps": "daily_active_users * reads_per_user_per_day / 86400",
    "avg_write_qps": "daily_active_users * writes_per_user_per_day / 86400",
    "peak_read_qps": "avg_read_qps * peak_to_average_ratio",
    "peak_write_qps": "avg_write_qps * peak_to_average_ratio",
    "storage_bytes_per_day": (
        "daily_active_users * writes_per_user_per_day * avg_write_payload_bytes"
        " * replication_factor"
    ),
    "total_storage_bytes": "storage_bytes_per_day * retention_days",
    "ingress_bytes_per_sec": "avg_write_qps * avg_write_payload_bytes",
    "egress_bytes_per_sec": "avg_read_qps * avg_read_response_bytes",
}

UNITS = {
    "avg_read_qps": "req/s",
    "avg_write_qps": "req/s",
    "peak_read_qps": "req/s",
    "peak_write_qps": "req/s",
    "storage_bytes_per_day": "bytes/day",
    "total_storage_bytes": "bytes",
    "ingress_bytes_per_sec": "bytes/s",
    "egress_bytes_per_sec": "bytes/s",
}

# The inputs that may be absent, in argument order. ``replication_factor`` and
# ``peak_to_average_ratio`` have defaults, so they are never missing.
NULLABLE_INPUTS = (
    "reads_per_user_per_day",
    "writes_per_user_per_day",
    "avg_read_response_bytes",
    "avg_write_payload_bytes",
    "retention_days",
)

# Which absent inputs leave each output out (from the D7 formulas).
NEEDS = {
    "avg_read_qps": {"reads_per_user_per_day"},
    "avg_write_qps": {"writes_per_user_per_day"},
    "peak_read_qps": {"reads_per_user_per_day"},
    "peak_write_qps": {"writes_per_user_per_day"},
    "storage_bytes_per_day": {"writes_per_user_per_day", "avg_write_payload_bytes"},
    "total_storage_bytes": {
        "writes_per_user_per_day",
        "avg_write_payload_bytes",
        "retention_days",
    },
    "ingress_bytes_per_sec": {"writes_per_user_per_day", "avg_write_payload_bytes"},
    "egress_bytes_per_sec": {"reads_per_user_per_day", "avg_read_response_bytes"},
}


def _arguments(**overrides: Any) -> EstimateCapacityArguments:
    """Parsed the way the executor parses them: from the provider's JSON text."""
    return EstimateCapacityArguments.model_validate_json(json.dumps({**BASE, **overrides}))


def _result(**overrides: Any) -> dict[str, Any]:
    outcome = estimate_capacity(_arguments(**overrides))
    assert isinstance(outcome, ToolSuccess)
    return outcome.result


def _values(result: dict[str, Any]) -> dict[str, float]:
    return {name: result[name]["value"] for name in OUTPUTS if name in result}


# --- Every formula, by hand ------------------------------------------------------------


def test_the_base_case_matches_the_hand_computed_values() -> None:
    assert _values(_result()) == {
        # 1e8 * 10 / 86400 = 11,574.07 -> 11,570
        "avg_read_qps": 11_570.0,
        # 1e8 * 1 / 86400 = 1,157.407 -> 1,157
        "avg_write_qps": 1_157.0,
        # 11,574.074 * 2.5 = 28,935.19 -> 28,940 (from the exact average, not 11,570)
        "peak_read_qps": 28_940.0,
        # 1,157.407 * 2.5 = 2,893.519 -> 2,894
        "peak_write_qps": 2_894.0,
        # 1e8 * 1 * 500 * 3 = 1.5e11
        "storage_bytes_per_day": 150_000_000_000.0,
        # 1.5e11 * 1,825 = 2.7375e14 -> 2.738e14
        "total_storage_bytes": 273_800_000_000_000.0,
        # 1,157.407 * 500 = 578,703.7 -> 578,700
        "ingress_bytes_per_sec": 578_700.0,
        # 11,574.074 * 2,000 = 23,148,148 -> 23,150,000
        "egress_bytes_per_sec": 23_150_000.0,
    }


def test_every_output_carries_value_unit_and_formula_in_a_fixed_order() -> None:
    result = _result()
    assert list(result) == [*OUTPUTS, "missing_inputs"]
    for name in OUTPUTS:
        assert set(result[name]) == {"value", "unit", "formula"}
        assert type(result[name]["value"]) is float
        assert result[name]["unit"] == UNITS[name]
        assert result[name]["formula"] == FORMULAS[name]
    assert result["missing_inputs"] == []


@pytest.mark.parametrize(
    ("overrides", "output", "expected"),
    [
        # 1 / 86400 = 1.157407e-5 -> 1.157e-5
        (
            {"daily_active_users": 1, "reads_per_user_per_day": 1.0},
            "avg_read_qps",
            1.157e-5,
        ),
        # 86,400 * 0.12345 / 86400 = 0.12345, a tie -> 0.1235 (half up)
        (
            {"daily_active_users": 86_400, "reads_per_user_per_day": 0.12345},
            "avg_read_qps",
            0.1235,
        ),
        # 1 * 1.0005 * 1 * 1 = 1.0005, a tie -> 1.001. Binary floating point
        # holds 1.0005 as 1.000499..., which would round down to 1.0.
        (
            {
                "daily_active_users": 1,
                "writes_per_user_per_day": 1.0005,
                "avg_write_payload_bytes": 1,
                "replication_factor": 1,
            },
            "storage_bytes_per_day",
            1.001,
        ),
        # 1.2345 -> 1.235 (half up; half even would give 1.234)
        (
            {
                "daily_active_users": 1,
                "writes_per_user_per_day": 1.2345,
                "avg_write_payload_bytes": 1,
                "replication_factor": 1,
            },
            "storage_bytes_per_day",
            1.235,
        ),
        # 12,345 bytes, a tie in an integer -> 12,350
        (
            {
                "daily_active_users": 1,
                "writes_per_user_per_day": 1.0,
                "avg_write_payload_bytes": 12_345,
                "replication_factor": 1,
            },
            "storage_bytes_per_day",
            12_350.0,
        ),
        # 9,999.5 rounds up into the next power of ten -> 10,000
        (
            {
                "daily_active_users": 1,
                "writes_per_user_per_day": 9_999.5,
                "avg_write_payload_bytes": 1,
                "replication_factor": 1,
            },
            "storage_bytes_per_day",
            10_000.0,
        ),
        # 1 * 1 * 1 * 1 * 3 days = 3, already exact
        (
            {
                "daily_active_users": 1,
                "writes_per_user_per_day": 1.0,
                "avg_write_payload_bytes": 1,
                "replication_factor": 1,
                "retention_days": 3,
            },
            "total_storage_bytes",
            3.0,
        ),
        # 1e6 * 3 / 86400 = 34.722 -> 34.72; * 1.5 = 52.083 -> 52.08
        (
            {
                "daily_active_users": 1_000_000,
                "writes_per_user_per_day": 3.0,
                "peak_to_average_ratio": 1.5,
            },
            "peak_write_qps",
            52.08,
        ),
        # 34.722 * 250 = 8,680.6 -> 8,681
        (
            {
                "daily_active_users": 1_000_000,
                "writes_per_user_per_day": 3.0,
                "avg_write_payload_bytes": 250,
            },
            "ingress_bytes_per_sec",
            8_681.0,
        ),
        # 1e6 * 20 / 86400 = 231.48; * 1,024 = 237,037.0 -> 237,000
        (
            {
                "daily_active_users": 1_000_000,
                "reads_per_user_per_day": 20.0,
                "avg_read_response_bytes": 1_024,
            },
            "egress_bytes_per_sec",
            237_000.0,
        ),
    ],
)
def test_single_outputs_round_to_four_significant_figures(
    overrides: dict[str, Any], output: str, expected: float
) -> None:
    assert _result(**overrides)[output]["value"] == expected


@pytest.mark.parametrize(
    ("exact", "expected"),
    [
        (Fraction(0), Fraction(0)),
        (Fraction(1000), Fraction(1000)),
        (Fraction(1), Fraction(1)),
        (Fraction(123_456), Fraction(123_500)),
        (Fraction(123_449), Fraction(123_400)),
        (Fraction(99_995, 10), Fraction(10_000)),
        (Fraction(99_994, 10), Fraction(9_999)),
        (Fraction(1, 3), Fraction(3_333, 10_000)),
        (Fraction(2, 3), Fraction(6_667, 10_000)),
        (Fraction(12_345, 10**9), Fraction(1_235, 10**8)),
        (Fraction(10**30), Fraction(10**30)),
        (Fraction(10**30 - 1), Fraction(10**30)),
    ],
)
def test_rounding_to_significant_figures_is_exact_and_half_up(
    exact: Fraction, expected: Fraction
) -> None:
    assert round_to_significant_figures(exact) == expected


def test_rounding_refuses_a_negative_value() -> None:
    """No valid input gives a negative output; a negative value would be a bug."""
    with pytest.raises(ValueError, match="negative"):
        round_to_significant_figures(Fraction(-1))


# --- Boundaries ------------------------------------------------------------------------


def test_the_smallest_arguments() -> None:
    result = _result(
        daily_active_users=1,
        reads_per_user_per_day=0.0,
        writes_per_user_per_day=0.0,
        avg_read_response_bytes=0,
        avg_write_payload_bytes=0,
        retention_days=1,
        replication_factor=1,
        peak_to_average_ratio=1.0,
    )
    assert _values(result) == dict.fromkeys(OUTPUTS, 0.0)
    assert result["missing_inputs"] == []


LARGEST: dict[str, Any] = {
    "daily_active_users": 10_000_000_000,
    "reads_per_user_per_day": 1_000_000.0,
    "writes_per_user_per_day": 1_000_000.0,
    "avg_read_response_bytes": 1_000_000_000,
    "avg_write_payload_bytes": 1_000_000_000,
    "retention_days": 36_500,
    "replication_factor": 10,
    "peak_to_average_ratio": 20.0,
}


def test_the_largest_arguments_match_the_hand_computed_values() -> None:
    assert _values(_result(**LARGEST)) == {
        # 1e10 * 1e6 / 86400 = 1.157407e11 -> 1.157e11
        "avg_read_qps": 1.157e11,
        "avg_write_qps": 1.157e11,
        # 1.157407e11 * 20 = 2.314815e12 -> 2.315e12
        "peak_read_qps": 2.315e12,
        "peak_write_qps": 2.315e12,
        # 1e10 * 1e6 * 1e9 * 10 = 1e26
        "storage_bytes_per_day": 1e26,
        # 1e26 * 36,500 = 3.65e30
        "total_storage_bytes": 3.65e30,
        # 1.157407e11 * 1e9 = 1.157407e20 -> 1.157e20
        "ingress_bytes_per_sec": 1.157e20,
        "egress_bytes_per_sec": 1.157e20,
    }


def test_the_largest_arguments_give_finite_numbers_in_one_small_result() -> None:
    outcome = estimate_capacity(_arguments(**LARGEST))
    assert isinstance(outcome, ToolSuccess)
    assert all(math.isfinite(value) for value in _values(outcome.result).values())
    serialized = serialize_tool_result(outcome)
    assert serialized.byte_count <= MAX_TOOL_RESULT_BYTES
    assert serialized.truncated is False
    assert json.loads(serialized.text)["result"] == outcome.result


@pytest.mark.parametrize(
    ("zeroed", "zero_outputs"),
    [
        (
            "reads_per_user_per_day",
            {"avg_read_qps", "peak_read_qps", "egress_bytes_per_sec"},
        ),
        (
            "writes_per_user_per_day",
            {
                "avg_write_qps",
                "peak_write_qps",
                "storage_bytes_per_day",
                "total_storage_bytes",
                "ingress_bytes_per_sec",
            },
        ),
    ],
)
def test_zero_reads_or_writes_give_zero_not_missing(zeroed: str, zero_outputs: set[str]) -> None:
    result = _result(**{zeroed: 0.0})
    values = _values(result)
    assert set(values) == set(OUTPUTS)
    assert {name for name, value in values.items() if value == 0.0} == zero_outputs
    assert result["missing_inputs"] == []


def test_a_null_peak_ratio_means_two() -> None:
    assert _result(peak_to_average_ratio=None) == _result(peak_to_average_ratio=2.0)
    # 1,157.407 * 2 = 2,314.8 -> 2,315
    assert _result(peak_to_average_ratio=None)["peak_write_qps"]["value"] == 2_315.0


def test_a_null_replication_factor_means_one() -> None:
    assert _result(replication_factor=None) == _result(replication_factor=1)
    # 1e8 * 1 * 500 * 1 = 5e10
    assert _result(replication_factor=None)["storage_bytes_per_day"]["value"] == 5e10


def test_defaulted_inputs_are_not_missing() -> None:
    result = _result(replication_factor=None, peak_to_average_ratio=None)
    assert set(_values(result)) == set(OUTPUTS)
    assert result["missing_inputs"] == []


def test_an_integer_for_a_number_field_gives_the_same_result() -> None:
    """Strict mode accepts an integer where a number is expected (T01)."""
    assert _result(reads_per_user_per_day=10, peak_to_average_ratio=2) == _result(
        reads_per_user_per_day=10.0, peak_to_average_ratio=2.0
    )


# --- Missing inputs --------------------------------------------------------------------

ABSENT_SETS = [
    combination
    for size in range(len(NULLABLE_INPUTS) + 1)
    for combination in itertools.combinations(NULLABLE_INPUTS, size)
]


@pytest.mark.parametrize("absent", ABSENT_SETS, ids=lambda absent: "+".join(absent) or "none")
def test_missing_inputs_lists_exactly_the_absent_inputs(absent: tuple[str, ...]) -> None:
    result = _result(**dict.fromkeys(absent, None))
    assert result["missing_inputs"] == list(absent)
    present = {name for name in OUTPUTS if not NEEDS[name] & set(absent)}
    assert set(_values(result)) == present
    # The outputs that remain do not change because others are missing.
    full = _result()
    for name in present:
        assert result[name] == full[name]


def test_no_computable_output_is_still_a_success_with_only_missing_inputs() -> None:
    outcome = estimate_capacity(_arguments(**dict.fromkeys(NULLABLE_INPUTS, None)))
    assert isinstance(outcome, ToolSuccess)
    assert outcome.ok is True
    assert outcome.result == {"missing_inputs": list(NULLABLE_INPUTS)}


# --- Invalid arguments never reach the tool --------------------------------------------


def _raw(**overrides: Any) -> str:
    return json.dumps({**BASE, **overrides})


def _without(name: str) -> str:
    return json.dumps({key: value for key, value in BASE.items() if key != name})


INVALID = {
    # out of range
    "users_zero": _raw(daily_active_users=0),
    "users_too_many": _raw(daily_active_users=10_000_000_001),
    "users_null": _raw(daily_active_users=None),
    "reads_negative": _raw(reads_per_user_per_day=-0.1),
    "writes_too_many": _raw(writes_per_user_per_day=1_000_000.5),
    "read_bytes_negative": _raw(avg_read_response_bytes=-1),
    "write_bytes_too_many": _raw(avg_write_payload_bytes=1_000_000_001),
    "retention_zero": _raw(retention_days=0),
    "retention_too_long": _raw(retention_days=36_501),
    "replication_zero": _raw(replication_factor=0),
    "replication_too_high": _raw(replication_factor=11),
    "peak_below_one": _raw(peak_to_average_ratio=0.99),
    "peak_too_high": _raw(peak_to_average_ratio=20.01),
    # wrong type
    "users_string": _raw(daily_active_users="100"),
    "users_fraction": _raw(daily_active_users=1.5),
    "users_bool": _raw(daily_active_users=True),
    "reads_string": _raw(reads_per_user_per_day="10"),
    "retention_float": _raw(retention_days=365.0),
    # extra or absent field
    "extra_field": _raw(region="eu"),
    "absent_field": _without("retention_days"),
    # not arguments at all
    "not_json": "{daily_active_users: 1",
    "not_an_object": "[1, 2, 3]",
}


@pytest.mark.parametrize("phase", [Phase.CAPACITY_ESTIMATION, Phase.DEEP_DIVE])
@pytest.mark.parametrize("raw", INVALID.values(), ids=INVALID.keys())
def test_invalid_arguments_give_invalid_arguments_and_no_result(phase: Phase, raw: str) -> None:
    outcome = screen_tool_call(phase, TOOL, raw, ToolBudget())
    assert isinstance(outcome, ToolFailure)
    assert outcome.error.code is ToolErrorCode.INVALID_ARGUMENTS
    envelope = json.loads(serialize_tool_result(outcome).text)
    assert envelope["ok"] is False
    assert "result" not in envelope


@pytest.mark.parametrize("phase", [Phase.CAPACITY_ESTIMATION, Phase.DEEP_DIVE])
def test_screened_arguments_run_the_tool(phase: Phase) -> None:
    screened = screen_tool_call(phase, TOOL, _raw(), ToolBudget())
    assert isinstance(screened, ScreenedCall)
    assert screened.spec is TOOL_SPECS[TOOL]
    assert isinstance(screened.arguments, EstimateCapacityArguments)
    outcome = estimate_capacity(screened.arguments)
    assert isinstance(outcome, ToolSuccess)
    assert outcome.result == _result()


# --- Pure and read-only ----------------------------------------------------------------


def test_the_result_is_deterministic_and_holds_no_candidate_text() -> None:
    arguments = _arguments()
    first, second = estimate_capacity(arguments), estimate_capacity(arguments)
    assert first == second
    assert first.contains_candidate_content is False
    assert serialize_tool_result(first).text == serialize_tool_result(second).text
