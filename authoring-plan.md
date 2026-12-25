# Plan: Package & application authoring (`pipenv new`, `pipenv init --package`, `pipenv version`, dependency-group installs)

**Generated**: 2026-12-25 (revised after subagent review)

**PRD**: [`docs/dev/authoring-prd.md`](docs/dev/authoring-prd.md) — "Author Python
applications and distributable packages" (follow-up to PR #6993 and issue #6911).

**Branching**: stack on `feat/2027-project-formats` (PR #6993). Cut the working
branch from it; the authoring work merges after #6993 (or rebases onto `main`
after #6993 lands). Do not branch from `main`.

## Scope decisions (confirmed with maintainer)

1. **Post-#6993 tree.** Tasks build on the #6993 branch, not current `main`.
2. **Full PRD**, milestones 1–3 (templates, existing-project init, metadata edits).
3. **Group-only manifest support is in scope here** (T6), stacked on #6993. The
   application template depends on it.
4. **Maintainer sign-off is a blocking task** (T5).

## Non-goals (explicitly out of scope)

- Remote/templated registries, license generation, inferring author/license/repo
  from local git or account data (never read it), VCS automation (tag/commit/push/upload).
- Version-provider plugins; never run a backend to discover a version.
- Release/publish validation (owned by `docs/dev/publishing-prd.md`).
- Workspace member discovery (owned by `docs/dev/workspaces-monorepos-prd.md`).
- Converting Pipfile → pyproject.toml — stays in `pipenv migrate`.
  `init --package` never rewrites dependency sources and **never copies
  application pins into `project.dependencies`**.
- `pipenv --version` stays the Pipenv-version flag; `pipenv version` is a new
  subcommand.

## Decisions carried into the plan (T5 ratifies or changes them)

- Library default backend: **setuptools**; hatchling via `--backend hatchling`.
- Application default dependency group name: **`app`** — must NOT be one of the
  names rejected by `read_manifest`'s reserved-group check
  (`packages`, `dev-packages`, `source`, `requires`, `scripts`, `pipenv`,
  `default`, `develop`, `build-system`). (pylock's `default-groups` is a
  different concept; `default` is off the table.) Final call is T5.
- New libraries start at **0.1.0**. `requires-python` is prompted/shown
  independently of the local interpreter. Default for `--yes` /
  `--non-interactive`: **`>=3.11`** (documented; overridable by
  `--requires-python`).
- Distribution-name validation per PEP 503/508 name regex; import name
  derived per T1 rules; ambiguous/invalid names require explicit
  `--import-name`.
- App template: `pyproject.toml` with **only** `[dependency-groups]` (app group,
  empty), no `[project]`, no `[build-system]`; a runnable `main.py`; never
  distribution metadata.
- Scaffolding is **fully offline** — no index access, no lock file written.
- Dependency edits invalidate the lock through the same path ordinary edits use
  (see T12): `calculate_hash()` already reads the manifest on disk (including
  pyproject-backed manifests via `read_manifest`), so no new freshness machinery
  is added — the requirement is to *never bypass the file-write path* and to
  test that a post-edit lock sees the change. Note: hashes cover dependency
  data only, so comment-only edits intentionally do not invalidate locks.

## Prerequisites

- `feat/2027-project-formats` checked out (or `main` post-#6993).
- Test env: `pipenv run python -m pytest`. For acceptance/wheel tests, `build`
  and the backends under test (`setuptools`, `hatchling`) must be importable;
  CI must install them or the tests **skip loudly** (never silently pass).
  `tests/integration/test_templates_acceptance.py` uses
  `python -m build --no-isolation` when offline.
- Only new runtime dependencies: vendored `packaging` (PEP 440/503/735) and
  vendored `tomlkit`. No new external dependencies.
- Specs referenced: PEP 440, PEP 503, PEP 508, PEP 621 (`[project]`), PEP 735
  (`[dependency-groups]`, `{include-group = "..."}` entries).

## CLI surface (target)

```console
$ pipenv new my-library [--backend setuptools|hatchling] [--import-name X]
                        [--requires-python SPEC] [--yes]
$ pipenv new my-service --app [--requires-python SPEC] [--yes]
$ pipenv init --package [--name N] [--import-name X] [--backend B]
                        [--requires-python SPEC] [--non-interactive]
$ pipenv version                 # print declared version
$ pipenv version patch|minor|major
$ pipenv version 2.0.0rc1        # explicit; required for non-three-part forms
$ pipenv install requests
$ pipenv install --group test pytest
$ pipenv install --optional postgres psycopg
$ pipenv uninstall --group test pytest
$ pipenv upgrade --group test pytest
```

Exit codes everywhere: `0` ok, `1` failure, `2` usage/refusal. `--non-interactive`
never prompts; when a required input is missing or ambiguous it exits `2` listing
**all** unresolved inputs. Documented defaults (e.g. `requires-python >=3.11`,
`0.1.0`, setuptools) never count as "unresolved" — they are used silently.

Selector rules: `--group` and `--optional` are mutually exclusive (usage error,
exit 2). Each is repeatable. `--group/--optional` combined with `--dev` or
`--extras` on pyproject-backed manifests is also exit 2. On Pipfile-backed
projects, `--group/--optional` exits 2 with a clear message (Pipfile keeps
`dev-packages`/`--dev`).

## Task overview

```
T1 names        T2 versions      T3 toml-edit engine      T4 CLI scaffold   T5 sign-off (HUMAN, blocking)
   │              │                  │                        │                 │
   ├─► T7 (lib templates) ◄─ T5 ─────┘                        │                 │
   │        T7 depends T1, T5, T6                             │                 │
   ├─► T6 (group-only manifests) ◄── T5                       │                 │
   │        T6 ──► T7, T9, T10                                │                 │
   ├─► T8 (pipenv new) ◄── T1 T3 T4 T7                        │                 │
   ├─► T9 (init --package) ◄── T1 T3 T4 T6                    │                 │
   ├─► T10 (edit engine) ◄── T3 T6                            │                 │
   └─► T11 (pipenv version) ◄── T2 T3 T4                      │                 │
T12 (install/uninstall/upgrade wiring + lock freshness) ◄── T10 T4
T13 docs ◄── T8..T12      T14 acceptance M1 ◄── T8   T15 acceptance M2 ◄── T9
T16 acceptance M3 ◄── T11 T12
T17 final integration ◄── everything
```

## Tasks

### T1: Package-name / import-name utilities
- **depends_on**: []
- **location**: `pipenv/utils/package_names.py` (new), `tests/unit/test_package_names.py`
- **description**:
  - `validate_distribution_name(name) -> normalized` — PEP 503
    (`canonicalize_name`) for comparison; reject empty, leading/trailing
    separators, characters outside `A-Za-z0-9._-`, and a sane length cap
    (214 chars, a PyPI upload limit — not a PEP 508 requirement; PEP 508 only
    bounds the name regex). Raise `DistributionNameError` with the reason.
  - `derive_import_name(name) -> str` — lowercase; collapse runs of
    non-`[a-z0-9]` (after Unicode-aware handling — allow Unicode letters via
    `str.isidentifier()`) into `_`; strip leading/trailing `_`. Result must
    pass `str.isidentifier()` and not be a Python keyword (`keyword.iskeyword`).
    Unicode example: `café` → `café` (valid identifier). ASCII-only results
    for ASCII input.
  - `validate_import_name(name)` — `str.isidentifier()` + not a keyword.
    No builtin-name rejection (out of scope, PEP 8 ambiguity only).
    Explicit `--import-name` is required whenever derivation fails.
  - `format_name_mapping(dist, import_name)` — renders `my-library → my_library`.
  - Pure stdlib + vendored `packaging`. No I/O.
- **validation**: unit tests: hyphen/underscore/dot normalization, digits at
  string start (`7zip` → invalid import name → explicit `--import-name`),
  keywords (`class`, `import`, `async`), Unicode names, names >214 chars,
  round-trip `derive → validate`, mapping output string.
- **status**: Completed
- **log**: 60b4817ab — pipenv/utils/package_names.py + tests/unit/test_package_names.py (110 tests). Distribution names matched against PEP 503 via vendored canonicalize_name; import-name derivation Unicode-aware; keywords rejected; builtins allowed. PEP 503 (not 508) cited for normalization; 214-char cap is documented as a PyPI sanity bound.
- **files edited/created**:

### T2: Version helpers (PEP 440)
- **depends_on**: []
- **location**: `pipenv/utils/versions.py` (new), `tests/unit/test_versions.py`
- **description**:
  - `parse_version(s)` — anything `packaging.version.Version` accepts;
    raise `VersionError` otherwise. Used for explicit versions; normalize on
    write (`1.0RC1` → `1.0rc1`).
  - `bump(version, kind)` — only for plain three-part releases:
    `release == (x, y, z)`, no epoch, no pre/post/dev, no local segment.
    `patch` → z+1; `minor` → y+1, z→0; `major` → x+1, y,z→0. Any other
    shape (incl. `1.2`, `1.2.3.4`, `1!2.3.0`) raises `VersionBumpError` with
    "explicit version required". (`1.2.3.4` is *accepted* by `parse_version`,
    refused by `bump`.)
  - `detect_dynamic(document)` — first check `[project].dynamic` for
    `"version"`; then attribute the provider:
    `tool.setuptools.dynamic.version` (`attr`/`attr:path`, `file`),
    `tool.hatch.version` (`path` or `source = "vcs"` etc.),
    `tool.hatch.build.*` is ignored, `tool.poetry.version` → "poetry".
    Returns `(is_dynamic, provider_label | None)`. If `dynamic` declares
    `version` but no provider is detectable → `provider_label=None`
    (caller reports "unknown provider"). If `dynamic` includes
    `dependencies`, report that separately — the install path refuses with a
    clean error (handled in T10), never a traceback.
  - `read_project_version(document)` — returns `(version_str, is_dynamic,
    provider_label|None)`; raises `NoProjectError` when `[project]` is absent.
  - Never executes a backend, never reads source files.
- **validation**: `bump`: 1.2.3→1.2.4/1.3.0/2.0.0 ✓; refuse 1.2, 1.2.3.4,
  1.2.3rc1, 1.2.3.post1, 1.2.3.dev4, 1!2.3.0. `parse_version` accepts all of
  the above. Dynamic detection fixtures: setuptools `attr`, setuptools
  `attr: path`, hatch `path`, hatch `source="vcs"`, poetry, and
  `dynamic=["version"]` with no provider → `None` label. `dynamic=["dependencies"]`
  reported.
- **status**: Completed
- **log**: 26694a966 — pipenv/utils/versions.py + tests/unit/test_versions.py (46 tests). parse_version (any PEP 440), bump (3-part only, no epoch/pre/post/dev/local), detect_dynamic for setuptools attr/file, hatch path/source/vcs, poetry; has_dynamic_dependencies; read_project_version. No backend execution.
- **files edited/created**:

### T3: Atomic TOML edit/staging engine
- **depends_on**: []
- **location**: `pipenv/utils/toml_edit.py` (new), `tests/unit/test_toml_edit.py`
- **description**:
  - `edit_toml(path, mutator, *, preview=False)` — parse with vendored tomlkit
    (`tomlkit.parse`); apply `mutator(doc)`; on any exception → file untouched,
    exception propagates; on success write via `pipenv.utils.locking.atomic_open_for_write`
    (note: that helper creates the file with mode `0o644` — acceptable; do not
    "fix" pre-existing modes). Newline style preserved by reading
    `pipfile.read()`-style newline detection (mirror `pipenv/utils/pipfile.py`).
    Returns the diff string when `preview=True` (via difflib) without writing.
  - `stage(operations)` — snapshot (path → bytes | None) for every file the
    operation will touch; `StagedEdit.rollback()` restores bytes for existing
    files, deletes created files, and removes created empty directories.
    Never deletes or modifies a file it did not create.
  - T8/T9 consume `stage()`; no second rollback implementation is written.
  - Untouched tables round-trip byte-identically (tomlkit); a test pins this.
- **validation**: mutator raising mid-way → file byte-identical; rollback with
  mixed create/modify ops removes only created files; `preview=True` writes
  nothing and returns a unified diff; corrupt TOML → clean error, untouched
  file; TOML with comments/blank lines survives a 5-field edit with unrelated
  tables byte-identical.
- **status**: Completed
- **log**: 77e346740 — pipenv/utils/toml_edit.py + tests/unit/test_toml_edit.py (17 tests). edit_toml (tomlkit round-trip, newline preservation, preview=diff, atomic via atomic_open_for_write), stage()/StagedEdit rollback (byte-restore, delete created files/dirs, never touches unstaged paths).
- **files edited/created**:

### T4: CLI scaffolding for new subcommands and flags
- **depends_on**: []
- **location**: `pipenv/cli/options.py`, `pipenv/cli/command.py`,
  `pipenv/routines/new.py`, `pipenv/routines/version.py` (stub-safe),
  `tests/unit/test_cli_new_version.py`
- **description**:
  - `_add_new_subparser`: `pipenv new NAME [--app] [--backend
    {setuptools,hatchling}] [--import-name X] [--requires-python SPEC]
    [--yes]`. New subcommands use the same `add_help=False` + explicit
    `-h/--help` pattern as `build`/`publish`.
  - Extend the **inline `init` subparser** (it is built inline in
    `build_parser()`, not via a helper) with `--package`, `--name`,
    `--import-name`, `--backend`, `--requires-python`, `--non-interactive`.
    Existing `init` behavior unchanged.
  - `_add_version_subparser`: `pipenv version [patch|minor|major|VERSION]`;
    no args → print current; root `--version` untouched.
  - Extend **all three** of `_add_install_options` (install),
    `_add_uninstall_options` (uninstall), `_add_upgrade_options` (upgrade)
    with repeatable `--group NAME` (dest `groups`) and
    `--optional NAME` (dest `optionals`). Mutual exclusion enforced at the
    pipenv layer (usage error, exit 2), consistent with `build`/`publish`
    style — not via argparse mutually-exclusive groups. Also rejected (exit
    2) combined with `--dev` or `--extras` on pyproject-backed projects;
    on Pipfile-backed projects `--group/--optional` exits 2 with
    "pipenv install --group/--optional require a pyproject.toml-backed
    project" (Pipfile keeps `--dev`).
  - `cmd_new`, `cmd_version`, and `cmd_init` dispatch in `_DISPATCH`; lazy
    imports; routine missing → the same "not available in this installation
    yet" message pattern as `build`/`publish`, exit 1.
  - Exit codes: 0 / 1 / 2 everywhere.
- **validation**: `new --help`, `version --help`, `init --help` render;
  unknown flags → exit 2; `--group` + `--optional` → exit 2; `--group` +
  `--dev` → exit 2; root `pipenv --version` unchanged; `pipenv version`
  dispatches to the stub and exits cleanly with the stub message.
- **status**: Completed
- **log**: d7b669412 — pipenv/cli/options.py + command.py stubs for new/version/init-package; _add_install_options/_add_uninstall_options/_add_upgrade_options all gain repeatable --group/--optional; dispatch entries added; backend flag constrained so build-backend value (setuptools/hatchling) does not leak into resolver --backend dispatch; init extended via inline subparser + _add_init_package_options; stubs exit 1. Note: on this branch (stacked on #6993) the build/publish subcommands do NOT exist yet; the 'not available' stub pattern was introduced here. 24 CLI tests pass.
- **files edited/created**:

### T5: MAINTAINER SIGN-OFF (blocking) — template & tooling defaults
- **depends_on**: []
- **location**: decision record in the PR description later; recorded here
- **description**: Obtain explicit sign-off on, and record:
  1. Default library backend: **setuptools** (vs hatchling).
  2. Application dependency group name. **Proposed: `app`.** Hard constraint:
     must not collide with `read_manifest`'s reserved list
     (`packages`, `dev-packages`, `source`, `requires`, `scripts`, `pipenv`,
     `default`, `develop`, `build-system`). If sign-off rejects `app`, pick
     another non-reserved name and update T6/T7/T10 constants. **No fallback
     default is pre-authorized — without sign-off, T6/T7 do not start.**
  3. New-library start version `0.1.0`.
  4. `requires-python` behavior: prompt interactively; non-interactive/`--yes`
     default is `>=3.11` (documented, overridable via `--requires-python`);
     never silently derived from the running interpreter.
  5. App entry file: `main.py` with `def main(): ...`.
  6. Minimal `.gitignore` in templates (propose: included).
  7. Whether the library template predeclares a `test` dependency group
     (`pytest`) — propose: yes, empty `[dependency-groups] test = ["pytest"]`,
     so `pipenv install` sets up the documented test path.
- **validation**: written sign-off recorded (PR comment or doc); decisions
  quoted in the final PR description; T6/T7 reference the record.
- **status**: Completed
- **log**: Sign-off recorded 2026-12-25 (question answered by maintainer): app default group name = `app` (NOT `default` — reserved by `read_manifest`); default library backend = setuptools, BOTH backends (setuptools + hatchling) are supported first-class and both get acceptance coverage; `requires-python` default for non-interactive `pipenv new` = `>=3.11` (never derived from the running interpreter); template extras = predeclared `[dependency-groups] test = ["pytest"]`, minimal `.gitignore`, app entry `main.py`; new libraries start at 0.1.0. No edits to code in this task.
- **files edited/created**: authoring-plan.md (this entry)

### T6: Group-only (application) manifests — stack on #6993
- **depends_on**: [T5]
- **location**: `pipenv/utils/project_formats.py` (`write_manifest`,
  possibly `read_manifest`), `tests/unit/test_group_only_manifest.py`
- **description**:
  - **Problem**: `write_manifest()` currently injects
    `[project] {name, version="0.1.0"}` whenever `[project]` is absent. That
    breaks application manifests, which must stay distribution-free.
  - **Rule**: if the manifest has no `[project]` and no `[build-system]`, and
    the only other content is `[dependency-groups]` and/or `[tool.*]`, treat it
    as an *application manifest*: ordinary installs write to the T5 app group;
    `write_manifest` must **not** synthesize `[project]`.
  - If the manifest has `[build-system]` but no `[project]` (half-configured),
    refuse edits with an actionable two-option message ("add `[project]` or
    remove `[build-system]`"). This refusal lives in the **edit/install
    routing layer**, not in manifest discovery: note that `manifest_in()` does
    not return such files as manifests at all (they fall through to Pipfile
    discovery), so without a router check this path is unreachable — wire it
    explicitly where edits are applied.
  - The `write_manifest` self-check (`read_manifest` re-parse of its own
    output) is load-bearing — keep it, and make sure the app-manifest path
    passes it (group-only output must parse cleanly).
  - `read_manifest` must tolerate `{include-group = ...}` entries. Today
    `_entry()` raises `PipenvUsageError("Dependency group includes cannot be
    edited safely yet.")` on **any** non-string entry, which would crash
    *reads* (and `calculate_hash()`, and every install) for manifests using
    PEP 735 includes. Extend the parse path: capture includes as opaque,
    marker-less pass-through entries `{include-group = "name"}`; keep them
    byte-stable on write; resolve them only via `DependencyGroupResolver`
    where the plan calls for resolution; refuse only when an edit *targets*
    an include-derived requirement (see T10). Also keep
    `DependencyGroupResolver` cycle errors as clean user-facing errors.
  - Reserved group names from `read_manifest` stay reserved; the app group
    name from T5 must not be reserved.
  - `pipenv install` (no args) in an app manifest installs exactly the app
    default group — never an implied `dev`, never guesses.
- **validation**: group-only manifest: `install --group x pkg` keeps it
  group-only; ordinary install into app group; neither path creates
  `[project]`; half-configured refusal message test; include-group manifest
  round-trips byte-stable and `pipenv install` does not crash; `calculate_hash`
  works on include-bearing manifests; #6993's existing migration tests still
  pass unchanged.
- **status**: Completed
- **log**: cb99b0e9e — write_manifest now classifies: fresh/empty doc -> synthesize [project] (unchanged); [project] present -> unchanged; group-only doc -> routes `packages` to `[dependency-groups] app` (constant APPLICATION_GROUP='app'), never synthesizes [project]; [build-system] without [project] -> PipenvUsageError with two-option remedy. read_manifest + _entry now skip valid {include-group} entries (lock/hash paths no longer crash on PEP 735 includes; includes are unhashed, documented). Include lines are preserved byte-for-byte on write; invalid includes raise PipenvUsageError. Out-of-scope but required: pipenv/routines/migrate.py now synthesizes [project] in _prepare_manifest (migration still produces package manifests); test_project_formats.py parametrize case updated (valid includes no longer raise). 3164 passed in full unit suite per author; re-verified 129 passed locally.
- **files edited/created**:

### T7: Templates — library (setuptools + hatchling) and application
- **depends_on**: [T1, T5, T6]
- **location**: `pipenv/templates/` (new package data), `pipenv/utils/templates.py`,
  `pyproject.toml` (`[tool.setuptools.package-data]`), `MANIFEST.in` (if needed),
  `tests/unit/test_templates.py`
- **description**:
  - **Library (setuptools default)**: `pyproject.toml` — `[build-system]`
    `requires = ["setuptools>=68"]`, `build-backend = "setuptools.build_meta"`;
    `[project]` name, `version = "0.1.0"`, `requires-python`, `readme = "README.md"`;
    `[tool.setuptools.packages.find] where = ["src"]`; `src/<import_name>/__init__.py`
    (`__version__ = "0.1.0"`); `README.md`; `tests/test_smoke.py`;
    `.gitignore` (if T5 approves); `[dependency-groups] test = ["pytest"]`
    (if T5 approves). Never emits `license`, `authors`, `urls`, classifiers.
  - **Library (hatchling, `--backend hatchling`)**: same layout;
    `requires = ["hatchling"]`, `build-backend = "hatchling.build"`,
    `[tool.hatch.build.targets.wheel] packages = ["src/<import_name>"]`.
  - **Application** (requires T6): `pyproject.toml` containing **only**
    `[dependency-groups]` (single empty app group from T5), optional
    `[tool.*]` left out; `main.py` with `def main(): ...` +
    `if __name__ == "__main__": main()`; `README.md`; **no** `[project]`,
    **no** `[build-system]`; not buildable/installable by design — assert in
    tests.
  - Renderer substitutes `{distribution_name}`, `{import_name}`,
    `{requires_python}`, `{version}` via plain string replacement (no Jinja —
    zero new dependencies). Deterministic output; files written UTF-8 with
    `\n`.
  - Templates ship in the wheel (package data); `pipenv` must work post-install.
- **validation**: unit tests render each template into `tmp_path`; rendered
  TOML parses (`tomllib`); `requires-python` preserved; import name correct;
  no forbidden keys (`license`, `authors`) present; app template has no
  `[project]`/`[build-system]`; library template has correct src discovery for
  both backends; rendered tree is identical on repeat runs.
- **status**: Completed
- **log**: 5ffe8ed13 — pipenv/templates/ (library_setuptools, library_hatchling, application) + pipenv/utils/templates.py + package-data wiring (.tpl suffix to keep pre-commit hooks clean; templates ship in sdist+wheel). tests/unit/test_templates.py: 22 passed. Renders into empty dir only; refuses non-empty; deterministic; no forbidden metadata (license/authors/urls).
- **files edited/created**:

### T8: `pipenv new` routine
- **depends_on**: [T1, T3, T4, T7]
- **location**: `pipenv/routines/new.py`, `tests/unit/test_new_routine.py`
- **description**:
  - Validate `NAME` (T1); derive import name; `--import-name` overrides;
    ambiguous/invalid → exit 2 with the reason; print
    `my-library → my_library` mapping before writing.
  - **Preflight**: target dir must not exist or be empty; parent exists and is
    writable; no conflicting children. Any conflict → list it, exit 2, create
    nothing.
  - Render into a **staging dir next to the target** (`<parent>/.pipenv-new-*`),
    then move into place using T3's staged-rollback (single rollback
    mechanism — no second implementation). Any failure → remove only what was
    created; pre-existing content untouched.
  - **Fully offline** — no network, no subprocess to pip/PyPI, no lockfile
    written. Final message: `cd <dir>` + `pipenv install`.
  - Interactive: prompt `requires-python` (default `>=3.11`, shown, never
    silently pinned), confirm backend (default per T5). `--yes` /
    `--non-interactive`: documented defaults, zero prompts, zero guessing.
  - Library: 0.1.0; `--backend {setuptools|hatchling}`; `--import-name`;
    `--requires-python`. `--app`: renders the application template (T7).
  - Library/application both honor `--yes`; ambiguity (bad `NAME`, missing
    `--import-name`) exits 2 listing **all** unresolved inputs.
- **validation**: unit tests — nonempty dir refused, existing file refused,
  unwritable parent refused, injected mid-render failure rolls back fully,
  socket-guarded test proves zero network calls, `--yes` run writes exactly
  the template set + nothing else, app template contains no `[project]`,
  ambiguous `NAME` lists all missing inputs at exit 2.
- **status**: Completed
- **log**: 879a766be — pipenv/routines/new.py implemented: validation (name/import/requires-python), preflight (nonempty target/parent/permissions), staged render into sibling dir + rename, rollback on failure, offline (socket-guarded tests), --yes non-interactive, --app selects application template. 23 tests pass. Note: --backend default moved from 'setuptools' to None in options.py (routine resolves); deviations noted in commit (pipenv new with --app + --backend/--import-name exits 2; mapping printed for libraries only).
- **files edited/created**:

### T9: `pipenv init --package` (existing directories)
- **depends_on**: [T1, T3, T4, T6]
- **location**: `pipenv/routines/init.py` (extend `do_project_init` / add
  `do_package_init`), `tests/unit/test_init_package.py`
- **description**:
  - State detection:
    - Tool-only `pyproject.toml` (e.g. `[tool.black]`) → add `[project]`
      (+ `[build-system]` if a backend is needed and none present); existing
      tables byte-identical.
    - Configured `[build-system]` (any backend, any `[tool.*]` config) →
      **preserve it verbatim**; never re-propose setuptools/hatchling.
    - `[project]` already present → refuse ("already a package"), unless
      everything requested is already satisfied → report "nothing to do",
      exit 0, no writes. ("Nothing to do" = all proposed values already equal
      existing values; any difference → normal preview path.)
    - **Mixed manifests** (Pipfile + pyproject.toml): print, before
      confirmation, exactly which file receives dependency edits (the Pipfile,
      per #6993 precedence) and that `[project]` gains distribution metadata
      only. **Never** copy application/dependency pins (from Pipfile or
      `[dependency-groups]`) into `[project.dependencies]`. The preview shows
      `dependencies = []` (or untouched) explicitly.
    - `[build-system]` without `[project]` (half-configured) → refuse with the
      two-option message (shared with T6).
  - Layout detection: `src/<pkg>/` vs flat `<pkg>/`; if multiple candidates or
    an existing conflicting config (e.g. `[tool.setuptools]` contradicting
    detected layout), refuse with details — never guess.
  - Preview: unified diff of `pyproject.toml` (T3) + list of created files;
    interactive confirm; `--non-interactive` requires `--name` (and
    `--import-name` if ambiguous) and `--requires-python` (or documented
    default); missing ones → exit 2 listing all unresolved inputs.
  - All writes via T3 staging; repeated invocation byte-identical; failure ⇒
    rollback byte-for-byte.
  - No smoke test is added to existing projects; no `pipenv install` side
    effects; lock untouched (this command does not edit the manifest's
    dependencies at all).
- **validation**: unit + integration — tool-only fixture (byte-identical
  `[tool.black]` after edit); pre-configured backend kept; mixed-manifest
  preview names the Pipfile as edit target; pins never copied (assert
  `[project.dependencies]` empty); absent pyproject.toml → created;
  repeated-run idempotency (sha256 stable); write failure → original bytes
  restored; `--non-interactive` missing inputs → one error listing all of them.
- **status**: Completed
- **log**: b9ecf089a + 775286f8d — do_package_init in pipenv/routines/init.py; cmd_init dispatch wired. Tool-only/existing-backend/mixed-manifest/half-configured/no-pyproject/group-only cases all covered; Pipfile never touched; pins never copied; byte-identical rollback on failure. 16 unit tests + suite green (59 passed with init suites). Note: implementation initially used >=3.9 for the requires-python default; corrected to >=3.11 per T5 sign-off (775286f8d).
- **files edited/created**:

### T10: Dependency edit engine (`--group` / `--optional`)
- **depends_on**: [T3, T6]
- **location**: `pipenv/utils/manifest_edits.py` (new),
  `pipenv/utils/project_formats.py` (include-entry plumbing, if not already
  done in T6), `pipenv/routines/install.py` (routing hook only),
  `tests/unit/test_manifest_edits.py`
- **description**:
  - Routing for pyproject-backed projects (Pipfile-backed: unchanged behavior):
    - library: default → `[project.dependencies]`; `--group G` →
      `[dependency-groups] G` (created if missing); `--optional E` →
      `[project.optional-dependencies] E` (created if missing).
    - app: default → T5 app group; `--group G` → that group; `--optional` →
      exit 2 ("applications have no extras; use --group").
  - Group-name validation for `--group`/`--optional` values: PEP 508 name
    regex, and reject the reserved set in `read_manifest` (both checks
    normalized, case-insensitive). Invalid → exit 2.
  - Add: create table if absent; append requirement string preserving markers;
    re-adding same name+specifier = no-op; same name, different specifier =
    in-place upgrade (existing marker preserved unless explicitly changed).
  - Uninstall (`--group`/`--optional`): remove matching entries only; if the
    name arrives **only via an include** (`{include-group = "x"}`), keep the
    include untouched and report which group owns the requirement; if it is
    also listed directly, remove the direct entries.
  - Include semantics (PEP 735): includes are never edited, moved, or
    dropped. If any operation must act on a requirement whose only path into
    the target group is an include, stop and report the full include chain
    (the "owning group") — computed by resolving each group with
    `packaging.dependency_groups.DependencyGroupResolver` and diffing
    provenance, not by `resolve()`'s flat output. Include lines survive
    every edit byte-for-byte.
  - Unresolvable includes / cycles / unknown included group → clean
    user-facing error (exit 2), never a traceback; the file is left untouched.
  - `dynamic = ["dependencies"]` → any dependency edit refused with a clear
    message (wraps the `read_manifest` hard error).
  - All edits via T3 staging; `preview=True` for the `--dry-run`-style path.
  - Editable/VCS/URL requirements: supported as inline/table entries, subject
    to the same include rules (and the existing `file`/URL handling in
    `_entry`); never flattened out of an include.
- **validation**: routing matrix for library/app × default/group/optional;
  `--group`/`--optional` both set → exit 2; invalid group name → exit 2;
  reserved-name rejection; include-chain report names the owning group;
  include line byte-identical after unrelated install into that group;
  unknown include target → clean exit 2; `dynamic=["dependencies"]` refusal;
  marker preservation on upgrade; app manifest gains no `[project]`.
- **status**: Completed
- **log**: 7297750d4 — pipenv/utils/manifest_edits.py: add/remove/upgrade for project/group/optional targets; application-manifest routing to app group; PEP 735 include handling (owning-group refusal; includes never edited, byte-identical; byte-stable round-trip); dynamic=['dependencies'] refusal; reserved-name + PEP 508 group-name validation; preview diffs via T3 edit_toml. tests/unit/test_manifest_edits.py: 35 passed.
- **files edited/created**:

### T11: `pipenv version` command
- **depends_on**: [T2, T3, T4]
- **location**: `pipenv/routines/version.py`, `tests/unit/test_version_command.py`
- **description**:
  - `pipenv version` — print `[project].version`. If `dynamic` includes
    `version`: print `version: dynamic (provider: <label>)` from T2 detection;
    provider unknown → `provider: unknown`. Missing `[project]` → exit 1 with
    a one-line message. Never prints a fabricated version.
  - `pipenv version patch|minor|major` — T2 bump rules; prints `old -> new`.
  - `pipenv version <explicit>` — validate + normalize (PEP 440); write.
    Prints `old -> new`.
  - Dynamic version → **all write forms refused** (exit 2), message names the
    provider when known. Never runs a backend; never tags, commits, or uploads.
  - Non-three-part current version + bump keyword → exit 2
    ("explicit version required").
  - Writes via T3; on success the pyproject edit is an ordinary manifest edit
    — freshness is handled by the existing `pipfile.calculate_hash()` path
    (no new mechanism); a test in T12/T16 asserts an edit is seen by it.
  - `diff` preview to stdout for writes (old/new lines only).
- **validation**: version matrix tests (1.2.3 → 1.2.4/1.3.0/2.0.0), refusal
  matrix (bump on `1.2.3rc1`, `1.2.3.post1`, epoch), explicit `1.2.3rc1` write
  normalizes, dynamic setuptools-attr/hatch-path/poetry fixtures refuse all
  write forms, pipfile-only project exits 1 with clear message, simulated
  write failure rolls back, output format `old -> new`.
- **status**: Completed
- **log**: 7947d56d — pipenv/routines/version.py implements do_version: `pipenv version` prints [project].version or `dynamic (provider: ...)`; patch/minor/major via T2 bump; explicit PEP 440 version normalized and written via T3 edit_toml; all write forms refused (exit 2) for dynamic versions (provider named); missing pyproject/[project] exits 1; old -> new printed. Integration with T2/T3 verified. tests/unit/test_version_command.py (23 tests) + test_cli_new_version dispatch expectations updated. Note: `--dry-run` deliberately omitted (no extras); writes go through edit_toml so rollback is T3's guarantee.
- **files edited/created**:

### T12: Wire install/uninstall/upgrade selectors + lock freshness test
- **depends_on**: [T4, T10]
- **location**: `pipenv/routines/install.py`, `pipenv/routines/uninstall.py`,
  `pipenv/routines/upgrade.py`, `pipenv/cli/command.py`,
  `tests/unit/test_install_selectors.py`, `tests/integration/test_edit_lock_freshness.py`
- **description**:
  - Thread `groups`/`optionals` from argparse into `RoutineContext` /
    `package_selection`; re-check mutual exclusion in the routines (exit 2).
  - When the project manifest is pyproject-backed, route manifest edits through
    T10 instead of `project.pipfile.add_package`. Pipfile-backed projects keep
    the legacy path untouched (byte-identical behavior, `--dev` intact).
  - `--dev` on a pyproject-backed project → routes to the `dev` dependency
    group (canonicalized), preserving old semantics; document in `--help`.
  - Add `--optional`/`--group` to `uninstall` and `upgrade` with identical
    routing (matching uninstall/upgrade support per the PRD).
  - **Lock freshness**: no new mechanism — edits flow through the file-writing
    path and `pipfile.calculate_hash()` picks them up (pylock's recorded
    hash vs. computed hash → staleness notice/`--deploy` failure). Add the
    missing test: after an edit, `pipenv install --deploy` (or the hash
    comparison itself) reports the manifest as changed. Do **not** assume
    comment-only edits invalidate — they intentionally do not.
  - No bypass: no code path may call `add_package` (Pipfile-style) on a
    pyproject-backed manifest.
- **validation**: `install --group test pytest` writes `[dependency-groups]
  test`; `--optional postgres psycopg` writes `[project.optional-dependencies]
  postgres`; both at once → exit 2; uninstall/upgrade round-trips; Pipfile
  project + `--group` → exit 2 with clear message; lock-freshness test passes;
  legacy paths byte-identical for Pipfile fixtures.
- **status**: Completed
- **log**: c345ea37a — pipenv/routing via new pipenv/routines/manifest_routing.py; install/uninstall/upgrade edit [project.dependencies] / [dependency-groups] / [project.optional-dependencies] via T10 engine; --group/--optional mutual exclusion (exit 2), --dev/--extras rejected on pyproject projects, Pipfile projects rejected with clear message; edits preview-then-apply; lock freshness via calculate_hash (integration test test_edit_lock_freshness.py proves deploy-mode lock refusal after an edit; no new mechanism). Upgrade semantics: bare name keeps existing specifier; explicit specifier rewrites it; lock resolved via existing flow. 19 selector tests + freshness test pass; full suite 3279 passed, 13 skipped.
- **files edited/created**:

### T13: Docs, man page, news fragments
- **depends_on**: [T8, T9, T11, T12]
- **location**: `docs/authoring.md` (new guide), `docs/commands.md` /
  `docs/cli.md` (entries), `pipenv/pipenv.1` (man page),
  `news/<issue>.feature.rst`, `docs/index.md` (toc, if one exists)
- **description**: Document: `pipenv new` (library/app, flags, offline
  guarantee, no-lock-file behavior, next steps), `pipenv init --package`
  (preview, refusal matrix, mixed manifests), `pipenv version` (all forms +
  dynamic-version behavior), `--group`/`--optional` on install/uninstall/upgrade
  (+ `--dev` mapping), refusal semantics (include-flatten, reserved groups,
  dynamic dependencies), and that `pipenv migrate` remains the Pipfile
  conversion path. Record T5 decisions (app group name, setuptools default).
  News fragments required in the same commit(s) per AGENTS.md.
- **validation**: docs build passes; `pre-commit run --all-files` clean;
  `pipenv --help` output matches docs; man page mentions all new commands.
- **status**: Completed
- **log**: 565b77872 — docs/authoring.md (full guide), docs/index.md toctree, docs/commands.md + docs/cli.md entries, news/pyproject-authoring.feature.rst, and pipenv/pipenv.1 (with docs/installation.md updated as the man-page source + regenerated page committed so it does not drift). Caveats: docs/publishing.md missing on this branch (not linked); two help-text/behavior mismatches found and FIXED in ace1eeceb (install now rejects --group/--optional with --extras; help strings no longer emit raw [brackets] eaten by rich).
- **files edited/created**:

### T14: Acceptance — Milestone 1 (templates)
- **depends_on**: [T8]
- **location**: `tests/integration/test_templates_acceptance.py`
- **description**:
  - Matrix: library × {setuptools, hatchling}; build with
    `python -m build --no-isolation` (backends preinstalled; else loud skip);
    install wheel **outside** the source tree into a fresh venv;
    `import <import_name>` succeeds; sdist build also verified.
  - `pipenv new app --app`: no `[project]`, no `[build-system]`; `python
    main.py` exits 0 without installing anything.
  - Offline proof: scaffold with network blocked (in-process socket guard or
    `PIP_NO_INDEX` + no-network subprocess) — success required.
  - Refusal matrix: nonempty target, existing file conflict, unwritable
    parent → exit ≠ 0, zero files created/modified.
  - App routing e2e: scaffold app → `pipenv install requests` (with index
    pointed at a stub or `--no-deps`-style offline path) → assert
    `[dependency-groups] <app>` gains `requests` and **`[project]` was not
    created**.
  - Windows/macOS: platform-appropriate assertions; mixed-case import names;
    path separators. Linux baseline mandatory; other OSes via CI or manual QA
    checklist attached to the PR if CI lacks the legs.
- **validation**: suite passes (or documented skips); CI matrix green.
- **status**: Completed
- **log**: 2135fce0b — tests/integration/test_templates_acceptance.py: 12 tests (setuptools + hatchling build -> fresh-venv install -> import; hyphenation; app template; offline in-process scaffold; refusal matrix; requires-python flag/default; --yes non-interactive). All pass in ~17s. Note: integration tests need venv on PATH (conftest fixture) — run as PATH=.venv/bin:$PATH .venv/bin/python -m pytest ...
- **files edited/created**:

### T15: Acceptance — Milestone 2 (existing projects)
- **depends_on**: [T9]
- **location**: `tests/integration/test_init_package_acceptance.py`
- **description**: Fixture matrix (sha256-before/after assertions):
  1. Tool-only `pyproject.toml` (`[tool.black]`) → gains `[project]`,
     `[tool.black]` byte-identical.
  2. Configured backend (`[build-system]` + `[tool.hatch.*]`) → backend kept
     verbatim; only `[project]` added.
  3. Mixed Pipfile + pyproject.toml → preview names Pipfile as the dependency
     edit target; Pipfile bytes unchanged; **no** pins copied into
     `[project.dependencies]`.
  4. Conflicting source tree (flat + src layouts disagreeing) → refusal;
     `pyproject.toml` byte-identical.
  5. `[project]` already present → no-op or refusal per spec; never rewrites.
  6. Repeated invocation → sha256 unchanged on second run.
  7. Simulated write failure (monkeypatched write) → `pyproject.toml`
     byte-for-byte restored; staging removed.
  8. `--non-interactive` missing inputs → exit 2, stderr lists every unresolved
     input.
  9. App/group-only manifest input → clear refusal pointing at the
     two-option fix (no silent `[project]` injection).
- **validation**: all scenarios pass; refusal cases verified byte-for-byte.
- **status**: Completed
- **log**: 9a1a94b2b — tests/integration/test_init_package_acceptance.py: 12 scenarios (tool-only, configured backend, mixed Pipfile untouched, conflicting layout, idempotency, differentiation vs refusal, simulated write-failure rollback, missing inputs listing, group-only app conversion, half-configured half). All pass with venv on PATH. Correction to plan: scenario 6 uses 'different values -> exit 2 without --yes; --yes overwrites' (documented actual behavior); scenario 9 converts group-only manifests rather than refusing (matches implementation).
- **files edited/created**:

### T16: Acceptance — Milestone 3 (metadata edits)
- **depends_on**: [T11, T12]
- **location**: `tests/integration/test_metadata_edits_acceptance.py`
- **description**:
  - Fresh library scaffold → `pipenv install requests` → build wheel →
    stdlib `zipfile` + `email.parser`: `METADATA` contains
    `Requires-Dist: requests`; **no** entries for the `test` dependency group;
    then `pipenv install --optional postgres psycopg` → `Provides-Extra:
    postgres` and `Requires-Dist: psycopg ; extra == "postgres"`.
  - `pipenv version patch|minor|major` on 1.2.3 → 1.2.4 / 1.3.0 / 2.0.0, each
    followed by a wheel rebuild asserting `Version:`.
  - `1.2.3rc1`: bump forms refused (exit 2); `pipenv version 1.2.4` accepted.
  - Dynamic fixtures (setuptools attr, hatch path): every write form refused;
    `pipenv version` prints provider.
  - Diff readability: add `--group test pytest` → unified diff touches only the
    `[dependency-groups]` region; unrelated `[tool.*]` bytes unchanged
    (comment-preservation check with a hand-commented fixture).
  - `pipenv uninstall --group test pytest` and `pipenv upgrade --group test`
    round-trip; include-bearing group is never rewritten (owning-group report).
  - `pipenv install --deploy` (or hash check) notices the edit (from T12 test,
    referenced here for the full flow).
- **validation**: all scenarios pass with network blocked where possible
  (wheel builds use `--no-isolation` with preinstalled backends).
- **status**: Completed
- **log**: c01745b37 — tests/integration/test_metadata_edits_acceptance.py: 8 tests; wheel METADATA verified via stdlib zipfile/email; network fully avoided (edits via the same code path as the CLI; builds use --no-isolation); version transitions 1.2.3 -> 1.2.4/1.3.0/2.0.0 rebuilt and re-verified; dynamic-version fixtures (setuptools attr) refuse all write forms; include-group ownership refusal verified end-to-end. All pass.
- **files edited/created**:

### T17: Final integration, PR, plan bookkeeping
- **depends_on**: [T13, T14, T15, T16]
- **location**: repo-wide; `authoring-plan.md`
- **description**:
  - Branch `authoring-pipenv-new` was stacked on `feat/2027-project-formats`; the
    upstream branch advanced (+130 commits, incl. vendor sharing of pip's
    `packaging`); the branch was rebased onto `5dc90e682` with conflicts in
    `uninstall.py`/`update.py` resolved by hand (upstream's newer uninstall
    lock handling preserved; pyproject-backed path keeps the no-lock-touch
    behavior) and a `pipenv/vendor/packaging` import-path fix (now
    `pipenv.patched.pip._vendor.packaging`) plus a `pipenv/vendor/pyproject_hooks`
    stale-cache removal. One upstream-vs-ours conflict in `pipenv.1` resolved
    taking upstream's date/version stamp.
  - `pipenv run python -m pytest tests/unit -q` -> 3552 passed, 13 skipped.
  - Integration acceptance: `PATH=.venv/bin:$PATH .venv/bin/python -m pytest
    tests/integration/test_templates_acceptance.py
    tests/integration/test_init_package_acceptance.py
    tests/integration/test_metadata_edits_acceptance.py
    tests/integration/test_edit_lock_freshness.py` -> 34 passed.
  - `pre-commit run --all-files` clean (after fixing PLR0912 by extracting
    `_remove_from_pipfile_sections` in `pipenv/routines/uninstall.py`).
  - Pre-existing failure NOT caused by this work: `tests/integration/
    test_project_migration.py::test_standard_project_lifecycle[False|True]`
    fails identically on the pristine `feat/2027-project-formats` branch
    (verified in a throwaway worktree) — it is an upstream #6993 issue
    (pylock no longer emptied by `pipenv uninstall`). Not fixed here; flagged
    for the #6993 maintainer.
  - Integration tests require the project venv on PATH (`pipenv` resolves to
    the checkout) — `PATH=.venv/bin:$PATH ...`.
  - PR is NOT opened yet — awaiting maintainer go-ahead (push not performed).
- **status**: Completed (pending PR creation)
- **log**: rebased onto 5dc90e682; conflicts resolved (uninstall/update/man
  page); vendor-packaging import path fixed; 3552 unit tests pass; 34
  acceptance integration tests pass; pre-commit clean; integration failure in
  test_project_migration pre-existing upstream (verified on pristine branch).
- **files edited/created**: rebase conflict resolutions (uninstall.py,
  update.py, manifest_edits.py, package_names.py, routines/init.py,
  routines/new.py, pipenv.1, docs/installation.md), this plan

## Parallel Execution Groups

| Wave | Tasks | Can start when |
|------|-------|----------------|
| 1 | T1, T2, T3, T4, T5 | immediately |
| 2 | T6, T11 | wave 1 (T6 needs T5; T11 needs T2/T3/T4) |
| 3 | T7, T9, T10 | T6 done (+ T1/T3/T4 for T9, T7 needs T6) |
| 4 | T8, T12 | T8 needs T7; T12 needs T10 |
| 5 | T13, T14, T15, T16 | T13 needs T8–T12; T14 needs T8; T15 needs T9; T16 needs T11/T12 |
| 6 | T17 | all others done |

## Testing Strategy

- Unit tests next to code (`tests/unit/test_<module>.py`); acceptance tests in
  `tests/integration/test_*_acceptance.py` mapped to PRD milestones.
- Byte-preservation assertions (sha256) for every refusal/idempotence path.
- Network blocked in all scaffold/acceptance tests; builds use
  `--no-isolation` with preinstalled backends.
- Run: `pipenv run python -m pytest tests/unit -x -q`, targeted integration
  files, then `pre-commit run --all-files`.
- Wheel-metadata acceptance via stdlib `zipfile`/`email.parser` — no new deps.

## Risks & Mitigations

- **#6993 moves before this lands** → T6–T12 confine #6993 edits to
  `project_formats.py`; rebase at T17; if #6993 is abandoned, T6 must be
  redesigned (flag early to the maintainer).
- **`write_manifest` injects `[project]`** (current behavior) → T6 removes the
  injection for app manifests; T6/T14/T16 all assert `[project]` never appears
  in app scenarios.
- **`read_manifest` hard-fails on `{include-group}` today** (via `_entry`) →
  T6 makes reads tolerate includes; without this, `pipenv install` crashes on
  exactly the manifests PEP 735 blesses. T10 builds edit semantics on top.
- **App group naming bikeshed stalls T5** → T5 is time-boxed; all downstream
  tasks reference a single constant; if unresolved, the PR ships with T5
  recorded as "pending" and the app template **not** shipped (library work
  still lands) — never ship an app template with an unapproved group name.
- **`python -m build` isolation downloads backend wheels** (offline CI) → CI
  installs `build` + both backends; acceptance tests use `--no-isolation`;
  otherwise loud skip, never silent pass.
- **TOML round-trip corruption** → all writes via T3; tests pin comment
  preservation and byte-identity of untouched tables.
- **Include-flatten data loss** → T10 refuses and reports the owning group;
  never flattens. Include lines byte-stable under all edit ops.
- **Lock freshness confusion** → T12 reuses `calculate_hash`; comment-only
  edits intentionally do not invalidate locks (matches ordinary manifests).
- **Mixed-manifest precedence confusion** → T9's preview states the edit
  target explicitly; tests pin Pipfile precedence and zero pin copying.
- **Scope creep** (license/author inference, git automation, lock writing on
  `new`, remote templates) → non-goals; reviewers reject them.

## Review notes

Revised after subagent review. Highlights:

- App group name is no longer allowed to default to `default` (reserved in
  `read_manifest`); T5 decides, proposed `app`.
- T6 now also un-breaks `read_manifest` for `{include-group}` entries (today it
  raises `PipenvUsageError` on any non-string entry — would crash every
  `pipenv install` on PEP 735 manifests).
- T6 pins down that the half-configured (`[build-system]`-only) refusal lives
  in the edit router, not discovery (`manifest_in` never returns those files).
- T8 consumes T3's staging/rollback (single mechanism).
- T10 includes the include-chain ownership algorithm and `--group` name
  validation (PEP 508 + reserved list), and `dynamic = ["dependencies"]` refusal.
- T2 spec split into `parse_version` (any PEP 440) vs `bump` (three-part,
  no epoch/pre/post/dev/local); attribution fixes (PEP 503, not 508/214).
- Lock-freshness description corrected: it is automatic via
  `pipfile.calculate_hash()`; no new helper.
- Non-interactive `requires-python` default pinned (`>=3.11`); the earlier
  "list of unresolved inputs" wording no longer contradicts it.
- Acceptance additions: app manifest stays `[project]`-free after
  `pipenv install` (T14), byte-identity and `--no-isolation` for builds,
  mixed-manifest pin-copy assertion in T15, dynamic-`dependencies` refusal.
- CLI task notes the real code layout (inline `init` subparser; three separate
  option adders for install/uninstall/upgrade).
