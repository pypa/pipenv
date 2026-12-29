# Virtual Environments

This guide explains how Pipenv manages virtual environments, including customization options, best practices, and troubleshooting tips.

## Understanding Virtual Environments

### What is a Virtual Environment?

A virtual environment is an isolated Python environment that allows you to install packages for a specific project without affecting your system Python installation or other projects. This isolation helps prevent dependency conflicts and ensures reproducible environments.

### How Pipenv Uses Virtual Environments

Pipenv automatically creates and manages virtual environments for your projects. When you run `pipenv install` for the first time in a project, Pipenv:

1. Creates a new virtual environment for your project
2. Installs the specified packages into that environment
3. Creates a `Pipfile` and `Pipfile.lock` to track dependencies

## Virtual Environment Location

### Default Location

By default, Pipenv stores virtual environments in a centralized location:

- **On Linux/macOS**: `~/.local/share/virtualenvs/`
- **On Windows**: `%USERPROFILE%\.virtualenvs\`

The virtual environment name is derived from the project directory name plus a hash of the full path to ensure uniqueness. For example, a project in `/home/user/projects/myproject` might have a virtual environment named `myproject-a1b2c3d4`.

### Finding Your Virtual Environment

To find the path to your project's virtual environment:

```bash
$ pipenv --venv
/home/user/.local/share/virtualenvs/myproject-a1b2c3d4
```

To find the Python interpreter path:

```bash
$ pipenv --py
/home/user/.local/share/virtualenvs/myproject-a1b2c3d4/bin/python
```

## Customizing Virtual Environment Location

### Disposable Linux environments on tmpfs

For a short-lived CI job with spare memory, keep the virtualenv on a
RAM-backed filesystem. Run these commands outside any active virtualenv
in a project with a lockfile.

```bash
export PIPENV_VENV_IN_RAM=1
export PIPENV_COMPILE_BYTECODE=deferred
pipenv sync --dev
pipenv --venv
pipenv run pytest
pipenv remove
unset PIPENV_VENV_IN_RAM PIPENV_COMPILE_BYTECODE
```

Keep the RAM setting for every command, including cleanup. Pipenv selects
a private per-user directory on an existing writable, executable Linux
`tmpfs` mount at `/tmp` or, second choice, `/dev/shm`. It reports an error
if neither mount qualifies. Pipenv never mounts a filesystem or requires
root. At creation Pipenv warns if the mount, host or a visible cgroup v2
limit has less than 256 MiB available. This check is advisory. It reserves
no memory and cannot predict how much space your dependencies will need.
Check the job's limits before installing large packages. Tmpfs can use swap.

RAM mode takes precedence over `WORKON_HOME`, `PIPENV_VENV_IN_PROJECT` and
the project's `.venv`. It leaves any existing directory or redirect alone
and creates no redirect. A RAM setting exported in the shell takes precedence
over the project's `.env` file, including during removal. Set
`PIPENV_VENV_IN_RAM=0` to select normal discovery even when `.env` enables RAM mode.
An active virtualenv still takes precedence unless you set
`PIPENV_IGNORE_VIRTUALENVS=1`. The RAM environment can disappear at reboot
or during temporary directory cleanup. Keep the project, lockfile and
download cache on persistent storage.

### Deferring bytecode compilation

Use `PIPENV_COMPILE_BYTECODE=deferred` independently on any platform,
including with disk-backed environments. To share this choice in a Pipfile,
use the following setting.

```toml
[pipenv]
compile_bytecode = "deferred"
```

Pipenv passes `--no-compile` to pip when installing dependencies. This saves
installation work for packages you never import. Python still compiles
imported modules as needed. Commands launched with `pipenv run` normally
inherit `PYTHONDONTWRITEBYTECODE=1`, so repeated starts can pay that cost
again. For long-lived environments, choose `eager` or leave the setting
unset for pip's usual behavior. Changing this option does not recompile
already installed packages.

Explicit `--compile` or `--no-compile` in `--extra-pip-args` takes precedence
over the environment variable, which takes precedence over the Pipfile.

### Project-Local Virtual Environments

You can tell Pipenv to create the virtual environment in your project directory by setting the `PIPENV_VENV_IN_PROJECT` environment variable:

```bash
$ export PIPENV_VENV_IN_PROJECT=1
$ pipenv install
```

This creates a `.venv` directory in your project, making it easier to find and manage.

```{note}
**Automatic .venv Detection**: If a `.venv` directory already exists in your project directory, Pipenv will automatically use it as the virtual environment location, even if `PIPENV_VENV_IN_PROJECT` is not set. This allows for seamless integration with projects that already have a `.venv` directory created by other tools (like `python -m venv .venv`).
```

Benefits of project-local virtual environments:
- Easier to locate and manage
- Self-contained project directory
- Better for version control (though you should still add `.venv` to your `.gitignore`)
- Useful for containerized environments

### Pointing to an environment with a .venv file

A project can use a [PEP 832](https://peps.python.org/pep-0832/) redirect file
in place of a `.venv` directory. Put one path in the file, encoded as UTF-8
without a byte order mark. A final LF or CRLF is optional. Pipenv reports an
error for an empty file or multiple lines.

For example, `./myenv` points to a directory next to the redirect file. If
`.venv` is a symlink, relative paths start from the directory of the real
file. Pipenv also accepts absolute paths and treats the text literally.

A bare name such as `myenv` selects the adjacent directory if it contains
`pyvenv.cfg`. Otherwise Pipenv looks under `WORKON_HOME` for compatibility
with existing named environments. Use `./myenv` to specify a relative path
even before the environment exists.

So `.venv` has two forms: a directory that is the environment itself, or a
one-line redirect file pointing at an environment elsewhere. When Pipenv
creates a new environment outside the project and no `.venv` exists yet, it
writes a redirect file containing the environment's absolute path, so
editors and type checkers that understand PEP 832 find it without extra
configuration. Reusing an existing environment does not add one, an existing
`.venv` file or directory is never overwritten, and failing to write the
redirect (for example in a read-only checkout) does not fail the command.
`pipenv --rm` removes the redirect only if it matches the file Pipenv recorded
in the environment and still points to that environment. Pipenv preserves
pre-existing redirects, including absolute paths, and leaves the redirect
in place if it cannot verify ownership.

To opt out, set this in the Pipfile:

```toml
[pipenv]
venv_redirect = false
```

Pipenv never edits `.gitignore` or `.git/info/exclude`. If the new redirect
is not ignored by git, Pipenv prints a hint once, at creation. Add `.venv`
with no trailing slash to `.gitignore`: `.venv/` matches only directories,
so it does not ignore a redirect file.

### Custom Virtual Environment Directory

You can specify a custom location for all virtual environments by setting the `WORKON_HOME` environment variable:

```bash
$ export WORKON_HOME=~/my-virtualenvs
$ pipenv install
```

This is useful if you want to store all virtual environments in a specific directory.

### Custom Virtual Environment Name

You can specify a custom name for your virtual environment by setting the `PIPENV_CUSTOM_VENV_NAME` environment variable:

```bash
$ export PIPENV_CUSTOM_VENV_NAME=myproject-env
$ pipenv install
```

This overrides the default naming scheme and uses your specified name instead.

## Managing Virtual Environments

### Activating the Virtual Environment

To activate the virtual environment:

```bash
$ pipenv shell
```

This spawns a new shell with the virtual environment activated. You can exit this shell with `exit` or Ctrl+D.

Alternatively, you can run commands in the virtual environment without activating it:

```bash
$ pipenv run python script.py
```

### Deactivating the Virtual Environment

If you're in a shell created by `pipenv shell`, you can deactivate the virtual environment by exiting the shell:

```bash
$ exit
```

### Removing the Virtual Environment

To remove the virtual environment:

```bash
$ pipenv --rm
```

This deletes the virtual environment but leaves your `Pipfile` and `Pipfile.lock` intact.

## Virtual Environment Naming

### Default Naming Scheme

The default virtual environment name follows this pattern:

```
{project_name}-{hash}
```

Where:
- `{project_name}` is the name of your project directory
- `{hash}` is a hash of the full path to your project

For example, a project in `/home/user/projects/myproject` might have a virtual environment named `myproject-a1b2c3d4`.

### Character Handling

Dangerous characters (i.e., ``$!*@"``, as well as space, line feed, carriage return, and tab) in the project name are converted to underscores in the virtual environment name.

## Moving or Renaming Projects

When you move or rename a project directory, Pipenv can no longer find the associated
virtual environment because the virtual environment name includes a hash of the full
project path. After a move or rename, `pipenv --venv` will report an error and
`pipenv shell` / `pipenv run` will fail.

### Recommended Workflow for Moving/Renaming

Follow these steps **before** moving or renaming your project directory:

1. Remove the virtual environment:
   ```bash
   $ pipenv --rm
   ```

2. Move or rename your project directory.

3. Recreate the virtual environment in the new location:
   ```bash
   $ cd /path/to/new/location
   $ pipenv install
   ```

This ensures that Pipenv creates a new virtual environment with the correct path hash.

### Recovery: Already Moved Without `pipenv --rm`

If you have already moved or renamed your project directory without first removing the
virtual environment, the old virtualenv is now orphaned. Follow these steps to recover:

1. **Navigate to the new project location:**
   ```bash
   $ cd /path/to/new/location
   ```

2. **Recreate the virtual environment** (Pipenv will create a fresh one for the new path):
   ```bash
   $ pipenv install
   ```
   This reads your existing `Pipfile` (and `Pipfile.lock` if present) and creates a
   correctly named virtual environment for the new path.

3. **Clean up the orphaned virtual environment** (optional, to reclaim disk space):
   ```bash
   # List all virtualenvs to find the orphaned one
   $ ls ~/.local/share/virtualenvs/   # Linux/macOS
   $ ls %USERPROFILE%\.virtualenvs\   # Windows

   # Remove it (replace <old-venv-name> with the orphaned environment's name)
   $ rm -rf ~/.local/share/virtualenvs/<old-venv-name>
   ```

```{tip}
To avoid this issue entirely, set `PIPENV_VENV_IN_PROJECT=1` in your shell
configuration. This places the virtual environment in a `.venv` directory **inside**
your project, so it always moves with the project directory and the path hash
problem does not arise.
```

## Using Different Python Versions

### Specifying Python Version

You can specify which Python version to use when creating a virtual environment:

```bash
$ pipenv --python 3.10
```

This creates a virtual environment using Python 3.10.

### Using pyenv with Pipenv

If you have [pyenv](https://github.com/pyenv/pyenv) installed, Pipenv can automatically use it to find and install the required Python version:

```bash
$ pipenv --python 3.10
```

If Python 3.10 isn't installed, Pipenv will prompt you to install it with pyenv.

### Using asdf with Pipenv

Similarly, if you have [asdf](https://asdf-vm.com/) installed with the Python plugin, Pipenv can use it to find and install the required Python version.

## Advanced Configuration

### Environment Variables

Several environment variables affect how Pipenv manages virtual environments:

| Variable | Description | Default |
|----------|-------------|---------|
| `PIPENV_VENV_IN_PROJECT` | Create virtualenv in project directory | `0` (disabled) |
| `WORKON_HOME` | Custom directory for virtual environments | Platform-specific |
| `PIPENV_CUSTOM_VENV_NAME` | Custom name for the virtual environment | None |
| `PIPENV_PYTHON` | Python for new virtual environments (version or path) | System default |
| `PIPENV_IGNORE_VIRTUALENVS` | Ignore active virtual environments | `0` (disabled) |

### Shell Configuration

For the best experience with `pipenv shell`, ensure your shell configuration only sets environment variables like `PATH` during login sessions, not during every subshell spawn.

For example, in fish:

```fish
if status --is-login
    set -gx PATH /usr/local/bin $PATH
end
```

In bash or zsh, you might use:

```bash
if [[ -z $PIPENV_ACTIVE ]]; then
    export PATH=/usr/local/bin:$PATH
fi
```

## Troubleshooting

### Virtual Environment Not Found

If Pipenv can't find your virtual environment:

1. Check if the virtual environment exists:
   ```bash
   $ pipenv --venv
   ```

2. If it doesn't exist, create it:
   ```bash
   $ pipenv install
   ```

3. If you've moved or renamed your project, follow the steps in the "Moving or Renaming Projects" section.

### Shell Activation Issues

If `pipenv shell` doesn't work correctly:

1. Try compatibility mode (the default):
   ```bash
   $ pipenv shell
   ```

2. If that doesn't work, try fancy mode:
   ```bash
   $ pipenv shell --fancy
   ```

3. If neither works, use `pipenv run` instead:
   ```bash
   $ pipenv run python
   ```

### Python Version Issues

If Pipenv uses the wrong Python version:

1. Specify the Python version explicitly:
   ```bash
   $ pipenv --python 3.10
   ```

2. Check your `Pipfile` for the required Python version:
   ```toml
   [requires]
   python_version = "3.10"
   ```

3. If using pyenv, ensure the required Python version is installed:
   ```bash
   $ pyenv versions
   $ pyenv install 3.10.4
   ```

## Best Practices

### Version Control

- Add `.venv/` to your `.gitignore` if using project-local virtual environments
- Commit both `Pipfile` and `Pipfile.lock` to version control
- Don't commit the virtual environment itself

### Project Organization

- Consider using project-local virtual environments (`PIPENV_VENV_IN_PROJECT=1`) for better organization
- Use a consistent approach across all your projects
- Document your virtual environment setup in your project's README

### CI/CD Integration

In CI/CD pipelines:

```yaml
# Example GitHub Actions workflow
steps:
  - uses: actions/checkout@v3
  - uses: actions/setup-python@v4
    with:
      python-version: '3.11'
  - name: Install pipenv
    run: pip install pipenv
  - name: Install dependencies
    run: pipenv install --deploy
  - name: Run tests
    run: pipenv run pytest
```

### Docker Integration

When using Pipenv with Docker, consider using project-local virtual environments:

```dockerfile
FROM python:3.11-slim

WORKDIR /app

COPY Pipfile Pipfile.lock ./

RUN pip install pipenv && \
    PIPENV_VENV_IN_PROJECT=1 pipenv install --deploy

COPY . .

CMD ["pipenv", "run", "python", "app.py"]
```

## Conclusion

Pipenv's virtual environment management simplifies Python project setup and dependency isolation. By understanding how Pipenv creates and manages virtual environments, you can ensure consistent, reproducible environments for your Python projects.
