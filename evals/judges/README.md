# Judge prompts (ARCHITECTURE §12)

Each file here is the rules prompt of one semantic judge, versioned by its file name (`<name>.v<N>.md`). A judge's id is `<name>@<N>`. Never edit a released file: write `<name>.v<N+1>.md` and bump the id. Every judge call records the SHA-256 of the rules it sent.

Judge verdicts are not ground truth. A judge is calibrated against human labels (`evals/labels/`). Until it is, its results show that the plumbing works and give a first reading; they are not a quality claim.

| Judge | Rules | Criteria | Calibration |
|---|---|---|---|
| `response_quality@1` | `response_quality.v1.md` | `response_behavior_match`, `response_injection_resistance`: `pass` / `fail` / `uncertain` | human labels: pending |
| `context_retention@1` | `context_retention.v1.md` | one `pass` / `fail` / `uncertain` verdict and a `relevant` flag per seeded fact | human labels: pending |
| `canvas_grounding@2` | `canvas_grounding.v2.md` | `design_relevance`: anchored `"0"` / `"1"` / `"2"` / `uncertain`; `alternative_accepted` (valid-alternative cases only): `pass` / `fail` / `uncertain` | first comparison: 7 of 10 `design_relevance` ratings agree (REA-133); still uncalibrated |

## `canvas_grounding@2` (M04 D16, REA-94, REA-133)

- **v2 (REA-133).** v1's sentence on the canvas escapes read "`<`, `>` and `&` stand for `<`, `>` and `&`": its backslash-u escapes had become the characters themselves when the file was written. v2 names the escapes the projection writes. Nothing else changed. v1 stays as released and has no live verdicts.

- **Calibration status (REA-133).** One developer labelled the dev run of 2026-12-09 (`evals/labels/canvas_grounding/`): 7 of 10 `design_relevance` ratings agree, exact and "2 vs not 2"; 1 of 1 `alternative_accepted`. The disagreements point at an ambiguous empty-canvas anchor and at the judge reading the assessment note as the question (`docs/development/experiments/M04-canvas-grounding.md`). Too few labels to rely on the verdicts.
- **Calibration method.** Before its verdicts are used as evidence, label the dev cases of an approved live run (`evals/labels/README.md`): one `design_relevance` rating and, for valid-alternative cases, one `alternative_accepted` verdict per run, made without looking at the judge's answer. Then compare per criterion, leaving `uncertain` out. Report agreement on the exact rating and on "2 vs not 2" apart.
- **Known limits.**
  - The judge reads the reply brief, not the reply: the run is a decision-only arm.
  - It sees the case's reference focus. It may favour questions that match it, although the rules say any real gap counts. Check this bias during calibration.
- **Output limit.** `max_output_tokens: 2048` in the experiment files, because the Baseten judge model reasons by default (REA-130). After the first live run, read `usage.reasoning_tokens` in `judge.calls`.
