# Content and asset rights review (M07-T08, REA-99)

Recorded on 2026-12-13 for the V1 release audit (M07 Technical Decisions D8, D11). It records what was
checked and what rests on the human reviews; it is not a legal opinion and it does not replace them.

## Scenario and lesson content

The repository's MIT license (`LICENSE`) covers the content in `content/`. M07 D8 requires all of it to
be original work by the team, with nothing copied or paraphrased from the original study material or from
third-party books, courses or blogs.

| Content | Files | Authorship record | Checked here |
|---|---|---|---|
| 9 scenarios | `content/scenarios/<id>/{scenario.yaml, problem.md, rubric.yaml, knowledge.md, reference-design.md, hints.yaml}` | `scenario.yaml` `schema_version: 3` with `authors: [developer-1]` and `reviewed_by: [developer-2]` in all nine (M07 A6; the loader refuses a file without them) | The fields are present in every scenario; the reviews themselves are REA-83 (writing) and REA-153 (human review of correctness and originality) |
| 9 lessons | `content/lessons/<id>.md` | None in the file: the lesson front matter (`id`, `scenario_id`, `version`, `title`, `schema_version`) has no `authors` or `reviewed_by` | Written and reviewed with their scenarios in REA-83 / REA-153. The file itself does not record it (open issue below) |

Other checks on `content/`:

* **No external links or assets.** The only URL in `content/` is `https://sho.rt/Ab3xY9`, a made-up
  example short link inside the URL shortener's text. There are no images, embeds or remote references,
  and the renderer would not load them anyway (safe Markdown, CSP `img-src 'self' data:`).
* **No originality comparison was made by the agent.** Comparing the text with the study material is the
  human review's job (REA-153). This audit only confirms that each scenario records it.

## Frontend assets

| Asset | Origin | License | Finding |
|---|---|---|---|
| Node icons (`frontend/src/canvas/icons/NodeIcons.tsx`) | Hand-written SVG in the repository (M04 D4) | MIT (the repository) | None |
| Fonts | None packaged: `index.css` declares no `@font-face` and loads no remote font | — | None |
| `frontend/public/favicon.svg` | Added in REA-7 with the Vite React scaffold. It is the purple lightning-bolt icon of the `create-vite` template, not an original asset | `create-vite` is MIT (vitejs/vite) | Open issue below: Vite's mark is the app's tab icon |
| npm packages shipped in the bundle | See [third-party-licenses.md](third-party-licenses.md#audit-m07-t08-rea-99-2026-12-13) | All on the allowlist | None |

## Open issues (for the developers)

1. **Lesson authorship is not recorded in the files** (minor). The scenarios carry `authors` and
   `reviewed_by`; the lessons do not. Adding the fields is a content schema change (gated, as in M07 A6).
   Until then, the lesson review is recorded only in REA-83 and REA-153.
2. **The favicon is the Vite template's icon** (minor). Its MIT license allows the use with the notice,
   but it is Vite's mark shown as this app's icon. The recommendation is an original icon (a small
   frontend change) or, if it stays, keeping the MIT notice of vitejs/vite in `third-party-licenses.md`.
