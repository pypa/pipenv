# Pipenv Command Line Interface

This comprehensive guide covers Pipenv's command line interface, including all available commands, options, and usage examples.

## Overview

Pipenv provides a powerful command line interface (CLI) that simplifies Python dependency management and virtual environment workflows. The CLI follows a consistent pattern:

```bash
pipenv [OPTIONS] COMMAND [ARGS]...
```

## Global Options

These options can be used with any Pipenv command:

| Option | Description |
|--------|-------------|
| `--where` | Output project home information |
| `--venv` | Output virtualenv information |
| `--py` | Output Python interpreter information |
| `--envs` | Output environment variable options |
| `--rm` | Remove the virtualenv (deprecated: use `pipenv remove` instead) |
| `--bare` | Minimal output |
| `--man` | Display manpage |
| `--support` | Output diagnostic information for GitHub issues |
| `--site-packages` | Enable site-packages for the virtualenv |
| `--python TEXT` | Specify which Python version to use |
| `--clear` | Clear caches (pipenv, pip) |
| `-q, --quiet` | Quiet mode |
| `-v, --verbose` | Verbose mode |
| `--pypi-mirror TEXT` | Specify a PyPI mirror |
| `--version` | Show the version and exit |
| `-h, --help` | Show help message and exit |

## Core Commands

### new

Scaffolds a new library or application project in `<cwd>/<NAME>`. Fully offline; never writes a lock file.

```bash
pipenv new [OPTIONS] NAME
```

#### Options

| Option | Description |
|--------|-------------|
| `--app` | Scaffold an application (dependency-group based, no distribution metadata) |
| `--backend setuptools\|hatchling` | Build backend for a library (default: setuptools) |
| `--import-name NAME` | Import package name (default: derived from NAME) |
| `--requires-python SPEC` | `requires-python` specifier (default: `>=3.11`) |
| `-y, --yes` | Accept all defaults without prompting |

```bash
$ pipenv new my-library
$ pipenv new my-service --app
```

### init

Creates a Pipfile for the project, walking through a dialog (add `--package` to instead adopt `pyproject.toml` distribution metadata in the current directory, with a preview and confirmation; `--non-interactive` fails with exit code 2 listing every problem).

```bash
pipenv init [--package]
```

See the `init` section of [commands.md](commands.md) and [authoring](authoring.md) for details.

### version

Shows or sets the `[project].version` in `pyproject.toml`.

```bash
$ pipenv version           # print the current version (or "version: dynamic (provider: ...)")
$ pipenv version patch     # bump 0.1.0 -> 0.1.1
$ pipenv version minor     # bump 0.1.0 -> 0.2.0
$ pipenv version major     # bump 0.1.0 -> 1.0.0
$ pipenv version 1.4.2     # set explicitly (normalized per PEP 440)
```

Write operations require a plain three-part version (`x.y.z`); explicit versions are normalized per PEP 440. When the version is dynamic, read mode reports the provider and every write form is refused. Never tags, commits, or uploads. See [authoring](authoring.md).

### install

Installs packages and adds them to Pipfile, or installs all packages from Pipfile.lock if no packages are specified.

```bash
pipenv install [OPTIONS] [PACKAGES]...
```

#### Options

| Option | Description |
|--------|-------------|
| `--dev` | Install both development and default packages |
| `--categories TEXT` | Install packages to specified category groups |
| `--system` | Install to system Python instead of virtualenv |
| `--deploy` | Abort if Pipfile.lock is out-of-date |
| `--ignore-pipfile` | Install from Pipfile.lock, ignoring Pipfile |
| `--skip-lock` | Skip locking of dependencies |
| `--requirements, -r TEXT` | Import a requirements.txt file |
| `--extra-pip-args TEXT` | Pass additional arguments to pip |
| `--python TEXT` | Specify which Python version to use |
| `--group NAME` | Dependency group to operate on (repeatable); pyproject.toml-backed projects only, writes to `[dependency-groups]`. Mutually exclusive with `--optional` and `--dev` |
| `--optional NAME` | Optional dependency to operate on (repeatable); pyproject.toml-backed projects only, writes to `[project.optional-dependencies]`. Mutually exclusive with `--group` and `--dev` |

#### Examples

Install a specific package:
```bash
$ pipenv install requests
```

Install a package with version constraint:
```bash
$ pipenv install "requests>=2.20.0"
```

Install a development dependency:
```bash
$ pipenv install pytest --dev
```

Install from requirements.txt:
```bash
$ pipenv install -r requirements.txt
```

Install with deployment check:
```bash
$ pipenv install --deploy
```

### uninstall

Uninstalls a provided package and removes it from Pipfile.

```bash
pipenv uninstall [OPTIONS] [PACKAGES]...
```

#### Options

| Option | Description |
|--------|-------------|
| `--all` | Purge all files from the virtual environment |
| `--all-dev` | Remove all development packages |
| `--skip-lock` | Skip locking of dependencies |
| `--categories TEXT` | Uninstall from specified category groups |
| `--group NAME` | Dependency group to remove from (repeatable); pyproject.toml-backed projects only. Mutually exclusive with `--optional`/`--dev`/`--extras` |
| `--optional NAME` | Optional dependency (extra) to remove from (repeatable); pyproject.toml-backed projects only, writes to `[project.optional-dependencies]`. Mutually exclusive with `--group`/`--dev`/`--extras` |

#### Examples

Uninstall a package:
```bash
$ pipenv uninstall requests
```

Uninstall all packages:
```bash
$ pipenv uninstall --all
```

Uninstall all development packages:
```bash
$ pipenv uninstall --all-dev
```

### lock

Generates Pipfile.lock with all dependencies and their sub-dependencies.

```bash
pipenv lock [OPTIONS]
```

#### Options

| Option | Description |
|--------|-------------|
| `--pre` | Allow pre-releases |
| `--clear` | Clear the dependency cache |
| `--verbose` | Show verbose output |
| `--categories TEXT` | Lock specified categories only |
| `--python TEXT` | Specify which Python version to use for resolution |
| `--extra-pip-args TEXT` | Pass additional arguments to pip |

#### Examples

Generate a lock file:
```bash
$ pipenv lock
```

Generate a lock file with pre-releases:
```bash
$ pipenv lock --pre
```

Lock specific categories:
```bash
$ pipenv lock --categories="docs,tests"
```

### sync

Installs all packages specified in Pipfile.lock.

> **Note**: `pipenv sync` only installs and updates packages. It does not
> uninstall packages that are present in the virtualenv but missing from
> `Pipfile.lock` (for example, a transitive dependency dropped by an upgrade).
> To make the environment match the lock file exactly, follow it with
> [`pipenv clean`](#clean):
>
> ```bash
> $ pipenv sync && pipenv clean
> ```

```bash
pipenv sync [OPTIONS]
```

#### Options

| Option | Description |
|--------|-------------|
| `--dev` | Install both development and default packages |
| `--all` | Install packages from all categories defined in the Pipfile |
| `--categories TEXT` | Install packages from specified category groups |
| `--extras EXTRAS` | In a Pipfile project, add these categories to the default selection, including any set by `PIPENV_DEFAULT_CATEGORIES`. |
| `--python TEXT` | Specify which Python version to use |
| `--extra-pip-args TEXT` | Pass additional arguments to pip |
| `--clean` | After installing, uninstall packages not in Pipfile.lock (same as running `pipenv clean`) |

If two selected categories in `Pipfile.lock` pin incompatible versions of a
package, `sync` reports both categories before installing anything.
Only pins whose markers match the target environment count.

#### Examples

Install packages from lock file:
```bash
$ pipenv sync
```

Install development packages too:
```bash
$ pipenv sync --dev
```

Install all categories (default, dev, and any custom categories):
```bash
$ pipenv sync --all
```

Install specific categories:
```bash
$ pipenv sync --categories="docs,tests"
```

### update

Runs lock when no packages are specified, or upgrade for specific packages, and then sync.

Without package arguments, the final sync checks the new lock for conflicting
pins before installing. Updates with package names or editable requirements
do not check for conflicting pins across categories.

```bash
pipenv update [OPTIONS] [PACKAGES]...
```

#### Options

| Option | Description |
|--------|-------------|
| `--dev` | Update development packages |
| `--all` | Update packages from all categories defined in the Pipfile |
| `--categories TEXT` | Update packages in specified categories |
| `--extras EXTRAS` | In a Pipfile project, add these categories to the default selection. Updates with package names or editable requirements (`-e`) ignore `--extras`. |
| `--outdated` | List out-of-date dependencies |
| `--dry-run` | Show what would happen without making changes |
| `--lock-only` | Update the lock file without installing the updated packages |
| `--python TEXT` | Specify which Python version to use |
| `--clear` | Clear the dependency cache |

#### Examples

Update all packages:
```bash
$ pipenv update
```

Update specific packages:
```bash
$ pipenv update requests pytest
```

Check for outdated packages:
```bash
$ pipenv update --outdated
```

### upgrade

Updates the lock file for specified dependencies without installing them.

```bash
pipenv upgrade [OPTIONS] [PACKAGES]...
```

#### Options

| Option | Description |
|--------|-------------|
| `--dev` | Upgrade development packages |
| `--all` | Upgrade packages from all categories defined in the Pipfile |
| `--categories TEXT` | Upgrade packages in specified categories |
| `--python TEXT` | Specify which Python version to use |
| `--clear` | Clear the dependency cache |
| `--group NAME` | Dependency group to rewrite in place (repeatable); pyproject.toml-backed projects only. Mutually exclusive with `--optional`/`--dev`/`--extras` |
| `--optional NAME` | Optional dependency (extra) to rewrite in place (repeatable); pyproject.toml-backed projects only. Mutually exclusive with `--group`/`--dev`/`--extras` |

#### Examples

Upgrade a specific package in the lock file:
```bash
$ pipenv upgrade requests
```

Upgrade development packages:
```bash
$ pipenv upgrade --dev
```

### check

Checks for security vulnerabilities and PEP 508 marker compliance.

```bash
pipenv check [OPTIONS]
```
**Note**: The legacy check implementation is deprecated and will be removed in v2027.0.0. Use `pipenv audit` for vulnerability scanning, or use the `--scan` option to run Safety's newer scan command during the transition.

#### Options

| Option | Description |
|--------|-------------|
| `--db TEXT` | Path or URL to a PyUp Safety vulnerabilities database |
| `--ignore, -i TEXT` | Ignore specified vulnerability |
| `--output [screen\|text\|json\|bare]` | Specify output format |
| `--key TEXT` | Safety API key from PyUp.io |
| `--use-installed` | Use installed packages instead of lockfile |
| `--categories TEXT` | Check packages in specified categories |
| `--auto-install` | Automatically install safety if not already installed |
| `--scan` | Use the new scan command instead |

#### Examples

Check for vulnerabilities:
```bash
$ pipenv check
```

Check with a specific output format:
```bash
$ pipenv check --output json
```

Use the new scan command:
```bash
$ pipenv check --scan
```

### sbom

Emits a CycloneDX 1.6 JSON document of the locked dependencies for the target
interpreter. Diagnostics go to stderr; the document goes to stdout, or to
`--output-file` (written atomically). The SBOM describes the *planned*
environment recorded in the lock — never an attestation of origin. See
[Supply Chain Security](supply-chain.md) for the full picture.

```bash
pipenv sbom
pipenv sbom --lockfile pylock.toml
pipenv sbom --lockfile pylock.toml --output-file sbom.json
pipenv sbom --strict
```

#### Options

| Option | Description |
|--------|-------------|
| `--lockfile PATH` | Read this lock file (`Pipfile.lock` or `pylock.toml`) instead of the project lock; works without a project. |
| `--all-groups` | Include all groups instead of the lock defaults. |
| `--target-python PATH` | Evaluate markers and wheel tags with this interpreter. |
| `--categories CATEGORIES` | Space/comma-separated list of dependency categories to include. |
| `--extras EXTRAS` | Comma/space-separated list of extras to select. |
| `--output-file PATH` | Write the SBOM to `PATH` atomically instead of stdout; on any failure no file is created or overwritten. |
| `--strict` | Emit nothing and exit 2 when any locked entry has unverifiable evidence. |
| `--allow-source SOURCE` | Allow a package source as `scheme://host[/path-prefix]` (repeatable); overrides the configured allow-source list. |
| `--require-immutable-refs` | Require VCS references to be full commit SHAs; branch and tag refs are treated as mutable. |
| `--require-hashes` | Require a usable recorded digest (sha256/sha384/sha512) for every recorded artifact. |

Exit codes: `0` ok, `1` policy violation, `2` usage error or incomplete evaluation.

### audit

Run pip-audit against the installed environment, or use `--locked` to check
the versions recorded in the primary `Pipfile.lock` or `pylock.toml`.
Pipenv offers to install pip-audit if it is missing. In CI, install it in the
target environment ahead of time, or set `PIPENV_YES=1`.

```bash
pipenv audit
pipenv audit --locked --strict --output json > audit.json
pipenv audit --locked --categories packages,docs --require-hashes
pipenv audit --locked --lockfile pylock.toml
```

`--lockfile PATH` audits an explicit lock file (`Pipfile.lock` or
`pylock.toml`) instead of the project lock and works **without a project**.
It takes precedence over `--locked`. Outside a project pip-audit is probed
with the current interpreter and is never auto-installed; if it is missing
the command exits with code 2 and a message naming pip-audit. Without a
project, the `[pipenv] audit-ignore` configuration is ignored and only CLI
`--ignore` applies. `--fix` is rejected with `--lockfile` (exit code 2).
Exit codes: `0` ok, `1` vulnerabilities found, `2` usage error or incomplete
evaluation.

#### Lockfile coverage

By default, `--locked` includes **all** categories, including development and
custom groups. Use `--categories` with a comma- or space-separated list to
narrow the scan. Both `packages` and `default` select runtime dependencies.
Both `dev-packages` and `develop` select development dependencies.

Pipenv evaluates environment markers for the current target and combines hashes
for matching pins. If two active groups pin different versions of one package,
audit each group separately. Run the audit on every target platform you support.
For dependencies without an exact version, such as a local directory, audit the
installed environment or use `--skip-editable` to exclude editable dependencies.

Locked scans pass `--disable-pip` to pip-audit. They query the advisory service
without resolving dependencies or building packages. By default, Pipenv passes
hashes to pip-audit when all selected pins have them. For a partially
hashed lock, Pipenv warns and scans exact versions only because pip-audit
requires consistent hash coverage. Use `--require-hashes` to fail if any
selected pin lacks hashes. This checks coverage without downloading files.

Use `--no-deps` (alias `--disable-pip`) to send exact pins without hashes even
when the lock is fully hashed. This includes locked transitive dependencies.
If both options are supplied, `--require-hashes` takes precedence over `--no-deps`.
These flags require `--locked`. Using them in installed mode exits with status 2.

#### Temporary exceptions

Use `--ignore` (alias `--ignore-vuln`) once per advisory ID or alias. To share
a time-limited exception, record the reason and expiry in the Pipfile.

```toml
[pipenv.audit_ignore]
"CVE-2026-12345" = { reason = "Waiting for the upstream patch, tracked in #42", expires = "2027-01-31" }
```

An exception expires at the start of the specified date in UTC. Expired rules
produce a warning and no longer suppress findings. A missing reason or invalid
date stops the audit. Explicit CLI ignores apply for the current invocation.

When ignores are active, Pipenv requests an additional unfiltered JSON report
from the same service to check IDs and aliases. It warns on stderr if an ID
matches nothing in the current selection. A warning alone does not fail CI.
Use `--strict` to treat scanner collection failures as errors.

#### Fixes

```bash
pipenv audit --locked --fix --dry-run
pipenv audit --locked --fix
pipenv sync
```

A normal audit makes no changes to dependencies. Use `--dry-run` only with
`--fix`. Without `--fix`, Pipenv exits with status 2 to avoid skipping the scan.

With `--locked --fix`, Pipenv checks the whole lock in strict mode. If it finds
unignored advisories, it resolves a fresh candidate under the existing Pipfile
constraints. This can update unrelated dependencies. The report describes the
candidate when one was resolved. Pipenv writes it only after a clean second
audit. A dry run leaves the lock unchanged and returns nonzero if the original
lock has findings, even if the candidate passes.

Start with an up-to-date Pipenv-managed lock. If a pin blocks a fix, review
the constraint in the Pipfile and re-lock. Partial fixes with `--categories`
or `--skip-editable` are rejected. Review the diff before syncing your environment.
Without `--locked`, `--fix` delegates to pip-audit and updates installed packages
only.

#### Reports

Use `--output` to select columns, Markdown, JSON, CycloneDX JSON or CycloneDX
XML. Use `--output-file` to save the report. Pipenv sends progress and exception
warnings to stderr so stdout contains only scanner output. See
`pipenv audit --help` for the complete option list.

### run

Spawns a command installed into the virtualenv.

```bash
pipenv run [OPTIONS] COMMAND [ARGS]...
```

#### Examples

Run a Python script:
```bash
$ pipenv run python app.py
```

Run tests:
```bash
$ pipenv run pytest
```

Run a custom script defined in Pipfile:
```bash
$ pipenv run start
```

### shell

Spawns a shell within the virtualenv.

```bash
pipenv shell [OPTIONS] [SHELL_ARGS]...
```

#### Options

| Option | Description |
|--------|-------------|
| `--fancy` | Use a fancy shell activation method |

#### Examples

Activate the virtual environment:
```bash
$ pipenv shell
```

Activate with fancy mode:
```bash
$ pipenv shell --fancy
```

### graph

Displays currently-installed dependency graph information.

```bash
pipenv graph [OPTIONS]
```

#### Options

| Option | Description |
|--------|-------------|
| `--bare` | Output graph in bare format |
| `--json` | Output graph in JSON format |
| `--json-tree` | Output graph as JSON tree |
| `--reverse` | Reversed dependency graph |

#### Examples

Show dependency graph:
```bash
$ pipenv graph
```

Show reverse dependencies:
```bash
$ pipenv graph --reverse
```

Show JSON output:
```bash
$ pipenv graph --json
```

### clean

Uninstalls all packages not specified in Pipfile.lock. Use it after [`sync`](#sync), which installs packages but never removes them.

```bash
pipenv clean [OPTIONS]
```

#### Options

| Option | Description |
|--------|-------------|
| `--dry-run` | Show what would be removed without removing |

#### Examples

Remove unused packages:
```bash
$ pipenv clean
```

Preview what would be removed:
```bash
$ pipenv clean --dry-run
```

### requirements

Generate a requirements.txt from Pipfile.lock.

```bash
pipenv requirements [OPTIONS]
```

#### Options

| Option | Description |
|--------|-------------|
| `--dev` | Include development packages |
| `--dev-only` | Only include development packages |
| `--hash` | Include package hashes |
| `--exclude-markers` | Exclude PEP 508 markers |
| `--categories TEXT` | Include packages from specified categories |

#### Examples

Generate requirements.txt:
```bash
$ pipenv requirements > requirements.txt
```

Include development packages:
```bash
$ pipenv requirements --dev > requirements-dev.txt
```

Include hashes:
```bash
$ pipenv requirements --hash > requirements.txt
```

### scripts

Lists scripts defined in the current environment config.

```bash
pipenv scripts [OPTIONS]
```

#### Examples

List available scripts:
```bash
$ pipenv scripts
```

### open

Opens a Python module in your editor.

```bash
pipenv open [OPTIONS] MODULE
```

#### Examples

Open the requests module:
```bash
$ pipenv open requests
```

Open with a specific editor:
```bash
$ EDITOR=code pipenv open requests
```

### verify

Verifies that the Pipfile.lock is up-to-date with the Pipfile.

```bash
pipenv verify [OPTIONS]
```

#### Verifying a wheelhouse

`--artifacts DIR` verifies every recorded artifact of the selected locked
dependencies against the wheels in the top level of `DIR`, instead of checking
the lock freshness. The check is wheel-only: an sdist never satisfies a
requirement. Foreign-platform wheels are hash-checked but do not satisfy an
entry; entries whose recorded wheels are all foreign-platform report
`not-applicable`. Legacy `Pipfile.lock` entries report package-level
digest membership (the lock records no filenames). The directory itself is
never modified.

```bash
$ pipenv verify --artifacts dist/wheels --lockfile pylock.toml
```

#### Options

| Option | Description |
|--------|-------------|
| `--artifacts DIR` | Verify the wheelhouse directory `DIR` (top level only) against the lock instead of checking the `Pipfile.lock` hash. Requires `--lockfile` outside a project. |
| `--lockfile PATH` | Read this lock file (`Pipfile.lock` or `pylock.toml`) instead of the project lock; works without a project. |
| `--all-groups` | Include all groups instead of the lock defaults. |
| `--target-python PATH` | Evaluate markers and wheel tags with this interpreter. |
| `--categories CATEGORIES` | Space/comma-separated list of dependency categories. |
| `--extras EXTRAS` | Comma/space-separated list of extras to select. |
| `--strict` | Exit 2 when any locked entry has unverifiable evidence; unrelated/invalid wheelhouse files also fail (exit 1). |
| `--allow-source SOURCE` | Allow a package source as `scheme://host[/path-prefix]` (repeatable); overrides the configured allow-source list. |
| `--require-immutable-refs` | Require VCS references to be full commit SHAs; branch and tag refs are treated as mutable. |
| `--require-hashes` | Require a usable recorded digest (sha256/sha384/sha512) for every recorded artifact. |

Bare `pipenv verify` (no `--artifacts`) is unchanged. Note that with no
`--artifacts`, the other supply-chain flags exit with code 2. Exit codes:
`0` ok, `1` a check failed (missing, mismatch, filename-mismatch, rejected
file, or unrelated/invalid file under `--strict`), `2` usage error or
incomplete evaluation.

#### Examples

Verify lock file integrity:
```bash
$ pipenv verify
```

### build

Builds distributions for the project using the backend declared in `pyproject.toml`. By default it builds an sdist and then a wheel from that sdist, writing the artifacts to `dist/`. The saved build selection is recorded for use by `pipenv publish`.

```bash
pipenv build [OPTIONS]
```

#### Options

| Option | Description |
|--------|-------------|
| `--wheel-only` | Build only a wheel (mutually exclusive with `--sdist-only`) |
| `--sdist-only` | Build only an sdist (mutually exclusive with `--wheel-only`) |
| `--outdir TEXT` | Directory to write the built distributions to (default: `dist`) |
| `--no-isolation` | Build without an isolated environment |
| `--json` | Emit the result as JSON on stdout |

Requires [PyPA `build`](https://build.pypa.io/) to be installed (`python -m pip install build`).

#### Examples

Build an sdist and a wheel:
```bash
$ pipenv build
```

Build only a wheel into a custom directory:
```bash
$ pipenv build --wheel-only --outdir out
```

### publish

Uploads distributions to a package index via Twine. With no file arguments it uploads the saved build selection from the last `pipenv build`; with explicit paths it uploads exactly those files.

```bash
pipenv publish [OPTIONS] [PATHS]...
```

#### Options

| Option | Description |
|--------|-------------|
| `PATH` | Distribution files to upload (no globbing; omit to use the saved selection) |
| `--repository TEXT` | Named repository (`pypi`, `testpypi`, or a section in `.pypirc`) |
| `--repository-url TEXT` | Direct URL of the repository (mutually exclusive with `--repository`) |
| `--config-file PATH` | Path to a twine configuration file (default: `~/.pypirc`) |
| `--dry-run` | Check the distributions without uploading; performs no network or credential access |
| `--skip-existing` | Skip files that already exist on the index (`upload.pypi.org` / `test.pypi.org` only) |
| `--non-interactive` | Never prompt; fail instead of asking for confirmation |
| `--build` | Build first, then publish the freshly built distributions |
| `--json` | Emit the result as JSON on stdout |

Requires [Twine](https://twine.readthedocs.io/) (`python -m pip install twine`). See [Publishing](publishing.md) for the full guide.

#### Examples

Preview the upload without uploading anything:
```bash
$ pipenv publish --dry-run
```

Upload the saved build selection to TestPyPI:
```bash
$ pipenv publish --repository testpypi
```

Upload explicit files:
```bash
$ pipenv publish dist/pkg-1.0.tar.gz dist/pkg-1.0-py3-none-any.whl
```

## Environment Variables

Pipenv's behavior can be customized through environment variables. Here are some commonly used ones:

| Variable | Description |
|----------|-------------|
| `PIPENV_VENV_IN_PROJECT` | Create virtualenv in project directory |
| `PIPENV_IGNORE_VIRTUALENVS` | Ignore active virtualenvs |
| `PIPENV_PIPFILE` | Custom Pipfile location |
| `PIPENV_DOTENV_LOCATION` | Custom .env file location |
| `PIPENV_CACHE_DIR` | Custom cache directory |
| `PIPENV_TIMEOUT` | Timeout for pip operations |
| `PIPENV_SKIP_LOCK` | Skip lock file generation |
| `PIPENV_PYPI_MIRROR` | PyPI mirror URL |
| `PIPENV_MAX_DEPTH` | Maximum depth for dependency resolution |
| `PIPENV_DONT_LOAD_ENV` | Don't load .env files |

For a complete list, see the [Configuration](configuration.md) page.

## Command Relationships

Understanding how Pipenv commands relate to each other can help you use them more effectively:

- `install`: Adds packages to Pipfile and updates Pipfile.lock
- `lock`: Updates Pipfile.lock without installing packages
- `sync`: Installs packages from Pipfile.lock without modifying it
- `update`: Combines `lock` and `sync` (or `upgrade` and `sync` for specific packages)
- `upgrade`: Updates Pipfile.lock for specific packages without installing them
- `uninstall`: Removes packages from virtualenv and Pipfile
- `clean`: Removes packages from virtualenv that aren't in Pipfile.lock
- `remove`: Deletes the entire virtualenv for the current project
- `build`: Builds distributions for the project and records them as the saved selection
- `publish`: Uploads distributions (the saved selection or explicit paths) to a package index

## Best Practices

### CI/CD Pipelines

For continuous integration and deployment:

```bash
# Verify the lock file is up-to-date
$ pipenv verify

# Install dependencies
$ pipenv sync --dev

# Run tests
$ pipenv run pytest
```

### Production Deployment

For production environments:

```bash
# Install only production dependencies
$ pipenv install --deploy

# Or for systems without virtualenv support
$ pipenv install --system --deploy
```

### Development Workflow

For daily development:

```bash
# Install dependencies including development packages
$ pipenv install --dev

# Activate environment
$ pipenv shell

# Run your application
$ python app.py
```

## Troubleshooting

### Common Issues

- **Command not found**: Ensure Pipenv is installed and in your PATH
- **Pipfile not found**: Run commands from your project directory
- **Lock file out of date**: Run `pipenv lock` to update it
- **Dependency conflicts**: Try `pipenv lock --clear` to clear the cache

For more troubleshooting tips, see the [Troubleshooting](troubleshooting.md) guide.

## Conclusion

Pipenv's CLI provides a comprehensive set of commands for managing Python dependencies and virtual environments. By understanding these commands and their options, you can streamline your Python development workflow and ensure consistent, reproducible environments.
