Pipenv: Python Development Workflow for Humans
==============================================

[![PyPI version](https://img.shields.io/pypi/v/pipenv.svg)](https://pypi.org/project/pipenv/)
[![License](https://img.shields.io/pypi/l/pipenv.svg)](https://pypi.org/project/pipenv/)
[![CI](https://github.com/pypa/pipenv/actions/workflows/ci.yaml/badge.svg)](https://github.com/pypa/pipenv/actions/workflows/ci.yaml)
[![Supported Python versions](https://img.shields.io/pypi/pyversions/pipenv.svg)](https://pypi.org/project/pipenv/)

**Pipenv** manages your project's dependencies and its virtual environment with one tool.
It creates the virtualenv for you, records what you install in your project file, and pins
exact versions and hashes in a lock file so the environment can be reproduced elsewhere.

New projects use the standard `pyproject.toml` and `pylock.toml`.
Existing projects with a `Pipfile` and `Pipfile.lock` keep working as they are.
See [project and lock file formats](https://pipenv.pypa.io/en/latest/pylock.html).

Pipenv is primarily meant for developers and users of applications.
*Linux, macOS, and Windows are all first-class citizens in Pipenv.*

Features
--------

- **Deterministic builds:** declare only what you want, and lock everything that gets installed.
- **Hash checking:** file hashes are recorded in the lock file and verified during install.
- **Automatic virtualenvs:** created when needed, and located from any project subdirectory.
- **Python version management:** installs the required Python if `pyenv` or `asdf` is available.
- **Dependency insight:** `pipenv graph` shows the dependency tree, and `pipenv audit` checks
  for known vulnerabilities.
- **Local configuration:** loads `.env` files automatically.

Installation
------------

Pipenv requires Python 3.11 or newer.

We recommend installing it with [pipx](https://pipx.pypa.io/), which keeps Pipenv isolated
from your system and project packages:

```console
$ pipx install pipenv
```

The [installation guide](https://pipenv.pypa.io/en/latest/installation.html) covers `pip`,
system package managers, Docker, CI, and upgrading.

Quick start
-----------

Install a package. In an empty directory, this also creates the virtualenv,
`pyproject.toml` and `pylock.toml`:

```console
$ mkdir my_project && cd my_project
$ pipenv install requests
```

Add a development dependency:

```console
$ pipenv install pytest --dev
```

Run a command inside the virtualenv, or open a shell in it:

```console
$ pipenv run python -c "import requests; print(requests.__version__)"
$ pipenv shell
```

On another machine, install exactly what was locked:

```console
$ pipenv sync --dev
```

Already have a `requirements.txt`? Import it, and Pipenv will create a `Pipfile` from it:

```console
$ pipenv install -r requirements.txt
```

Common commands
---------------

| Command | What it does |
| --- | --- |
| `pipenv install [package]` | Install a package and add it to the project file, or install everything if no package is given. |
| `pipenv uninstall <package>` | Uninstall a package and remove it from the project file. |
| `pipenv lock` | Resolve dependencies and write the lock file. |
| `pipenv sync` | Install the packages specified in the lock file. |
| `pipenv update` | Run `lock`, then `sync`. |
| `pipenv run <command>` | Run a command inside the virtualenv. |
| `pipenv shell` | Open a shell inside the virtualenv. |
| `pipenv graph` | Show the installed dependency graph. |
| `pipenv audit` | Check packages for known vulnerabilities, using `pip-audit`. |
| `pipenv requirements` | Generate a `requirements.txt` from the lock file. |
| `pipenv --venv` | Show where the virtualenv is. |
| `pipenv remove` | Remove the project's virtualenv. |

Run `pipenv --help` for the full list, or see the
[command reference](https://pipenv.pypa.io/en/latest/commands.html).

Documentation
-------------

Full documentation is at [pipenv.pypa.io](https://pipenv.pypa.io/en/latest/). Good places to start:

- [Quick start guide](https://pipenv.pypa.io/en/latest/quick_start.html)
- [Migrating from other tools](https://pipenv.pypa.io/en/latest/migrating.html)
- [Specifying versions, and installing from Git](https://pipenv.pypa.io/en/latest/specifiers.html)
- [Shell completion](https://pipenv.pypa.io/en/latest/shell.html#shell-completion)
- [Troubleshooting](https://pipenv.pypa.io/en/latest/troubleshooting.html)

To contribute, see [CONTRIBUTING.md](https://github.com/pypa/pipenv/blob/main/CONTRIBUTING.md).

✨🍰✨

Star History
------------

<a href="https://star-history.com/#pypa/pipenv&Date">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://api.star-history.com/svg?repos=pypa/pipenv&type=Date&theme=dark" />
    <source media="(prefers-color-scheme: light)" srcset="https://api.star-history.com/svg?repos=pypa/pipenv&type=Date" />
    <img alt="Star History Chart" src="https://api.star-history.com/svg?repos=pypa/pipenv&type=Date" />
  </picture>
</a>
