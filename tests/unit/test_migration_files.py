"""Migration file conventions (M00 D8): ``NNNN_short_slug.py``, id = file name.

Alembic generates a random hex id unless ``--rev-id`` is given. This test
catches a revision created without it.
"""

import re
from pathlib import Path

from alembic.script import ScriptDirectory

from app.persistence.readiness import MIGRATIONS_DIR

FILE_NAME = re.compile(r"^(?P<number>\d{4})_[a-z0-9]+(?:_[a-z0-9]+)*\.py$")


def _revision_files(migrations_dir: Path) -> list[Path]:
    return sorted(p for p in (migrations_dir / "versions").glob("*.py") if p.name != "__init__.py")


def test_revision_files_follow_the_naming_convention() -> None:
    files = _revision_files(MIGRATIONS_DIR)
    assert files, "no revision files found"
    for path in files:
        assert FILE_NAME.match(path.name), (
            f"{path.name}: name revisions NNNN_short_slug.py, "
            'e.g. alembic revision -m "add sessions" --rev-id 0002_add_sessions'
        )


def test_revision_id_equals_file_name_and_numbers_are_sequential() -> None:
    script = ScriptDirectory(str(MIGRATIONS_DIR))
    revisions = {rev.revision: rev for rev in script.walk_revisions()}
    file_stems = [path.stem for path in _revision_files(MIGRATIONS_DIR)]

    assert sorted(revisions) == file_stems  # every file is a revision named after itself

    # A single linear history: 0001 has no parent, each NNNN revises NNNN-1.
    for index, stem in enumerate(file_stems, start=1):
        assert stem.startswith(f"{index:04d}_"), f"{stem}: expected number {index:04d}"
        expected_parent = file_stems[index - 2] if index > 1 else None
        assert revisions[stem].down_revision == expected_parent
