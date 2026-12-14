"""The install and release documents stay in step with the code (REA-102, M07 D12).

* ``docs/development/RELEASE-V1.md`` lists exactly the CI jobs of the workflow as
  required checks (humans set them as branch protection).
* ``docs/troubleshooting.md`` explains every ``user_action`` the API can return.
* ``docs/models.md`` names the defaults the settings actually use, for the V1
  providers only (Anthropic and Gemini come in M07a, A13).
* Relative links in the user documents point at files that exist.
"""

import re
import typing
from pathlib import Path

import pytest

from app.config import DEFAULT_BASETEN_MODEL, Settings
from app.llm.errors import UserAction
from tests.unit.test_ci_workflow import EXPECTED_JOBS

ROOT = Path(__file__).resolve().parents[2]
RELEASE = ROOT / "docs" / "development" / "RELEASE-V1.md"
INSTALL = ROOT / "docs" / "install.md"
TROUBLESHOOTING = ROOT / "docs" / "troubleshooting.md"
MODELS = ROOT / "docs" / "models.md"
README = ROOT / "README.md"
USER_DOCS = [README, INSTALL, TROUBLESHOOTING, MODELS, RELEASE]


@pytest.mark.parametrize("provider", ["openai", "baseten"])
def test_release_links_each_provider_smoke_record_and_its_experiment(provider: str) -> None:
    from app.llm.capabilities import CAPABILITIES
    from evals.experiment import ComparisonExperiment, load_experiment

    record = ROOT / f"docs/development/experiments/M07-smoke-{provider}.md"
    text = record.read_text(encoding="utf-8")
    assert f"M07-smoke-{provider}.md" in RELEASE.read_text(encoding="utf-8")
    experiment_path = f"evals/experiments/m07_session_smoke_{provider}_live.yaml"
    assert experiment_path in text
    experiment = load_experiment(ROOT / experiment_path)
    assert isinstance(experiment, ComparisonExperiment)
    assert f"Provider: {provider}\n" in text
    assert f"Model: {experiment.model}\n" in text
    statuses = [
        line.removeprefix("Status: ") for line in text.splitlines() if line.startswith("Status: ")
    ]
    assert len(statuses) == 1
    assert statuses[0] in {"not approved", "blocked", "recorded"}
    for capability in CAPABILITIES:
        assert f"| {capability} |" in text


def test_openai_paid_smoke_is_deferred_to_m07a_without_a_capability_claim() -> None:
    text = (ROOT / "docs/development/experiments/M07-smoke-openai.md").read_text(encoding="utf-8")
    assert "M07a" in text and "REA-151" in text
    assert "Status: not approved" in text
    assert "OpenAI paid smoke moved to M07a" in RELEASE.read_text(encoding="utf-8")


def _section(path: Path, heading: str) -> str:
    text = path.read_text(encoding="utf-8")
    match = re.search(rf"^## {re.escape(heading)}\n(.*?)(?=^## |\Z)", text, re.M | re.S)
    assert match, f"{path.name} has no '## {heading}' section"
    return match.group(1)


def test_release_record_lists_exactly_the_ci_jobs_as_required_checks() -> None:
    section = _section(RELEASE, "Required CI checks")
    listed = set(re.findall(r"^\| `([\w-]+)` \|", section, re.M))
    assert listed == EXPECTED_JOBS


def test_release_record_has_the_fresh_install_procedure_and_a_result() -> None:
    procedure = _section(RELEASE, "Fresh install check")
    for needed in ("docs/install.md", "APP_LLM_ADAPTER=fake", "git clone"):
        assert needed in procedure
    results = _section(RELEASE, "Fresh install results")
    # One table row per run: date, OS, Docker, Compose, commit, result.
    rows = [line for line in results.splitlines() if re.match(r"^\| \d{4}-\d{2}-\d{2} \|", line)]
    assert rows, "no fresh install run recorded"


def test_troubleshooting_explains_every_user_action() -> None:
    text = TROUBLESHOOTING.read_text(encoding="utf-8")
    actions = typing.get_args(UserAction.__value__)
    assert actions
    for action in actions:
        assert f"`{action}`" in text, f"user_action {action} is not explained"


def test_troubleshooting_covers_the_issue_topics() -> None:
    text = TROUBLESHOOTING.read_text(encoding="utf-8")
    for needed in (
        "8000",
        "migrate",
        "/api/ready",
        "503",
        "provider_rate_limited",
        "unverified",
        "docker compose logs app",
        "printable ASCII",
    ):
        assert needed in text, needed


def test_models_doc_names_the_coded_defaults_for_the_v1_providers_only() -> None:
    text = MODELS.read_text(encoding="utf-8")
    default_openai = Settings.model_fields["openai_model"].default
    assert f"`{default_openai}`" in text
    assert f"`{DEFAULT_BASETEN_MODEL}`" in text
    for status in ("verified", "unverified", "known_incompatible", "unknown"):
        assert f"`{status}`" in text
    # A13: Anthropic and Gemini defaults are M07a's, not V1's.
    for later in ("claude-", "gemini-"):
        assert later not in text


def test_install_doc_covers_the_install_lifecycle() -> None:
    text = INSTALL.read_text(encoding="utf-8")
    for needed in (
        "git clone",
        "cp .env.example .env",
        "docker compose up --build -d",
        "http://127.0.0.1:8000",
        "git pull",
        "migrate",
        "pgdata",
        "docker compose down -v",
        "SECURITY.md",
    ):
        assert needed in text, needed


_LINK = re.compile(r"\]\((?!https?://|mailto:|#)([^)#\s]+)(?:#[^)]*)?\)")


@pytest.mark.parametrize("doc", USER_DOCS, ids=lambda path: path.name)
def test_relative_links_resolve(doc: Path) -> None:
    for target in _LINK.findall(doc.read_text(encoding="utf-8")):
        assert (doc.parent / target).exists(), f"{doc.name} links to missing {target}"


def _subsection(path: Path, heading: str) -> str:
    text = path.read_text(encoding="utf-8")
    match = re.search(rf"^### {re.escape(heading)}\n(.*?)(?=^##+ |\Z)", text, re.M | re.S)
    assert match, f"{path.name} has no '### {heading}' section"
    return match.group(1)


def test_restore_never_touches_the_existing_data_volume() -> None:
    """Regression (REA-102 review): the restore must not erase the current volume
    before the backup is proven. It checks the archive, restores into a new,
    explicitly named Compose project, verifies it there, and only then switches."""
    restore = _subsection(INSTALL, "Restore")
    # Nothing in the restore deletes data.
    for forbidden in ("rm -rf", "down -v", "volume rm", "docker volume prune"):
        assert forbidden not in restore, forbidden
    for shell in ("```bash", "```powershell"):
        block = restore[restore.index(shell) :]
        block = block[: block.index("```", len(shell))]
        # The archive is read before anything is created.
        check = block.index("tar -tzf")
        # A separate project, so its volume is new and the original one is never mounted.
        project = block.index("-p ai-interview-restore up --no-start db")
        # The target volume comes from Docker, not from a typed name, and must be empty.
        resolved = block.index("docker inspect")
        extract = block.index("tar -C /var/lib/postgresql -xzf")
        assert check < project < resolved < extract
        assert '[ -z "$(ls -A /var/lib/postgresql)" ]' in block
        assert "ai-interview_pgdata" not in block
        # Verified on another port before the switch.
        assert "8081" in block
    assert restore.index("/api/ready") < restore.index("COMPOSE_PROJECT_NAME=ai-interview-restore")


def test_backup_is_outside_the_checkout_from_the_running_volume() -> None:
    """Regression (REA-102 review): a backup holds every private session, so it is
    written outside the Git checkout and Docker build context. The volume comes from
    the running db container (a mistyped `-v name:` would create an empty volume and
    "succeed"), and must hold PostgreSQL 18 before anything is written."""
    backup = _subsection(INSTALL, "Back up")
    for shell in ("```bash", "```powershell"):
        block = backup[backup.index(shell) :]
        block = block[: block.index("```", len(shell))]
        assert "$(pwd)" not in block
        assert "${PWD}" not in block
        assert "ai-interview-backups" in block
        assert "ai-interview_pgdata" not in block
        resolved = block.index("docker inspect")
        stop = block.index("docker compose down")
        archive = block.index("tar -C /var/lib/postgresql -czf")
        assert resolved < stop < archive
        assert block.index('PG_VERSION)" = 18') < archive
        assert "umask 077" in block
