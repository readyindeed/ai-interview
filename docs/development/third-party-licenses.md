# Third-party licenses

The licenses of the third-party packages the app ships, with their locked versions. This file grows with
each package that needs a note. The full audit of every dependency is M07-T08 (REA-99); until then, the
list holds the packages that milestone reviews asked to record:

* the canvas packages M04 added (REA-96, deferred to the end of M06);
* the report checkpointer packages M06 added (REA-64; M06 Technical Decisions A17).

A license outside the allowlist (M07 Technical Decisions D11: MIT, BSD-2-Clause, BSD-3-Clause, Apache-2.0,
ISC, PSF-2.0, MPL-2.0) has an entry with its reason in [license-exceptions.md](license-exceptions.md).

`tests/unit/test_license_notes.py` checks every row below against the lock files and the license data:
change a locked version and the test asks for this file to be updated too.

## Frontend (npm)

Versions from `frontend/package-lock.json`. Each license was checked against the package's `package.json`
and its LICENSE file, as installed by `npm ci`; the test re-checks the version and the lock's `license`
field, and that the package is not dev-only.

| Package | Registry | Version | License | Checked against | Note |
|---|---|---|---|---|---|
| `@xyflow/react` | npm | 13.0.3 | MIT | `package.json`, LICENSE | The canvas editor (M04 D1) |
| `@xyflow/system` | npm | 1.0.1 | MIT | `package.json`, LICENSE | Exact dependency of `@xyflow/react` |
| `zustand` | npm | 5.1.0 | MIT | `package.json`, LICENSE | Transitive only; app code must not import it (M04 D1) |
| `classcat` | npm | 5.0.5 | MIT | `package.json`, LICENSE.md | |
| `react-compiler-runtime` | npm | 1.0.0 | MIT | `package.json` only | The npm package has no LICENSE file |
| `d3-color` | npm | 3.1.1 | ISC | `package.json`, LICENSE | |
| `d3-dispatch` | npm | 3.0.2 | ISC | `package.json`, LICENSE | |
| `d3-drag` | npm | 3.0.1 | ISC | `package.json`, LICENSE | |
| `d3-ease` | npm | 3.0.2 | BSD-3-Clause | `package.json`, LICENSE | Not ISC, as REA-96 assumed. Comes in through `d3-transition` |
| `d3-interpolate` | npm | 3.0.2 | ISC | `package.json`, LICENSE | |
| `d3-selection` | npm | 3.0.1 | ISC | `package.json`, LICENSE | |
| `d3-timer` | npm | 3.0.2 | ISC | `package.json`, LICENSE | |
| `d3-transition` | npm | 3.0.2 | ISC | `package.json`, LICENSE | |
| `d3-zoom` | npm | 3.0.1 | ISC | `package.json`, LICENSE | |
| `@types/d3-color` | npm | 3.1.3 | MIT | `package.json`, LICENSE | Type definitions, dependency of `@xyflow/system` |
| `@types/d3-drag` | npm | 3.0.7 | MIT | `package.json`, LICENSE | Same |
| `@types/d3-interpolate` | npm | 3.0.4 | MIT | `package.json`, LICENSE | Same |
| `@types/d3-selection` | npm | 3.0.13 | MIT | `package.json`, LICENSE | Same |
| `@types/d3-transition` | npm | 3.0.9 | MIT | `package.json`, LICENSE | Same |
| `@types/d3-zoom` | npm | 3.0.9 | MIT | `package.json`, LICENSE | Same |

## Backend (PyPI)

Versions from `uv.lock`. Licenses from the installed distribution's metadata (`License-Expression`), which
the test re-reads; each distribution also ships its license text in `*.dist-info/licenses/`.

| Package | Registry | Version | License | Checked against | Note |
|---|---|---|---|---|---|
| `langgraph-checkpoint-postgres` | PyPI | 3.2.1 | MIT | metadata, LICENSE | The report checkpointer (M06 D13) |
| `psycopg` | PyPI | 3.3.9 | LGPL-3.0-only | metadata, LICENSE.txt | **Exception**, see [license-exceptions.md](license-exceptions.md) |
| `psycopg-binary` | PyPI | 3.3.9 | LGPL-3.0-only | metadata, LICENSE.txt | **Exception**, same entry. The wheel bundles native libraries |
| `psycopg-pool` | PyPI | 3.3.3 | LGPL-3.0-only | metadata, LICENSE.txt | **Exception**, same entry |
