"""The canvas module specification exists and cites every M04 decision (REA-22)."""

import re
from pathlib import Path

SPEC = Path(__file__).resolve().parents[2] / "docs" / "development" / "modules" / "canvas.md"


def test_the_spec_cites_d1_to_d16_by_number() -> None:
    text = SPEC.read_text(encoding="utf-8")
    cited = {int(n) for n in re.findall(r"\bD(\d{1,2})\b", text)}
    assert set(range(1, 17)) <= cited


def test_the_spec_links_the_decisions_document() -> None:
    text = SPEC.read_text(encoding="utf-8")
    assert "https://linear.app/ready-indeed/document/m04-technical-decisions-ede73472c828" in text


def test_the_spec_marks_d11_and_d12_as_approved() -> None:
    """D11 was approved on 2026-11-27 and D12 on 2026-12-06 (decisions document)."""
    text = SPEC.read_text(encoding="utf-8")
    assert re.search(r"D11[^\n]*approved by the user on 2026-11-27", text)
    assert re.search(r"D12 \(context policy[^.]*\) was approved by the\s+user on 2026-12-06", text)
    assert "**Context policy (D12, approved on 2026-12-06).**" in text
    assert "pending human approval" not in text
