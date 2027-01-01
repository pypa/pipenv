# Publishing

`pipenv build` and `pipenv publish` build Python distributions and upload
them to a package index, without leaving pipenv. They are intended for
release maintainers and CI pipelines. This guide covers the full workflow,
credential handling, and the safety checks involved.

`pipenv build` delegates to the [PyPA `build`](https://build.pypa.io/) frontend,
and `pipenv publish` delegates to [Twine](https://twine.readthedocs.io/) —
both are invoked as subprocesses and are never vendored or imported into
pipenv itself. You need both tools available in the environment that runs
pipenv:

```bash
$ python -m pip install build twine
```

If either is missing, the command fails with an actionable error telling you
exactly what to install. Build and publish also run without a `Pipfile` and
without a virtualenv. Run them from the distribution project directory.
Neither command searches parent directories for a Pipfile or loads a project
`.env` file. Export any required variables in the calling environment.

## Quick start

```bash
$ pipenv build
$ pipenv publish --dry-run
$ pipenv publish
```

1. `pipenv build` builds an sdist and a wheel into `dist/` and records the
   result as the *saved selection*.
2. `pipenv publish --dry-run` validates the artifacts and shows exactly what
   would be uploaded, without uploading anything or touching the network.
3. `pipenv publish` asks for confirmation, then uploads.

## `pipenv build`

```bash
$ pipenv build [--wheel-only | --sdist-only] [--outdir DIR] [--no-isolation] [--json]
```

- By default, pipenv builds an **sdist** and then a **wheel from that
  sdist**, matching the default behavior of `python -m build`. `--wheel-only`
  and `--sdist-only` restrict the output (they are mutually exclusive).
- `--outdir DIR` sets the output directory (default: `dist/`).
- `--no-isolation` opts out of the isolated build environment; the project's
  build dependencies must then be preinstalled in the interpreter running
  pipenv.
- `--json` prints the build result (project, version, per-file size and
  SHA-256) as JSON on **stdout**. Diagnostics and logs go to **stderr**.
- The build backend is whatever the project declares in `pyproject.toml`;
  pipenv never hard-codes or replaces it. A sibling `Pipfile` is ignored —
  building never locks, installs, or reads dependency pins.

Builds stage into a temporary `<outdir>/.pipenv-build-*` directory and move
artifacts into place only after every artifact validates. Before anything
moves:

- If a staged artifact's target already exists with **different bytes**, the
  whole build is aborted and nothing is moved or replaced.
- If a staged artifact's target exists with **identical bytes**, it is
  silently replaced (rebuilding is idempotent for byte-identical output).
- Pre-existing files unrelated to the build are never touched.

Before starting a build, Pipenv discards the previous saved selection.
If it cannot remove that selection, it stops before invoking the backend.
Backend failures and validation errors leave existing artifacts untouched.
An I/O error during the final moves or cache write can leave new files in
the output directory without a saved selection.

## `pipenv publish`

```bash
$ pipenv publish [FILES ...] [--repository NAME | --repository-url URL]
                 [--config-file PATH] [--dry-run] [--skip-existing]
                 [--non-interactive] [--build] [--json]
```

### Selecting what to upload

- **Explicit paths**: `pipenv publish dist/pkg-1.0.tar.gz dist/pkg-1.0-py3-none-any.whl`
  publishes exactly the files you name. pipenv never globs `dist/` for you.
- **Saved selection**: with no positional arguments, `pipenv publish` uses
  the "last successful build" selection recorded by `pipenv build`. It is
  re-verified before upload (existence, size, SHA-256); if anything changed,
  the upload is refused and the problems are listed.
- Selected files must all belong to one release: the same normalized name
  and version. Mixed-version or duplicate-artifact selections are rejected.

### Where the saved selection lives

The saved selection is a small JSON state file at:

```text
$PIPENV_CACHE_DIR/publish/<sha256 of the resolved project directory>.json
```

(`PIPENV_CACHE_DIR` defaults to the platform user cache directory — the same
root pipenv uses for its other state). The file records the absolute paths,
sizes, SHA-256 digests, normalized name and version of each artifact, plus a
build timestamp. It is written atomically with mode `0600`.

Important properties:

- **Every `pipenv build` invalidates the selection.** A stale selection can
  never describe what a newer build produced.
- **It can only detect change, not prove provenance.** Verification re-checks
  the recorded digests at upload time, but a determined local modification
  between the check and Twine's read (a time-of-check/time-of-use race) is
  outside its threat model — as is a malicious local modification restored to
  match the recorded digest. For high assurance, inspect the files yourself,
  re-verify with e.g. `sha256sum`, and pass explicit paths after review.
- **There is deliberately no locking.** Two concurrent builds in one project
  race on the state file; last writer wins.

### Dry runs

`--dry-run` runs `twine check --strict` on the selected files and prints
what would be uploaded (target, release, files, digests), then exits 0 with
the message "Dry run: N file(s) would be uploaded to <target>. No files were
uploaded." It performs **no network access, no credential lookup, and no
backend execution**.

`--dry-run` is a pre-flight check, not a guarantee: it cannot guarantee the
repository will accept the upload (permissions, size limits, duplicate
releases, and metadata requirements are only enforced server-side). It also
does not weaken the requirement that `twine` be installed: `twine check
--strict` is the one external call a dry run makes, and it happens offline.

### TestPyPI promotion

A typical release uploads the same bytes first to TestPyPI, then to PyPI:

```bash
$ pipenv build
$ pipenv publish --repository testpypi --dry-run
$ pipenv publish --repository testpypi

# smoke-test the release from TestPyPI
$ pip install --index-url https://test.pypi.org/simple/ my-package

# promote the same artifacts to PyPI
$ pipenv publish --repository pypi
```

`--repository testpypi` and `--repository pypi` are built-in names that work
with no configuration at all. Because the saved selection is what gets
uploaded both times, both uploads ship the exact same bytes.

### Choosing the destination

Destination resolution, in order of precedence:

1. **Flags**: `--repository NAME` or `--repository-url URL` (mutually
   exclusive — passing both is an error).
2. **Environment**: `TWINE_REPOSITORY` or `TWINE_REPOSITORY_URL` (both set at
   once is an error, as is mixing a flag of one kind with an env var of the
   other kind).
3. **`.pypirc`**: looked up via `--config-file PATH`, then `TWINE_CONFIG_FILE`,
   then `~/.pypirc`.
4. **Default**: `https://upload.pypi.org/legacy/`.

Leave both destination variables unset to use the default PyPI destination.
If either variable is set to an empty or whitespace-only value, Pipenv exits
with code 2 before uploading, even when a destination flag is present.
This prevents an empty CI setting from sending a private release to PyPI.

Supported names with no configuration: `pypi` →
`https://upload.pypi.org/legacy/`, `testpypi` → `https://test.pypi.org/legacy/`.

Custom repository names must match the case of their sections in `.pypirc`. Use
`[distutils] index-servers` to declare the names:

```ini
[distutils]
index-servers =
    pypi
    testpypi
    internal

[pypi]
repository = https://upload.pypi.org/legacy/
username = __token__
password = <your-pypi-token>

[testpypi]
repository = https://test.pypi.org/legacy/
username = __token__
password = <your-testpypi-token>

[internal]
repository = https://packages.example.com/simple/
username = __token__
password = <your-internal-token>
```

The `[pypi]` and `[testpypi]` sections can contain just credentials.
An omitted `repository` uses the built-in URL. An explicitly empty URL is
an error. These built-in sections also work without a `[distutils]` block.
A section declared in `index-servers` but missing from the file, or a custom section without a
`repository` key, is a hard error that names the file and the section. A
config file that exists but cannot be parsed is a hard error too — pipenv
never silently falls back to PyPI. A name that resolves nowhere is an error
that names the consulted config path.

`--config-file` points at an alternate config file when you do not want
`~/.pypirc` to be consulted (useful in CI and for testing).

### HTTPS only

The final upload URL must use `https://`. The only exception is loopback
HTTP (`http://localhost`, `http://127.0.0.1`, `http://[::1]`), which is
allowed for local testing. Any other scheme, or `http://` to a non-loopback
host, is rejected before any network call.

Pipenv strips user information from direct URLs and prints a warning.
It rejects URLs containing query parameters and rejects embedded credentials
in a `.pypirc` repository URL because Twine reads that URL again at upload.
Use keyring, separate `.pypirc` fields, or `TWINE_*` environment variables.
Pipenv displays the destination as `scheme://host[:port]/path` without credentials.
The upload target is independent of the configured package index and
`default_source`. Pipenv never switches repositories after a failed upload.

### Credentials

Twine resolves credentials. After you confirm an interactive upload, answer
any credential prompts in the terminal. For automated releases, use
`--non-interactive` and configure credentials in advance.

Select a named repository with `--repository`
to use its `.pypirc` credentials. Direct URLs and the default destination
bypass named sections. Twine supports the following credential sources.

- **keyring** — `keyring` integrations for PyPI (e.g. `keyring` with a
  token stored via `keyring set -r https://upload.pypi.org/ __token__`).
- **`.pypirc`** — the `[pypi]` / `[testpypi]` / custom named sections shown
  above. Keep it outside the project; never commit it.
- **Environment variables** — `TWINE_USERNAME` / `TWINE_PASSWORD` (and
  `TWINE_REPOSITORY`, `TWINE_REPOSITORY_URL`, `TWINE_CONFIG_FILE`,
  `TWINE_NON_INTERACTIVE`).

Never put credentials in the project, in `Pipfile`, in command lines, or in
CI logs. See [Credentials](credentials.md) for general guidance on managing
secrets with pipenv. Credentials are never passed on the command line (Twine
reads them from the environment/keyring/config), and any `TWINE_*` values in
Twine's output are scrubbed before printing.

### `--skip-existing`

`--skip-existing` is honored **only** for uploads to `upload.pypi.org` and
`test.pypi.org`; anywhere else it is a usage error. It tells the index to
report already-present files as "skipped" instead of failing. A skipped file
is reported as skipped — it is **not** verified to be byte-identical to the
file already on the index, and it is never reported as "uploaded" or
"verified". If you need byte-identical assurance, compare digests yourself.

### Exit codes

| Code | Meaning |
|------|---------|
| `0` | Success — all files uploaded (or skipped via `--skip-existing`), or the dry run completed |
| `1` | Failure — `twine check` failed, the upload failed, a selected file changed before upload, `twine` is missing, or Twine's output could not be parsed |
| `2` | Usage/selection error — conflicting options, nothing selected, saved selection failed verification, bad repository configuration, insecure URL, `--skip-existing` for a non-PyPI host, or the confirmation prompt was refused/not available |

On upload failure the batch stops at the first failed file. Files already
attempted are reported **uploaded**, the failing file as **failed**, and the
files after it as **unattempted**. Pipenv never reruns the batch or
switches repositories. Twine may retry an individual file when the server
returns an HTTP 5xx error. A single file in the report can therefore
correspond to several upload requests. If Twine's output cannot be parsed at
all, every file is reported as failed.

### `--json` contract

With `--json`, the machine-readable payload goes to **stdout** and all logs,
progress, and the four-group upload report (uploaded / skipped / failed /
unattempted) go to **stderr**. The payload contains the target, source,
normalized name/version, and per-file `filename`, `path`, `kind`, `size`,
`sha256`. Nothing secret is ever included.

### `--build`

`pipenv publish --build` runs `pipenv build` first and then publishes the
freshly built artifacts in one invocation. It is a **local convenience** and
is deliberately restrictive:

- Rejected with exit code 2 when combined with `--dry-run` (a dry run must
  not build), positional paths (mutually exclusive), or `--non-interactive`
  (a combined build+publish runs project-controlled code and always requires
  an interactive confirmation). Pipenv also checks for a terminal before
  running any build code.
- Pipenv removes `TWINE_*` variables from the build environment. The backend
  can still access files and other environment variables available to your user.
- Because the backend executes project code, prefer separate jobs in CI.
- If the build fails, nothing is uploaded and the previously saved selection
  is discarded (as with any build).

The confirmation prompt for `--build` states that the build backend executed
project-controlled code and lists the exact files that will be uploaded.

## CI/CD guidance

Never publish from a routine test job. Use a two-job workflow where the
publish job is the only job with OIDC permission, and transfer artifacts
between jobs with the artifact actions:

```yaml
name: release

on:
  push:
    tags:
      - "v*"

jobs:
  build:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with:
          python-version: "3.12"
      - name: Install build tools
        run: python -m pip install pipenv build
      - name: Build distributions
        run: pipenv build --outdir dist
      - uses: actions/upload-artifact@v4
        with:
          name: dist
          path: dist/

  publish:
    needs: build
    runs-on: ubuntu-latest
    permissions:
      id-token: write   # OIDC trusted publishing; no long-lived password
    steps:
      - uses: actions/download-artifact@v4
        with:
          name: dist
          path: dist
      - name: Publish to PyPI
        uses: pypa/gh-action-pypi-publish@release/v1
        with:
          packages-dir: dist/
```

Notes:

- **Trusted publishing**: register the workflow as a trusted publisher on
  PyPI (owner/repository/workflow filename) instead of storing a token.
  Test it against TestPyPI first by pointing the action at TestPyPI (or by
  installing `twine` and running `pipenv publish --repository testpypi`).
- The `build` job runs without `id-token` permission; only the `publish`
  job gets it. Routine CI and test jobs must never publish.
- Port the same pattern to other CI systems by keeping the two phases
  separate: an unprivileged build job that produces `dist/`, then a job
  with release credentials that uploads exactly those bytes.
- Keep the human confirmation out of CI by using `--non-interactive` in the
  publish job (or `pypa/gh-action-pypi-publish`, which does the same job).
  Never use `--build` in CI; build in one job, publish in another.

For this repository's own release process (the `pypi_upload.yml` trusted
publishing setup, staging via `workflow_dispatch` against TestPyPI, and the
maintainer checklist), see `RELEASING.md`.

## Troubleshooting

**`build` or `twine` is missing.** Both commands fail with an actionable
error. Install them into the environment that runs pipenv:

```bash
$ python -m pip install build twine
```

**`no saved selection` / nothing to publish.** You ran `pipenv publish`
with no arguments in a project whose last build was invalidated (every
`pipenv build` invalidates it, and a failed build discards it). Run
`pipenv build` first, or pass explicit paths:
`pipenv publish dist/pkg-1.0-py3-none-any.whl dist/pkg-1.0.tar.gz`. When a
saved selection exists but fails verification, the error lists every
mismatched file and names the state file location.

**Mixed-version selection rejected.** All selected artifacts must belong to
one release (same normalized name and version). This holds for both explicit
paths and the saved selection — e.g. an old wheel left in `dist/` will not
be mixed into a new release unless you name it explicitly.

**Conflicting artifacts.** If a file about to be built has different bytes
than a pre-existing file in `dist/`, the build aborts and moves nothing.
Byte-identical pre-existing artifacts are silently replaced; unrelated
pre-existing files are never touched. If you hit the abort, remove or
rename the stale artifact in `dist/` and rebuild.

**Digest mismatch after editing `dist/` by hand.** `pipenv publish`
re-hashes every selected file immediately before upload. If you edited,
re-compressed, or regenerated anything after the build, the upload is
refused with the list of changed files. Rebuild (`pipenv build`) instead of
editing artifacts in place.

**`--skip-existing` refused.** It is only valid for
`upload.pypi.org`/`test.pypi.org`; on any other host it is a usage error.
There is no "skip" escape hatch elsewhere because silently skipping on an
unknown index could mask a mistaken target.

**Upload failed mid-batch.** Files before the failure are reported
uploaded, the failing file as failed, and the rest as unattempted.
Twine may have retried the failed file. Check which artifacts reached
the repository before resuming. On PyPI or TestPyPI, use `--skip-existing`
to skip files already present.
