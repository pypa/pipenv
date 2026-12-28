# Authoring packages and libraries with Pipenv

This guide covers the project-authoring commands added to Pipenv: scaffolding
a new project, adopting `pyproject.toml` metadata in an existing directory,
managing the version of a project, and editing dependency declarations in
`pyproject.toml` directly. All of these commands work offline and never touch
a lock file as a side effect.

If you are converting an existing `Pipfile` project to `pyproject.toml`, use
[`pipenv migrate`](pylock.md) instead. This guide covers *greenfield* and
*incremental authoring* of `pyproject.toml` projects.

## Creating a new project: `pipenv new`

```console
$ pipenv new my-library
```

creates `./my-library/` as a **library** project: a `src/`-layout package with
`pyproject.toml`, a `tests/` directory, a minimal `.gitignore`, and a
`README.md`. Libraries start at version `0.1.0`.

```console
$ pipenv new my-service --app
```

creates `./my-service/` as an **application**: a `pyproject.toml` with only a
`[dependency-groups]` table (no `[project]`, no `[build-system]`), a
`main.py`, a `README.md`, and a `.gitignore`. Applications carry no
distribution metadata and no version.

### What gets written

Library (default, `--backend setuptools`):

```text
my-library/
├── pyproject.toml           # [build-system], [project], [dependency-groups]
├── README.md
├── .gitignore
├── src/
│   └── my_library/
│       └── __init__.py      # __version__ = "0.1.0"
└── tests/
    └── test_smoke.py        # import smoke test
```

The library `pyproject.toml` declares `setuptools>=68` with
`setuptools.build_meta` (or `hatchling` / `hatchling.build` with
`--backend hatchling`), a `[project]` table with the distribution name,
version `0.1.0`, `requires-python`, an empty `dependencies` list, and a
`[dependency-groups]` table with `test = ["pytest"]`. The setuptools backend
adds `[tool.setuptools.packages.find] where = ["src"]`; the hatchling backend
adds `[tool.hatch.build.targets.wheel] packages = ["src/<import_name>"]`.

Application (`--app`):

```text
my-service/
├── pyproject.toml           # [dependency-groups] app = [] and nothing else
├── README.md
├── .gitignore
└── main.py
```

### Naming rules

- `NAME` is validated as a [PEP 503](https://peps.python.org/pep-0503/)
  distribution name (ASCII letters, digits, `.`, `-`, `_`; no leading or
  trailing separator; at most 214 characters). The directory is created as
  `<cwd>/NAME` with the name exactly as given.
- The import name for a library is derived from `NAME` (lowercased, runs of
  non-alphanumerics collapsed to `_`, leading/trailing `_` stripped, must be
  a valid Python identifier and not a keyword). Override it with
  `--import-name`. The derived mapping is printed before anything is written:
  `my-library → my_library`. Applications have no import name
  (`--import-name` is rejected with `--app`).
- `--requires-python SPEC` sets `requires-python` (default `>=3.11`).
  The specifier must be valid according to [PEP 440](https://peps.python.org/pep-0440/)
  specifiers.
- `--backend setuptools|hatchling` selects the library build backend
  (default `setuptools`). It is rejected with `--app`.

### Safety invariants

`pipenv new` is deliberately boring:

- **Fully offline.** No network access, no subprocesses, and no lock file
  is ever written.
- The target directory must not exist, or exist and be **completely
  empty** — a lone `.git` directory counts as non-empty and is refused. The
  parent directory must exist and be writable. Any violation lists every
  problem found and exits with code 2; nothing is created.
- Files are rendered into a staging directory next to the target and renamed
  into place. On any failure the staging tree is discarded and the rename
  target is removed; pre-existing content is never touched.
- It never writes a license, author, or repository URL — those are project
  decisions, and nothing is inferred from your local git config.
- Exit codes: `0` on success, `1` on an internal failure (e.g. the staging
  rename fails), `2` for usage errors and refused preconditions.

### Interactivity and `--yes`

In a terminal, `pipenv new` prompts for `requires-python` (default
`>=3.11`), the library backend (default `setuptools`, skipped when
`--backend` is given), and a final confirmation. `--yes` (or a non-terminal
stdin) skips all prompts and uses the documented defaults; missing or
invalid input in non-interactive mode exits 2 and lists every problem.

```console
$ pipenv new my-library --requires-python '>=3.9' --backend hatchling --yes
```

## Adopting packaging in an existing directory: `pipenv init --package`

`pipenv init --package` turns the current directory into a distributable
package project by adding (or reconciling) the `[project]` table in
`pyproject.toml`. It **previews** the changes as a unified diff, asks for
confirmation (in a terminal), and then applies them. Nothing is written
until you confirm.

```console
$ pipenv init --package
--- pyproject.toml (existing)
+++ pyproject.toml (proposed)
...
Create pyproject.toml
  backend: setuptools (added: setuptools.build_meta)
  layout: src (src layout)
  Pipfile remains the dependency-edit target: no (no Pipfile present)
```

Options:

| Option | Description |
|--------|-------------|
| `--name NAME` | Distribution name (default: derived from the directory name; prompted in a terminal if invalid) |
| `--import-name NAME` | Import package name (default: derived from the name) |
| `--requires-python SPEC` | `requires-python` value (default `>=3.11`) |
| `--backend setuptools\|hatchling` | Build backend — **only used when no `[build-system]` exists**; an existing one is always kept |
| `--yes` | Accept the proposed changes without prompting |
| `--non-interactive` | Never prompt; every input must come from a flag. If anything is missing or invalid, every problem is listed and the command exits 2 |

### Behaviour details

- **Existing `[project]` table**: if `name`, `version` (default `0.1.0`),
  and `requires-python` already match, the command prints
  `already a package; nothing to do` and exits 0. If they differ, the
  proposed diff is shown; you confirm interactively, pass `--yes`, or the
  command refuses (exit 2) without writing anything.
- **Existing `[build-system]` table is kept verbatim.** `--backend` is
  ignored in that case (a note saying so is printed). When there is no
  `[build-system]`, one is added (`setuptools` by default, or the
  `--backend` choice).
- **`[project]` is added** to files that only contain tool tables (e.g.
  `[tool.*]`), alongside the `[build-system]` if missing.
- **Build discovery**: for a `src/` layout with setuptools and no existing
  `[tool.setuptools]`, a `[tool.setuptools.packages.find] where = ["src"]`
  table is added; for hatchling a `[tool.hatch.build.targets.wheel]
  packages = [...]` entry is added. A flat layout needs no setuptools
  configuration. Existing discovery configuration is kept as-is. If no
  package directory matches, no discovery configuration is added.
- **`Pipfile` (if present) stays the dependency-edit target.** `[project]`
  carries distribution metadata only; dependency pins are never copied from
  the Pipfile or `[dependency-groups]` into `[project.dependencies]`. A note
  is printed saying so.
- **Writes are staged** and applied via the same edit engine used elsewhere;
  on failure the file is left byte-identical and the command exits 1.
- Exit codes: `0` applied (or already a package), `1` write failure, `2`
  refusal or invalid input.

`pipenv init --package` is also the remedy for the *half-configured* state
(a `[build-system]` table with no `[project]` table), which is refused by
every other manifest-editing command.

## Showing and setting the version: `pipenv version`

```console
$ pipenv version           # prints e.g. 0.1.0
$ pipenv version patch     # 0.1.0 → 0.1.1
$ pipenv version minor     # 0.1.0 → 0.2.0
$ pipenv version major     # 0.1.0 → 1.0.0
$ pipenv version 1.4.2     # explicit, normalized per PEP 440 (e.g. 2.0.0RC1 → 2.0.0rc1)
```

- Reads and writes only `[project].version` in `./pyproject.toml`. It never
  runs a build backend, never tags, commits, or uploads, and never looks for
  the file elsewhere.
- When the version is declared dynamic, the read form prints
  `version: dynamic (provider: <setuptools|hatch|poetry|unknown>)`, and every
  write form (`patch`/`minor`/`major`/explicit) is refused with exit code 2:
  `cannot change the version: it is dynamic (provider: ...); set it in the
  provider's source instead`.
- `patch`/`minor`/`major` require a plain three-part version (`x.y.z`, no
  epoch, pre/post/dev segment, or local part). Anything else exits 2 — use an
  explicit version instead. Explicit versions are normalized to canonical
  [PEP 440](https://peps.python.org/pep-0440/) form.
- Missing `pyproject.toml` or a `Pipfile`-only project exits 1. A
  `pyproject.toml` with no `[project]` table exits 1.

## Editing dependencies: `--group` and `--optional`

`pipenv install`, `pipenv uninstall`, and `pipenv upgrade` accept repeatable
`--group NAME` and `--optional NAME` flags on **pyproject.toml-backed
projects**. The edit is applied to the manifest, not the Pipfile.

Where a requirement line is written depends on the project type:

| Manifest type | Default | `--group G` | `--optional E` |
|---------------|---------|-------------|----------------|
| Library (`[project]` present) | `[project] dependencies` | `[dependency-groups] G` | `[project.optional-dependencies] E` |
| Application (no `[project]`, no `[build-system]`) | `[dependency-groups] app` | `[dependency-groups] G` | refused |
| Half-configured (`[build-system]`, no `[project]`) | refused | refused | refused |

Applications default to the `app` group (`pipenv new --app` creates it).
Missing tables/groups/extra arrays are created on demand.

```console
$ pipenv install requests                 # → [project] dependencies
$ pipenv install pytest --group test      # → [dependency-groups] test
$ pipenv install psycopg --optional postgres   # → [project.optional-dependencies] postgres
$ pipenv install httpx --group test --group ci # repeatable; both get httpx
```

`--dev` on a pyproject-backed project routes to the `dev` group of
`[dependency-groups]` (it is a Pipfile-era shortcut).

### Validation and refusals (exit code 2)

- `--group` and `--optional` together → refused.
- `--group`/`--optional` with `--dev` → refused ("`--dev` is a Pipfile-era
  flag; use `--group dev`").
- `--group`/`--optional` with `--extras` → refused on `install`, `uninstall`,
  and `upgrade` ("`--optional` cannot be combined with `--extras`"). On
  `pyproject.toml` projects, `--extras` selects `[project.optional-dependencies]`
  extras to install alongside the default dependencies on `sync` and `install`
  (including `install --deploy`); on `Pipfile` projects it keeps its legacy
  category behaviour.
- `--group`/`--optional` on a Pipfile-backed project → refused
  ("require a pyproject.toml-backed project").
- Group names must match `[A-Za-z0-9]([A-Za-z0-9._-]*[A-Za-z0-9])?`.
  For `--group`, the reserved names `packages`, `dev-packages`, `source`,
  `requires`, `scripts`, `pipenv`, `default`, `develop`, and `build-system`
  (case- and separator-insensitive) are rejected.
- Requirement lines must be valid [PEP 508](https://peps.python.org/pep-0508/)
  requirements. A leading `-e ` is stripped (editable markers are not
  representable in the manifest); anything unparsable is refused with exit 2.
- A `[project]` table with `"dependencies"` in `dynamic` refuses edits to
  `[project.dependencies]`; `"optional-dependencies"` in `dynamic` refuses
  edits to `[project.optional-dependencies]`. The error names the dynamic
  field and tells you to remove it from `dynamic` (and the backend's
  provider) first.
- **PEP 735 includes** (`{include-group = "name"}`) are never edited, moved,
  dropped, copied, or flattened. Adding a direct entry alongside an include
  is allowed (it is legal PEP 735) and the message names the group(s) the
  requirement is also provided by. *Removing* a requirement that is only
  provided via an include — or upgrading one whose only copies come from
  an include — is refused and names the owning group(s); edit the owning
  group instead. If an include cannot be resolved (unknown group, cycle,
  malformed entry), the edit is refused and the file is left untouched.
- On a **half-configured** manifest (`[build-system]` but no `[project]`),
  every edit is refused with instructions to run `pipenv init --package` or
  remove `[build-system]`.
- For an **application** manifest, edits aimed at `[project]` are refused
  ("Application manifests have no [project] table; use a dependency group
  (e.g. --group app) instead"), and `--optional` is refused
  ("Applications have no extras; use --group instead").

All refusals print the reason and exit 2; unexpected failures exit 1.

### What the edit looks like

Edits are applied with a style-preserving TOML library (tomlkit): the
requirement line is inserted or replaced in place, and comments, formatting,
and unrelated tables in `pyproject.toml` are left byte-identical. Nothing is
rewritten beyond the targeted array.

### Included groups

A group is locked and installed with the packages of all groups it includes:

```toml
[dependency-groups]
test = ["pytest>=8"]
dev = [{include-group = "test"}, "pytest<9", "ruff"]
```

`pipenv sync --dev` installs `ruff` and a version of `pytest` that meets both
requirements. Pipenv locks one version of a package for a group and the groups
it includes. If the requirements can't all be met, or if a group is unknown or
includes itself, `pipenv lock` fails and names the groups.

A package also has one marker in the lock. So `demo` in one group and
`demo[windows]; sys_platform == 'win32'` in the other can't be combined: the
extra would be installed on every platform. Pipenv also rejects a URL or
index override that would extend beyond its platform marker.

An edit of a group also updates the lock for the groups that include it.

### Optional dependencies (extras)

`[project.optional-dependencies]` entries are locked alongside
`[project.dependencies]` into `pylock.toml` using PEP 751 `extras` and
`'NAME' in extras` markers:

```toml
[project]
name = "mypkg"
version = "0.1.0"
dependencies = ["six"]

[project.optional-dependencies]
cli = ["iniconfig"]
all = ["mypkg[cli]"]
```

Self-references such as `all = ["mypkg[cli]"]` are expanded to the contents of
the referenced extras; cycles and unknown extras fail with an error. All extras
are resolved together with the default dependencies so shared packages receive
one compatible version. If two extras conflict, `pipenv lock` fails, names the
extras involved, and leaves any existing lock file unchanged.

Extras are never installed unless requested. Select them with `--extras` on
`pipenv sync` or `pipenv install` (including `pipenv install --deploy`):

```console
$ pipenv sync                  # installs only six
$ pipenv sync --extras cli     # installs six and iniconfig
$ pipenv sync --extras all     # installs six and iniconfig
$ pipenv install --deploy --extras cli
```

Passing an unknown extra name fails with an error.

### Lock freshness

When `pipenv uninstall` removes a direct project, group, or optional dependency,
it refreshes an existing lock before uninstalling from the environment.
Use `--skip-lock` to leave the lock unchanged. If resolution fails,
Pipenv restores the original manifest and lock.

Edits made with `--skip-lock` can leave the lock out of date. Run
`pipenv lock` before `pipenv install --deploy`. The content hash covers PEP 735
include lines and `[project.optional-dependencies]` (including self-references).

### Per-command behaviour

- `pipenv install` — add/replace requirement lines in the target; an identical
  existing entry is a no-op; same name with a different specifier replaces the
  existing entry in place (marker/extras carried over unless restated).
- `pipenv uninstall` — remove direct entries by name. Include-provided copies
  are never removed; missing targets are a no-op.
- `pipenv upgrade` — rewrite requirement lines in place; a bare name keeps the
  existing specifier, `name>=x` replaces it; a missing requirement is appended.

## Not in scope

- **Building or publishing distributions.** `pipenv build` and
  `pipenv publish` cover sdist/wheel builds and uploading; they are separate
  commands, not part of the authoring workflow.
- **Converting a `Pipfile` project** — use `pipenv migrate`, which converts
  `Pipfile`/`Pipfile.lock` to `pyproject.toml`/`pylock.toml` with a backup.
- **Workspace/monorepo discovery** — this guide covers single projects;
  multi-project layouts are not auto-discovered.
- **License, authors, repository metadata** — never inferred or written.
- **Git automation** — no tags, commits, or pushes; `pipenv version` only
  edits the one field.

## References

- [PEP 621 — Storing project metadata in `pyproject.toml`](https://peps.python.org/pep-0621/)
- [PEP 735 — Dependency Groups in `pyproject.toml`](https://peps.python.org/pep-0735/)
- [PEP 440 — Version identification and version specifiers](https://peps.python.org/pep-0440/)
- [PEP 503 — Simple Repository API / name normalization](https://peps.python.org/pep-0503/)
- [PEP 508 — Specifiers for Python Software Dependencies](https://peps.python.org/pep-0508/)
