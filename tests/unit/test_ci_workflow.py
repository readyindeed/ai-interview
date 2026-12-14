"""Policy checks for the CI workflow (M00 Technical Decisions D12, REA-14).

The workflow is reviewed by humans, but these rules are easy to break with a
small edit, so they are also checked on every run:

* no ``secrets.*`` reference anywhere (CI is keyless);
* ``permissions: contents: read`` at the top level;
* every action pinned to a full commit SHA with a version comment;
* a 15-minute timeout on every job;
* no ``actions/setup-python`` (uv provides Python).

PyYAML (also a runtime dependency, for scenario content) reads YAML 1.1, where the bare key
``on`` means ``True``; ``_triggers`` accounts for that.
"""

import re
from pathlib import Path
from typing import Any

import pytest
import yaml

WORKFLOW = Path(__file__).resolve().parents[2] / ".github" / "workflows" / "ci.yml"
EXPECTED_JOBS = {
    "backend",
    "migrations",
    "frontend",
    "compose-smoke",
    "e2e",
    "evals-keyless",
    "audit",
}
# "uses: owner/repo@<40 hex>  # vX.Y.Z"
PINNED_USES = re.compile(r"^\s*-?\s*uses:\s*[\w.-]+/[\w./-]+@[0-9a-f]{40}\s+#\s*v\d+\.\d+\.\d+\s*$")


@pytest.fixture(scope="module")
def text() -> str:
    return WORKFLOW.read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def workflow(text: str) -> dict[Any, Any]:
    data = yaml.safe_load(text)
    assert isinstance(data, dict)
    return data


def _triggers(workflow: dict[Any, Any]) -> dict[str, Any]:
    triggers = workflow.get("on", workflow.get(True))
    assert isinstance(triggers, dict), "the workflow needs an 'on:' mapping"
    return triggers


def _jobs(workflow: dict[Any, Any]) -> dict[str, dict[str, Any]]:
    jobs = workflow["jobs"]
    assert isinstance(jobs, dict)
    return jobs


def test_triggers_are_pull_requests_and_pushes_to_main(workflow: dict[Any, Any]) -> None:
    triggers = _triggers(workflow)
    assert set(triggers) == {"pull_request", "push"}
    assert triggers["push"] == {"branches": ["main"]}


def test_top_level_permissions_are_read_only(workflow: dict[Any, Any]) -> None:
    assert workflow["permissions"] == {"contents": "read"}
    for name, job in _jobs(workflow).items():
        assert "permissions" not in job, f"job {name} widens permissions"


def test_concurrency_is_per_ref_and_cancels_in_progress(workflow: dict[Any, Any]) -> None:
    concurrency = workflow["concurrency"]
    assert "github.ref" in concurrency["group"]
    assert concurrency["cancel-in-progress"] is True


def test_no_secrets_are_referenced(text: str) -> None:
    assert "secrets" not in text.lower()


def test_expected_jobs_each_have_a_15_minute_timeout(workflow: dict[Any, Any]) -> None:
    jobs = _jobs(workflow)
    assert set(jobs) == EXPECTED_JOBS
    for name, job in jobs.items():
        assert job.get("timeout-minutes") == 15, f"job {name} needs timeout-minutes: 15"


def test_e2e_needs_backend_and_frontend(workflow: dict[Any, Any]) -> None:
    assert set(_jobs(workflow)["e2e"]["needs"]) == {"backend", "frontend"}


def test_every_action_is_pinned_to_a_commit_sha_with_a_version_comment(text: str) -> None:
    uses_lines = [line for line in text.splitlines() if re.match(r"^\s*-?\s*uses:", line)]
    assert uses_lines, "expected at least one action"
    for line in uses_lines:
        assert PINNED_USES.match(line), f"not pinned to a SHA with a version comment: {line!r}"


def test_python_comes_from_uv_not_setup_python(workflow: dict[Any, Any], text: str) -> None:
    assert "actions/setup-python" not in text
    for job in _jobs(workflow).values():
        for step in job.get("steps", []):
            if str(step.get("uses", "")).startswith("astral-sh/setup-uv@"):
                assert step["with"]["python-version"] == "3.14"
                assert re.fullmatch(r"0\.13\.\d+", step["with"]["version"])


def test_uv_version_matches_the_dockerfile(workflow: dict[Any, Any]) -> None:
    dockerfile = (WORKFLOW.parents[2] / "Dockerfile").read_text(encoding="utf-8")
    match = re.search(r"ghcr\.io/astral-sh/uv:(\d+\.\d+\.\d+)", dockerfile)
    assert match
    versions = {
        step["with"]["version"]
        for job in _jobs(workflow).values()
        for step in job.get("steps", [])
        if str(step.get("uses", "")).startswith("astral-sh/setup-uv@")
    }
    assert versions == {match.group(1)}


def test_node_version_comes_from_nvmrc(workflow: dict[Any, Any]) -> None:
    for name in ("frontend", "e2e"):
        node_steps = [
            step
            for step in _jobs(workflow)[name]["steps"]
            if str(step.get("uses", "")).startswith("actions/setup-node@")
        ]
        assert node_steps, f"job {name} needs setup-node"
        assert node_steps[0]["with"]["node-version-file"] == ".nvmrc"


def test_postgres_services_use_the_approved_image(workflow: dict[Any, Any]) -> None:
    for name in ("backend", "migrations", "evals-keyless"):
        service = _jobs(workflow)[name]["services"]["postgres"]
        assert service["image"] == "postgres:18-trixie"
        assert "pg_isready" in service["options"]


def test_backend_job_checks_the_spike_lockfiles(workflow: dict[Any, Any]) -> None:
    """REA-34: spikes depend on the app, so their locks go stale silently."""
    runs = [step.get("run", "") for step in _jobs(workflow)["backend"]["steps"]]
    assert "bash scripts/check-spike-locks.sh" in runs


def test_evals_keyless_validates_then_runs_one_fake_experiment(workflow: dict[Any, Any]) -> None:
    """REA-97, M07 A9: ``validate`` plus one fake-provider run on a migrated database."""
    job = _jobs(workflow)["evals-keyless"]
    runs = [step.get("run", "") for step in job["steps"]]
    assert "uv sync --locked" in runs
    assert "uv run python -m evals validate" in runs
    migrate = runs.index("uv run alembic upgrade head")
    fake_run = runs.index("uv run python -m evals run evals/experiments/m01_baseline.yaml")
    assert migrate < fake_run
    assert "APP_DATABASE_URL" in job["env"]
    # A fake run never needs a key, and no step may allow a paid one.
    assert not any("--allow-paid" in run for run in runs)
    assert not any("_API_KEY" in name for name in job.get("env", {}))


# --- Release CI (REA-102, M07 D12 and A9) ------------------------------------


def _scripts_run_by(workflow: dict[Any, Any]) -> list[Path]:
    """The repository scripts the workflow's steps run, and the helpers they source."""
    root = WORKFLOW.parents[2]
    found: set[Path] = set()
    for job in _jobs(workflow).values():
        for step in job.get("steps", []):
            found.update(
                root / m for m in re.findall(r"scripts/[\w./-]+\.(?:sh|py)", step.get("run", ""))
            )
    for script in list(found):
        text = script.read_text(encoding="utf-8")
        found.update(root / "scripts" / m for m in re.findall(r"scripts/(lib/[\w.-]+\.sh)", text))
    return sorted(found)


def test_the_scripts_run_by_the_workflow_exist(workflow: dict[Any, Any]) -> None:
    scripts = _scripts_run_by(workflow)
    names = {path.name for path in scripts}
    assert {"compose-smoke.sh", "e2e-smoke.sh", "audit.sh", "smoke-stack.sh"} <= names
    for path in scripts:
        assert path.is_file(), path


@pytest.mark.parametrize(
    "forbidden",
    [
        "docker push",
        "docker login",
        "docker/build-push-action",
        "docker/login-action",
        "ghcr.io/readyindeed",
        "secrets.",
        "packages: write",
        "deployments: write",
        "id-token: write",
        "gh release",
        "npm publish",
        "uv publish",
        "twine upload",
    ],
)
def test_no_step_publishes_deploys_or_uses_a_secret(
    workflow: dict[Any, Any], text: str, forbidden: str
) -> None:
    """M07 D12: no CD, image publishing or deployment, no secrets. The scripts the
    steps run are read too, so the rule cannot move one level down."""
    assert forbidden not in text.lower()
    # In the scripts, "secrets." is Python's module (a generated password); a
    # GitHub secret is only reachable through a `${{ secrets.* }}` expression.
    script_forbidden = "${{ secrets." if forbidden == "secrets." else forbidden
    for script in _scripts_run_by(workflow):
        content = re.sub(r"\$\{\{\s*", "${{ ", script.read_text(encoding="utf-8").lower())
        assert script_forbidden not in content, script


def test_no_job_deploys_to_an_environment(workflow: dict[Any, Any]) -> None:
    for name, job in _jobs(workflow).items():
        assert "environment" not in job, f"job {name} deploys to an environment"


def test_audit_job_runs_the_audit_script_on_the_installed_tools(workflow: dict[Any, Any]) -> None:
    """M07 D11 and A9: the T08 audit commands and the license allowlist, as one script
    that also runs locally. It needs uv (Python 3.14) and node_modules for the npm license
    check; no keys and no database."""
    job = _jobs(workflow)["audit"]
    uses = [str(step.get("uses", "")).split("@")[0] for step in job["steps"]]
    assert {"actions/checkout", "astral-sh/setup-uv", "actions/setup-node"} <= set(uses)
    runs = [step.get("run", "") for step in job["steps"]]
    npm_ci = next(i for i, step in enumerate(job["steps"]) if step.get("run") == "npm ci")
    assert job["steps"][npm_ci].get("working-directory") == "frontend"
    assert runs.index("bash scripts/audit.sh") > npm_ci
    assert "services" not in job
    assert not any("_API_KEY" in name for name in job.get("env", {}))
