# PEP 751 pylock.toml Support

Pipenv supports [PEP 751](https://peps.python.org/pep-0751/) pylock.toml files, which provide a standardized format for recording Python dependencies to enable installation reproducibility.

## What is pylock.toml?

The pylock.toml file is a standardized lock file format introduced in PEP 751. It is designed to be:

- Human-readable and machine-generated
- Secure by default (includes file hashes)
- Able to support both single-use and multi-use lock files
- Compatible across different Python packaging tools

## Using pylock.toml with Pipenv

In Pipenv 2027, a new project in an empty directory uses `pyproject.toml` and
`pylock.toml`. If your repository already contains a Pipfile, keep using
`pipenv sync` and `pipenv install --deploy` as before. Upgrading Pipenv does
not convert your project.

### How Pipenv chooses files

| Project files | Default behavior |
| --- | --- |
| Empty directory | `pipenv init --yes` creates `pyproject.toml`. Run `pipenv lock` to write `pylock.toml`. |
| Pipfile with or without Pipfile.lock | Continue writing Pipfile.lock. A sibling pyproject.toml does not take over. |
| Pipfile with only pylock.toml | Continue using pylock.toml. |
| Pipfile with both locks | Prefer Pipfile.lock unless explicitly configured to use pylock. |
| pyproject.toml with project metadata or dependency groups | Read standard dependencies and write pylock.toml. |

An explicit `PIPENV_PIPFILE` takes precedence. Automatic imports of an existing
`requirements.txt`, directories with a `setup.py` or `setup.cfg`, and
directories with only unrelated tool configuration retain the Pipfile creation
workflow. Set `pylock_name` when choosing between multiple named locks. A single
named lock is reused when it is the only lock.

### Migrating a Pipfile project

Start from a clean checkout. If there is a lock, check it with `pipenv verify`.
Preview the conversion before changing files.

```console
$ pipenv migrate --dry-run
$ pipenv migrate
$ pipenv verify
$ pipenv sync
```

A preview stages and validates the conversion. It may contact package indexes
to match recorded hashes to distribution files. Migration uses existing pins
without resolving new versions. For a project without a lock, run `pipenv lock`
after migration before verifying and syncing.
Migration preserves empty extras and refuses to convert a `Pipfile.lock` when
any extra in `pyproject.toml` has a dependency or references another extra.
`Pipfile.lock` does not record the project's own optional dependency groups.
It records extras requested on individual dependencies, such as `requests[socks]`.

Pipenv keeps the originals as `Pipfile.bak` and `Pipfile.lock.bak`. Review the
diff before committing. Keep backups out of version control, especially if a
source URL contains credentials. To roll back, move the generated files aside,
restore any previous pyproject.toml from version control, and rename the
backups to their original names. Use `pipenv migrate --keep-legacy` to leave the
original files in place for comparison. Pipenv continues to select the Pipfile
while it is present. The two sets of files are independent.

Migration stops for a stale lock, conflicting dependencies or Python
requirements, existing pylocks, or a pin that cannot be preserved. Resolve
those conflicts explicitly. Existing unrelated TOML tables and comments are
retained. A new project table gets a directory-derived name and version
`0.1.0`. Review these values before publishing a distribution.

### Editing a standard project

```toml
[project]
name = "example"
version = "0.1.0"
requires-python = ">=3.11"
dependencies = ["requests>=2"]

[dependency-groups]
dev = ["pytest"]
docs = ["sphinx"]

[tool.pipenv]
resolver_backend = "pip"

[tool.pipenv.scripts]
test = "pytest -q"
```

`pipenv install` manages `project.dependencies`. Use `--group` (or `--dev` /
`--categories`) for dependency groups and `--optional` to edit
`[project.optional-dependencies]`. `pipenv lock` resolves all declared optional
dependencies together with `[project.dependencies]`, writing top-level `extras`
and `'NAME' in extras` markers in `pylock.toml`. Extras are never installed
unless requested with `--extras` on `pipenv sync` or `pipenv install`
(including `pipenv install --deploy`). Pipenv records source definitions,
scripts, and interpreter settings under `tool.pipenv`. Its `overrides` table
stores per-package index selection, editable flags and local paths. Other
installers may ignore these extensions. Use `pipenv sync` to reproduce the
complete environment.

A dependency group is locked and installed with the packages of the groups it
includes. See [authoring](authoring.md).

This version requires static dependency lists. Dynamic dependencies and
duplicate package requirements within a group's own list require manual
conversion. Keep using the Pipfile workflow if the standard representation
cannot express your project yet.

### Example pylock.toml File

Here's a simplified example of a pylock.toml file:

```toml
lock-version = '1.0'
environments = ["sys_platform == 'win32'", "sys_platform == 'linux'", "sys_platform == 'darwin'"]
requires-python = '>=3.8'
extras = []
dependency-groups = ['dev']
default-groups = ['default']
created-by = 'pipenv'

[[packages]]
name = 'requests'
version = '2.28.1'
marker = "'default' in dependency_groups"
requires-python = '>=3.7'
index = 'https://pypi.org/simple/'

[[packages.wheels]]
name = 'requests-2.28.1-py3-none-any.whl'
upload-time = '2022-07-13T14:00:00Z'
url = 'https://files.pythonhosted.org/packages/ca/91/6d9b8ccacd0412c08820f72cebaa4f0c61441f4AE7b7338a82051330d70/requests-2.28.1-py3-none-any.whl'
size = 61805
hashes = {sha256 = 'b8aa58f8cf793ffd8782d3d8cb19e66ef36f7aba4353eec859e74678b01b07a7'}

[[packages]]
name = 'pytest'
version = '7.0.0'
marker = "'dev' in dependency_groups"
index = 'https://pypi.org/simple/'
```

## Benefits of Using pylock.toml

- **Standardization**: pylock.toml is a standardized format that can be used by multiple Python packaging tools.
- **Security**: pylock.toml includes file hashes by default, making it more secure against supply chain attacks.
- **Flexibility**: pylock.toml supports extras and dependency groups for multi-use lock files.
- **Interoperability**: pylock.toml can be used by different tools, reducing vendor lock-in.
- **Auditability**: Packages include their index URL for SBOM generation.

## Writing pylock.toml Files

Pipenv can generate pylock.toml files alongside Pipfile.lock files. To enable this feature, add the following to your Pipfile:

```toml
[pipenv]
use_pylock = true
```

With this setting, whenever Pipenv updates the Pipfile.lock file (e.g., when running `pipenv lock`), it will also generate a pylock.toml file in the same directory. Pipenv records the Pipfile hash in `[tool.pipenv]`. When `pipenv install --deploy` uses `pylock.toml`, it checks that hash for Pipfile changes. For older pylocks and files from other tools that lack the hash, Pipenv warns and installs from the existing lock.

### Choosing the lock files

`[pipenv] lock_format` picks which lock files `pipenv lock` (and every command that locks) writes:

| `lock_format` | Writes |
| --- | --- |
| `"pipfile"` (legacy default) | `Pipfile.lock` only |
| `"both"` | `Pipfile.lock` and `pylock.toml` |
| `"pylock"` | `pylock.toml` only |

`use_pylock = true` is the older spelling of `lock_format = "both"` and keeps working. When both are set, `lock_format` wins. Any other value is an error.

To use `pylock.toml` as the only lock file while continuing to manage dependencies in a Pipfile, add the following setting.

```toml
[pipenv]
lock_format = "pylock"
```

Pipenv then never writes `Pipfile.lock`. `pipenv install`, `sync`, `install --deploy`, `update`, `upgrade`, `uninstall`, `verify`, `requirements`, `check`, `scan` and `audit --locked` read `pylock.toml` instead. If writing `pylock.toml` fails, the command fails, because there is no other lock file to fall back on. An existing `Pipfile.lock` is left on disk but no longer read or updated, so you can delete it. Pipenv versions without this setting ignore it and write `Pipfile.lock` again.

You can also specify a custom name for the pylock.toml file:

```toml
[pipenv]
use_pylock = true
pylock_name = "dev"  # This will generate pylock.dev.toml
```

### Recording attestation identities

Pipenv can record PEP 740 publisher identities from the index under
`[[packages.attestation-identities]]` when generating `pylock.toml`. Recording
is opt-in and off by default. Enable it per project in `Pipfile`:

```toml
[pipenv]
lock_format = "pylock"
record_attestation_identities = true
```

or in `pyproject.toml`:

```toml
[tool.pipenv]
record_attestation_identities = true
```

When both files set `record_attestation_identities`, the `Pipfile` value wins.
Because this setting changes lock contents, it has no environment variable
override.

- With recording off (default), locking makes no extra provenance requests.
- With recording on, Pipenv fetches each locked file's PEP 740 provenance
  document (when advertised in the Simple API JSON response) and records every
  publisher table (`kind` and all publisher keys) unchanged under
  `[[packages.attestation-identities]]`.
- Packages without published attestations remain valid and omit
  `attestation-identities`. Failing to fetch an advertised provenance document
  is reported as an error rather than treated as "no attestation".
- Existing `attestation-identities` in a `pylock.toml` written by another tool
  are preserved for unchanged locked releases.
- When relocking against an existing `pylock.toml`, Pipenv warns on stderr
  whenever a package's recorded identities are added, removed, or changed,
  showing the previous and new identities before writing the updated lock.

> **Security note:** Recorded `attestation-identities` capture only what the
> package index claimed at lock time. They are **not** cryptographically
> verified during locking and do not require Sigstore. Use `pipenv attest` to
> verify attestation signatures against artifact bytes.

`Pipfile.lock` records packages whose markers exclude the platform it was locked
on without a pinned version (for example `colorama` with a
`sys_platform == 'win32'` marker on Linux). Such an entry has no version,
wheels or sdist, which PEP 751 installers reject as an invalid lock file.
Pipenv therefore omits these packages from `pylock.toml` and prints a warning
naming each one. Lock on the target platform, or pin the package, to include
it.

## CLI Commands

Pipenv provides a `pylock` command for managing pylock.toml files:

### Generate pylock.toml from Pipfile.lock

```bash
pipenv pylock --generate
```

### Generate pylock.toml from pyproject.toml

When `pyproject.toml` is the active manifest, resolve its dependencies and
install the locked packages with these commands.

```bash
pipenv lock
pipenv sync
```

`pipenv lock` writes an installable `pylock.toml` directly. No preview or
`use_pylock` setting is needed. If a `Pipfile` sits beside `pyproject.toml`,
Pipenv selects the `Pipfile` by default. See
[How Pipenv chooses files](#how-pipenv-chooses-files).

### Validate pylock.toml

```bash
pipenv pylock --validate
```

### Custom Output Path

```bash
pipenv pylock --generate --output /path/to/pylock.toml
```

### Custom Dependency Groups

Custom Pipfile categories such as `[lint]` and `[docs]` are exported with their
own dependency group names, normalized as PEP 735 requires (`[My_Docs]` becomes
`my-docs`). Pipenv records the original category of each group under
`[tool.pipenv.categories]`, so reading the file restores the same categories. The `dev` group maps to `dev-packages` (`develop` in
`Pipfile.lock`); `--dev` does not enable every custom group.

```bash
pipenv sync --categories="lint"
pipenv sync --categories="packages,lint"
```

The first command installs the `lint` category alone. The second also installs
the default packages. Group selection is applied before checking package
Python requirements and choosing between alternative locked versions.

Use `--dev-groups` to label develop packages with alternative group names:

```bash
pipenv pylock --generate --dev-groups "dev,test,docs"
```

Other installers can then select those packages through any of the named
groups; Pipenv reads them back as `dev-packages`. Custom Pipfile categories are
exported automatically, independently of this option. Generation fails if two
categories, or a category and one of the `--dev-groups`, normalize to the same
group name.
Shared dependencies retain each category's environment markers during conversion.

## pyproject.toml Support

Pipenv reads these dependency declarations from `pyproject.toml`.

- `dependencies` in `[project]` - Main project dependencies
- `[project.optional-dependencies]` - Optional dependencies (extras)
- `[dependency-groups]` - Dependency groups (PEP 735)

To preview dependency names and markers without resolving them, run

```bash
pipenv pylock --from-pyproject --output preview.toml
```

This command refuses to overwrite an existing file. The preview has no
resolved versions, artifacts or hashes and cannot be installed. Keep it
outside the `pylock.*.toml` naming pattern. If `pylock.draft.toml` is the
only lock in the project, `pipenv lock` can reuse that name and replace the
preview when it resolves the active manifest.

## Installing a pipenv pylock.toml with other tools

Pipenv-generated pylock.toml files follow PEP 751, but other installers differ in what they support:

| Tool | Command | Notes |
| --- | --- | --- |
| Pipenv | `pipenv sync` / `pipenv sync --extras cli` | Supports all pipenv-generated entries, including VCS (`packages.vcs`), local directory (`packages.directory`), and direct archive (`packages.archive`). Respects categories, dependency groups, default groups, extras, and markers. Extras are never installed unless passed via `--extras`. |
| pip | `pip install -r pylock.toml` / `pip install -r "pylock.toml[cli]"` | Installs in hash-checking mode and cannot install VCS entries (`Can't verify hashes for these requirements because we don't have a way to hash version control repositories`). Select groups with `pip install --group pylock.toml:dev` and extras by appending `[extras]` to the lock filename (`pip install -r "pylock.toml[cli]"`). Unpinned marker-excluded packages are omitted when Pipenv generates `pylock.toml`. |
| uv | `uv pip install -r pylock.toml` | Use [uv 0.12.20](https://github.com/astral-sh/uv/releases/tag/0.12.20) or later. Earlier versions can silently skip default packages ([#6907](https://github.com/pypa/pipenv/issues/6907)). Plain `uv pip install -r pylock.toml` installs default packages without extras; `uv pip install` does not support pip's `pylock.toml[extra]` extra-selector syntax. |

To install `[packages]` with uv, omit `--group`. Pipenv lists `default` in
[`default-groups`](https://peps.python.org/pep-0751/#default-groups) and marks
runtime packages with `'default' in dependency_groups`. This keeps runtime-only
packages out of a docs-only install. The name `default` is absent from the
selectable `dependency-groups` list, so `--group default` can install nothing.
Use `--group dev` to select just the development group.

A pylock.toml with a git dependency works with `pipenv sync` but not with `pip install -r pylock.toml`.

## Marker Evaluation

Pipenv supports PEP 751 marker syntax for extras and dependency groups:

- `'name' in extras` - Include package when extra is enabled
- `'name' in dependency_groups` - Include package when dependency group is enabled

Example:

```toml
[[packages]]
name = 'pytest'
version = '7.0.0'
marker = "'dev' in dependency_groups"
```

## Features

### Implemented

- ✅ Core pylock.toml format (read/write)
- ✅ Bidirectional conversion with Pipfile.lock
- ✅ Package index tracking (`packages.index`)
- ✅ Extras and dependency groups
- ✅ Marker evaluation for filtering packages
- ✅ CLI commands for generation and validation
- ✅ pyproject.toml dependency reading
- ✅ VCS package support (`packages.vcs`)
- ✅ Local directory support (`packages.directory`)
- ✅ Direct archive support (`packages.archive`)
- ✅ Opt-in PEP 740 attestation identity recording (`packages.attestation-identities`)
- ✅ Verifying artifacts against locked `packages.attestation-identities` in `pipenv attest` (GitHub and GitLab.com)
