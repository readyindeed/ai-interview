# Human labels (ARCHITECTURE §12, M03 D15)

Judge verdicts are not ground truth. Human labels written here are what each judge is calibrated against.

The first labels are for the canvas grounding judge, on the dev run of 2026-12-09: `canvas_grounding/20261209T084134284513Z-m04-canvas-grounding-baseten-live.jsonl`. `developer-1` labelled it for `canvas_grounding@2` (REA-133); `developer-2` labelled it blind for `canvas_grounding@3` (REA-136). `context_retention@1` (REA-57) has none yet. The report labels (REA-79) have none yet.

## Rules

- Label only outputs of approved runs on synthetic or curated cases. Never label real sessions, and never add them to a dataset.
- Label without looking at the judge's verdict first, and without knowing the arm when you can avoid it.
- Keep development and held-out labels apart, as the datasets are.
- A labels file is versioned in Git like a dataset. Correct a label by a new line with a later `labeled_at`; never edit a line in place.

## Format: `context_retention/<run_id>.jsonl`

One JSON object per line, one line per seeded fact of one judged run:

| Field | Value |
|---|---|
| `run_id` | the result file's `run_id`, for example `20261206T125719656282Z-m03-context-retention-baseten-live` |
| `case` | the case id |
| `arm` | the arm id |
| `fact_id` | the seeded fact's id |
| `relevant` | `true` or `false`, as the judge rules define it (`evals/judges/context_retention.v1.md`) |
| `label` | `pass`, `fail` or `uncertain` |
| `note` | optional, at most 300 characters |
| `labeler` | a role, never a name or an e-mail address (for example `developer-1`) |
| `labeled_at` | ISO 8601 date |

Agreement is computed by hand until there are enough labels to justify a tool. Count verdict agreement and relevance agreement apart, and leave `uncertain` out of both.

## Format: `canvas_grounding/<run_id>.jsonl` (REA-133)

One JSON object per line, one line per criterion of one judged run: `design_relevance` for every case, and `alternative_accepted` as well for a `valid_alternative` case.

| Field | Value |
|---|---|
| `run_id` | the result file's `run_id` |
| `case` | the case id |
| `arm` | the arm id (`decision`) |
| `criterion` | `design_relevance` or `alternative_accepted` |
| `label` | `design_relevance`: `"0"`, `"1"`, `"2"` or `uncertain`; `alternative_accepted`: `pass`, `fail` or `uncertain`, as the judge rules define them (`evals/judges/canvas_grounding.v3.md`; `developer-1` used v2's) |
| `note` | optional, at most 300 characters |
| `labeler` | a role, never a name or an e-mail address (for example `developer-1`) |
| `labeled_at` | ISO 8601 date |

Label from the case, the canvas and the decision's reply brief, before reading the judge's verdict or another labeller's labels. Every labeller of a run labels the same items, so agreement is counted item by item; a test checks it (`tests/unit/test_evals_labels.py`). Compare per criterion and leave `uncertain` out. For `design_relevance`, report agreement on the exact rating and on "2 vs not 2" apart (`evals/judges/README.md`).

## Format: `report/<suite>-<split>.jsonl` (REA-79)

`<suite>` is `report_criterion` or `report`; `<split>` is `dev` or `heldout`. One JSON object per line, one line per case and criterion of the dataset. A label describes the **case**, not a run: what a careful reviewer would conclude from the transcript and the canvas. Every arm and every run of that dataset is compared with the same labels.

| Field | Value |
|---|---|
| `case` | the case id |
| `criterion` | a rubric criterion id (`report_criterion` cases have one, `report` cases all of them) |
| `status` | `scored`, `not_addressed` or `insufficient_evidence`, as `docs/development/modules/reports.md` defines them |
| `score` | 0 to 4 for `scored`, `null` otherwise, against the rubric's anchors |
| `note` | optional, at most 300 characters |
| `labeler` | `developer-<n>`, never a name or an e-mail address |
| `labeled_at` | ISO 8601 date |

Label before reading any run's result or another labeller's labels. The latest line per labeller, case and criterion wins. The result compares each labeller with each arm: status agreement over every labelled item, exact score and score within one point over items both scored, per criterion and overall (`evals/report_labels.py`). These labels do not measure the `report_evidence_support@1` judge, which rates single citations.
