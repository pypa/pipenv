# Pipenv Commands Reference

This document provides a comprehensive reference for all Pipenv commands, including detailed explanations, options, and practical examples.

## Core Commands Overview

| Command | Description |
|---------|-------------|
| `init` | Create a Pipfile for a new project, prompting for its settings |
| `install` | Install packages or create/update virtual environment |
| `uninstall` | Remove packages from virtual environment and Pipfile |
| `lock` | Generate Pipfile.lock with dependencies and hashes |
| `sync` | Install packages from Pipfile.lock without modifying the lockfile |
| `update` | Update dependencies and install them (lock + sync) |
| `upgrade` | Update the lock of specified dependencies without installing |
| `check` | Check for security vulnerabilities and PEP 508 compliance (use `--scan` for enhanced scanning) |
| `audit` | Audit locked dependencies for known vulnerabilities via pip-audit |
| `sbom` | Emit a CycloneDX JSON SBOM of the locked dependencies |
| `shell` | Spawn a shell within the virtual environment |
| `run` | Run a command within the virtual environment |
| `graph` | Display dependency graph information |
| `remove` | Remove the virtualenv for the current project |
| `clean` | Remove packages not specified in Pipfile.lock |
| `verify` | Verify the Pipfile.lock hash is up-to-date |
| `requirements` | Generate a requirements.txt from Pipfile.lock |
| `scripts` | List scripts defined in the environment |
| `open` | Open a Python module in your editor |

## init

The `init` command creates a Pipfile in the current directory by walking you through a short dialog, similar to `npm init`. It asks only about settings a Pipfile records:

1. Whether to import packages from a `requirements.txt` in the directory (if one exists)
2. The Python version (defaults to the detected interpreter, or `--python`)
3. The package index URL (defaults to PyPI, or your pip configuration)
4. Packages and dev packages to add, space-separated (e.g. `requests 'flask[async]>=3'`)
5. Whether to create the virtualenv and lock right away

Project metadata such as name, version and author belongs in `pyproject.toml` and is not part of the dialog.

### Options

| Option | Description |
|--------|-------------|
| `-y`, `--yes` | Accept every default without prompting. Implied when stdin is not a terminal. |
| `--install` / `--no-install` | Create the virtualenv and lock after writing the Pipfile, or skip it. By default you are asked; with `--yes` it is skipped. |
| `--python VERSION` | Python version or interpreter path to record and use. |

`init` refuses to overwrite an existing Pipfile in the current directory. A Pipfile in a *parent* directory does not stop it, so you can start a new project inside another one.

### Examples

```bash
# Answer the dialog
$ pipenv init

# Non-interactive: write a Pipfile with defaults (and import requirements.txt if present)
$ pipenv init --yes

# Non-interactive, then create the virtualenv and lock
$ pipenv init --yes --install --python 3.12
```

Packages given by path, URL or VCS reference aren't accepted in the dialog; add those afterwards with `pipenv install`.

## install

The `install` command is used for installing packages into the Pipenv virtual environment and updating your Pipfile and Pipfile.lock.

### Basic Usage

```bash
$ pipenv install [package_name]
```

When run without arguments, `pipenv install` will create a virtual environment if one doesn't exist, and install all packages specified in the Pipfile.

When a package name is provided, it will install that package, add it to the Pipfile, and update the Pipfile.lock.

### Examples

Install a specific package:

```bash
$ pipenv install requests
```

Install a package with version constraint:

```bash
$ pipenv install "requests>=2.20.0"
```

Install a package from a Git repository:

```bash
$ pipenv install -e git+https://github.com/requests/requests.git@master#egg=requests
```

Install a package as a development dependency:

```bash
$ pipenv install pytest --dev
```

Install packages from a requirements.txt file:

```bash
$ pipenv install -r requirements.txt
```

### Options

| Option | Description |
|--------|-------------|
| `--dev` | Install both development and default packages from Pipfile |
| `--categories` | Install packages to the specified category groups |
| `--deploy` | Abort if Pipfile.lock is out-of-date |
| `--ignore-pipfile` | Install from Pipfile.lock, ignoring Pipfile |
| `--system` | Install to system Python instead of virtual environment |
| `--python` | Specify which Python version to use |
| `--requirements, -r` | Import a requirements.txt file |
| `--extra-pip-args` | Pass additional arguments to pip |

### Important Note

Prior to Pipenv 2024, the `install` command would relock the lock file every time it was run. Based on user feedback, this behavior was changed so that `install` only updates the lock when adding or changing a package. To relock the entire set of Pipfile specifiers, use `pipenv lock`.

### --ignore-pipfile vs sync

The `--ignore-pipfile` flag is similar to `pipenv sync`, but with an important difference:

- **`pipenv install --ignore-pipfile`**: Installs packages from `Pipfile.lock`, ignoring the `Pipfile`. However, it may still attempt to re-lock your dependencies unless you also use the `--deploy` flag.

- **`pipenv sync`**: Installs packages exactly as specified in `Pipfile.lock` without ever attempting to re-lock. Like `install`, it does not remove packages that are installed but absent from the lock file; see [`clean`](#clean).

**For deployment scenarios, `pipenv sync` is the recommended command** because it guarantees that no modifications will be made to your lock file.

```bash
# Development: may re-lock if needed
$ pipenv install --ignore-pipfile

# Production: never re-locks, fails if lock is out of date
$ pipenv install --ignore-pipfile --deploy

# Production (recommended): install from lock file without re-locking
$ pipenv sync

# Long-lived environments: also remove packages no longer in the lock file
$ pipenv sync && pipenv clean
```

## sync

The `sync` command installs dependencies from the Pipfile.lock without making any changes to the lockfile. This is useful for deployment scenarios where you want to ensure exact package versions are installed.

> **Note**: `pipenv sync` only installs and updates packages. It does not
> uninstall packages that are present in the virtualenv but missing from
> `Pipfile.lock` (for example, a transitive dependency dropped by an upgrade).
> To make the environment match the lock file exactly, follow it with
> [`pipenv clean`](#clean):
>
> ```bash
> $ pipenv sync && pipenv clean
> ```

### Basic Usage

```bash
$ pipenv sync
```

### Examples

Install only default packages:

```bash
$ pipenv sync
```

Install both default and development packages:

```bash
$ pipenv sync --dev
```

Install all categories (default, dev, and any custom categories):

```bash
$ pipenv sync --all
```

Install specific package categories:

```bash
$ pipenv sync --categories="tests,docs"
```

### Options

| Option | Description |
|--------|-------------|
| `--dev` | Install both development and default packages |
| `--all` | Install packages from all categories defined in the Pipfile |
| `--categories` | Install packages from specified category groups |
| `--clean` | After installing, uninstall packages not in `Pipfile.lock` (same as running `pipenv clean`) |

## uninstall

The `uninstall` command removes packages from your virtual environment and Pipfile.

### Basic Usage

```bash
$ pipenv uninstall [package_name]
```

### Examples

Uninstall a specific package:

```bash
$ pipenv uninstall requests
```

Uninstall multiple packages:

```bash
$ pipenv uninstall requests pytest
```

Uninstall all packages:

```bash
$ pipenv uninstall --all
```

Uninstall all development packages:

```bash
$ pipenv uninstall --all-dev
```

Uninstall a dev package using --dev flag:

```bash
$ pipenv uninstall ruff --dev
```

### Options

| Option | Description |
|--------|-------------|
| `--all` | Remove all packages from virtual environment |
| `--all-dev` | Remove all development packages |
| `--dev` | Uninstall package from dev-packages section |
| `--categories` | Specify which categories to uninstall from |
| `--skip-lock` | Don't update Pipfile.lock after uninstalling |

## lock

The `lock` command generates a Pipfile.lock file, which contains all dependencies (including sub-dependencies) with their exact versions and hashes.

### Basic Usage

```bash
$ pipenv lock
```

### Examples

Generate a lockfile including pre-release versions:

```bash
$ pipenv lock --pre
```

Generate a lockfile for a specific Python version:

```bash
$ pipenv lock --python 3.9
```

### Options

| Option | Description |
|--------|-------------|
| `--pre` | Allow pre-releases to be pinned |
| `--clear` | Clear the dependency cache |
| `--python` | Specify which Python version to use for resolution |
| `--categories` | Lock specified categories only |

## update

The `update` command runs `lock` when no packages are specified, or `upgrade` for specific packages, and then runs `sync` to install the updated packages.

### Basic Usage

```bash
$ pipenv update [package_name]
```

### Examples

Update all packages:

```bash
$ pipenv update
```

Update specific packages:

```bash
$ pipenv update requests pytest
```

Check for outdated packages without updating:

```bash
$ pipenv update --outdated
```

### Options

| Option | Description |
|--------|-------------|
| `--outdated` | List out-of-date dependencies |
| `--dev` | Update development packages |
| `--categories` | Update packages in specified categories |

## upgrade

The `upgrade` command updates the lock file for specified dependencies and their sub-dependencies, but does not install the updated packages.

### Basic Usage

```bash
$ pipenv upgrade [package_name]
```

### Examples

Upgrade a specific package in the lock file:

```bash
$ pipenv upgrade requests
```

Upgrade multiple packages:

```bash
$ pipenv upgrade requests pytest
```

A plain package name keeps the package's entry in the `Pipfile`, so the new version stays within its specifier. To change the entry, pass a specifier:

```bash
$ pipenv upgrade "requests>=2.32"
```

### Options

| Option | Description |
|--------|-------------|
| `--dev` | Upgrade development packages |
| `--categories` | Upgrade packages in specified categories |

## check

The `check` command checks for security vulnerabilities in your dependencies and verifies that your environment meets PEP 508 requirements.

### Basic Usage

```bash
$ pipenv check
```

### Examples

Check with a specific vulnerability database:

```bash
$ pipenv check --db /path/to/db
```

Check with a specific output format:

```bash
$ pipenv check --output json
```

### Options

| Option | Description |
|--------|-------------|
| `--db` | Path or URL to a PyUp Safety vulnerabilities database |
| `--ignore, -i` | Ignore specified vulnerability |
| `--output` | Specify output format (screen, text, json, bare) |
| `--key` | Safety API key from PyUp.io |
| `--use-installed` | Use installed packages instead of lockfile |
| `--categories` | Check packages in specified categories |
| `--auto-install` | Automatically install safety if not already installed |
| `--scan` | Enable the newer version of the check command with improved functionality. |

**Note**: The legacy check implementation is deprecated and will be removed in v2027.0.0. Use `pipenv audit` for vulnerability scanning, or use `pipenv check --scan` to run Safety's newer scan command during the transition.

## sbom

The `sbom` command emits a CycloneDX 1.6 JSON document of the locked dependencies for the target interpreter. Diagnostics go to stderr; the document goes to stdout, or to `--output-file` (written atomically). The SBOM describes the *planned* environment recorded in the lock — never an attestation of origin. See [Supply Chain Security](supply-chain.md).

### Basic Usage

```bash
$ pipenv sbom
$ pipenv sbom --lockfile pylock.toml
$ pipenv sbom --lockfile pylock.toml --output-file sbom.json
$ pipenv sbom --strict
```

### Options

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

## audit

The `audit` command audits dependencies for known vulnerabilities using pip-audit. With `--locked` it audits the versions recorded in the lock instead of the installed environment.

### Basic Usage

```bash
$ pipenv audit
$ pipenv audit --locked
$ pipenv audit --locked --lockfile pylock.toml
```

`--lockfile PATH` audits an explicit lock file instead of the project lock and works without a project. Outside a project, pip-audit is probed with the current interpreter and is never auto-installed; if it is missing the command exits with code 2 and a message naming pip-audit. `[pipenv] audit_ignore` is ignored without a project; only CLI `--ignore` applies. `--fix` is rejected with `--lockfile` (exit code 2).

Exit codes: `0` ok, `1` vulnerabilities found, `2` usage error or incomplete evaluation. Selection, parse and environment errors map to exit 2.

## run

The `run` command executes a command within the context of the virtual environment.

### Basic Usage

```bash
$ pipenv run [command]
```

### Examples

Run a Python script:

```bash
$ pipenv run python main.py
```

Run a test suite:

```bash
$ pipenv run pytest
```

Run a custom script defined in Pipfile:

```bash
$ pipenv run start
```

## shell

The `shell` command spawns a shell within the virtual environment, allowing you to interact with your installed packages.

### Basic Usage

```bash
$ pipenv shell
```

### Examples

Activate the shell with a specific shell program:

```bash
$ pipenv shell --fancy
```

### Options

| Option | Description |
|--------|-------------|
| `--fancy` | Use a fancy shell activation method |

## graph

The `graph` command displays a dependency graph of your installed packages.

### Basic Usage

```bash
$ pipenv graph
```


### Examples

Show a dependency graph with reverse dependencies:

```bash
$ pipenv graph --reverse
```

### Options

| Option | Description |
|--------|-------------|
| `--bare` | Output graph in bare format |
| `--json` | Output graph in JSON format |
| `--json-tree` | Output graph as JSON tree |
| `--reverse` | Reversed dependency graph |

## requirements

The `requirements` command generates a requirements.txt file from your Pipfile.lock.

### Basic Usage

```bash
$ pipenv requirements
```

### Examples

Generate requirements with hashes:

```bash
$ pipenv requirements --hash
```

Generate requirements for development packages only:

```bash
$ pipenv requirements --dev-only
```

Generate requirements for specific categories:

```bash
$ pipenv requirements --categories="tests,docs"
```

### Options

| Option | Description |
|--------|-------------|
| `--dev` | Include development packages |
| `--dev-only` | Only include development packages |
| `--hash` | Include package hashes |
| `--exclude-markers` | Exclude PEP 508 markers |
| `--categories` | Include packages from specified categories |

## remove

The `remove` command deletes the virtualenv associated with the current project.

### Basic Usage

```bash
$ pipenv remove
```

### Examples

Remove the current project's virtualenv:

```bash
$ pipenv remove
Removing virtualenv (/home/user/.local/share/virtualenvs/myproject-abc123)...
```

You can then recreate it with `pipenv install`.

> **Note**: The legacy `pipenv --rm` flag performs the same action but is deprecated and will be removed in a future release. Use `pipenv remove` instead.

## clean

The `clean` command uninstalls all packages not specified in Pipfile.lock. Packages locked in any category are kept, regardless of which categories were installed.

Since [`sync`](#sync) and `install` never remove packages, run `clean` after them when an environment is reused rather than rebuilt from scratch (for example, a long-lived dev virtualenv or a non-containerised server).

### Basic Usage

```bash
$ pipenv clean
```

### Examples

Dry run to see what would be removed:

```bash
$ pipenv clean --dry-run
```

### Options

| Option | Description |
|--------|-------------|
| `--dry-run` | Show what would be removed without removing |

## verify

The `verify` command checks that the Pipfile.lock is up-to-date with the Pipfile.

### Basic Usage

```bash
$ pipenv verify
```

This command is useful in CI/CD pipelines to ensure that the lock file is synchronized with the Pipfile before deployment.

### Verifying a wheelhouse

`--artifacts DIR` verifies every recorded artifact of the selected locked dependencies against the wheels in the top level of `DIR`, instead of checking the lock freshness. The check is wheel-only: an sdist never satisfies a requirement. Foreign-platform wheels are hash-checked but do not satisfy an entry; entries whose recorded wheels are all foreign-platform report `not-applicable`. Legacy `Pipfile.lock` entries report package-level digest membership (the lock records no filenames). The directory itself is never modified.

```bash
$ pipenv verify --artifacts dist/wheels --lockfile pylock.toml
```

### Options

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

Bare `pipenv verify` (no `--artifacts`) is unchanged. With no `--artifacts`, the supply-chain flags exit with code 2. Exit codes: `0` ok, `1` a check failed (missing, mismatch, filename-mismatch, rejected file, or unrelated/invalid file under `--strict`), `2` usage error or incomplete evaluation.

## scripts

The `scripts` command lists scripts defined in the current environment configuration.

### Basic Usage

```bash
$ pipenv scripts
```

## open

The `open` command opens a Python module in your editor.

### Basic Usage

```bash
$ pipenv open [module_name]
```

### Examples

Open the requests module in your editor:

```bash
$ pipenv open requests
```

**Note**: This command uses the `EDITOR` environment variable to determine which editor to use.
