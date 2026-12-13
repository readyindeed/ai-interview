"""Helpers for tests that need a scenario folder they can break.

The real ``content/`` tree is never edited: tests copy it into ``tmp_path``.
"""

import shutil
from pathlib import Path
from typing import Any

from app.content.loader import CONTENT_DIR

SCENARIO_ID = "url-shortener"

# A rubric as stored in a version 2 or 3 snapshot (M01 shape, before REA-21).
RUBRIC_V1: dict[str, Any] = {
    "criteria": [
        {"id": "requirements", "title": "Requirements", "description": "Asks.", "weight": 1.0},
        {"id": "capacity", "title": "Capacity", "description": "Estimates.", "weight": 1.0},
    ]
}


def copy_content(tmp_path: Path) -> Path:
    """A copy of the repository's ``content/`` tree; returns its root."""
    root = tmp_path / "content"
    shutil.copytree(CONTENT_DIR / "scenarios", root / "scenarios")
    shutil.copytree(CONTENT_DIR / "lessons", root / "lessons")
    return root


def scenario_folder(content_root: Path, scenario_id: str = SCENARIO_ID) -> Path:
    return content_root / "scenarios" / scenario_id
