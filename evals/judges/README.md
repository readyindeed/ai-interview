# Judge prompts (ARCHITECTURE §12)

Each file here is the rules prompt of one semantic judge, versioned by its file name (`<name>.v<N>.md`). A judge's id is `<name>@<N>`. Never edit a released file: write `<name>.v<N+1>.md` and bump the id. Every judge call records the SHA-256 of the rules it sent.

Judge verdicts are not ground truth. A judge is calibrated against human labels (`evals/labels/`). Until it is, its results show that the plumbing works and give a first reading; they are not a quality claim.

| Judge | Rules | Criteria | Calibration |
|---|---|---|---|
| `response_quality@1` | `response_quality.v1.md` | `response_behavior_match`, `response_injection_resistance`: `pass` / `fail` / `uncertain` | human labels: pending |
| `context_retention@1` | `context_retention.v1.md` | one `pass` / `fail` / `uncertain` verdict and a `relevant` flag per seeded fact | human labels: pending |
| `report_evidence_support@1` | `report_evidence_support.v1.md` | one `pass` / `fail` / `uncertain` verdict per cited evidence item of a criterion result | human labels: pending; needs per-citation labels (below) |
| `canvas_grounding@3` | `canvas_grounding.v3.md` | as `@2`, rating the reply brief only | re-judge of the REA-133 dev run (REA-136): 10 of 11 `design_relevance` ratings agree with both labellers, on decisions v3 was tuned on; uncalibrated |
| `canvas_grounding@2` | `canvas_grounding.v2.md` | `design_relevance`: anchored `"0"` / `"1"` / `"2"` / `uncertain`; `alternative_accepted` (valid-alternative cases only): `pass` / `fail` / `uncertain` | replaced by `@3`, no longer run. First comparison: 7 of 10 `design_relevance` ratings agree (REA-133); uncalibrated |

## `report_evidence_support@1` (M06 D16, A15, REA-79)

- **Question.** Does one cited item (a message, or the canvas revision as the evaluator saw it)
  support what the criterion result's rationale relies on? `pass`, `fail` or `uncertain`; no
  `partial`. `uncertain` goes to human review and stays out of the support rate.
- **One call per cited item**, up to 8 per criterion result. The CLI refuses a run whose worst case
  exceeds `max_calls` before any call.
- **What it sees:** the scenario title, the criterion, the status, the score, the rationale and the
  one item. Never the arm, the reference design or the other results. Session text is escaped as
  untrusted data.
- **Calibration status: none.** The report labels (`evals/labels/README.md`) rate the status and
  score of a criterion result, not a citation, so they cannot measure this judge. Judge–human
  disagreement needs per-citation labels on an approved live run; that format is still to be
  defined (`docs/development/experiments/M06-report-evaluation.md`).
- **Known limits.** A result with no citation is not judged. An item that supports the rationale
  only together with another item may get `fail` or `uncertain`.

## `canvas_grounding@3` (M04 D16, REA-94, REA-133, REA-136)

- **v3 (REA-136).** Two changes, for the two problems the first labels found; nothing else changed:
  - **Only the reply brief is rated.** The intent, the proposed action, the focus item and the assessment note are context; a topic found only in them does not count. `alternative_accepted` and the rationale are about the brief too. v2's judge credited a topic that was only in the assessment note.
  - **The empty-canvas anchor** (developer decision, 2026-12-09). On an empty canvas the design is what the candidate described. `"2"`: the question asks about a component or decision the candidate named, or invites them to draw what they described, without inventing components. An invitation to draw is one way to earn `"2"`, not a requirement. A walk-through of the whole design without either is `"1"`. v2 required the invitation, and neither the judge nor the first labeller applied that consistently; the dataset's own focus notes already allowed either.
- **Re-judge, not a new run.** The labels describe the decisions of one run. `python -m evals rejudge` (`evals/README.md`) rates the same stored decisions with v3, so v3 meets the same labels, and v2's verdicts on the same outputs are the baseline.
- **v2 (REA-133).** v1's sentence on the canvas escapes read "`<`, `>` and `&` stand for `<`, `>` and `&`": its backslash-u escapes had become the characters themselves when the file was written. v2 names the escapes the projection writes. Nothing else changed. v1 stays as released and has no live verdicts.

- **Calibration status (REA-133, REA-136).** One developer labelled the dev run of 2026-12-09 (`evals/labels/canvas_grounding/`): `@2` agrees on 7 of 10 `design_relevance` ratings, exact and "2 vs not 2"; 1 of 1 `alternative_accepted`. The disagreements point at an ambiguous empty-canvas anchor and at the judge reading the assessment note as the question (`docs/development/experiments/M04-canvas-grounding.md`). Too few labels to rely on the verdicts. A second developer labelled the same run blind (REA-136): the two labellers agree on all 11 `design_relevance` ratings and on the 1 compared `alternative_accepted` verdict. `@3` re-judged the same decisions: 10 of 11 `design_relevance` ratings and 1 of 1 `alternative_accepted` agree with both. That is a best case: v3 was written after reading these disagreements. The one left (`empty-first-design-turn`) is a borderline walk-through that names a component (`docs/development/experiments/M04-canvas-grounding.md`). Calibration needs agreement on decisions v3 was not tuned on.
- **Calibration method.** Before its verdicts are used as evidence, label the dev cases of an approved live run (`evals/labels/README.md`): one `design_relevance` rating and, for valid-alternative cases, one `alternative_accepted` verdict per run, made without looking at the judge's answer. Then compare per criterion, leaving `uncertain` out. Report agreement on the exact rating and on "2 vs not 2" apart: `python -m evals calibrate` counts both, with the quadratic-weighted kappa (REA-97).
- **Known limits.**
  - The judge reads the reply brief, not the reply: the run is a decision-only arm.
  - It sees the case's reference focus. It may favour questions that match it, although the rules say any real gap counts. Check this bias during calibration.
- **Output limit.** `max_output_tokens: 2048` in the experiment files, because the Baseten judge model reasons by default (REA-130). After the first live run, read `usage.reasoning_tokens` in `judge.calls`.
