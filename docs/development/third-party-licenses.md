# Third-party licenses

The licenses of the third-party packages the app ships, with their locked versions. The table rows
are the packages that need a note:

* the canvas packages M04 added (REA-96, deferred to the end of M06);
* the report checkpointer packages M06 added (REA-64; M06 Technical Decisions A17);
* the license exception and the platform-only package the M07 audit found (REA-99).

Every other runtime dependency was checked by the audit below and is on the allowlist.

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
| `regex` | PyPI | 2026.11.19 | Apache-2.0 AND CNRI-Python | metadata, LICENSE.txt | **Exception**, see [license-exceptions.md](license-exceptions.md#2-regex-apache-20-and-cnri-python). Through `tiktoken` (LiteLLM) |
| `tzdata` | PyPI | 2026.6 | Apache-2.0 | PyPI metadata (`License`) | Windows only (`sys_platform == 'win32'` in `uv.lock`); the test checks the installed metadata on Windows |

## Audit (M07-T08, REA-99, 2026-12-13)

Run with temporary tools, none of them a project dependency (M07 Technical Decisions D11). The gate is
the runtime dependency tree; dev tools are not shipped.

| Check | Command | Result |
|---|---|---|
| Python advisories | `uv export --no-hashes --format requirements.txt --no-emit-project`, then `uvx pip-audit -r <file> --disable-pip --no-deps` | Before: `filelock` 4.2.12 (30 advisories, fixed in 4.3.0) and `orjson` 3.13.0 (4, no fix). After the update to `filelock` 4.3.3: `orjson` only, accepted in M06 A19 (3.13.0 is still the latest release) |
| Python licenses | `uvx pip-licenses --python .venv/bin/python --from=mixed` | Outside the allowlist: `psycopg`, `psycopg-binary`, `psycopg-pool` (LGPL-3.0-only) and `regex` (Apache-2.0 AND CNRI-Python), both exceptions. Every other entry is an allowlisted license, written as a classifier name (for example "BSD License"), an `AND`/`OR` of allowlisted licenses, or the MIT text itself. `--python` matters: without it, `uvx` lists its own environment |
| npm advisories | `npm audit --omit=dev --audit-level=high` (in `frontend/`) | 0. A full `npm audit` lists one low finding in the dev-only `minimatch` |
| npm licenses | `npx license-checker-rseidelsohn@5.0.1 --production --excludePrivatePackages --onlyAllow "MIT;BSD-2-Clause;BSD-3-Clause;Apache-2.0;ISC;PSF-2.0;MPL-2.0"` | Pass: MIT 118, ISC 9, BSD-3-Clause 1. `--excludePrivatePackages` skips the app's own unpublished package (`UNLICENSED`). Version 5.0.1 is from 2026-05; a 6.0.0 release candidate followed in 2026-07, so the tool is maintained |

`pip-audit` and `npm audit` see packages only: the native libraries bundled inside `psycopg-binary` (see
[license-exceptions.md](license-exceptions.md)) are outside both.

## Release audit gate (M07-T09, REA-102)

`scripts/audit.sh` repeats the audit above on every CI run (the `audit` job) and by hand. It is not
part of `scripts/ci-local.sh`, because advisory data changes over time. The tools are pinned temporary
installs: `pip-audit` 2.10.1, `pip-licenses` 6.0.1 and `license-checker-rseidelsohn` 5.0.1. Only the
runtime dependency tree is checked (`uv export --no-dev`, a separate `uv sync --no-dev` environment for
the licenses, `npm --omit=dev`/`--production`).

* **Python advisories.** `pip-audit` reports no severity, so the gate fails on **any** finding that is
  not ignored, not only on high or critical ones. The only ignored IDs are the four `orjson` 3.13.0
  advisories accepted in M06 A19 (no fixed release when checked on 2026-12-14):

  | ID | Aliases |
  |---|---|
  | PYSEC-2026-4403 | CVE-2026-111182, GHSA-8w9h-qcf8-jg86 |
  | PYSEC-2026-4404 | CVE-2026-111186, GHSA-gxwc-9pfr-x84p |
  | PYSEC-2026-4405 | CVE-2026-111189, GHSA-xx49-6mph-j9xm |
  | PYSEC-2026-4406 | CVE-2026-120506, GHSA-x24x-6cph-g679 |

  The script passes these IDs to `pip-audit` only while the exported runtime tree pins exactly
  `orjson==3.13.0`, the version M06 A19 reviewed. After any change of `orjson` in the lock, the new
  version is audited without them. A new advisory, for `orjson` or any other package, fails the job
  until it is fixed or a human records its acceptance here and in the script. `tests/unit/test_audit_script.py` checks that every ignored ID
  is listed in this table.
* **Python licenses.** `scripts/check_licenses.py` reads `pip-licenses --from=mixed --format=json`.
  Every precise license statement of a package (an SPDX expression, a classifier naming one license such
  as "MIT License", or license text) must be on the allowlist; an SPDX `OR` needs one allowlisted choice.
  A **generic** classifier ("BSD License", "Apache Software License", "Python Software Foundation
  License", "Dual License") names no version or variant ("BSD License" also covers BSD-4-Clause), so it
  is ignored beside a precise statement and never proves a license by itself. A package with only generic
  classifiers passes only through a [license normalization](#license-normalizations) for its exact
  version and metadata. Any license outside the allowlist passes only if a PyPI row above is marked
  **Exception** for the same package, version and license, so a version bump of an exception needs a
  new review.
* **npm.** `npm audit --omit=dev --audit-level=high` fails on high or critical findings;
  `license-checker-rseidelsohn --onlyAllow` fails on any license outside the allowlist.

## License normalizations

Packages whose `pip-licenses` value consists of generic classifiers only. For each, the license was
verified by hand in the locked artifact (the wheel `uv` installs on Linux, as in the Docker image) or,
where the wheel ships no license file, in the upstream source at the released tag. A row covers exactly
that package, version and `pip-licenses` value: a new version or changed metadata fails the `audit` job
until someone verifies it again and updates the row. This is a normalization of metadata, not a license
exception; the verified license must be on the allowlist. Verified on 2026-12-14 (REA-102).

| Package | Version | `pip-licenses` value | Verified license | Verified against |
|---|---|---|---|---|
| `Jinja2` | 3.1.6 | `BSD License` | BSD-3-Clause | `jinja2-3.1.6.dist-info/licenses/LICENSE.txt`: the three-clause BSD text (Pallets) |
| `fastuuid` | 0.14.0 | `BSD License` | BSD-3-Clause | `fastuuid-0.14.0.dist-info/licenses/LICENSE`: the three-clause BSD text (Omer Katz) |
| `python-dateutil` | 2.9.0.post0 | `Apache Software License; BSD License; Dual License` | Apache-2.0 AND BSD-3-Clause | `python_dateutil-2.9.0.post0.dist-info/LICENSE`: Apache-2.0 for contributions after 2017-12-01, and the three-clause BSD text, which "applies to all code" |
| `tokenizers` | 0.23.3 | `Apache Software License` | Apache-2.0 | The wheel has no license file. Upstream `LICENSE` at tag `v0.23.3` of `huggingface/tokenizers`: Apache License 2.0. See the note below |

**`tokenizers` bundled Rust crates (open, needs human review).** The wheel is a compiled extension. Its
CycloneDX SBOM (`tokenizers-0.23.3.dist-info/sboms/tokenizers-python.cyclonedx.json`) lists 127
statically linked crates. Most are MIT, Apache-2.0 or a choice of them, but two have terms outside the
allowlist: one `Apache-2.0 WITH LLVM-exception` and one `(MIT OR Apache-2.0) AND Unicode-3.0`. Like the
native libraries of `psycopg-binary` ([license-exceptions.md](license-exceptions.md)), they are
invisible to `pip-licenses`, and V1 never redistributes them because each install downloads the wheel
from PyPI. This row normalizes only the `tokenizers` package's own license; whether the bundled crates
need a recorded exception is a human decision and is not taken here.
