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
| `shell` | Spawn a shell within the virtual environment |
| `run` | Run a command within the virtual environment |
| `graph` | Display dependency graph information |
| `remove` | Remove the virtualenv for the current project |
| `clean` | Remove packages not specified in Pipfile.lock |
| `verify` | Verify the Pipfile.lock hash is up-to-date |
| `requirements` | Generate a requirements.txt from Pipfile.lock |
| `scripts` | List scripts defined in the environment |
| `open` | Open a Python module in your editor |
| `build` | Build source and wheel distributions for the project |
| `publish` | Upload distributions to a package index |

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

## build

The `build` command builds distributions for the project using the build backend declared in `pyproject.toml`. By default it builds an sdist and then a wheel from that sdist (the default behavior of PyPA `build`), writing the artifacts to `dist/`. It never reads the Pipfile or lock file, and never runs your package's install-time dependencies.

Builds stage into a temporary `<outdir>/.pipenv-build-*` directory and are moved into place only after every artifact validates. Pre-existing files in the output directory with the same bytes are silently replaced; files with different bytes abort the whole build before anything is moved; unrelated files are never touched. Every build — successful or failed — invalidates the saved selection used by `pipenv publish`.

### Basic Usage

```bash
$ pipenv build
```

### Options

| Option | Description |
|--------|-------------|
| `--wheel-only` | Build only a wheel (mutually exclusive with `--sdist-only`) |
| `--sdist-only` | Build only an sdist (mutually exclusive with `--wheel-only`) |
| `--outdir` | Directory to write the built distributions to (default: `dist`) |
| `--no-isolation` | Build without an isolated environment; build dependencies must be preinstalled |
| `--json` | Emit the result as JSON on stdout (logs stay on stderr) |

### Examples

Build an sdist and a wheel:

```bash
$ pipenv build
```

Build only a wheel into a custom directory:

```bash
$ pipenv build --wheel-only --outdir out
```

### Exit Codes

| Code | Meaning |
|------|---------|
| `0` | Build succeeded |
| `1` | Build or validation failure |
| `2` | Usage error (for example, `--wheel-only` combined with `--sdist-only`) |

Requires [PyPA `build`](https://build.pypa.io/) to be installed (`python -m pip install build`). See [Publishing](publishing.md) for the full guide.

## publish

The `publish` command uploads distributions to a package index via Twine. With no arguments it uploads the saved selection recorded by the last `pipenv build`; with explicit paths it uploads exactly those files (pipenv never globs `dist/` for you). HTTPS is required for remote hosts; pipenv never derives the target from your configured package index.

### Basic Usage

```bash
$ pipenv publish [files...]
```

### Options

| Option | Description |
|--------|-------------|
| `PATH...` | Distribution files to upload; with no paths the saved build selection is used |
| `--repository` | Named repository — a built-in name (`pypi`, `testpypi`) or a section in `.pypirc` |
| `--repository-url` | Direct URL of the repository (mutually exclusive with `--repository`) |
| `--config-file` | Path to a twine configuration file (default: `~/.pypirc`, or `TWINE_CONFIG_FILE`) |
| `--dry-run` | Check the distributions and show what would be uploaded, without uploading; performs no network or credential access |
| `--skip-existing` | Skip files that already exist on the index (`upload.pypi.org` / `test.pypi.org` only) |
| `--non-interactive` | Never prompt; fail instead of asking for confirmation |
| `--build` | Build first, then publish the freshly built distributions (interactive only; rejected with `--dry-run`, explicit paths, or `--non-interactive`) |
| `--json` | Emit the result as JSON on stdout (logs stay on stderr) |

### Examples

Preview the upload without uploading anything:

```bash
$ pipenv publish --dry-run
```

Upload the saved build selection to TestPyPI, then to PyPI:

```bash
$ pipenv publish --repository testpypi
$ pipenv publish --repository pypi
```

Upload explicit files:

```bash
$ pipenv publish dist/pkg-1.0.tar.gz dist/pkg-1.0-py3-none-any.whl
```

### Exit Codes

| Code | Meaning |
|------|---------|
| `0` | All files uploaded (or skipped via `--skip-existing`), or the dry run completed |
| `1` | Failure — `twine check` failed, upload failed, selected files changed before upload, `twine` missing, or unparseable Twine output |
| `2` | Usage/selection error — conflicting options, nothing selected, saved selection failed verification, bad repository configuration, insecure URL, `--skip-existing` for a non-PyPI host, or the confirmation was refused |

Requires [Twine](https://twine.readthedocs.io/) (`python -m pip install twine`). Credentials are resolved by Twine from keyring, `.pypirc`, or `TWINE_*` environment variables and are never stored or printed by pipenv. See [Publishing](publishing.md) for the full guide, including CI usage and the saved-selection model.
