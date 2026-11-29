# `app.content`: scenario content

Static scenarios live in the repository under `content/scenarios/<id>/` and are versioned in Git
(M01 Technical Decisions D3). This package validates them at startup, snapshots them per session and
decides what each consumer may see.

```
content/scenarios/<id>/  ──load_catalog()──>  Scenario  ──>  ScenarioSnapshot  ──>  InterviewProjection
   (lifespan, once)                                        (per session, T04)  ──>  ReportProjection (M06)
```

| Module | Role |
|---|---|
| `schemas.py` | Pydantic models for `scenario.yaml`, `rubric.yaml`, `hints.yaml`: frozen, strict, `extra="forbid"` |
| `loader.py` | `load_catalog` / `load_scenario`, `content_hash`, `ScenarioCatalog` (`get`, `all`), `ScenarioContentError`, `CANARY_PATTERN` |
| `projection.py` | `ScenarioSnapshot` (every file), `InterviewProjection` (problem + knowledge), `ReportProjection` (stub) |

The routes are in `app/api/scenarios.py`: `GET /api/scenarios` and `GET /api/scenarios/{id}`. They
return metadata and the problem statement only.

## Folder rules

- Exactly six files: `scenario.yaml`, `problem.md`, `knowledge.md`, `rubric.yaml`, `hints.yaml`,
  `reference-design.md`. A missing or extra file, or a subdirectory, is an error. Hidden entries
  (names starting with `.`, such as `.DS_Store`) are ignored and not hashed.
- `scenario.yaml` has `schema_version: 1`, and its `id` equals the folder name. `difficulty` is
  `easy`, `medium` or `hard`.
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
