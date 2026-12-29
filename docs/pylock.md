# PEP 751 pylock.toml Support

Pipenv supports [PEP 751](https://peps.python.org/pep-0751/) pylock.toml files, which provide a standardized format for recording Python dependencies to enable installation reproducibility.

## What is pylock.toml?

The pylock.toml file is a standardized lock file format introduced in PEP 751. It is designed to be:

- Human-readable and machine-generated
- Secure by default (includes file hashes)
- Able to support both single-use and multi-use lock files
- Compatible across different Python packaging tools

## Using pylock.toml with Pipenv

Pipenv can automatically detect and use pylock.toml files in your project. When both a Pipfile.lock and a pylock.toml file exist, Pipenv will prioritize the pylock.toml file.

### Reading pylock.toml Files

When you run commands like `pipenv install` or `pipenv sync`, Pipenv will check for a pylock.toml file in your project directory. If found, it will use the dependencies specified in the pylock.toml file instead of Pipfile.lock.

Pipenv looks for pylock.toml files in the following order:
1. A file named `pylock.toml` in the project directory
2. A file matching the pattern `pylock.*.toml` in the project directory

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
| `"pipfile"` (default) | `Pipfile.lock` only |
| `"both"` | `Pipfile.lock` and `pylock.toml` |
| `"pylock"` | `pylock.toml` only |

`use_pylock = true` is the older spelling of `lock_format = "both"` and keeps working. When both are set, `lock_format` wins. Any other value is an error.

Pipenv plans to make `pylock.toml` the default lock format in 2027. To use it as your project’s only lock file today, set the following in your Pipfile.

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

Create a pylock.toml skeleton from your pyproject.toml dependencies (PEP 621/735):

```bash
pipenv pylock --from-pyproject
```

**Note:** This only writes an unresolved skeleton: dependency names and markers, with no versions, artifacts, or hashes. It is not an installable lock file. Running `pipenv lock` does not complete this skeleton; it resolves dependencies from your `Pipfile` instead. To produce an installable `pylock.toml`, enable `use_pylock = true` under `[pipenv]` and run `pipenv lock`, or convert an existing `Pipfile.lock` with `pipenv pylock --generate`.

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

Pipenv can read dependencies from `pyproject.toml` files following PEP 621 and PEP 735:

- `[project.dependencies]` - Main project dependencies
- `[project.optional-dependencies]` - Optional dependencies (extras)
- `[dependency-groups]` - Dependency groups (PEP 735)

Use `pipenv pylock --from-pyproject --output pylock.draft.toml` to preview
the dependency names and markers. This command refuses to overwrite an
existing file with a skeleton. Running `pipenv lock` without options reads
the Pipfile and does not resolve this preview.

## Installing a pipenv pylock.toml with other tools

Pipenv-generated pylock.toml files follow PEP 751, but other installers differ in what they support:

| Tool | Command | Notes |
| --- | --- | --- |
| Pipenv | `pipenv sync` | Supports all pipenv-generated entries, including VCS (`packages.vcs`), local directory (`packages.directory`), and direct archive (`packages.archive`). Respects categories, dependency groups, default groups, and markers. |
| pip | `pip install -r pylock.toml` | Installs in hash-checking mode and cannot install VCS entries (`Can't verify hashes for these requirements because we don't have a way to hash version control repositories`). Select groups with `pip install --group pylock.toml:dev`. Unpinned marker-excluded packages are omitted when Pipenv generates `pylock.toml`. |
| uv | `uv pip install -r pylock.toml` | Use [uv 0.12.20](https://github.com/astral-sh/uv/releases/tag/0.12.20) or later. Earlier versions can silently skip default packages ([#6907](https://github.com/pypa/pipenv/issues/6907)). |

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

### Future Enhancements

- Using locked `packages.attestation-identities` directly in `pipenv attest`
