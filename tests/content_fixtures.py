"""Helpers for tests that need a scenario folder they can break.

The real ``content/`` tree is never edited: tests copy it into ``tmp_path``.
"""

import shutil
from pathlib import Path

from app.content.loader import CONTENT_DIR

SCENARIO_ID = "url-shortener"


def copy_content(tmp_path: Path) -> Path:
    """A copy of the repository's ``content/`` tree; returns its root."""
    root = tmp_path / "content"
    shutil.copytree(CONTENT_DIR / "scenarios", root / "scenarios")
    return root


def scenario_folder(content_root: Path, scenario_id: str = SCENARIO_ID) -> Path:
    return content_root / "scenarios" / scenario_id
