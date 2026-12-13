# `app.content`: scenario content and prompt files

Static scenarios live in the repository under `content/scenarios/<id>/`, and one static lesson per
scenario under `content/lessons/<id>.md`; both are versioned in Git (M01 Technical Decisions D3, M07
D8). This package validates them at startup, snapshots scenarios per session and decides what each
consumer may see.

```
content/scenarios/<id>/  ──load_catalog()──>  Scenario  ──>  ScenarioSnapshot  ──>  InterviewProjection
   (lifespan, once)                                        (per session, T04)  ──>  ReportProjection (M06)
```

| Module | Role |
|---|---|
| `schemas.py` | Pydantic models for `scenario.yaml` (with `phases`), `rubric.yaml`, `hints.yaml`: frozen, strict, `extra="forbid"`; `INTERVIEW_PHASES` |
| `loader.py` | `load_catalog` / `load_scenario`, `content_hash`, `ScenarioCatalog` (`get`, `all`), `ScenarioContentError`, `CANARY_PATTERN`; `Scenario.authorship` and `Scenario.alternative_designs` (REA-83) |
| `lessons.py` | `load_lessons` / `load_lesson`, `LessonMeta` (front matter), `Lesson`, `LessonCatalog` (`for_scenario`, `all`), `LessonContentError` (a `ScenarioContentError`) |
| `projection.py` | `ScenarioSnapshot` (every file), `InterviewProjection` (problem + knowledge), `ReportProjection` (problem, phases, constraints, knowledge, rubric, reference design) |
| `prompts.py` | The prompt manifest and lock of `backend/app/prompts/` (M03 D2, A2): `load_registry` (startup check, `prompt_manifest_invalid`), `PromptRegistry.source(task, phase)` (the joined template, `<task>@<N>`, sha256), `write_lock`; CLI `python -m app.content.prompts [--write-lock]` |

The routes are in `app/api/scenarios.py`: `GET /api/scenarios`, `GET /api/scenarios/{id}` and
`GET /api/scenarios/{id}/lesson` (REA-83). They return metadata, the problem statement and the lesson
only.

## Folder rules

- Exactly six files: `scenario.yaml`, `problem.md`, `knowledge.md`, `rubric.yaml`, `hints.yaml`,
  `reference-design.md`. A missing or extra file, or a subdirectory, is an error. Hidden entries
  (names starting with `.`, such as `.DS_Store`) are ignored and not hashed.
- `scenario.yaml` has `schema_version: 3`, and its `id` equals the folder name. `difficulty` is
  `easy`, `medium` or `hard`. `authors` and `reviewed_by` are non-empty lists of handles (lowercase
  slugs, never emails or names). They are kept out of `ScenarioMeta` and the session snapshot, which
  accepts `schema_version` 2 (sessions stored before REA-83) and 3.
- `knowledge.md` has a `## Acceptable alternative designs` section with at least two `###` designs.
- `scenario.yaml` has `phases` with exactly the six interview phases (REA-16). Each has a coverage
  `checklist` of `{id, label, required}` items, at least one of them required, and may override the
  M02 D5 limits with `max_turns` and `soft_target_s`. Item ids are unique across the scenario. Every
  hint in `hints.yaml` names its `phase`. The full rules are in
  [`docs/development/modules/interview.md`](../../../docs/development/modules/interview.md) §5.
- `rubric.yaml` has `schema_version: 1`, a `rubric_version`, and a `scenario_id` equal to the folder
  name. Each criterion has a phase, a weight from 1 to 5 and the anchors `"0"` to `"4"` (quoted: an
  unquoted key is an integer and is refused). The full rules are in
  [`docs/development/modules/reports.md`](../../../docs/development/modules/reports.md) §2. Bump
  `rubric_version` when a change alters how an interview would be scored.
- The session snapshot is `snapshot_schema_version: 4`. Sessions stored with version 2 or 3 keep the
  M01 rubric and keep taking turns, but cannot get a report. A session stored with version 1 keeps
  its snapshot but takes no new turns (`session_outdated`).
- YAML is read with `yaml.safe_load` only. Markdown files are UTF-8 and not empty.
- `content_hash` is sha256 over the sorted file names and bytes. Each file is framed as
  `name NUL length bytes`. Bump `version` in `scenario.yaml` when a change alters meaning.
- An invalid scenario, or no scenario at all, fails startup with a `content_load_failed` log line.
  Nothing is skipped silently.

## The reference design never reaches the interviewer

- `reference-design.md` contains exactly one `REFDESIGN-CANARY-<16 hex>` marker, and no other file
  contains one. `Scenario.reference_canary` exposes the value. Tests and evals (T05, T08) assert that
  it never appears in a prompt or an event.
- Projections are built from the snapshot, never from live content, so a content edit does not
  change a running session.
- Every projection names its fields and forbids extra ones. Passing a snapshot dict to
  `InterviewProjection` fails validation; it cannot carry the rubric, the hints or the reference
  design along. Use `InterviewProjection.from_snapshot`.
- The candidate can read the repository. Keeping the reference design out of prompts protects the
  interview's behaviour; it is not an anti-cheating guarantee.

## Lessons

- `content/lessons/<id>.md`, only `.md` files (hidden entries ignored). The file starts with YAML
  front matter between two `---` lines: `schema_version: 1`, `id` (equal to the file name),
  `scenario_id`, `version`, `title`. The Markdown body after it is not blank.
- Every scenario has exactly one lesson, and every lesson names a known scenario.
- A lesson contains no `REFDESIGN-CANARY-<16 hex>` marker: it is shown to the candidate.
- Lessons never enter AI context and are not part of the session snapshot. The frontend renders them
  with `SafeMarkdown` (no raw HTML, no images).
