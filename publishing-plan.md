# Plan: `pipenv build` and `pipenv publish` (per docs/dev/publishing-prd.md)

**Generated**: 2026-12-25 (revised after subagent review)

## Overview

Implement the 2027 publishing roadmap item: two new subcommands, `pipenv build`
and `pipenv publish`, plus supporting machinery, tests, docs, and the adoption
changes for pipenv's own release workflow.

Scope decisions (confirmed with maintainer):

- All PRD increments are in scope: **Build**, **Preview**, **Upload**, and
  **Adoption** (TestPyPI promotion docs, PyPA publishing action docs, and the
  `pypi_upload.yml` trusted-publisher switch gated on manual PyPI registration).
- Build and upload tools (`build`, `twine`) are **explicitly provisioned
  tools invoked via subprocess** — never vendored, never imported. When they
  are missing, fail with an actionable error. No new pipenv dependencies.
- The "last successful build" selection is stored in
  `PIPENV_CACHE_DIR/publish/<sha256(resolved absolute project_directory)>.json`
  (same `user_cache_dir("pipenv")` root used by the manifest cache).
- `pipenv publish --build` is in scope, rejected together with `--dry-run` or
  explicit paths.
- No new pipenv dependencies are added anywhere, including test extras; CI
  installs `build`/`twine` ad hoc (see T9/T12).

Key PRD constraints honored throughout:

- Build backend is whatever the project declares (setuptools, hatchling,
  flit-core, poetry-core, ...). Never hard-code setuptools.
- Never initialize a manifest, never relock, never convert locked pins into
  package metadata. A buildable project with a sibling Pipfile is built as-is;
  the sibling Pipfile is ignored, not processed.
- Never implicitly glob `dist/`; selection is explicit paths or the saved
  build selection only.
- Never derive the upload target from the configured pip index /
  `default_source`; never fall back to another index after an upload error.
- Never log, persist or display secrets. Credentials go through Twine
  (keyring / `.pypirc` / env / prompt) only.
- Dry run = `twine check --strict` + report only; **zero** network access,
  zero credential lookup, zero backend execution.

## Prerequisites

- `pipenv` dev checkout (this repo), Python ≥ 3.11.
- For running the new commands: `python -m pip install build twine` in the
  environment that runs pipenv (NOT added to `dependencies`; documented in
  docs and in error messages).
- For tests: existing `tests/` harness; fixtures add local package sources.
  `build` and `twine` must be importable in the test env for the integration
  tests; otherwise those tests skip loudly (see T9).
- PyPA docs already consulted: `build` (how-to/basic-usage, cli), `twine`
  (commands, `.pypirc`, keyring, env vars). No Context7 available in this
  environment; `webfetch` was used instead.

## CLI surface (target UX)

```console
$ pipenv build [--wheel-only | --sdist-only] [--outdir DIR] [--no-isolation]
              [--json]
$ pipenv publish [FILES ...] [--repository NAME | --repository-url URL]
                 [--config-file PATH] [--dry-run] [--skip-existing]
                 [--non-interactive] [--build] [--json]
```

- `build` defaults to isolated sdist → wheel-from-sdist (PyPA `build`
  default). `--wheel-only` passes `--wheel`, `--sdist-only` passes `--sdist`,
  `--outdir DIR` sets the final output dir (default `<project>/dist`).
  Human output lists each artifact with size + sha256; `--json` prints the
  same data as JSON on **stdout** (human/log chatter goes to **stderr**).
- `publish` with no positional paths uses the saved build selection. With
  positional paths it uses exactly those files (never globs).
- `--repository` is a **name** resolved via twine (built-in `pypi`/`testpypi`,
  env, or `.pypirc`); `--repository-url` is a direct URL. Mutually exclusive;
  conflict is a hard error.
- `--skip-existing` is only honored for the PyPI/TestPyPI hosts
  (`upload.pypi.org`, `test.pypi.org`); anywhere else it is a hard error.
- `--non-interactive` required for CI; without it, upload asks for
  confirmation and aborts on non-TTY stdin.
- Exit codes everywhere: `0` success; `1` failure (upload/check/build);
  `2` usage/selection errors (bad flags, empty selection, conflicting
  options, selection verification failure, prompt refused/EOF).

## Dependency Graph

```
T1, T2, T3            (no dependencies — Wave 1)
T4 depends on T1, T2, T3
T5 depends on T1, T2, T3
T6 depends on T4, T5
T7 depends on T4, T6
T8 depends on T6, T7
T9 depends on T4, T6, T7
T10 depends on T7 (docs cover T6/T7 behavior)
T11 depends on T10
T12 depends on T8, T9, T10, T11
```

## Tasks

### T1: Distribution metadata + validation helpers
- **depends_on**: []
- **location**: `pipenv/utils/distributions.py` (new), `tests/unit/test_distributions.py`
- **description**:
  - `DistributionInfo` dataclass: `path`, `filename`, `kind` (`wheel`|`sdist`),
    `name` (original), `normalized_name` (`packaging.utils.canonicalize_name`
    via `pipenv.patched.pip._vendor.packaging`), `version` (normalized via
    `packaging.version.Version`), `size`, `sha256`.
  - Wheel: read `*.dist-info/METADATA` from the zip via `zipfile`.
    Sdist: read `PKG-INFO` from a top-level dir inside `.tar.gz`/`.zip` via
    `tarfile`/`zipfile`, **member-by-member reads only — never `extractall`**.
    `.tgz` is **rejected** (unsupported) — or explicitly normalized by the
    caller before validation; the validator itself accepts exactly
    `.tar.gz`, `.zip`, and `.whl`. Parse metadata with stdlib `email.parser`.
  - Cross-check filename vs. metadata when parseable
    (`packaging.utils.parse_wheel_filename` / `parse_sdist_filename` from the
    vendored packaging). Any `InvalidWheelFilename`/`InvalidSdistFilename`
    or `Version(...)` failure → raise `DistributionError` (hard error), never
    a traceback. Metadata is authoritative for name/version; mismatch with a
    parseable filename is also a hard error.
  - `inspect_distribution(path) -> DistributionInfo`;
    `validate_selection(files)` enforcing: non-empty list (empty → hard
    error "nothing selected"); every file exists; no duplicate paths or
    duplicate basenames; all artifacts share one normalized `(name, version)`
    (mixed-release rejection); each artifact is a valid wheel or sdist.
  - `sha256_file(path)` streaming helper.
- **validation**: unit tests cover wheel, sdist (.tar.gz), sdist (.zip),
  dynamic-version metadata (version present only in METADATA/PKG-INFO),
  rejection of invalid filenames/versions, mixed-version set rejected,
  duplicate basename rejected, corrupt metadata rejected, empty selection
  rejected. `pipenv` imports without `build`/`twine` installed (helpers are
  stdlib + vendored packaging only).
- **status**: Completed
- **log**: Added `pipenv/utils/distributions.py` (stdlib + vendored
  `packaging` only): `DistributionInfo` dataclass, `inspect_distribution()`
  (wheel METADATA via `zipfile`; sdist `PKG-INFO` member-by-member from
  `.tar.gz`/`.zip`, never `extractall`; `.tgz` rejected), filename<->metadata
  cross-check via `parse_wheel_filename`/`parse_sdist_filename` with hard
  `DistributionError` on any mismatch or parse failure, `validate_selection()`
  (non-empty, existence, duplicate path/basename, single normalized
  `(name, version)`), and streaming `sha256_file()`. `DistributionError`
  raised for all failure modes - never a traceback. Unit tests in
  `tests/unit/test_distributions.py` (30 tests) cover wheel, sdist
  (.tar.gz/.zip), dynamic-version metadata, invalid filenames/versions,
  mixed-release rejection, duplicate basename/path rejection, corrupt
  archives/metadata, and empty selection. `pipenv` imports the module
  without `build`/`twine` installed. Validation:
  `pipenv run python -m pytest tests/unit/test_distributions.py -q` (30
  passed) and `-k distribution` over tests/unit (41 passed).
- **files edited/created**:
  - `pipenv/utils/distributions.py` (new)
  - `tests/unit/test_distributions.py` (new)

### T2: Build-selection state store
- **depends_on**: []
- **location**: `pipenv/utils/build_state.py` (new), `tests/unit/test_build_state.py`
- **description**:
  - Path: `Path(project.s.PIPENV_CACHE_DIR) / "publish" /
    f"{sha256(str(project_dir))}.json"` where `project_dir =
    Path(project.pipfile.project_directory).resolve()` (works without a
    Pipfile via the cwd fallback already in `Pipfile.project_directory`;
    consistent `resolve()` semantics everywhere — no `abs()`/`resolve()` mix).
  - `mkdir(parents=True, exist_ok=True)` on the `publish/` dir before first
    write; state file written with mode `0o600`.
  - Schema v1: `{ "schema": 1, "project_directory": str, "built_at": iso8601,
    "name": str, "version": str, "files": [ {path, filename, kind, size,
    sha256} ] }`. Absolute paths only.
  - API: `load_selection(project_dir)`, `write_selection(project_dir, infos)`,
    `invalidate(project_dir)` (unlink, `missing_ok=True`), `selection_path(project_dir)`.
    Atomic write (tempfile + `os.replace`), mirroring `ParsedManifestCache`.
    Corrupt/unreadable state → treated as "no selection" with a warning,
    never a crash.
  - `verify_selection(sel)` re-checks existence + size + sha256 of every
    recorded file and returns `(ok, problems)`.
  - Document the known race (two concurrent builds in one project) in the
    module docstring; last-writer-wins is accepted and noted as
    out-of-scope to fix (no lockfile).
- **validation**: unit tests: round-trip, invalidation, corrupt JSON,
  digest-mismatch detection, `publish/` dir missing at first write, key
  stability across cwd changes, `0o600` mode.
- **status**: Completed
- **log**: Implemented `pipenv/utils/build_state.py` with the schema-v1
  state store (`load_selection` / `write_selection` / `invalidate` /
  `selection_path` / `verify_selection`). `cache_dir` keyword argument
  defaults to `None` (resolved via `pipenv.environments.Setting().PIPENV_CACHE_DIR`,
  matching how `prefetch.py` reads `project.s.PIPENV_CACHE_DIR`); tests pass
  `cache_dir=tmp_path` or monkeypatch `PIPENV_CACHE_DIR`. Atomic write via
  tempfile + `os.replace` (mirrors `ParsedManifestCache`), `publish/` dir
  created on first write, state file mode `0o600`. Corrupt/unreadable state
  warns (`warnings.warn`, `stacklevel=2`) and returns `None`. State key is
  `sha256(str(resolved project_dir))` so it is cwd-independent; paths stored
  absolute. Race (concurrent builds, last-writer-wins, no lockfile)
  documented in the module docstring as accepted/out-of-scope. 22 unit tests
  green via `pipenv run python -m pytest tests/unit/test_build_state.py -x -q`;
  ruff + black clean (line length 90). `write_selection` duck-types `infos`
  entries (attributes or mappings) carrying `path`/`filename`/`kind`/`size`/
  `sha256` plus shared `name`/`version` from the first entry; empty selection
  raises `ValueError`. T4/T5 call sites may assume this exact signature.
- **files edited/created**: `pipenv/utils/build_state.py` (new),
  `tests/unit/test_build_state.py` (new)

### T3: CLI wiring for `build` and `publish` + tool probe
- **depends_on**: []
- **location**: `pipenv/cli/options.py`, `pipenv/cli/command.py`,
  `pipenv/utils/publish_tools.py` (new)
- **description**:
  - New parsers `build` and `publish` in `build_parser()` following the
    existing `add_help=False` + explicit `-h/--help` pattern:
    - `build`: `--wheel-only`, `--sdist-only` (reject both together at the
      pipenv level with a clear error), `--outdir DIR` (default `dist`),
      `--no-isolation`, `--json`, `-h/--help`.
    - `publish`: positional `paths` (`nargs="*"`), `--repository`,
      `--repository-url` (pipenv-level mutual exclusion, error not argparse
      group, consistent with existing CLI style), `--config-file PATH`,
      `--dry-run`, `--skip-existing`, `--non-interactive`, `--build`,
      `--json`, `-h/--help`.
  - `_DISPATCH` entries `"build"` / `"publish"`; `cmd_build` / `cmd_publish`
    in `command.py` that lazily import the routines and call them. These are
    thin wrappers; the routines never edit `cli/command.py` (so T4–T7 can run
    without touching it). Exit codes per the CLI-surface table above.
  - No `require_pipfile`-style gating exists in this codebase; instead note
    that both commands run without a Pipfile and without a virtualenv — this
    works because `Project(chdir=True)` falls back to cwd when no Pipfile
    exists (`pipenv/utils/pipfile.py`). Add a code comment to that effect.
    Running under `pipenv` inside a virtualenv triggers the usual
    `warn_in_virtualenv` notice, which is acceptable and unchanged.
  - `pipenv/utils/publish_tools.py`: `require_tool(module: str, purpose: str)`
    → probes `sys.executable -m <module> --version` (import check) and
    raises `ToolUnavailableError` with an actionable message
    (`python -m pip install build` / `python -m pip install twine`), or
    `shutil.which("twine")` fallback for the entry-point form. Never
    auto-installs.
- **validation**: `pipenv build --help` / `pipenv publish --help` render;
  unknown flags error; both commands dispatch and fail with the actionable
  error when `build`/`twine` are absent (test by running with a PATH/env
  that hides them); `pipenv build` works from a directory with no Pipfile.
- **status**: Completed
- **log**: Added `build`/`publish` subparsers via `_add_build_subparser()` /
  `_add_publish_subparser()` (same `add_help=False` + explicit `-h/--help`
  pattern as the other subcommands). `cmd_build`/`cmd_publish` in
  `cli/command.py` do pipenv-level mutual exclusion (`--wheel-only` +
  `--sdist-only`; `--repository` + `--repository-url`) with `err.print` +
  `sys.exit(2)`, then lazily `importlib.import_module("pipenv.routines.build")`
  / `("pipenv.routines.publish")` and call `do_build(args, state)` /
  `do_publish(args, state)` — T4/T5 implement those callables; both take the
  parsed argparse namespace and the `State` and return an int exit code,
  which the wrappers pass to `sys.exit()`. Call signature (consumed by T4/T5):
  `do_build(args, state) -> int` / `do_publish(args, state) -> int`; args
  carries `wheel_only`, `sdist_only`, `outdir`, `no_isolation`, `json` (build)
  and `paths`, `repository`, `repository_url`, `config_file`, `dry_run`,
  `skip_existing`, `non_interactive`, `build`, `json` (publish). If the
  routine module does not exist yet, the wrapper prints a one-line
  "not available in this installation yet" error and exits 1 (ModuleNotFoundError
  with a non-matching `.name` is re-raised). `pipenv/utils/publish_tools.py`
  adds `require_tool(module, purpose)` and `ToolUnavailableError`;
  `require_tool` probes `sys.executable -m <module> --version` first, then
  falls back to `shutil.which(module)` + `--version`, never installs, and
  returns the winning command prefix (e.g. `[sys.executable, "-m", "build"]`
  or `["/path/to/twine"]`). Mutual exclusion exits 2 per the CLI-surface
  table. Both commands run without a Pipfile/virtualenv (Project(chdir=True)
  cwd fallback); no `require_pipfile` gating added. Verified: `build --help` /
  `publish --help` render (in-tree and from a Pipfile-less cwd), unknown
  flags exit 2, both mutual-exclusion pairs exit 2, `pipenv build` from a
  Pipfile-less directory exits 1 with the “not available yet” message in this
  pre-T4 tree. 11 unit tests in `tests/unit/test_cli_build_publish.py`
  (help rendering, mutual exclusion, parse defaults, `require_tool` probe
  fallback + missing-tool error); `pytest -k "build or publish"` → 86 passed.
  Note: no news fragment added per task instructions (explicit file list).
- **files edited/created**: `pipenv/cli/options.py`, `pipenv/cli/command.py`,
  `pipenv/utils/publish_tools.py` (new),
  `tests/unit/test_cli_build_publish.py` (new)

### T4: `pipenv build` — routine implementation
- **depends_on**: [T1, T2, T3]
- **location**: `pipenv/routines/build.py` (new) only — NOT `cli/command.py`
- **description**:
  1. Resolve project dir via `project.pipfile.project_directory` (cwd fallback).
  2. `invalidate()` the saved selection immediately; on build failure the
     user is told in the error message that the saved selection was
     discarded (PRD: "Invalidate the previous selection when a new build
     starts").
  3. Create staging as a **sibling of the output dir**:
     `<outdir>/.pipenv-build-<random>` (same filesystem as the final
     destination, so `os.replace` is atomic). `mkdir` requires the outdir's
     parent to be writable — if not, fail with a clear message before
     running anything. Create outdir if missing. Sweep stale
     `.pipenv-build-*` directories in the outdir before starting (best
     effort); always `rmtree` staging in `finally`.
  4. Run `subprocess.run([sys.executable, "-m", "build", *flags, "--outdir",
     staging], cwd=project_dir)`. Flags: default → no format flags (PyPA
     default = sdist → wheel-from-sdist); `--wheel-only` → `--wheel`;
     `--sdist-only` → `--sdist`; `--no-isolation` → `--no-isolation`.
     Build subprocess env is scrubbed of **all** `TWINE_*` variables
     (not just PASSWORD/USERNAME) — upload credentials must never flow into
     a build backend that executes project code.
  5. Non-zero exit → fail; output dir untouched; nothing recorded. (Covers
     broken sdists: default build fails, `dist/` not modified.)
  6. Inspect staged artifacts (T1); validate name/version.
     **Before moving anything**: if any staged file's target name in the
     outdir already exists with **different bytes**, abort the whole move and
     report every conflict (nothing is replaced). If target exists with
     identical bytes, it is simply replaced (no error). Unrelated pre-existing
     files are never touched or reported.
  7. Move staged files into outdir (`os.replace` — same fs).
  8. Re-inspect moved files (digests), `write_selection()`.
  9. Human output lists `filename  size  sha256` per file + normalized
     name/version; `--json` emits the same as JSON on **stdout**; logs go to
     stderr.
  - Behavior is independent of any Pipfile/lockfile: building never locks,
    installs, or reads dependency pins. `sys.executable` (the interpreter
    running pipenv) is the build frontend; `--no-isolation` expects build
    deps preinstalled there. A sibling Pipfile is ignored entirely.
- **validation**: setuptools fixture, hatchling fixture, dynamic-version
  fixture (attr-based, no VCS dependency), all build; wheel installs into a
  clean venv and imports; broken-sdist fixture exits non-zero, `dist/`
  untouched/absent; `--outdir` respected; unrelated pre-existing file in
  `dist/` preserved; stale `.pipenv-build-*` dirs cleaned; state file
  written and re-read; byte-identical pre-existing artifact replaced without
  error; different-bytes conflict aborts the whole move.
- **status**: Completed
- **log**: Added `pipenv/routines/build.py` with `do_build(args, state) -> int`
  (exit 0 success / 1 build or validation failure / 2 usage errors, e.g.
  `--wheel-only` + `--sdist-only`). Staging is `<outdir>/.pipenv-build-<random>`
  (same filesystem as the output dir; `os.replace` move), stale staging dirs
  are swept best-effort, and the staging tree is always removed in `finally`.
  The output directory is created up front (clear error before running
  anything if that fails) and stale staging dirs are swept before the build
  starts. The saved selection is invalidated immediately at build start; every failure
  path reports that the saved selection was discarded. The build subprocess
  runs as `[sys.executable-or-probed `build` prefix, *flags, --outdir staging]`
  with `cwd=<project_dir>` and all `TWINE_*` variables scrubbed from the env;
  build stdout is routed to stderr so `--json` stdout stays clean. Staged
  artifacts are validated with T1 (`validate_selection`) and inspected with
  T1 (`inspect_distribution`); pre-existing target files whose bytes differ
  abort the whole move with every conflict reported (nothing moved);
  byte-identical targets are replaced silently; unrelated pre-existing files
  are never touched. After the move, artifacts are re-inspected and the
  selection is recorded via `write_selection` with the normalized name
  recorded. `--json` prints the selection as JSON on stdout; the human
  listing (`filename  size  sha256`, plus normalized name/version) goes to
  stdout; all diagnostics/logs go to stderr. Plain `print`, no markup.
  Note: non-reproducible rebuilds (fresh wheel/sdist bytes) always conflict
  with a previous `dist/` — per spec this aborts rather than overwriting;
  clean `dist/` before rebuilding. Deviation from the plan text: the plan
  named `[sys.executable, "-m", "build", ...]`; the routine uses the command
  prefix returned by `require_tool("build", ...)` (which is
  `[sys.executable, "-m", "build"]` when available and falls back to a
  probed `build` entry point) — strictly more robust, same default.
  Unit tests added in `tests/unit/test_build_routine.py` (10 tests, stubbed
  subprocess/inspection) cover invalidation, staging/move, conflict abort,
  identical-bytes replacement, failure paths, JSON output, and env scrubbing.
  The full T9 fixture matrix (setuptools/hatchling/dynamic-version/broken
  sdist) is intentionally not duplicated here. Validation: `pipenv run python
  -m pytest tests/unit -x -q` passes except the pre-existing, unrelated
  `test_pylock_artifacts.py::test_unreadable_cache_entry_still_warns`
  (verified failing on the base tree via `git stash -u`); full suite with
  that one test deselected: 3234 passed. `ruff check` and `black --check`
  clean. Manual smoke: fresh setuptools fixture in /tmp built successfully
  via `pipenv build` (exit 0), `--json` output parsed on stdout, saved
  selection verified via `load_selection`/`verify_selection`; rebuild over
  different bytes correctly aborted with both conflicts reported. Also note:
  `pipenv run pipenv build` from a bare directory creates a venv + Pipfile
  via `pipenv run` itself; invoke via `python -c "from pipenv.cli.command
  import cli; ..."` or the repo venv interpreter instead. No news fragment
  added (plan tracks release notes under T12).
- **files edited/created**: `pipenv/routines/build.py` (new),
  `tests/unit/test_build_routine.py` (new)

### T5: `pipenv publish` — selection & destination resolution
- **depends_on**: [T1, T2, T3]
- **location**: `pipenv/routines/publish.py` (new, first half),
  `pipenv/utils/pypirc.py` (new, minimal `.pypirc` reader)
- **description**:
  - **Selection**: positional paths (resolve to absolute, reject duplicate
    paths/basenames, validate via T1) or fall back to
    `build_state.load_selection()` + `verify_selection` (every problem
    listed, hard error on any mismatch — this is the "saved selection can't
    protect against malicious local changes" check, documented as such).
    No saved selection → error message: how to build (`pipenv build`) or
    pass files explicitly; exit code 2. Empty selection (e.g. empty
    positional list is impossible, but a saved selection with zero files)
    → exit 2 with a clear message.
  - **Destination resolution** (never derived from pipenv's configured pip
    index/`default_source`), precedence:
    1. Explicit flags: `--repository NAME` or `--repository-url URL` (both →
       hard error).
    2. Env: `TWINE_REPOSITORY` / `TWINE_REPOSITORY_URL` (both set → hard
       error). Flag-vs-env of the *opposite kind* (e.g. `--repository` +
       `TWINE_REPOSITORY_URL`) → hard error too (defines the mixed-source
       case; mirrors twine's own refusal to guess).
    3. `.pypirc` (path from `--config-file` or `TWINE_CONFIG_FILE` or
       `~/.pypirc`): parse `[distutils] index-servers` + named sections with
       `repository = <url>`; support the legacy single `[pypi]` section with
       `repository =` as a fallback; supported out of the box: the built-in
       names `pypi` (`https://upload.pypi.org/legacy/`) and `testpypi`
       (`https://test.pypi.org/legacy/`) with no config required.
       - `--repository NAME` not found in built-ins or config → hard error
         naming the missing section and the config path consulted (before
         any upload is attempted).
       - Missing file is fine (falls through); a file that exists but is
         unparseable → hard error with path + parse error. Never silently
         fall back to PyPI.
    4. Default: `https://upload.pypi.org/legacy/`.
  - HTTPS enforcement: final URL must be `https://` unless the host is
    loopback (`localhost`, `127.0.0.1`, `::1`), which may use http (needed
    for the integration fixture and local dev). Any other scheme/host mix →
    hard error.
  - Display: `scheme://host[:port]/path` only — userinfo is always stripped
    from anything printed; if the URL embedded credentials, print a warning.
  - Resolution yields a `ResolvedRepository(url, source, display)`; the
    `source` (one of `flag`, `env`, `pypirc`, `builtin`, `default`) is
    shown in the dry-run output for transparency.
- **validation**: unit tests for every branch: both built-ins, pypirc
  parsing (both formats), name-not-found, flag/env/flag-vs-env conflicts,
  unparseable config, missing config fall-through, default fallback,
  http-rejected non-loopback, loopback allowed (http, incl. `[::1]`),
  userinfo stripped from display.
- **status**: Completed
- **log**: Implemented `pipenv/utils/pypirc.py` (minimal `.pypirc` reader:
  `default_config_path`/`resolve_config_path` (flag > TWINE_CONFIG_FILE >
  ~/.pypirc), `load_pypirc` (missing file → None; unparseable →
  `PypircError` with path + reason; credentials never read/stored),
  `find_repository` (modern `[distutils] index-servers` + named sections,
  legacy lone `[pypi]` fallback, config wins over built-ins),
  `find_builtin` for pypi/testpypi) and `pipenv/routines/publish.py`
  (first half). `select_files()` covers positional paths (absolute resolve +
  `validate_selection`) and the saved selection path (`load_selection` +
  `verify_selection` with every problem listed; missing/corrupt/empty →
  exit-2-style error explaining how to `pipenv build`). `resolve_repository()`
  implements flag > env > pypirc > builtin > default precedence with
  flag-vs-env opposite-kind conflicts rejected, HTTPS enforcement with an
  http loopback exception (localhost/127.0.0.1/::1), and userinfo stripped
  from the effective URL and the `scheme://host[:port]/path` display (with a
  warning). Error model: `PublishError` (exit 1) / `PublishUsageError`
  (exit 2); `do_publish` maps them to exit codes; T6 plugs into the marked
  slot (selection + resolution done, execution not). Unit tests:
  `tests/unit/test_publish_selection.py` + `tests/unit/test_publish_destination.py`
  (57 passed); `pytest -k "publish or build"` → 153 passed; ruff + black clean.
- **files edited/created**:
  - `pipenv/routines/publish.py` (new)
  - `pipenv/utils/pypirc.py` (new)
  - `tests/unit/test_publish_selection.py` (new)
  - `tests/unit/test_publish_destination.py` (new)

### T6: `pipenv publish` — check, dry-run, upload execution
- **depends_on**: [T4, T5]
- **location**: `pipenv/routines/publish.py` (second half) only — NOT `cli/command.py`
- **description**:
  1. Run selection (T5). Print release summary (human or `--json`):
     target (`scheme://host/path`), normalized name + version, per-file
     `filename size sha256`. `--json` → stdout only; logs → stderr.
  2. `twine check --strict <files...>` via subprocess (probe via T3 helper;
     missing `twine` → actionable error even in `--dry-run`, exit 1).
     Non-zero → abort before any upload, exit 1.
     **Dry-run performs no network access, no credential lookup, no backend
     execution — `twine check` is the only external call, and it is offline.**
  3. `--dry-run`: print summary + "Dry run: <N> file(s) would be uploaded
     to <display>. No files were uploaded."; exit 0. No keyring, no config
     resolution beyond what's needed to *display* the target (config read is
     allowed, no secrets are read).
  4. Confirmation gate (non-dry-run, no `--non-interactive`): prompt
     `Upload <name> <version> to <display>? [y/N]`; default no; non-TTY stdin
     or EOF → error exit 2 (never hangs, never proceeds); `n`/EOF → exit 2
     with "aborted".
  5. Immediately before upload, re-hash every selected file; any digest/size
     change vs the selection snapshot → abort listing changed files, exit 1.
     (Note: the window between this check and twine's read still exists —
     documented in docs as the PRD's accepted TOCTOU caveat; we never upload
     bytes we haven't hashed at selection time.)
  6. Upload: construct argv `[sys.executable? no: "twine"]
     upload [--skip-existing] [--config-file PATH] (--repository NAME |
     --repository-url URL) files...`. Use `--repository NAME` when resolved
     from a name (lets twine apply env/config/keyring natively), else
     `--repository-url URL`. `--skip-existing` is accepted **only** when the
     effective host is exactly `upload.pypi.org` or `test.pypi.org`;
     anywhere else → usage error (exit 2). It never implies uploaded bytes
     were identical — reported as "skipped", never "verified".
  7. Parse twine's combined output to classify per-file
     **uploaded / skipped / failed / unattempted** (lines matching
     `(Uploading|Skipping|Failed|…)` per file). If parsing yields no
     per-file verdicts (format change, crash), classify every file as
     failed, exit 1. Stop on first failure: twine aborts the batch; remaining
     files are reported **unattempted**. **Never retry** the batch; **never**
     fall back to a different repository/URL.
  8. Redaction: capture combined output, then scrub (a) every `TWINE_*` env
     value, (b) userinfo (`user:pass@`) from any URL in the output, (c) any
     `password`/`token` query params — before printing or logging. Upload
     never places credentials on argv (twine reads env/keyring/config).
  9. Exit codes: 0 = all uploaded or skipped; 1 = check/upload failure or
     unparseable output; 2 = usage/selection/prompt refusal. Report prints
     four groups: uploaded, skipped, failed, unattempted.
- **validation**: unit tests with mocked subprocess for every branch:
  check-failure, check-missing-twine, upload failure mid-batch (2nd file
  reported unattempted), unparseable output → all-failed, redaction,
  `--skip-existing` host gating, prompt EOF → exit 2, digest-changed-abort,
  dry-run performs zero network/keyring calls (patch `socket`/`subprocess`
  to assert call count).
- **status**: Completed
- **log**: Implemented the execution half of `pipenv publish` in
  `pipenv/routines/publish.py`. Flow: selection + repository resolution →
  `--skip-existing` host gate (exit 2 unless the effective host is exactly
  `upload.pypi.org` or `test.pypi.org`) → print summary (`--json` → stdout,
  logs → stderr) → `twine check --strict` via the T3 `require_tool("twine",
  ...)` probe (missing twine → actionable error, exit 1, even in `--dry-run`)
  → `--dry-run` prints the summary + "Dry run: N file(s) would be uploaded
  to <display>. No files were uploaded." and exits 0 without any network or
  credential access → confirmation gate (non-TTY stdin or EOF → exit 2;
  `n`/EOF → exit 2 "aborted"; `--non-interactive` skips the gate) → digest
  re-verification of every selected file (sha256 + size drift → exit 1,
  listing the changed files) → upload argv
  `[twine, upload, [--skip-existing], [--config-file PATH], (--repository
  NAME | --repository-url URL), files...]` — `--repository NAME` when the
  target was resolved via a name (flag/env/pypirc/built-in;
  `ResolvedRepository` grew an additive `name: str | None = None` field),
  otherwise `--repository-url URL`. Combined stdout/stderr is captured and
  scrubbed (all `TWINE_*` env values, URL userinfo, `password=`/`token=`
  query params) before printing. Per-file classification from twine 7.0
  output: lines matching `Uploading <basefilename>` mark attempted,
  `Skipping <basefilename> because it appears to already exist` mark
  skipped; exit 0 with no per-file lines ⇒ all uploaded; exit != 0 ⇒ the
  last attempted (non-skipped) file failed, earlier attempted files
  uploaded, later files unattempted; no per-file lines at all with a
  non-zero exit ⇒ every file failed (exit 1). twine aborts at the first
  failure — no retry, no repository fallback. Report prints the four
  groups (uploaded / skipped / failed / unattempted) with counts; exit 0
  iff no failed file. Validation: `tests/unit/test_publish_exec.py` (26
  tests) with a monkeypatched `_run` helper and mocked `require_tool`;
  publish-related unit tests green (`pytest tests/unit -k publish` → 95
  passed); `ruff check` and `black` clean. Verified real twine 7.0.0 output
  format in the venv (`twine/commands/upload.py`, `repository.py`): prints
  `Uploading <basefilename>` via rich and `Skipping ... already exist` via a
  WARNING log; `check --strict` prints `Checking <file>: PASSED|FAILED...`
  and exits non-zero on failure (confirmed by running it on a sample wheel).
- **files edited/created**: `pipenv/routines/publish.py`,
  `tests/unit/test_publish_exec.py` (new)

### T7: `pipenv publish --build` convenience flag
- **depends_on**: [T4, T6]
- **location**: `pipenv/routines/publish.py` (extension of T6), `pipenv/routines/build.py` (called in-process)
- **description**:
  - `--build` runs the T4 build routine first (fresh staging, default
    `dist/` output unless build's own options apply — publish does not gain
    `--outdir`; it uses the build default), produces a fresh selection,
    then proceeds through the T5/T6 flow.
  - Rejected (exit 2) with: `--dry-run` (no side effects allowed),
    positional paths (mutually exclusive), and `--non-interactive` (combined
    build+publish requires a human review gate; CI uses separate jobs —
    this is stricter than the PRD minimum, documented in help text).
  - The confirmation prompt wording states the build backend executed
    project-controlled code and lists exactly what will upload.
  - Credential separation: the build subprocess receives an env scrubbed of
    all `TWINE_*` vars (T4 handles); the upload step receives the normal
    environment. `--build` never changes how `--dry-run` or selection work.
  - If the build fails, publish exits before selection/upload; the previous
    saved selection is already invalidated per T4 and the error says so.
- **validation**: unit tests: `--build --dry-run` → exit 2; `--build` +
  positional paths → exit 2; `--build --non-interactive` → exit 2; happy path
  with the build routine mocked (build called, then publish proceeds on the
  fresh selection); upload-env contains `TWINE_*`, build env does not.
- **status**: Completed
- **log**: Implemented in `pipenv/routines/publish.py`. `do_publish` now
  handles `--build` before anything else: rejected (exit 2, before the
  build runs, before any selection/network work) with `--dry-run` (a dry
  run must not build), positional paths (mutually exclusive with
  `--build`), and `--non-interactive` (a combined build+publish runs
  project-controlled code and requires an interactive confirmation; CI must
  run `pipenv build` and `pipenv publish --non-interactive` as separate
  jobs — stricter than the PRD minimum, as planned). On acceptance, a
  fresh `argparse.Namespace` (wheel-only/sdist-only/no-isolation all false,
  `json` passed through from publish's `--json`) is handed to
  `pipenv.routines.build.do_build` in-process; the build always uses its
  own default `dist/` output (publish gains no `--outdir`). On non-zero
  build exit, publish prints a short note that nothing was uploaded and
  that the build discarded the previous saved selection (T4 already prints
  that discard notice), then returns the build's exit code. On success the
  normal T5/T6 flow runs unchanged; `select_files` reads the fresh
  selection written by the build (verified end-to-end in tests with a
  stale pre-existing selection present — the fresh files are uploaded,
  never the stale ones). The confirmation prompt is extended only when
  `--build` is set: it states the build backend executed
  project-controlled code and lists the exact absolute paths to be
  uploaded; the non-`--build` prompt is unchanged. Credential separation
  verified by test: the upload subprocess runs with no `env` override
  (inherits the process environment, including `TWINE_*`); the build
  subprocess env is scrubbed of `TWINE_*` by T4's `_build_env()` (tested
  directly). `--json` pass-through means `pipenv publish --build --json`
  prints the build JSON payload followed by the publish JSON summary on
  stdout. `pipenv/routines/build.py` was not modified. Unit tests:
  `tests/unit/test_publish_build.py` (13 tests: rejection matrix,
  happy-path fresh-selection upload, build failure exit-code propagation,
  prompt wording, env separation, build-before-twine ordering).
  `pytest tests/unit -k publish` → 108 passed; `-k "publish or build"` →
  192 passed. `ruff check` and `black` clean.
- **files edited/created**:
  - `pipenv/routines/publish.py` (extended: `--build` handling in
    `do_publish`, extended `_confirm_upload`, docstring updated)
  - `tests/unit/test_publish_build.py` (new)

### T8: Unit tests for build/publish logic
- **depends_on**: [T6, T7]
- **location**: `tests/unit/test_publish_exec.py`, `tests/unit/test_publish_selection.py`,
  `tests/unit/test_publish_destination.py`, plus **augmentation** of T1/T2's
  `test_distributions.py` / `test_build_state.py` (T8 owns only the
  branch-heavy cases; T1/T2 files are owned by T1/T2 — no rewrites, append-only)
- **description**: Consolidated branch coverage: selection rejection matrix
  (missing/changed/duplicate/mixed/corrupt state/empty), destination
  resolution matrix (T5 branches), digest recheck, redaction, exit-code
  taxonomy, `--build` rejection matrix, `--json` stdout/stderr separation,
  saved-selection error message includes `PIPENV_CACHE_DIR` path.
  `tests/integration/` cases stay in T9.
- **validation**: `python -m pytest tests/unit -x -k "publish or build or distribution"` green. Coverage is reported but not gated (no new tooling added).
- **status**: Completed
- **log**: Implemented as a new unit-test module `tests/unit/test_publish_branchcoverage.py` (26 tests; existing T5/T6/T7 files untouched). Covers saved-selection rejection paths that pass digest verification but fail later stages (corrupt wheel failing inspection despite matching sha, duplicate entries, mixed releases), the `PIPENV_CACHE_DIR`-derived state-file path in the no-selection error message (via `do_publish`), the corrupt-state warning path (UserWarning captured explicitly because `pipenv/__init__.py` filters `UserWarning`), the `--skip-existing` host gate (rejected on `example.com` and `http://127.0.0.1:8080/`, accepted on `upload.pypi.org` / `test.pypi.org` / via `TWINE_REPOSITORY`), exit-code taxonomy through `do_publish` (conflicting flags -> 2 without invoking twine, twine `OSError` on both check and upload -> 1), `--json` stdout/stderr separation on success, failure and check-failure, `twine check` output echoed to stderr on success, `_changed_files` size-drift and sha-drift branches (direct unit tests) plus unreadable-file -> exit 1, URL query/fragment handling (query kept in the URL, fragment dropped, display is `scheme://host/path`), IPv6 loopback userinfo stripping, config-file-is-a-directory rejection, empty-config fallback to builtin/default, and the `--build` + `--dry-run` + positional-paths matrix row. Validation: `python -m pytest tests/unit -x -k "publish or build or distribution or build_state"` -> 258 passed (was 232). `ruff check` and `black --check` clean. No production code changed; no behavioral changes. Note (not fixed, out of scope): `pipenv/__init__.py` globally ignores `UserWarning`, which hides the corrupt-selection warning from end users.
- **files edited/created**:
  - `tests/unit/test_publish_branchcoverage.py` (new)

### T9: Integration tests + fixtures
- **depends_on**: [T4, T6, T7]
- **location**: `tests/integration/test_build.py`, `tests/integration/test_publish.py`,
  `tests/integration/fixtures/{setuptools_project,hatchling_fixture,dynamic_version_fixture,broken_sdist_fixture}/`,
  `tests/integration/conftest.py` (extend with a recording upload repository fixture)
- **description**:
  - Fixtures: minimal setuptools project; minimal hatchling project;
    dynamic-version project (**attr-based** `__version__`, avoiding a
    `setuptools-scm` dependency); broken-sdist project (default build must
    fail: e.g. `MANIFEST.in` that drops a required file so the wheel built
    from the sdist fails).
  - **Build-from-isolation decision (CI)**: `python -m build` builds in an
    isolated env and needs an index for the backend. Two supported modes,
    chosen by env var `PIPENV_BUILD_TEST_MODE`:
    - `no-isolation` (default in CI): pass `--no-isolation` and rely on
      `setuptools`+`wheel`+`hatchling` preinstalled in the test venv
      (CI installs them ad hoc: `pipenv run python -m pip install build
      twine setuptools wheel hatchling` — **not** added to `pyproject.toml`).
    - `local-index`: reuse `local_pypi_index_root`-style fixture serving the
      needed backends from `tests/pypi` over loopback http.
    Tests skip (loudly, `pytest.skip` with reason) when `build`/`twine` are
    not importable, so local runs without them stay green; CI explicitly
    installs them so acceptance tests actually execute.
  - **Build acceptance (PRD "Build")**: all three good fixtures build;
    resulting wheel installs into a clean venv (`pip install --no-deps
    --no-index --find-links <dist>`) and imports; broken-sdist exits
    non-zero and leaves `dist/` absent/empty.
  - **Sibling-Pipfile test**: run `pipenv build` in a directory containing a
    `Pipfile` (+ optional `Pipfile.lock`) and assert the lock is untouched
    (hash before/after) and no `pipenv lock` runs (no network to the index).
  - **Preview acceptance (PRD "Preview")**: seed `dist/` with an older
    release, rebuild, and assert the saved selection references **only** the
    new files; byte-flip a selected file → publish aborts pre-upload;
    mixed-version selection → rejected; invalid-metadata artifact → rejected;
    dry-run passes with network *and* keyring blocked (monkeypatch
    `socket.socket` and `keyring` to raise).
  - **Upload acceptance (PRD "Upload")**: recording HTTP repository
    (ThreadingHTTPServer on loopback, storing path+bytes+Authorization
    header per file, returning configurable status per file):
    - received bytes == bytes measured at preview time;
    - auth failure (401) → exit 1, logs contain no token, and **no**
      redirect to any other host is attempted;
    - duplicate file (upload same file twice) → second reported skipped/failed
      per `--skip-existing` semantics, never "byte-identical" claim;
    - second-file failure → first file reported uploaded, second failed,
      remaining unattempted; exit 1; no implicit retry.
    - Note: `--skip-existing` is host-gated to `upload.pypi.org` /
      `test.pypi.org` (T5/T6), so it cannot be exercised against the loopback
      fixture; exercise that gate at unit level (T8) instead.
  - **Empty-cwd publish**: `pipenv publish --dry-run FILE.whl` in a directory
    with no project markers works (no `Project` crash).
- **validation**: `python -m pytest tests/integration/test_build.py
  tests/integration/test_publish.py -x` green; tests skip cleanly without
  `build`/`twine`.
- **status**: Completed
- **log**: Added the four fixture projects under `tests/integration/fixtures/`
  (`setuptools_project`, `hatchling_project`, `dynamic_version_project` with
  attr-based `version = {attr = "samplepkg.__version__"}`, and
  `broken_sdist_project` whose sdist drops `REQUIRED.txt` via `MANIFEST.in`, so
  the wheel-from-sdist step fails deterministically). Extended
  `tests/integration/conftest.py` with `recording_upload_repository` (a
  `ThreadingHTTPServer` on loopback that stores path, multipart filename,
  raw file bytes, Authorization header and per-file status code; statuses
  configurable via `set_status`). Added `tests/integration/test_build.py` and
  `tests/integration/test_publish.py`; all subprocess invocations use
  `[sys.executable, "-m", "pipenv", ...]` with a scrubbed env (`TWINE_*`
  removed, `HOME` sandboxed to tmp, `PIPENV_CACHE_DIR`/`PIPENV_NOSPIN=1`/`CI=1`,
  `COLUMNS=200`) capturing stdout/stderr separately. `PIPENV_BUILD_TEST_MODE`
  selects `no-isolation` (default, passes `--no-isolation`) or `local-index`
  (isolated build against `local_pypi_index_root` via `PIP_INDEX_URL`; only
  setuptools fixtures — hatchling is not in the local index and its test
  skips there). Tests skip (not fail) with a clear reason when `build`/`twine`/
  `hatchling` are missing. Results: `pipenv run python -m pytest
  tests/integration/test_build.py tests/integration/test_publish.py -q` →
  18 passed, 1 skipped (hatchling, not installed; skips cleanly);
  `PIPENV_BUILD_TEST_MODE=local-index` → 18 passed, 1 skipped (hatchling not in
  the local index). `ruff check` clean on the new/changed files.
  Notable findings/deviations:
  * Byte-flip of a selected file aborts BEFORE upload with exit **2**, not 1:
    the saved-selection re-verification at the top of `do_publish` fails
    (`PublishUsageError` → exit 2 per the plan's own "2 = selection
    verification failure" contract), so the exit-1 pre-upload re-hash path in
    T6 is unreachable from the CLI once the byte flip happens before launch.
    The test asserts exit 2 + filename in output + zero requests to the
    recording server (the T6 exit-1 path stays covered by unit tests).
  * Twine retries 5xx with `status_forcelist=[500,501,502,503]` (5 retries),
    so the mid-batch-failure tests use 403 (never attempted for the sdist,
    exactly one request each, matching "no retries") and the duplicate-upload
    test uses 409; with 409 twine does not retry, and the batch aborts on the
    first failure, so a second `publish` run produces exactly one extra
    request. "Uploaded (1)" / "Failed (1)" report shapes verified.
  * `wheel` is NOT required in the venv: setuptools >= 70.1 has a native
    bdist_wheel, so no `wheel` import check is needed (it is genuinely absent
    from this venv and builds still succeed).
  * Fixture projects declare `readme = "README.md"` because
    `twine check --strict` (part of publish dry-run) fails without
    `long_description`.
  * Dry-run tests poison `http_proxy`/`https_proxy` (and upper-case variants)
    with `http://127.0.0.1:1/` and pass no `TWINE_*` credentials; a dry run
    exits 0 with zero network/credential access.
  * The byte-flip/dry-run/preview tests pass `--repository-url`/
    `--repository testpypi`; nothing ever hits the network.
- **files edited/created**:
  - `tests/integration/test_build.py` (new)
  - `tests/integration/test_publish.py` (new)
  - `tests/integration/conftest.py` (added `recording_upload_repository` fixture + import; no other fixtures touched)
  - `tests/integration/fixtures/setuptools_project/` (new)
  - `tests/integration/fixtures/hatchling_project/` (new)
  - `tests/integration/fixtures/dynamic_version_project/` (new)
  - `tests/integration/fixtures/broken_sdist_project/` (new)

### T10: Documentation + news fragment
- **depends_on**: [T7]
- **location**: `docs/commands.md`, `docs/cli.md`, new `docs/publishing.md`
  (+ `docs/index.md` toctree), `news/publishing.feature.rst`,
  `docs/credentials.md` (cross-link only)
- **description**:
  - `docs/commands.md`: `build` and `publish` sections (usage, options,
    examples, exit codes); add rows to the overview table.
  - `docs/publishing.md` (new): end-to-end guide —
    TestPyPI promotion (`pipenv build` → `pipenv publish --repository
    testpypi` → install-check from TestPyPI → `pipenv publish --repository
    pypi`); `--dry-run` semantics **and its limits** (cannot guarantee
    repository acceptance); the "saved selection" model and what it can and
    cannot protect (TOCTOU caveat, explicit); where the state file lives
    (`PIPENV_CACHE_DIR/publish/…`) and that it is invalidated on every
    build; credential handling (keyring, `.pypirc`, `TWINE_*`, never in
    project files, never in logs); HTTPS-only uploads; `--skip-existing`
    semantics (never implies byte-identical bytes); exit codes; `--json`
    stdout contract; CI guidance (two jobs: `build` without `id-token`,
    `publish` with `id-token: write` + `pypa/gh-action-pypi-publish`,
    artifact transfer via `actions/upload-artifact`, routine CI never
    publishes); `--build` as local-only convenience with the interactive
    confirmation gate; behavior when `build`/`twine` are missing.
    Cross-link `docs/credentials.md`.
  - `docs/cli.md`: add both commands to the command list.
  - `news/publishing.feature.rst`: Towncrier fragment, semantic line breaks.
  - `pipenv/pipenv.1` is regenerated by the release process
    (`tasks/release.py`) — do not hand-edit.
- **validation**: `make -C docs html` (or `python -m sphinx -b html docs
  docs/_build`) builds without warnings for changed files;
  `pre-commit run --all-files` passes (news-fragment filename check);
  `docs/index.md` toctree includes `publishing`.
- **status**: Completed
- **log**: Added `docs/publishing.md` (end-to-end guide: quick start,
  TestPyPI promotion flow, `--dry-run` semantics and limits, the saved-
  selection model — location under `PIPENV_CACHE_DIR/publish/<sha256(project_dir)>.json`,
  invalidation on every build, re-verification before upload, the TOCTOU
  caveat — explicit-path publishing, credential resolution (keyring,
  `.pypirc` with `[distutils] index-servers` + built-in `pypi`/`testpypi`,
  `TWINE_*`, never on argv/logs/project files), HTTPS-only with loopback
  exception, `--skip-existing` scoped to upload.pypi.org/test.pypi.org,
  exit-code table, `--json` stdout/stderr contract, CI two-job pattern with
  `id-token: write` + `pypa/gh-action-pypi-publish@release/v1` +
  artifact transfer, OIDC trusted publishing, TestPyPI-first staging, and a
  troubleshooting section). `docs/commands.md` gained `build` and `publish`
  sections (synopsis, options, examples, exit codes) plus overview-table rows.
  `docs/cli.md` gained `### build` and `### publish` sections under Core
  Commands plus two bullets in Command Relationships. `docs/index.md`
  toctree includes `publishing` (after `pylock`). `docs/credentials.md`
  gained a single cross-link to the publishing guide (CI/CD section); not
  restructured. `news/publishing.feature.rst` added (Towncrier `feature`,
  semantic line breaks). Sphinx build succeeded (`pipenv run python -m
  sphinx -b html docs docs/_build`, exit 0); no warnings reference the new
  files (pre-existing warnings only: `commands.md` `#sync`/`#clean` anchors,
  `credentials.md:44` `cmd` lexer). `pipenv/pipenv.1` untouched
  (release-tooling regenerated). Committed as `docs: document pipenv build
  and publish`; pre-commit hooks passed.
- **files edited/created**: `docs/publishing.md` (new),
  `docs/commands.md`, `docs/cli.md`, `docs/index.md`,
  `docs/credentials.md` (cross-link only),
  `news/publishing.feature.rst` (new)

### T11: Adoption — pipenv's own release workflow → trusted publishing
- **depends_on**: [T10]
- **location**: `.github/workflows/pypi_upload.yml`, `RELEASING.md`,
  `docs/publishing.md` (cross-check)
- **description**:
  - **Manual gate (before this merges, not automatable)**: register the
    trusted publisher on PyPI
    (https://pypi.org/manage/project/pipenv/settings/publishing/) — owner
    `pypa`, repo `pipenv`, workflow `pypi_upload.yml`; then exercise a
    **staging release**. Concrete mechanism: add to the workflow a
    `workflow_dispatch` input `repository-url` (default
    `https://test.pypi.org/legacy/`) so `gh workflow run pypi_upload.yml -f
    ref=<tag> -f repository-url=...` publishes to TestPyPI for verification
    without moving tags. Note explicitly: **a tag push before registration
    completes will fail at the publish step with 403 by design.**
  - **Workflow change** (lands only after the gate): split into `build` and
    `publish` jobs. `build`: checkout, setup-python, install, `python -m
    build`, `actions/upload-artifact` the `dist/` dir; no `id-token`.
    `publish`: `needs: build`, `permissions: id-token: write` only
    (drops `contents: write`? — keep `contents: write` on the release-creation
    step's job only), download artifact,
    `pypa/gh-action-pypi-publish@release/v1` with `packages-dir: dist/`,
    **no** `user`/`password`, attestations retained (default). Release
    creation stays in a separate job retaining `contents: write`.
    `PYPI_TOKEN` usage removed entirely.
  - **RELEASING.md** updated: document registration prerequisite, the
    staging-verification procedure, rollback (re-add token step or
    re-register), and that routine CI never publishes.
  - If the manual gate cannot be confirmed during this work: deliver the
    workflow edit on the branch **documented as blocked**, do not merge to
    `main`, and call it out in the PR body — the PR itself does not publish
    anything.
- **validation**: `actionlint` (or YAML parse + manual review) of the
  workflow; checklist in PR body: (1) publisher registered on PyPI,
  (2) staging release to TestPyPI succeeded, (3) token removed only after
  (1)+(2). No workflow is run against real PyPI as part of this task.
- **status**: Completed
- **log**: Rewrote `.github/workflows/pypi_upload.yml` for trusted
  publishing: three jobs — `build` (checkout, setup-python 3.11,
  `pip install --upgrade pip setuptools build wheel` + `pip install -e .`,
  `python -m build`, `actions/upload-artifact@v4` of `dist/`, no
  `id-token`), `publish` (`needs: build`, `permissions: id-token: write`
  only, downloads the artifact, `pypa/gh-action-pypi-publish@release/v1`
  with `packages-dir: dist/`, attestations left at their default (enabled),
  NO `user`/`password`, `PYPI_TOKEN` removed entirely; `repository-url` is
  `${{ inputs.repository-url || '' }}` — an empty string selects the
  action's PyPI default, while the `workflow_dispatch` input defaults to
  `https://test.pypi.org/legacy/` for staging), and `release`
  (`needs: publish`, `permissions: contents: write` only, ncipollo/
  release-action; additionally gated to tag refs so staging dispatches
  never cut a GitHub release). Added `workflow_dispatch` trigger with a
  `repository-url` input (default `https://test.pypi.org/legacy/`).
  Top-of-file comments document the trusted-publisher registration (owner
  `pypa`, repository `pipenv`, workflow `pypi_upload.yml`) and that a tag
  push before registration completes fails at the publish step with 403 by
  design. RELEASING.md rewritten: OIDC overview, one-time manual PyPI
  registration prerequisite (owner `pypa`, repo `pipenv`, workflow
  `pypi_upload.yml`), staging-verification procedure via `workflow_dispatch`
  against TestPyPI (TestPyPI needs its own registration), maintainer
  checklist (register publisher → staging run → merge → tag → verify),
  rollback (re-add the token step or re-register the publisher),
  `PYPI_TOKEN` retirement after two verified releases, and the statement
  that routine CI never publishes. `docs/publishing.md` already documented
  `pypa/gh-action-pypi-publish@release/v1` + OIDC (T10); added a single
  pointer to RELEASING.md for this repo's release process. Validation:
  `yaml.safe_load` parses the workflow cleanly (actionlint not installed —
  manual review + YAML parse); workflow NOT run, no tag pushed, nothing
  published. Committed as `ci: switch release workflow to PyPI trusted
  publishing`.
  EXPLICITLY NOT DONE (requires maintainer PyPI access; the manual gate):
  (1) trusted-publisher registration on PyPI (owner `pypa`, repo `pipenv`,
  workflow `pypi_upload.yml`) and the matching TestPyPI registration;
  (2) a staging release via `workflow_dispatch` verified on TestPyPI;
  (3) deletion of the `PYPI_TOKEN` repository secret (only after two
  verified releases). A tag push before (1) completes will fail at the
  publish step with HTTP 403 by design. The PR body must call these out:
  maintainer checklist = register publisher → staging run via
  `workflow_dispatch` → merge → tag → verify (PyPI + GitHub release).
- **files edited/created**:
  - `.github/workflows/pypi_upload.yml` (rewritten: build/publish/release
    jobs, OIDC, workflow_dispatch staging trigger)
  - `RELEASING.md` (rewritten: registration prerequisite, staging
    procedure, rollback, token retirement, routine-CI note)
  - `docs/publishing.md` (one pointer to RELEASING.md; T10 content kept)

### T12: Final verification & lint
- **depends_on**: [T8, T9, T10, T11]
- **location**: whole repo
- **description**: `ruff check pipenv/ tests/`, `black --check .`
  (line length 90), `python -m pytest tests/unit -x`,
  `pytest tests/integration/test_build.py tests/integration/test_publish.py -x`,
  `pre-commit run --all-files`. Manual smoke: create a toy package;
  `pipenv build`; `pipenv publish --dry-run --repository testpypi`; confirm
  zero network calls during dry-run (e.g. `strace`-free check: run with
  `http_proxy`/`https_proxy` pointed at a dead port and confirm success);
  confirm the actionable error when `build`/`twine` are unavailable (run in
  an env without them); confirm publish from an **empty directory** with an
  explicit file argument works; confirm byte-identical rebuild replaces
  rather than errors, and different-bytes artifact aborts the move.
- **validation**: all commands exit 0; integration tests actually ran (not
  skipped) — report their pass/fail explicitly in the PR body.
- **status**: Completed
- **log**: T12 verification run on `add-build-publish-commands` (8de78708e),
  2026-12-25. Commands and results:
  * `pipenv run ruff check pipenv/ tests/` → exit 1, 38 errors, **all in
    pre-existing files untouched by this branch** (verified: none of the
    failing files appear in `git diff origin/main...HEAD`; none are this
    branch's new files). All branch-authored Python files pass ruff clean.
    Nothing fixed — not ours to fix in this task.
  * `pipenv run python -m black --check .` (black 26.10.1, line length 90) →
    exit 1, 162 files would be reformatted; the three branch-overlapping
    files (`pipenv/cli/command.py`, `pipenv/cli/options.py`,
    `tests/integration/conftest.py`) also fail on `origin/main` (verified via
    `git show origin/main:<file> | black --check -`), i.e. pre-existing style
    drift vs. the installed black, not introduced by this branch. All
    branch-new files are black-clean. Nothing reformatted.
  * `pipenv run python -m pytest tests/unit -x -q` → stopped at the known
    pre-existing failure `tests/unit/test_pylock_artifacts.py::test_unreadable_cache_entry_still_warns`
    (2095 passed before it; `git diff origin/main...HEAD -- tests/unit/test_pylock_artifacts.py`
    is empty, so the branch is not implicated). Re-run without `-x` with
    `--deselect` for that test → **3356 passed, 13 skipped, 1 deselected**.
    Skips are Windows-only tests plus a cmd.exe-gated one.
  * `pipenv run python -m pytest tests/integration/test_build.py tests/integration/test_publish.py -q`
    → **18 passed, 1 skipped** (hatchling not installed; skip reason printed).
    Integration tests genuinely run, not skipped.
  * `pipenv run pre-commit run --all-files` → exit 0; every hook Passed or
    Skipped (ruff hook included).
  * Manual smoke (toy setuptools project `samplepkg` 0.1.0 in /tmp, repo venv
    `python -m pipenv` with cwd=toy project):
    * `pipenv build` → exit 0; sdist + wheel built; dist/ populated.
    * `pipenv publish --dry-run --repository testpypi` → exit 0, lists both
      files, "Dry run: 2 file(s) would be uploaded".
    * Same dry run with `http_proxy`/`https_proxy` (and upper-case) =
      `http://127.0.0.1:1/` → exit 0, identical output — no network access.
    * Byte-identical rebuild: with `SOURCE_DATE_EPOCH=1700000000` the wheel
      is reproducible (the sdist is not — setuptools embeds the gzip header
      mtime, so the tar.gz always differs; environmental, not pipenv).
      Wheel-only rebuild over an existing `dist/` → exit 0, artifact silently
      replaced (mtime updated, hash unchanged). Full SDE rebuild: wheel
      byte-identical (not flagged), sdist flagged as different.
    * Corrupted one byte in `dist/samplepkg-0.1.0-py3-none-any.whl` (offset
      100) → rebuild exits **1**, prints "Refusing to overwrite existing
      artifacts", corrupt file left **untouched** (sha256 unchanged),
      "Nothing was moved or replaced."
    * After `rm -rf dist` rebuild → exit 0, pristine artifacts restored
      (wheel hash matches the original).
    * Empty directory + explicit file arg: `pipenv publish --dry-run
      /path/to/wheel` in an empty cwd → exit 0 (also exit 0 with dead
      proxies).
    * Missing-tool error: `require_tool('nonexistent-module-xyz', 'test')`
      raises `ToolUnavailableError` with the actionable message:
      "The 'nonexistent-module-xyz' package is required to test, but it is
      not installed (or failed to run).\nInstall it with: python -m pip install
      nonexistent-module-xyz".
    * Note: a bare `pipenv run pipenv build` from an unrelated cwd creates a
      fresh venv for the toy project whose `pipenv` is the *released* pipenv
      without `build`; the repo's pipenv must be invoked as
      `python -m pipenv` from the repo venv instead.
  * `git status` → only `resolver-parity-plan.md` untracked (pre-existing,
    not ours; left alone). No stray files in the repo.
  * No fixes were committed for lint/format: every finding is either
    pre-existing (ruff 38, black 162) or clearly outside this branch;
    branch-touched files are clean. No commits beyond this plan update.
  * Correction: the previous content of this T12 log entry (fixtures,
    recording-repository details, PIPENV_BUILD_TEST_MODE results) described
    T9's work and has been replaced with the actual T12 verification results.
- **files edited/created**:
  - `publishing-plan.md` (this entry only)

## Parallel Execution Groups

| Wave | Tasks | Can Start When |
|------|-------|----------------|
| 1 | T1, T2, T3 | Immediately (T1/T2 own new `pipenv/utils/` modules + their own tests; T3 owns `cli/options.py`, `cli/command.py`, `utils/publish_tools.py` — no file overlap) |
| 2 | T4, T5 | T1, T2, T3 complete (T4 → `routines/build.py`; T5 → `routines/publish.py` + `utils/pypirc.py` — no file overlap) |
| 3 | T6 | T4, T5 complete (only `routines/publish.py`) |
| 4 | T7 | T6 complete |
| 5 | T8, T9, T10 | T7 complete (T8: T6+T7; T9: T4+T6+T7; T10: T7) |
| 6 | T11 | T10 complete and manual PyPI gate confirmed |
| 7 | T12 | T8, T9, T10, T11 complete |

Serialization notes: `cmd_build`/`cmd_publish` in `cli/command.py` are
created by T3 as thin lazy-import wrappers; no later task edits
`cli/command.py` or `cli/options.py`. T1/T2 own their test files; T8 only
appends new files. `docs/publishing.md` is created only in T10.

## Testing Strategy

- Unit: `tests/unit/test_distributions.py`, `test_build_state.py`,
  `test_publish_selection.py`, `test_publish_destination.py`,
  `test_publish_exec.py` — fast, no network, `subprocess` mocked.
- Integration: `tests/integration/test_build.py`, `test_publish.py` with
  local fixtures (setuptools/hatchling/attr-dynamic-version/broken-sdist) and
  a loopback recording repository; network-blocked dry-run test; CI installs
  `build twine setuptools wheel hatchling` ad hoc (never added to
  `pyproject.toml`) so these tests run rather than skip.
- Acceptance mapping (PRD → tasks): Build → T4/T9; Preview → T5/T6/T9
  (stale-release seeding, byte-flip, mixed-version, invalid metadata,
  network-blocked dry-run); Upload → T6/T9 (recording repo, digest compare,
  auth failure, duplicate, second-file failure, no PyPI redirect, no token in
  logs); Adoption → T10/T11.
- Regression: full `pytest tests/unit` plus the two integration modules.

## Risks & Mitigations

- **Saved selection confusion** (user reruns publish after `dist/` changed):
  verify digests every time (T5); error message names the state file path and
  how to rebuild. Documented in `docs/publishing.md`.
- **TOCTOU between digest check and twine's read**: inherent; mitigated by
  selection-time + pre-upload verification; documented as a known caveat
  (per PRD: a saved selection cannot protect against malicious local
  changes). Never claim "verified identical" for skip-existing.
- **Byte-identical rebuilds**: identical files are replaced silently;
  only *different-bytes* collisions abort (PRD: "Reject conflicting
  artifacts"). Prevents the "rebuild always fails" trap.
- **Credential leakage**: no secrets on argv; scrub `TWINE_*` + URL userinfo
  + `password=`/`token=` patterns from captured output; `--verbose` documented
  as risky; `--json` carries no secrets.
- **Build backend executing project code**: `--build` is interactive-only,
  rejected with `--dry-run`/explicit paths/`--non-interactive`; docs push CI
  toward separate jobs; build subprocess env scrubbed of `TWINE_*`.
- **HTTPS enforcement**: only loopback may use http; typo'd or malicious
  repository URLs fail before any network call.
- **Twine output drift**: parser is conservative; unparseable ⇒ all files
  "failed", exit 1; never "uploaded" without an explicit twine success line.
- **pypirc edge cases**: built-in `pypi`/`testpypi` always work; legacy
  single `[pypi]` section supported; unknown `--repository NAME` errors out
  before upload; unparseable config errors out loudly.
- **PyPI trusted-publisher registration timing**: T11 gated on the manual
  step; until then the workflow branch may carry the change with a BLOCKED
  note; PyPI rejects the publish (403) until registered — by design.
- **CI without `build`/`twine`**: tests skip loudly by default; CI workflow
  installs them ad hoc so acceptance tests execute; `pyproject.toml`
  dependencies stay untouched.
- **Scope creep** (new backend, signing, version bump, token store,
  workspace release): explicitly out of scope per PRD "Decisions and
  limits".

## Explicitly out of scope

- New build backends, signing/attestation beyond gh-action-pypi-publish
  defaults, automatic version bumping, bulk/workspace releases, any token
  storage, authoring/metadata generation.
- Vendoring `build`/`twine` into `pipenv/vendor`.
- New runtime dependencies (`build`/`twine` are user-provisioned; CI installs
  them ad hoc).
- Changes to dependency resolution, locking, or installation.
- Uploading anything to real PyPI/TestPyPI from CI or tests.
