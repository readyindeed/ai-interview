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


def test_the_spec_marks_only_d12_as_pending() -> None:
    text = SPEC.read_text(encoding="utf-8")
    assert re.search(r"D12[^\n]*pending human approval", text)
    assert not re.search(r"D11[^\n]*pending human approval", text)
