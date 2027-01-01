# Pipenv Quick Start Guide

This guide will help you get started with Pipenv quickly. It covers installation, basic usage, and common workflows to help you become productive with Pipenv in minutes.

## Installation

### Install Pipenv

Pipenv requires Python 3.11 or newer. We recommend installing it with [pipx](https://pipx.pypa.io/):

```bash
$ pipx install pipenv
```

Verify the installation:

```bash
$ pipenv --version
pipenv, version 2027.0.3
```

If the command isn't found, run `pipx ensurepath` and open a new terminal. See the [Installation](installation.md) page for other ways to install Pipenv.

## Creating a New Project

### Initialize a New Project

```bash
# Create a project directory
$ mkdir my_project
$ cd my_project

# Initialize a Pipenv environment
$ pipenv install
```

In a new directory, this creates:

- `pyproject.toml`, which lists the packages you ask for
- `pylock.toml`, which records the exact version and hashes of everything installed
- a virtual environment for the project

```{note}
If the project already has a `Pipfile`, Pipenv keeps using it, along with `Pipfile.lock`.
The commands in this guide work the same way. See [how Pipenv chooses files](pylock.md).
```

### Specify Python Version

To create the project with a specific Python version:

```bash
$ pipenv --python 3.14
```

Pipenv records the exact version it finds, such as `requires-python = "==3.14.4"`, in `pyproject.toml`.
To accept other versions too, change that line, for example to `requires-python = ">=3.14"`.

## Managing Dependencies

### Installing Packages

```bash
# Install a package
$ pipenv install requests

# Install a package with version constraint
$ pipenv install "django>=5.0"

# Install a development dependency
$ pipenv install pytest --dev
```

### Viewing Installed Packages

```bash
# Show dependency graph
$ pipenv graph

# List installed packages
$ pipenv run pip list
```

### Uninstalling Packages

```bash
# Uninstall a package
$ pipenv uninstall requests
```

## Using Your Environment

### Activating the Environment

```bash
# Activate the virtual environment
$ pipenv shell

# Now you're in the virtual environment
(my_project) $ python --version
Python 3.14.4

# Exit the environment
(my_project) $ exit
```

### Running Commands

Without activating the environment:

```bash
# Run a Python script
$ pipenv run python app.py

# Run a command
$ pipenv run pytest
```

## Working with Project Files

### Understanding pyproject.toml

After installing packages, your `pyproject.toml` will look something like this:

```toml
[project]
name = "my-project"
version = "0.1.0"
requires-python = ">=3.14"
dependencies = ["requests", "django>=5.0"]

[dependency-groups]
dev = ["pytest"]

[[tool.pipenv.source]]
url = "https://pypi.org/simple"
verify_ssl = true
name = "pypi"

[tool.pipenv.requires]
python_version = "3.14"
```

For projects that use a `Pipfile`, see [Pipfile Format](pipfile.md).

### Locking Dependencies

`pipenv install` updates the lock file for you. If you edit `pyproject.toml` by hand, update the lock file with:

```bash
$ pipenv lock
```

### Installing from the Lock File

Install the exact versions recorded in the lock file:

```bash
$ pipenv sync
```

Add `--dev` to include development packages. Commit both `pyproject.toml` and `pylock.toml` to version control, so that everyone installs the same versions.

## Common Workflows

### Development Workflow

```bash
# Clone a repository
$ git clone https://github.com/example/project.git
$ cd project

# Install the locked dependencies, including development packages
$ pipenv sync --dev

# Activate environment
$ pipenv shell

# Run tests
$ pytest

# Add a new dependency
$ pipenv install new-package
```

### Deployment Workflow

```bash
# Install only production dependencies, and stop if the lock file is out of date
$ pipenv install --deploy
```

### Checking for Security Vulnerabilities

```bash
# Scan for security vulnerabilities
$ pipenv audit
```

This uses `pip-audit`. Pipenv offers to install it if it is missing.

## Environment Variables

### Using .env Files

Create a `.env` file in your project directory:

```
# .env
DEBUG=True
API_KEY=your_secret_key
```

Pipenv automatically loads these variables when you use `pipenv shell` or `pipenv run`.

Access them in your Python code:

```python
import os

debug = os.environ.get("DEBUG")
api_key = os.environ.get("API_KEY")
```

## Project Examples

### Web Application with Django

```bash
# Create project
$ mkdir django_project
$ cd django_project

# Install Django
$ pipenv install django

# Create Django project
$ pipenv run django-admin startproject mysite .

# Run development server
$ pipenv run python manage.py runserver
```

### Data Science Project

```bash
# Create project
$ mkdir data_analysis
$ cd data_analysis

# Install data science packages
$ pipenv install numpy pandas matplotlib jupyter

# Start Jupyter notebook
$ pipenv run jupyter notebook
```

### CLI Tool

```bash
# Create project
$ mkdir cli_tool
$ cd cli_tool

# Install dependencies
$ pipenv install click

# Create main.py
$ cat > main.py <<'EOF'
import click

@click.command()
@click.option("--name", default="World", help="Who to greet")
def hello(name):
    """Simple CLI tool that greets you."""
    click.echo(f"Hello, {name}!")

if __name__ == "__main__":
    hello()
EOF

# Run the tool
$ pipenv run python main.py --name Friend
Hello, Friend!
```

## Tips and Tricks

### Locate the Virtual Environment

```bash
# Show virtualenv location
$ pipenv --venv
/home/user/.local/share/virtualenvs/my_project-a1b2c3d4
```

### Locate the Python Interpreter

```bash
# Show Python interpreter path
$ pipenv --py
/home/user/.local/share/virtualenvs/my_project-a1b2c3d4/bin/python
```

### Generate requirements.txt

```bash
# Generate requirements.txt from the lock file
$ pipenv requirements > requirements.txt
```

### Store Virtualenv in Project Directory

```bash
# Set environment variable
$ export PIPENV_VENV_IN_PROJECT=1

# Install dependencies
$ pipenv install

# The virtualenv is now in .venv in your project directory
```

### Custom Script Shortcuts

Add custom scripts to your `pyproject.toml`:

```toml
[tool.pipenv.scripts]
start = "python app.py"
test = "pytest"
lint = "flake8"
```

In a `Pipfile`, the table is named `[scripts]`.

Run them with:

```bash
$ pipenv run start
$ pipenv run test
```

## Next Steps

Now that you're familiar with the basics of Pipenv, you can explore more advanced topics:

- [Detailed Commands Reference](commands.md)
- [Project and Lock File Formats](pylock.md)
- [Creating Libraries and Applications](authoring.md)
- [Pipfile Format](pipfile.md)
- [Best Practices](best_practices.md)
- [Workflows](workflows.md)
- [Configuration](configuration.md)
- [Troubleshooting](troubleshooting.md)

For a complete reference of all Pipenv features, check out the [full documentation](index.md).
