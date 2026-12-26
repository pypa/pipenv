# Pipenv Commands Reference

This document provides a comprehensive reference for all Pipenv commands, including detailed explanations, options, and practical examples.

## Core Commands Overview

| Command | Description |
|---------|-------------|
| `new` | Scaffold a new library or application project |
| `init` | Create a Pipfile for a new project, prompting for its settings (or adopt `pyproject.toml` with `--package`) |
| `version` | Show or set the `[project].version` in `pyproject.toml` |
| `install` | Install packages or create/update virtual environment |
| `uninstall` | Remove packages from virtual environment and Pipfile |
| `lock` | Generate Pipfile.lock with dependencies and hashes |
| `sync` | Install packages from Pipfile.lock without modifying the lockfile |
| `update` | Update dependencies and install them (lock + sync) |
| `upgrade` | Update the lock of specified dependencies without installing |
| `check` | Check for security vulnerabilities and PEP 508 compliance (use `--scan` for enhanced scanning) |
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

### `init --package`

`pipenv init --package` instead adopts `pyproject.toml` distribution metadata in the current directory: it previews a unified diff of the proposed `[project]`/`[build-system]` changes, asks for confirmation, and applies them. An existing `[build-system]` is kept verbatim (a `--backend` is only used when none exists); an existing `[project]` table is only rewritten on confirmation (`--yes` in non-interactive mode). If a `Pipfile` is present it remains the dependency-edit target — pins are never copied into `[project.dependencies]`. With `--non-interactive`, every input must come from a flag and every problem is listed before exiting with code 2. See [authoring](authoring.md) for the full behavior matrix.

```bash
# Add [project] and [build-system] to an existing (tool-only) pyproject.toml
$ pipenv init --package

# Non-interactive with explicit values
$ pipenv init --package --non-interactive --name mypkg --requires-python '>=3.9'
```

## new

The `new` command scaffolds a new project in `<cwd>/<NAME>`. It is fully offline, never writes a lock file, and refuses to touch a non-empty existing directory (a lone `.git` counts as non-empty).

```bash
$ pipenv new my-library                  # library (default), setuptools backend
$ pipenv new my-library --backend hatchling
$ pipenv new my-service --app            # application, dependency-group based
```

Libraries get a `src/` layout, a `[project]` table (version `0.1.0`), and a
`[dependency-groups]` `test` group with pytest. Applications get no
`[project]` table at all — only `[dependency-groups] app = []`, a `main.py`,
and a README. `NAME` is validated as a [PEP 503](https://peps.python.org/pep-0503/)
distribution name; the import name is derived from it (or set with
`--import-name`). Nothing about the project is inferred from your local git
config, and no license or author metadata is written. See
[authoring](authoring.md) for the full guide.

### Options

| Option | Description |
|--------|-------------|
| `--app` | Scaffold an application (dependency-group based, no distribution metadata or import name) |
| `--backend setuptools\|hatchling` | Build backend for a library project (default: `setuptools`) |
| `--import-name NAME` | Import package name (default: derived from NAME) |
| `--requires-python SPEC` | `requires-python` specifier (default: `>=3.11`) |
| `-y`, `--yes` | Accept all defaults without prompting. Implied when stdin is not a terminal. |

## version

The `version` command shows or sets the `[project].version` in `pyproject.toml`.

### Basic Usage

```bash
$ pipenv version           # print the current version
$ pipenv version patch     # bump 0.1.0 -> 0.1.1
$ pipenv version minor     # bump 0.1.0 -> 0.2.0
$ pipenv version major     # bump 0.1.0 -> 1.0.0
$ pipenv version 1.4.2     # set an explicit version (normalized per PEP 440)
```

### Behavior

- Only `./pyproject.toml` is read/written; nothing else is located or modified, and no build backend is run.
- `patch`/`minor`/`major` require a plain three-part version (no epoch, pre/post/dev segment, or local part); anything else exits with an error — pass an explicit version instead.
- If the version is dynamic (`[project] dynamic = ["version"]`), the read form prints `version: dynamic (provider: ...)` and all write forms are refused with an error naming the provider.
- A `pyproject.toml` with no `[project]` table, or a `Pipfile`-only project, is an error.
- Does not tag, commit, or upload anything. See [authoring](authoring.md).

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
| `--group NAME` | Dependency group to operate on (repeatable). On pyproject.toml projects, writes to `[dependency-groups]`; mutually exclusive with `--optional`/`--dev` |
| `--optional NAME` | Optional dependency (extra) to operate on (repeatable). On pyproject.toml projects, writes to `[project.optional-dependencies]`; mutually exclusive with `--group`/`--dev` |

On pyproject.toml-backed projects, `pipenv install requests` writes to
`[project] dependencies` (libraries) or to the `app` group in
`[dependency-groups]` (applications). `--group` and `--optional` select
another target; `--dev` maps to the `dev` group. See [authoring](authoring.md).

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
| `--group NAME` | Dependency group to operate on (repeatable). On pyproject.toml projects, removes from `[dependency-groups]`; mutually exclusive with `--optional`/`--dev`/`--extras` |
| `--optional NAME` | Optional dependency (extra) to operate on (repeatable). On pyproject.toml projects, removes from `[project.optional-dependencies]`; mutually exclusive with `--group`/`--dev`/`--extras` |

On pyproject.toml-backed projects, `--group`/`--optional` select the manifest table to edit; entries provided only via a PEP 735 `{include-group = ...}` are never removed (the owning group is named in the error). See [authoring](authoring.md).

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
| `--group NAME` | Dependency group to operate on (repeatable). On pyproject.toml projects, rewrites entries in `[dependency-groups]`; mutually exclusive with `--optional`/`--dev`/`--extras` |
| `--optional NAME` | Optional dependency (extra) to operate on (repeatable). On pyproject.toml projects, rewrites entries in `[project.optional-dependencies]`; mutually exclusive with `--group`/`--dev`/`--extras` |

On pyproject.toml-backed projects, a bare name rewrites the requirement in place, keeping the existing specifier; a name with a specifier (`requests>=2.32`) replaces it. See [authoring](authoring.md).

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
