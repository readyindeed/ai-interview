# Eval CLI (M01 D18)

A small command-line runner for evaluating the interviewer. It is keyless by default.

```bash
scripts/test-db.sh start                     # a disposable database (prints its URL)
export APP_DATABASE_URL=<the printed URL>
uv run alembic upgrade head
uv run python -m evals run evals/experiments/m01_baseline.yaml
```

Each case runs as a real interview session in the database named by `APP_DATABASE_URL`, and the runner leaves
those sessions there. Use the disposable test database, not the one you use for real interviews.

## Layout

| Path | What it holds |
|---|---|
| `experiments/*.yaml` | One file per experiment: `id`, `workflow_version`, `prompt`, `provider`, `model`, `dataset`, `mode` (`fake` or `live`). The workflow and prompt versions must match the app's, or the file is refused |
| `datasets/workflow/baseline/dev/cases.jsonl` | Synthetic cases, one JSON object per line, validated by `evals/dataset.py`. Admit a case only after a human review. Never add real sessions |
| `datasets/component/decision/dev/cases.jsonl` | Decision component cases (M02 D15), validated as `DecisionCase`: the phase, the candidate message and the expected intent and approved action. REA-27 added the injection and off-topic cases; T08 (REA-45) adds the runner |
| `runners/baseline.py` | Runs a case through the app's own services, `baseline.run_turn` and `create_gateway` |
| `evaluators/deterministic.py` | Five evaluators: canary absent, non-empty output, exactly one terminal event, turn completed, metrics captured |
| `results/` | One JSON file per run. Gitignored and never part of the Docker image |

## Modes

- **`fake`**: plays each case's `fake_fixture` from `tests/fixtures/llm_streams/` through the real gateway. The adapter is always `fake`, whatever `APP_LLM_ADAPTER` says, so this mode never needs a key and never calls a provider.
- **`live`**: calls the provider and **costs money**. It needs:
  - `--allow-paid`;
  - a key in `APP_<PROVIDER>_API_KEY`;
  - an interactive terminal, where you type `yes` after the run's provider, model and case count are shown.

  Without a terminal it refuses. The terminal check stops scripts and CI, but it is not a sandbox. Every live run needs explicit developer approval (AGENTS.md §2, §7), and CI never runs one.

Exit codes:

- `0`: every case passed.
- `1`: at least one case failed an evaluator.
- `2`: refused, invalid input, or the run stopped early. The cases that finished are still written, with `aborted` set.

Write the results of a reviewed run up in `docs/development/experiments/`. M01's review is
[`M01-baseline.md`](../docs/development/experiments/M01-baseline.md).
