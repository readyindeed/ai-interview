# License exceptions

Dependencies whose license is outside the allowlist of M07 Technical Decisions D11 (MIT, BSD-2-Clause,
BSD-3-Clause, Apache-2.0, ISC, PSF-2.0, MPL-2.0), each with the reason it is accepted. The packages and
their locked versions are in [third-party-licenses.md](third-party-licenses.md);
`tests/unit/test_license_notes.py` fails if a package listed there with another license has no entry here,
and when the bundled components of section 3 change.

This is the project's own record, not legal advice. The audit that produced it is M07-T08 (REA-99); its
commands and results are in [third-party-licenses.md](third-party-licenses.md#audit-m07-t08-rea-99-2026-12-13).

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

**Native libraries in `psycopg-binary`** (REA-99): the wheel bundles compiled libraries, each under its own
license. The Docker image installs the Linux wheel, `manylinux2014_x86_64` or `manylinux_2_28_aarch64` for
3.3.9; both hold the same set, in `psycopg_binary.libs/`:

| Library | Files | Upstream license (not on the allowlist unless noted) |
|---|---|---|
| PostgreSQL client | `libpq` | PostgreSQL License (permissive, BSD-like) |
| OpenSSL 3 | `libssl`, `libcrypto` | Apache-2.0 (allowlist) |
| MIT Kerberos | `libgssapi_krb5`, `libkrb5`, `libk5crypto`, `libkrb5support`, `libcom_err` (`.so.3`) | MIT-style Kerberos license |
| e2fsprogs | `libcom_err` (`.so.2`; CentOS 7 package 1.42.9) | MIT-style |
| OpenLDAP | `libldap`, `liblber` | OpenLDAP Public License 2.8 |
| Cyrus SASL | `libsasl2` (CentOS 7 package 2.1.26) | BSD-style with an attribution clause |
| keyutils | `libkeyutils` (CentOS 7 package 1.5.8) | LGPL-2.1-or-later |
| libxcrypt | `libcrypt` | LGPL-2.1-or-later |

The files come from the wheel listing and its `auditwheel` SBOM (which names the CentOS 7 packages above).
The licenses are the upstream projects' licenses, as published by them: the wheel ships no license text
for these libraries, so they were not read from the wheel. **Scope: source-only V1.** They are accepted under this exception for the same reason as psycopg itself,
and only for that distribution model: V1 distributes source only (GitHub plus Docker Compose, `AGENTS.md`
§10), and each install downloads the wheel unmodified from PyPI, so the project never redistributes the
libraries. **Distribution caveat:** a release that ships built images, wheels or other bundles would
redistribute them and would have to carry their license notices (and meet the LGPL terms of `keyutils`
and `libxcrypt`); this exception does not cover that.

`pip-audit` does not see these libraries, so advisories against them (for example in OpenSSL or Cyrus SASL)
are not covered by the audit. The pure-Python `psycopg` with a system libpq is the alternative; it is not
taken here (REA-99 open issue).

**Recorded:** REA-134 (M06 Technical Decisions A17; M07 Technical Decisions D11 names it the first exception).

## 2. regex: Apache-2.0 AND CNRI-Python

**Package:** `regex` 2026.11.19 (version in [third-party-licenses.md](third-party-licenses.md#backend-pypi)).
The license is the `License-Expression` of the installed distribution, `Apache-2.0 AND CNRI-Python`.
CNRI-Python is a permissive license, but it is not on the allowlist.

**Why the app needs it:** it is not a direct dependency. `tiktoken`, which LiteLLM uses to count tokens
locally (M03), requires it; the app cannot drop it without dropping LiteLLM's token counting.

**What the license text says** (`regex-2026.11.19.dist-info/licenses/LICENSE.txt`, as installed):

> This work was derived from the 're' module of CPython 2.6 and CPython 3.1, copyright (c) 1998-2001 by
> Secret Labs AB and licensed under CNRI's Python 1.6 license.
>
> All additions and alterations are licensed under the Apache 2.0 License.

The file continues with the full Apache License 2.0 and "Copyright 2020 Matthew Barnett".

**Notice obligations:** both licenses ask that redistributed copies keep their copyright and license
notices (Apache-2.0 section 4; the CNRI Python 1.6 license's notice condition). The project distributes
source only, and uv installs `regex` unmodified from PyPI with its `LICENSE.txt` in the distribution's
`licenses/` folder, so the notices travel with every install. No `regex` code is copied into the
repository. A release that ships a built image or bundle would have to keep that file.

**Recorded:** REA-99 (M07 Technical Decisions D11), approved by the developer on 2026-12-13.

## 3. tokenizers 0.23.3: two bundled Rust components

**Package:** `tokenizers` 0.23.3, the locked, unmodified PyPI wheel. Its own license is Apache-2.0
(normalized in [third-party-licenses.md](third-party-licenses.md#license-normalizations)). This exception
covers only two components compiled into that wheel, not `tokenizers` itself.

**Why the app needs it:** it is not a direct dependency. LiteLLM uses it for local token counting (M03),
like `regex` above.

**What the wheel contains:** `tokenizers` is a compiled Rust extension. It statically links 127 Rust crates
and lists them in a CycloneDX 1.5 SBOM, `tokenizers-0.23.3.dist-info/sboms/tokenizers-python.cyclonedx.json`.
The SBOM's license expressions put exactly two components outside the allowlist:

| Component (Cargo crate) | Version | SPDX expression in the SBOM | Outside the allowlist because |
|---|---|---|---|
| `target-lexicon` | 0.13.5 | `Apache-2.0 WITH LLVM-exception` | A license exception (`WITH`) changes Apache-2.0's terms |
| `unicode-ident` | 1.0.24 | `(MIT OR Apache-2.0) AND Unicode-3.0` | `Unicode-3.0` (the Unicode data license) is required beside the MIT or Apache-2.0 choice |

The same two components, at the same versions, are in each locked Linux wheel
(`cp310-abi3` and `cp314t`, `manylinux_2_17` x86_64 and aarch64; the Docker image installs a `cp310-abi3`
one), each checked against its `uv.lock` sha256, and in the macOS arm64 wheel, on 2026-12-14. Every other
component has an allowlisted license or a choice that includes one. The licenses are the SBOM's
declarations, not read from license texts: the wheel ships none for the crates.

**Rationale:** the same as for the native libraries of `psycopg-binary` (section 1). V1 distributes source only
(GitHub plus Docker Compose, `AGENTS.md` §10). Each install, including a local `docker compose build`,
downloads the wheel unmodified from PyPI, so the project never redistributes these components. Both
licenses are permissive. `pip-licenses` and `pip-audit` do not see them.

**Scope, exactly:** these two components at these versions, inside the unmodified `tokenizers` 0.23.3 wheel,
in source-only V1. It does **not** approve either license in general, any redistribution (a built image,
wheel or other bundle would have to carry their notices and needs a separate review), or any other version
of `tokenizers` or of the components. `tests/unit/test_license_notes.py` fails when `uv.lock` moves
`tokenizers` off 0.23.3, and when the installed wheel's SBOM has any other component outside the allowlist.

**Recorded:** REA-102, accepted on 2026-12-14 by the developer acting as PM (delegated authority).
