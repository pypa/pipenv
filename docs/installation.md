# Installing Pipenv

Pipenv requires Python 3.11 or newer. Python 3.15 is supported.

We recommend installing Pipenv with [pipx](#recommended-pipx), on every platform. It keeps Pipenv
separate from your system's packages and your projects' packages.

Check which Python you have:

```bash
$ python3 --version
Python 3.14.4
```

On Windows, use `python --version`. If you don't have Python, download it from [python.org](https://www.python.org/downloads/).

(recommended-pipx)=
## Recommended: pipx

### Linux and macOS

1. Install pipx with your package manager:

   ```bash
   # Debian and Ubuntu
   $ sudo apt install pipx

   # Fedora
   $ sudo dnf install pipx

   # macOS with Homebrew
   $ brew install pipx
   ```

   For other systems, see the [pipx installation guide](https://pipx.pypa.io/stable/how-to/install-pipx.html).

2. Make sure that commands installed by pipx are on your `PATH`, then open a new terminal:

   ```bash
   $ pipx ensurepath
   ```

3. Install Pipenv:

   ```bash
   $ pipx install pipenv
   ```

### Windows

1. Install pipx, then open a new terminal so that the updated `PATH` takes effect:

   ```powershell
   > python -m pip install --user pipx
   > python -m pipx ensurepath
   ```

2. Install Pipenv:

   ```powershell
   > pipx install pipenv
   ```

## Verify the Installation

```bash
$ pipenv --version
pipenv, version 2027.0.3
```

If the command isn't found, see [Troubleshooting](#installation-troubleshooting).

Next, follow the [Quick Start Guide](quick_start.md) to create a project.

## Other Ways to Install

### Dedicated Virtual Environment

If you can't use pipx, install Pipenv in a virtual environment of its own:

```bash
# Create the environment and install Pipenv in it
$ python3 -m venv ~/.pipenv-venv
$ ~/.pipenv-venv/bin/pip install pipenv

# Add it to your PATH (use ~/.zshrc for zsh)
$ echo 'export PATH="$HOME/.pipenv-venv/bin:$PATH"' >> ~/.bashrc
$ source ~/.bashrc
```

### pip

On Windows, and on systems that allow it, you can install Pipenv with pip:

```bash
$ python -m pip install --user pipenv
```

```{warning}
Many Linux distributions, and Python from Homebrew, block this with an `externally-managed-environment`
error, as described in [PEP 668](https://peps.python.org/pep-0668/). Use pipx instead.
Don't use `sudo pip install`, which can break packages that your system depends on.
```

If the `pipenv` command isn't found afterwards, you can run it as `python -m pipenv`, or
[add it to your PATH](#pipenv-path).

### System Packages

Some systems package Pipenv. These packages are often older than the latest release, and versions
before 2027 create a `Pipfile` for new projects, unlike the rest of this documentation.

| System | Command |
| --- | --- |
| macOS or Linux with Homebrew | `brew install pipenv` |
| Debian and Ubuntu | `sudo apt install pipenv` |
| FreeBSD | `pkg install devel/py-pipenv` |
| Void Linux | `sudo xbps-install -S python3-pipenv` |

Gentoo's main repository doesn't include Pipenv. Use pipx there.

## Upgrade Pipenv

Use the same tool that you installed Pipenv with:

```bash
# pipx
$ pipx upgrade pipenv

# Dedicated virtual environment
$ ~/.pipenv-venv/bin/pip install --upgrade pipenv

# pip
$ python -m pip install --user --upgrade pipenv

# Homebrew
$ brew upgrade pipenv
```

## Install a Specific Version

```bash
$ pipx install pipenv==2026.6.1
```

If pipx already manages Pipenv, run `pipx uninstall pipenv` first.

## Docker

Use the Python version that your project requires:

```dockerfile
FROM python:3.14-slim

# Install Pipenv
RUN pip install pipenv

WORKDIR /app

# Install the locked dependencies
COPY pyproject.toml pylock.toml ./
RUN pipenv install --system --deploy

# Copy the application code
COPY . .

CMD ["python", "app.py"]
```

If your project uses a `Pipfile`, copy `Pipfile` and `Pipfile.lock` instead.
See [Docker](docker.md) for more examples.

## Continuous Integration

This GitHub Actions workflow installs the locked dependencies and runs the tests:

```yaml
name: Python CI

on: [push, pull_request]

jobs:
  test:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v7
      - uses: actions/setup-python@v7
        with:
          python-version: "3.14"
      - name: Install Pipenv
        run: python -m pip install pipenv
      - name: Install dependencies
        run: pipenv sync --dev
      - name: Run tests
        run: pipenv run pytest
```

(installation-troubleshooting)=
## Troubleshooting

### Command Not Found

If you used pipx, run `pipx ensurepath` and open a new terminal.

(pipenv-path)=
If you used `pip install --user`, add the directory that holds the `pipenv` command to your `PATH`.

On Linux and macOS, run `python -m site --user-base`. The directory is `bin` inside the path it prints,
usually `~/.local/bin` on Linux. Add it to `~/.bashrc`, `~/.zshrc` or `~/.profile`, then open a new terminal:

```bash
export PATH="$HOME/.local/bin:$PATH"
```

On Windows:

1. Run `python -m site --user-site`, and replace `site-packages` with `Scripts` in the path it prints.
   For example, `C:\Users\Username\AppData\Roaming\Python\Python314\Scripts`.
2. Open **System → Advanced system settings → Environment Variables**.
3. Under "User variables", edit `Path` and add the directory.
4. Open a new terminal.

### Externally Managed Environment

If pip reports `externally-managed-environment`, your system doesn't allow pip to install packages
into its Python. Install Pipenv with [pipx](#recommended-pipx) instead.

### pip Not Found

Follow the [pip installation guide](https://pip.pypa.io/en/stable/installation/).

## Next Steps

- [Quick Start Guide](quick_start.md)
- [Creating libraries and applications](authoring.md) with `pipenv new`, `pipenv init --package` and `pipenv version`
- [Commands Reference](commands.md)
- [Troubleshooting](troubleshooting.md)
