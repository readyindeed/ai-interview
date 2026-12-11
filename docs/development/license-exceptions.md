# License exceptions

Dependencies whose license is outside the allowlist of M07 Technical Decisions D11 (MIT, BSD-2-Clause,
BSD-3-Clause, Apache-2.0, ISC, PSF-2.0, MPL-2.0), each with the reason it is accepted. The packages and
their locked versions are in [third-party-licenses.md](third-party-licenses.md);
`tests/unit/test_license_notes.py` fails if a package listed there with another license has no entry here.

This is the project's own record, not legal advice. The full audit is M07-T08 (REA-99).

## 1. psycopg: LGPL-3.0-only

**Packages:** `psycopg`, `psycopg-binary`, `psycopg-pool` (versions in
[third-party-licenses.md](third-party-licenses.md#backend-pypi)). The license is the `License-Expression`
of each installed distribution.

**Why the app needs them:** the report workflow's LangGraph checkpointer (`langgraph-checkpoint-postgres`)
works only on psycopg 3 and its connection pool (M06 D13, approved under M00 D8). The rest of the app uses
asyncpg.

**How the app uses them:**

* They are ordinary PyPI dependencies in `pyproject.toml`, installed unmodified from PyPI by uv, at the
  versions in `uv.lock`.
* The app loads them at runtime with `import`: directly only in `backend/app/reports/checkpointer.py`
  (which `setup_checkpointer.py` uses), and indirectly through `langgraph-checkpoint-postgres`. No psycopg
  code is copied into the repository or modified.
* The project distributes source only (GitHub plus Docker Compose; no published images or packages,
  `AGENTS.md` §10). Each install, including a local `docker compose build`, downloads psycopg from PyPI,
  so the user can install a different compatible version.

**Native libraries in `psycopg-binary`:** the wheel bundles compiled libraries, each under its own license.
The macOS wheel of 3.3.9 has libpq, OpenSSL, Kerberos and OpenLDAP; the set depends on the platform, and the
Linux wheel the Docker image installs was not inspected. Their licenses are not reviewed here
(OpenLDAP's, for one, is not on the allowlist); that is part of the full audit in REA-99.

**Recorded:** REA-134 (M06 Technical Decisions A17; M07 Technical Decisions D11 names it the first exception).
