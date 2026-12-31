# Supply Chain Security

Pipenv can inspect the dependencies recorded in your lock file and verify the
artifacts you actually ship or deploy. This page covers `pipenv sbom`,
`pipenv verify --artifacts`, `pipenv audit --locked`, and the opt-in policy
checks. SBOM generation and artifact checks work offline. Audits query an advisory service.

An SBOM describes the planned environment. Artifact verification checks bytes
against lock digests. Use `pipenv attest` to check the publisher separately.

## Verify a publisher

Install `pipenv[attest]` in the environment running Pipenv. This optional
extra provides Sigstore. The command queries PyPI by default and does not
modify the lock.

Pass `--publisher` for an exact-match signing identity URI (a GitHub Actions
or GitLab.com workflow URI), or omit `--publisher` to read expected
`[[packages.attestation-identities]]` from the project's `pylock.toml` (or
`--lockfile PATH`):

```bash
pipenv attest dist/* --publisher "$WORKFLOW_URI" --require-attestation --json
pipenv attest dist/* --lockfile pylock.toml --require-attestation --json
```

When reading locked identities from `pylock.toml`, Pipenv verifies GitHub and
GitLab.com certificates by OIDC issuer, repository and workflow (taking the
ref or commit digest from the certificate). Unsupported publisher kinds are
reported as `unverified`, never as `verified`. An explicit `--publisher`
always takes precedence as an exact-match override.

Reporting mode exits 0 after a completed check, even for absent or unverified
evidence. `--require-attestation` exits 1 if any file lacks a verified signing
identity and matching subject digest. `--require-slsa` (alias `--strict`)
additionally requires verified SLSA provenance for each file. Usage and
evaluation errors exit 2. The JSON report includes `schema_version` (1),
`files` with path, status and detail, and `counts`. Diagnostics go to stderr.

To record publisher identities claimed by the index in `pylock.toml` during
locking (and warn on relock when a package's publisher changes), enable
`record_attestation_identities = true` under `[pipenv]` in `Pipfile` or
`[tool.pipenv]` in `pyproject.toml`. Recorded identities are index claims from
lock time — they are not verified until `pipenv attest` checks the signatures.

## What is checked

| Command | What it checks | Network |
|---------|----------------|---------|
| `pipenv attest` | Publisher and signed artifact subject | Yes |
| `pipenv verify` (bare) | The `Pipfile.lock` is up to date with the `Pipfile` | No |
| `pipenv sbom` | Emits a CycloneDX SBOM of the locked dependencies | No |
| `pipenv verify --artifacts DIR` | Files in a wheelhouse against the recorded digests | No |
| `pipenv audit --locked` | Locked versions against a vulnerability advisory service | Yes (advisory service) |

The inventory commands accept `--lockfile PATH` (a `pylock.toml` or `Pipfile.lock`).
With `--lockfile` the project is not required; without it, Pipenv discovers
the project as usual. Lock and selection errors (unreadable file, malformed
lock, unknown category, target outside the lock's supported environments)
exit with code 2.

### Legacy lock limitation

A `Pipfile.lock` records **package-level digests only** — no filenames.
Verification against a `Pipfile.lock` therefore establishes *package-level
digest membership* only. At least one wheel compatible with the target must
match a recorded digest. A matching sdist or foreign wheel alone gives
`missing` (exit 1). The same rule applies to digest-only `pylock.toml` archives.

For `pylock.toml` wheels and sdists, Pipenv checks the recorded filename.
If the lock omits `name`, Pipenv uses the last component of the URL or path.
A missing compatible wheel with a usable digest still gives `missing` if
another artifact lacks hashes. An unevaluatable marker keeps the entry
`unverifiable` because its applicability is unknown.

## Target selection

When selected `Pipfile.lock` sections specify different sources, revisions or
markers for the same package, the inventory keeps those entries separate.
For a direct `file` URL, source policies and the SBOM use the file host.

`sbom` and `verify --artifacts` select the default groups recorded in pylock.toml
or the default section of Pipfile.lock. Pass `--all-groups` for a whole-lock
inventory or `--categories` for a specific selection. Locked audits continue
to check all categories by default.

Both commands evaluate markers and wheel compatibility with the existing
project interpreter, falling back to the interpreter running Pipenv when
there is no project environment. Use `--target-python PATH` to select a
trusted interpreter explicitly, including outside a project.

## Exit codes

All supply-chain commands use the same exit-code table:

| Code | Meaning | Examples |
|------|---------|----------|
| `0` | Success | all checks ran and passed |
| `1` | A check ran and found violations | missing or mismatched wheel, policy violation, attestation unverified under `--strict` |
| `2` | Usage error or incomplete evaluation | bad flags, unknown config key, unreadable lock, unknown category selected, unverifiable evidence under `--strict`, network failure in the attestation command |

Lock and selection errors (malformed `pylock.toml`, unknown category,
environment mismatch) map to exit code 2, never 1.

## `pipenv sbom`

Emits a CycloneDX **1.6** JSON document of the locked dependencies for the
current interpreter. The document is deterministic: no timestamps, no serial
number, stable ordering, and no `dependencies` edges (the lock records no
dependency relationships). Diagnostics go to stderr; the document goes to
stdout, or to `--output-file PATH` which is written atomically (on any
failure no file is created or overwritten).

Per component:

- `purl` is `pkg:pypi/<name>@<version>`.
- `hashes` carries every recorded digest using the CycloneDX algorithm for
  sha256 / sha384 / sha512.
- `pipenv:source` property: `<kind> <host>` (host only — userinfo, path and
  query are never emitted; `editable` sources report `editable`, `path`
  sources report `path <basename>`). Absolute local paths never appear.
- `pipenv:evidence` property: comma-separated unverifiable reasons, only
  present when the entry has them.
- If any entry has unverifiable evidence, one BOM-level
  `metadata.properties` entry `pipenv:evidence-gaps` is set to the number of
  affected components.

The SBOM describes the **planned environment**, i.e. what the lock records
for the target interpreter — not the installed state, and not proof of
origin.

```bash
# SBOM to stdout
pipenv sbom --lockfile pylock.toml

# SBOM to a file, atomically
pipenv sbom --lockfile pylock.toml --output-file sbom.json

# Fail (exit 2, nothing written) if any entry has unverifiable evidence
pipenv sbom --lockfile pylock.toml --strict
```

### Options

| Option | Description |
|--------|-------------|
| `--lockfile PATH` | Read this lock file (`Pipfile.lock` or `pylock.toml`) instead of the project lock; works without a project. Format is detected by extension with a content sniff fallback. |
| `--categories CATEGORIES` | Space/comma-separated list of dependency categories to include. |
| `--extras EXTRAS` | Comma/space-separated list of extras to select (read from `pylock.toml`; unknown names are an error). |
| `--output-file PATH` | Write the SBOM to `PATH` atomically instead of stdout. |
| `--strict` | Emit nothing and exit 2 when any locked entry has unverifiable evidence. |
| `--allow-source SOURCE` | Allow a package source as `scheme://host[/path-prefix]` (repeatable). Overrides the configured allow-source list. |
| `--require-immutable-refs` | Require VCS references to be full commit SHAs; branch and tag refs are treated as mutable. |
| `--require-hashes` | Require a usable recorded digest (sha256/sha384/sha512) for every recorded artifact. |

With `--strict`, entries with unverifiable evidence (editable installs,
mutable VCS refs, missing digests, unevaluatable markers, unsupported digest
algorithms, unparseable recorded filenames) cause exit code 2 and **no
output is written** — not to stdout, not to `--output-file`. Without
`--strict`, the SBOM is emitted with the evidence-gap properties set and a
per-entry warning on stderr.

## `pipenv verify --artifacts`

Verifies a wheelhouse (a directory of wheels) against the locked
dependencies. This is a **wheel-only** check: an sdist alone never satisfies
a requirement, and it is reported as `missing` with the message "no wheel
recorded (sdist-only entry)".

```bash
pipenv verify --artifacts dist/wheels --lockfile pylock.toml
```

Behavior:

- Only the **top level** of the directory is scanned; subdirectories are
  ignored.
- For each selected entry, at least one *compatible* recorded wheel must
  verify. The wheel filename must identify the locked distribution and,
  when pinned, its version. Names are normalized and versions are compared
  under PEP 440. The bytes must match every usable digest recorded for
  that file. Compatibility follows
  PEP 425 / pip semantics: a wheel is compatible when at least one of its
  tag triples appears in the target interpreter's `sys_tags()`.
- A present but foreign-platform wheel is still hash-checked, but counts
  toward neither satisfaction nor failure; an entry whose recorded wheels are
  all foreign-platform reports `not-applicable` and does not fail the check.
- Every recorded digest of every recorded artifact of the selected release is
  checked — not just sha256, and not just the file that satisfied the entry.
- Symlinks that escape the wheelhouse directory are rejected (exit 1).
- Legacy `Pipfile.lock` entries (no recorded filenames) match by
  package-level digest membership and are reported as such — never as
  filename verification.
- Files that fail wheel-filename parsing are reported as `invalid`;
  parseable files that no selected entry records are reported as
  `unrelated`. Both are warnings by default and fail under `--strict`.
- `--strict` also fails (exit 2) when any entry has unverifiable evidence.
  When both a hard failure and a strict unverifiable gap exist, exit code 2
  wins.

Exit codes: `0` = nothing failed; `1` = a missing, mismatched,
filename-mismatched, or rejected file, or unrelated/invalid files under
`--strict`; `2` = usage error or incomplete evaluation (e.g. `--strict` with
unverifiable evidence). Foreign-platform-only entries are `not-applicable`
and do not fail the check.

`pipenv verify --artifacts` needs `--lockfile` only outside a project;
inside a project it uses the project lock. The wheelhouse directory is
never modified. Like `sbom`, it also accepts `--lockfile PATH`,
`--categories CATEGORIES` and `--extras EXTRAS` to select what to check,
plus the policy flags (`--allow-source`, `--require-immutable-refs`,
`--require-hashes`) and `--strict`.

## `pipenv audit --locked` and `--lockfile`

`pipenv audit --locked` audits the versions recorded in the lock instead of
installed distributions. `--lockfile PATH` audits an explicit lock file and
works **without a project**:

```bash
pipenv audit --locked --lockfile pylock.toml
```

Notes:

- Outside a project, pip-audit is probed with the current interpreter and is
  **not** auto-installed; if it is missing, the command exits with code 2
  and a message naming pip-audit.
- `--lockfile` takes precedence over `--locked`; both work together.
- `--fix` is rejected with `--lockfile` (there is no project to re-lock),
  exit code 2.
- Without a project, the `[pipenv] audit_ignore` configuration is ignored;
  only CLI `--ignore` is honored.
- `--require-hashes` fails the audit if any selected pin lacks hashes;
  `--no-deps` (`--disable-pip`) sends exact pins without hashes.
- Selection, parse and environment errors exit 2.

## Policy checks

An opt-in policy layer can require specific properties of locked
dependencies. Policy is enforced by `sbom` and `verify --artifacts` (not by
`audit --locked` or by bare `pipenv install`). Policy is **off by
default**; when off, behavior is unchanged.

Configure it in `pyproject.toml`:

```toml
[tool.pipenv.supply-chain]
allow-source = ["https://pypi.org/simple", "https://packages.example.com/simple"]
require-immutable-refs = true
require-hashes = true
```

or in the `Pipfile`:

```toml
[pipenv.supply-chain]
allow-source = ["https://pypi.org/simple"]
require-immutable-refs = true
```

`allow-source` entries are `scheme://host[/path-prefix]`. Matching is
case-insensitive for scheme and host; the host matches exactly or as a
dot-boundary subdomain (`pypi.org` matches `files.pypi.org` but not
`notpypi.org`); the path matches as a segment-boundary prefix. A `git+`
prefix and scp-style `git@host:path` refs are normalized before matching. An
explicit port in the allowlist entry must match the source port.

- `allow-source` — array of allowed source prefixes. An empty/absent list
  allows all sources.
- `require-immutable-refs` — boolean. VCS entries whose ref is not a full
  40- or 64-hex commit SHA are violations (`mutable-ref`). Branch and tag
  names are always mutable. Editable VCS dependencies are subject to both
  source and revision checks. Local editable directories remain exempt.
- `require-hashes` — boolean. Every entry needs at least one *usable*
  recorded digest (sha256/sha384/sha512) on every recorded wheel/sdist;
  for entries with no recorded artifacts, the entry-level digest set must
  contain one. SHA-256, SHA-384 and SHA-512 require exactly 64, 96 and 128
  hexadecimal characters respectively. Malformed digests are flagged as
  evidence gaps and omitted from SBOM hashes.

CLI flags beat configuration; the Pipfile section beats `pyproject.toml`:

| Flag | Description |
|------|-------------|
| `--allow-source SOURCE` | Repeatable; overrides the configured allow-source list |
| `--require-immutable-refs` | Same as the config key |
| `--require-hashes` | Same as the config key |

Unknown keys in the config section are an error that lists the valid keys
(exit code 2). Pipenv validates value types; wrong types are also exit
code 2.

All violations are reported (never fail-fast); the command exits 1. Policy
is evaluated before any output is produced.

## CI example: wheelhouse gate

Commit `pylock.toml` to the repository and gate releases on the wheelhouse:

```yaml
name: wheelhouse-gate
on: [push, pull_request]
jobs:
  verify:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with:
          python-version: '3.12'
      - name: Install pipenv
        run: pip install pipenv
      - name: Build wheels
        run: pip wheel --no-deps -r requirements.txt -w dist/wheels
      - name: Verify wheelhouse
        run: pipenv verify --artifacts dist/wheels --lockfile pylock.toml
```

`pylock.toml` in the repository is the source of truth for the check: the
wheels in `dist/wheels` must match the digests recorded in the lock. The
step exits non-zero if any recorded wheel is missing, mismatched, or fails
the recorded digests.

## What is not checked (yet)

- **Offline checks.** Only SBOM generation and wheel checks run offline.
- **Wheelhouse contents.** An sdist alone cannot satisfy a wheel requirement.
- **Target selection.** Use an available Python interpreter. Arbitrary foreign
  platform simulation is unsupported.
- **No filename verification for `Pipfile.lock`.** Legacy locks record
  package-level digests only.
- **No reproducible-build proof.** A passing check does not mean an sdist
  builds the same wheel.
- **Non-goals of strict mode.** `--strict` turns *incomplete evidence* into
  exit code 2; it does not make the SBOM attest provenance.
