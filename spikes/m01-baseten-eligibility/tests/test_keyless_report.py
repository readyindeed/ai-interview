"""The keyless report: one Markdown row per candidate from the local map."""

from spike.candidates import CANDIDATES
from spike.keyless_report import render


def test_one_row_per_candidate_in_candidate_order() -> None:
    lines = render().splitlines()
    rows = [line for line in lines if line.startswith("| `")]
    assert [row.split("`")[1] for row in rows] == [c.slug for c in CANDIDATES]


def test_row_shows_window_price_and_flags() -> None:
    row = next(line for line in render().splitlines() if "`zai-org/GLM-5.3-Flash`" in line)
    cells = [cell.strip() for cell in row.strip("|").split("|")]
    # slug, deprecation, max input, max output, $/1M in, $/1M cached, $/1M out,
    # function calling, response schema, reasoning, parallel fc flag
    assert cells[1:] == [
        "-",
        "1048576",
        "131072",
        "0.15",
        "0.03",
        "0.5",
        "true",
        "true",
        "true",
        "absent",
    ]


def test_deprecating_rows_name_the_replacement() -> None:
    row = next(line for line in render().splitlines() if "`zai-org/GLM-5.2-Fast`" in line)
    assert "→ `zai-org/GLM-5.3-Fast`" in row


def test_header_names_the_litellm_version() -> None:
    assert "litellm 1.111.0" in render().splitlines()[0]
