# Module: reports

Specification of the report engine, written as it is built. This version covers the contracts and
the scoring (REA-21, M06-T01): the rubric, the result schemas and the aggregation. Decisions:
[M06 Technical Decisions](https://linear.app/ready-indeed/document/m06-technical-decisions-a2cee76a5023)
(D1–D4, D10, D11; A2, A3, A8). Not built yet: tables, LLM calls, the workflow and the UI.

## 1. Where things are

| File | Content |
|---|---|
| `content/scenarios/<id>/rubric.yaml` | The rubric of a scenario |
| `backend/app/content/schemas.py` | `Rubric`, `RubricCriterion`. They live in `content`, which validates them at startup; `reports` imports `content`, never the other way round |
| `backend/app/content/projection.py` | `ReportProjection`: what a report may see of the scenario |
| `backend/app/reports/schemas.py` | `CriterionResult`, `SynthesisOutput`: what the model returns |
| `backend/app/reports/scoring.py` | `aggregate()`: the scores |

## 2. The rubric

```yaml
schema_version: 1        # of this format
rubric_version: 1        # of this content; bump it when scoring changes
scenario_id: url-shortener
scale: {min: 0, max: 4}
criteria:
  - id: capacity         # kebab-case, unique
    phase: capacity_estimation
    kind: performance
    title: Capacity estimation
    description: What is judged.
    weight: 2            # whole number, 1 to 5
    anchors:             # what each score looks like; all five, quoted keys
      "0": ...
      "1": ...
      "2": ...
      "3": ...
      "4": ...
    evidence_hints:      # where to look
      - Links per second derived from a daily volume
    alternatives_note: Which other answers are equally good.
```

An invalid rubric stops startup with a `content_load_failed` log line. Anchor keys are strings,
because the rubric is stored as JSONB, where every key is a string.

`url-shortener` has no criterion for `problem_introduction`: restating the problem leaves too little
to score. The other phases have at least one.

A session keeps the rubric it started with, in its scenario snapshot. Snapshots below version 4 hold
the M01 rubric, which has no anchors, so those sessions cannot get a report.

**Coverage is not quality.** Coverage (the phase checklists) says which topics came up. A score says
how well they were handled. Coverage is never a rubric criterion, and a report shows it separately.

## 3. A criterion result

| Field | Rule |
|---|---|
| `criterion_id` | The criterion that was judged |
| `rationale` | 1–600 characters. Written before the score, so the score follows from it |
| `status` | `scored`, `not_addressed` or `insufficient_evidence` |
| `score` | 0–4 when `scored`, otherwise null |
| `evidence_refs` | 0–8; at least one when `scored` |

Default meaning of a score, refined by each criterion's anchors: 0 incorrect or harmful, 1 weak,
2 partial, 3 solid, 4 strong with trade-offs.

The statuses in plain words:

- **`scored`**: the candidate dealt with it, and we can say how well.
- **`not_addressed`**: the candidate had the chance and said nothing about it. The interview reached
  the criterion's phase, but the topic never came up. **It counts as 0 points.**
- **`insufficient_evidence`**: we cannot tell. Usually the candidate never had the chance, for
  example because the interview ended before that phase. **It does not count at all**, neither for nor
  against the candidate.

`not_addressed` and `insufficient_evidence` must never be merged, in code or in the UI: one is a
finding about the candidate, the other is a gap in what we know. A score of 0 is different again: the
candidate did address it, and the answer was wrong.

An evidence ref is `{kind: "message", alias}` or `{kind: "canvas_revision", alias, node_ids,
edge_ids}`, where `node_ids` and `edge_ids` are lists or null. The schema checks what one answer shows
on its own. Whether the criterion, the alias, the nodes and the edges exist is checked against the
job's frozen evidence (M06-T04).

## 4. Scores

Python computes every score from the criterion results. The model never does.

- A criterion counts if it is `scored` or `not_addressed` (with 0 points).
- `score = 100 × Σ(weight × points) / Σ(weight × 4)` over the criteria that count, rounded half up to
  2 decimals.
- The same formula gives each phase score and the overall score. The overall score is over all
  criteria; it is **not** the average of the phase scores.
- `evaluated_weight_ratio` is the counted weight divided by the total weight. Below 0.5 there is no
  score, with the reason `insufficient_evidence`. Exactly 0.5 is enough. The exact ratio is compared;
  the stored one is rounded to 4 decimals.
- A phase without criteria has no score and no ratio, with the reason `no_criteria`.

Example with the `url-shortener` weights, for an interview that ended after High-Level Design:

| Criterion | Weight | Result | Weight × points |
|---|---|---|---|
| requirements | 2 | scored 3 | 6 |
| capacity | 2 | not_addressed | 0 |
| code-generation | 2 | scored 4 | 8 |
| architecture | 3 | scored 2 | 6 |
| scaling | 3 | insufficient_evidence | – |
| trade-offs | 2 | insufficient_evidence | – |

Counted weight is 9 of 14 (ratio 0.6429), so there is an overall score: 100 × 20 / (9 × 4) =
**55.56**. `capacity_estimation` scores 0.00. `deep_dive` and `tradeoffs_wrapup` have no score.

The scale, the 0.5 threshold and the meaning of the statuses change only with human approval. They
are not calibrated against human labels yet.

## 5. Synthesis

`SynthesisOutput` has `strengths`, `weaknesses` and `recommendations`, each with 0–5 items. An item has
a `text` (1–400 characters), at least one criterion ID and 0–8 evidence refs. Refs are optional: a
topic that never came up has nothing to cite. There is no score field, so synthesis cannot change a
score.
