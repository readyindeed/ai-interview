"""Re-judging the stored decisions of a grounding run (REA-136), keyless.

``python -m evals rejudge <experiment> <result> --judge canvas_grounding@3``
rates the decisions of an earlier run again, without new interviewer calls, so
a new judge version is compared with human labels on the same outputs. Nothing
here reaches a database or a provider.
"""

import hashlib
import io
import json
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from app.canvas.projection import render_canvas_context
from app.content.loader import load_catalog
from app.interview.domain.decision import InterviewDecision
from app.llm.contracts import ChatMessage
from evals import cli, grounding, rejudge
from evals.dataset import CanvasGroundingCase, load_cases
from evals.evaluators.grounding_judge import (
    CANVAS_GROUNDING,
    grounding_judge_input,
    grounding_prompt_sha256,
)
from evals.experiment import EXPERIMENTS_DIR, REPO_ROOT, ComparisonExperiment, load_experiment
from evals.results import WITHHELD
from evals.runners.grounding import GroundingRun

FAKE = EXPERIMENTS_DIR / "m04_canvas_grounding.yaml"
LIVE = EXPERIMENTS_DIR / "m04_canvas_grounding_baseten_live.yaml"
DEV = REPO_ROOT / "evals/datasets/component/canvas_grounding/dev/cases.jsonl"


class _Tty(io.StringIO):
    def isatty(self) -> bool:
        return True


@pytest.fixture
def live_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APP_DATABASE_URL", "postgresql+asyncpg://u:p@127.0.0.1:1/db")
    monkeypatch.setenv("APP_BASETEN_API_KEY", "bt-" + "k" * 30)


@pytest.fixture
def executed(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """Replaces the re-judge: nothing calls a model."""
    calls: list[dict[str, Any]] = []

    def fake_execute(*args: object, **kwargs: object) -> int:
        calls.append({"args": args, "kwargs": kwargs})
        return 0

    monkeypatch.setattr(cli, "execute_rejudge", fake_execute)
    return calls


def _main(*argv: str, stdin: io.StringIO | None = None) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    code = cli.main(list(argv), stdin=stdin or io.StringIO(""), stdout=out, stderr=err)
    return code, out.getvalue(), err.getvalue()


def _experiment(path: Path = FAKE) -> ComparisonExperiment:
    experiment = load_experiment(path)
    assert isinstance(experiment, ComparisonExperiment)
    return experiment


def _cases() -> list[CanvasGroundingCase]:
    return load_cases(DEV, CanvasGroundingCase)


def _run(experiment: ComparisonExperiment, case: CanvasGroundingCase) -> GroundingRun:
    """A completed run whose decision call held the case's canvas, as the runner records it."""
    canvas = render_canvas_context(case.graph(), 1, "full").content
    raw = case.fake_decision.render(
        history_ids=[f"h{i}" for i in range(case.history_pairs)], current_id="c"
    )
    return GroundingRun(
        case=case,
        arm=experiment.arms[0],
        session_id=uuid.uuid4(),
        outcome="completed",
        calls=(),
        revision_no=1,
        decision_messages=(
            ChatMessage(role="system", content=f"# Rules\n\n{canvas}\n\n# Phase"),
            ChatMessage(role="user", content=case.candidate_message),
        ),
        decision=InterviewDecision.model_validate_json(raw),
    )


def _result(experiment: ComparisonExperiment, runs: list[GroundingRun]) -> dict[str, Any]:
    now = datetime.now(UTC)
    result = grounding.build_grounding_result(
        experiment=experiment,
        adapter="fake" if experiment.mode == "fake" else "litellm",
        catalog=load_catalog(),
        cases=_cases(),
        runs=runs,
        started_at=now,
        finished_at=now,
    )
    # A canvas record as a real run has it (context_meta is the runner's).
    for case in result["cases"]:
        case["canvas"] = {"revision_no": 1, "tokens": 100, "estimator": "fake", "degraded": []}
    return result


def _write(tmp_path: Path, result: dict[str, Any]) -> Path:
    path = tmp_path / f"{result['run_id']}.json"
    path.write_text(json.dumps(result), encoding="utf-8")
    return path


def _source_file(tmp_path: Path, experiment: ComparisonExperiment | None = None) -> Path:
    experiment = experiment or _experiment()
    return _write(tmp_path, _result(experiment, [_run(experiment, c) for c in _cases()]))


# --- Loading the stored run ---------------------------------------------------------------


def test_the_stored_run_gives_the_judge_input_the_run_itself_gave(tmp_path: Path) -> None:
    experiment = _experiment()
    runs = [_run(experiment, case) for case in _cases()]
    path = _write(tmp_path, _result(experiment, runs))
    source = rejudge.load_source(path, experiment, _cases())
    assert source.run_id == json.loads(path.read_text(encoding="utf-8"))["run_id"]
    assert source.sha256 == hashlib.sha256(path.read_bytes()).hexdigest()
    assert [t.case.id for t in source.targets] == [run.case.id for run in runs]
    for target, run in zip(source.targets, runs, strict=True):
        assert target.reason is None
        assert target.item == grounding_judge_input(run)


def test_a_run_that_cannot_be_judged_again_is_skipped_with_its_reason(tmp_path: Path) -> None:
    experiment = _experiment()
    cases = _cases()
    result = _result(experiment, [_run(experiment, c) for c in cases[:4]])
    no_decision, withheld, degraded, no_canvas = result["cases"]
    no_decision["decision"] = None
    withheld["decision"]["response_brief"] = WITHHELD
    degraded["canvas"]["degraded"] = [{"event": "canvas_projection_degraded"}]
    no_canvas["canvas"] = None
    source = rejudge.load_source(_write(tmp_path, result), experiment, cases)
    assert [(t.item, t.reason) for t in source.targets] == [
        (None, "no decision"),
        (None, "decision withheld"),
        (None, "canvas degraded"),
        (None, "no canvas"),
    ]


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda r: r.update(kind="canvas_grounding_rejudge"), "not a canvas_grounding result"),
        (lambda r: r.update(schema_version=99), "schema version"),
        (lambda r: r["experiment"].update(id="another-experiment"), "experiment"),
        (lambda r: r.update(mode="live"), "mode"),
        (lambda r: r["versions"]["dataset"].update(sha256="0" * 64), "dataset"),
        (lambda r: r["versions"].update(projection_version=99), "projection"),
        (lambda r: r["cases"][0].update(id="no-such-case"), "no-such-case"),
        (lambda r: r["cases"][0].update(arm="no-such-arm"), "no-such-arm"),
    ],
    ids=["kind", "schema", "experiment", "mode", "dataset", "projection", "case", "arm"],
)
def test_a_result_that_does_not_match_the_experiment_is_refused(
    tmp_path: Path, change: Any, message: str
) -> None:
    experiment = _experiment()
    result = _result(experiment, [_run(experiment, c) for c in _cases()[:2]])
    change(result)
    with pytest.raises(rejudge.RejudgeError, match=message):
        rejudge.load_source(_write(tmp_path, result), experiment, _cases())


def test_a_file_that_is_not_a_result_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "broken.json"
    path.write_text("{not json", encoding="utf-8")
    with pytest.raises(rejudge.RejudgeError, match="not a JSON result"):
        rejudge.load_source(path, _experiment(), _cases())


@pytest.mark.parametrize(
    "change",
    [
        lambda r: r.pop("versions"),
        lambda r: r["experiment"].pop("id"),
        lambda r: r["cases"][0].pop("decision"),
        lambda r: r["cases"][0].update(canvas=[]),
        lambda r: r.update(cases=None),
    ],
    ids=["versions", "experiment-id", "case-decision", "canvas-type", "cases"],
)
def test_an_incomplete_result_is_refused_not_a_crash(tmp_path: Path, change: Any) -> None:
    experiment = _experiment()
    result = _result(experiment, [_run(experiment, c) for c in _cases()[:2]])
    change(result)
    with pytest.raises(rejudge.RejudgeError, match="incomplete"):
        rejudge.load_source(_write(tmp_path, result), experiment, _cases())


def test_a_canvas_record_without_a_revision_is_skipped(tmp_path: Path) -> None:
    experiment = _experiment()
    result = _result(experiment, [_run(experiment, c) for c in _cases()[:1]])
    result["cases"][0]["canvas"]["revision_no"] = None
    source = rejudge.load_source(_write(tmp_path, result), experiment, _cases())
    assert [(t.item, t.reason) for t in source.targets] == [(None, "no canvas")]


@pytest.mark.usefixtures("live_env")
def test_the_command_refuses_an_incomplete_result(
    executed: list[dict[str, Any]], tmp_path: Path
) -> None:
    path = tmp_path / "incomplete.json"
    path.write_text(json.dumps({"kind": "canvas_grounding", "schema_version": 1}), encoding="utf-8")
    code, _, err = _main("rejudge", str(FAKE), str(path), "--judge", CANVAS_GROUNDING)
    assert code == 2
    assert "incomplete" in err
    assert executed == []


# --- The command ---------------------------------------------------------------------------


@pytest.mark.usefixtures("live_env")
def test_the_rejudge_runs_only_the_suite_judge(
    executed: list[dict[str, Any]], tmp_path: Path
) -> None:
    path = _source_file(tmp_path)
    code, _, err = _main("rejudge", str(FAKE), str(path), "--judge", "canvas_grounding@2")
    assert code == 2
    assert "canvas_grounding@3" in err
    code, _, err = _main(
        "rejudge",
        str(EXPERIMENTS_DIR / "m03_context_retention.yaml"),
        str(path),
        "--judge",
        CANVAS_GROUNDING,
    )
    assert code == 2
    assert "canvas_grounding experiment" in err
    assert executed == []


@pytest.mark.usefixtures("live_env")
def test_the_keyless_rejudge_goes_to_the_executor(
    executed: list[dict[str, Any]], tmp_path: Path
) -> None:
    path = _source_file(tmp_path)
    code, _, err = _main("rejudge", str(FAKE), str(path), "--judge", CANVAS_GROUNDING)
    assert code == 0, err
    (call,) = executed
    experiment, source = call["args"][:2]
    assert experiment.id == "m04-canvas-grounding"
    assert len(source.targets) == len(_cases())


@pytest.mark.usefixtures("live_env")
def test_the_judge_budget_must_cover_every_stored_decision(
    executed: list[dict[str, Any]], tmp_path: Path
) -> None:
    path = _source_file(tmp_path)
    count = len(_cases())
    text = FAKE.read_text(encoding="utf-8").replace(f"max_calls: {count}", "max_calls: 3")
    experiment_path = tmp_path / "fake.yaml"
    experiment_path.write_text(text, encoding="utf-8")
    code, _, err = _main("rejudge", str(experiment_path), str(path), "--judge", CANVAS_GROUNDING)
    assert code == 2
    assert "judge call budget 3" in err
    assert executed == []


@pytest.mark.usefixtures("live_env")
def test_a_live_rejudge_without_allow_paid_is_refused(
    executed: list[dict[str, Any]], tmp_path: Path
) -> None:
    path = _source_file(tmp_path, _experiment(LIVE))
    code, _, err = _main("rejudge", str(LIVE), str(path), "--judge", CANVAS_GROUNDING)
    assert code == 2
    assert "--allow-paid" in err
    assert executed == []


@pytest.mark.usefixtures("live_env")
def test_a_live_rejudge_names_the_judge_model_and_no_interviewer_calls_before_the_yes(
    executed: list[dict[str, Any]], tmp_path: Path
) -> None:
    path = _source_file(tmp_path, _experiment(LIVE))
    code, out, err = _main(
        "rejudge",
        str(LIVE),
        str(path),
        "--allow-paid",
        "--judge",
        CANVAS_GROUNDING,
        stdin=_Tty("no\n"),
    )
    assert code == 2
    assert executed == []
    count = len(_cases())
    assert "PAID" in out
    assert "provider: baseten" in out
    assert "model:    zai-org/GLM-5.3-Flash" in out
    assert "DeepSeek" not in out
    assert "no interviewer calls" in out
    assert f"judge: {CANVAS_GROUNDING}, re-judging {count} stored decision(s)" in out
    assert f"at most {count} logical calls" in out
    assert "judge output limit: 2048 tokens" in out
    assert "not confirmed" in err


@pytest.mark.usefixtures("live_env")
def test_a_keyless_rejudge_writes_its_own_result(tmp_path: Path) -> None:
    """The fake judge on stored decisions: plumbing only, no model, no database."""
    experiment = _experiment()
    cases = _cases()
    result = _result(experiment, [_run(experiment, c) for c in cases])
    result["cases"][0]["decision"] = None
    path = _write(tmp_path, result)
    results_dir = tmp_path / "results"
    code, out, err = _main(
        "rejudge",
        str(FAKE),
        str(path),
        "--judge",
        CANVAS_GROUNDING,
        "--results-dir",
        str(results_dir),
    )
    assert code == 0, out + err
    (written,) = results_dir.glob("*.json")
    data = json.loads(written.read_text(encoding="utf-8"))
    assert data["kind"] == "canvas_grounding_rejudge"
    assert data["run_id"].endswith("-m04-canvas-grounding-rejudge")
    assert data["source"]["run_id"] == result["run_id"]
    assert data["source"]["sha256"] == hashlib.sha256(path.read_bytes()).hexdigest()
    assert data["skipped"] == [{"case": cases[0].id, "arm": "decision", "reason": "no decision"}]
    judge = data["judge"]
    assert (judge["judge"], judge["live"], judge["status"]) == (
        CANVAS_GROUNDING,
        False,
        "completed",
    )
    assert len(judge["calls"]) == len(cases) - 1
    for call in judge["calls"]:
        ref = call["prompt_ref"]
        assert (ref["prompt_id"], ref["prompt_version"]) == ("canvas_grounding", "3")
        assert ref["prompt_sha256"] == grounding_prompt_sha256()
    metrics = judge["arms"]["decision"]
    assert metrics["judged_runs"] == len(cases) - 1
    assert metrics["not_judged"] == 1
    assert "contract only" in judge["note"]
    assert f"result: {written}" in out
