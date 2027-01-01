import contextlib
import os
import re
import shutil
import stat
import sys
import sysconfig
from pathlib import Path

from pipenv import environments, exceptions
from pipenv.patched.pip._vendor.rich.markup import escape as rich_escape
from pipenv.utils import Confirm, console, err
from pipenv.utils.benchmark_events import annotate, traced
from pipenv.utils.dependencies import python_version
from pipenv.utils.environment import ensure_environment
from pipenv.utils.fileutils import create_tracked_tempdir
from pipenv.utils.processes import subprocess_run
from pipenv.utils.shell import find_python, shorten_path


def virtualenv_scripts_dir(b):
    """returns a system-dependent scripts path

    POSIX environments (including Cygwin/MinGW64) will result in
    `{base}/bin/`, native Windows environments will result in
    `{base}/Scripts/`.

    :param b: base path
    :type b: str
    :returns: pathlib.Path
    """
    return Path(f"{b}/{Path(sysconfig.get_path('scripts')).name}")


def warn_in_virtualenv(project):
    # Only warn if pipenv isn't already active.
    if environments.is_in_virtualenv() and not project.s.is_quiet():
        err.print("[green]Courtesy Notice[/green]:")
        err.print(
            "Pipenv found itself running within a virtual environment, ",
            "so it will automatically use that environment, instead of ",
            "creating its own for any project. You can set",
        )
        err.print(
            "[bold]PIPENV_IGNORE_VIRTUALENVS=1[/bold]",
            "to force pipenv to ignore that environment and create ",
            "its own instead.",
        )
        err.print(
            "You can set [bold]PIPENV_VERBOSITY=-1[/bold] to suppress this warning."
        )


def _venv_redirect_enabled(project):
    # A persistent redirect would keep selecting the disposable environment
    # after the user unsets PIPENV_VENV_IN_RAM or the mount is cleared.
    if getattr(getattr(project, "s", None), "PIPENV_VENV_IN_RAM", False) is True:
        return False
    settings = getattr(project, "settings", None)
    if settings is not None:
        try:
            return settings.get("venv_redirect", True) is not False
        except Exception:
            pass
    parsed = getattr(project.pipfile, "parsed", {}) or {}
    return parsed.get("pipenv", {}).get("venv_redirect", True) is not False


_REDIRECT_RECORD = ".pipenv-redirect"


def _redirect_identity(redirect, created=None):
    """Identify the original redirect across CLI invocations without following links."""
    info = redirect.lstat()
    if created is not None and not os.path.samestat(created, info):
        return None
    if not stat.S_ISREG(info.st_mode) or not info.st_ino:
        return None
    return f"{info.st_dev}:{info.st_ino}:{info.st_mtime_ns}"


def write_venv_redirect(project, venv_path=None):
    """Write a PEP 832 ``.venv`` redirect for a newly created environment.

    Only for environments outside the project, only when no ``.venv``
    exists yet, and never at the cost of failing the command: a read-only
    project directory simply gets no redirect. Returns whether one was
    written.
    """
    project_directory = getattr(project.pipfile, "project_directory", None)
    if not project_directory or not _venv_redirect_enabled(project):
        return False
    project_dir = Path(project_directory)
    venv = Path(venv_path or project.venv_locator.location)
    try:
        venv_resolved = venv.resolve()
        if venv_resolved.is_relative_to(project_dir.resolve()):
            return False
    except (OSError, RuntimeError):
        return False
    redirect = project_dir / ".venv"
    try:
        # Exclusive creation: never overwrite a file or directory that
        # Pipenv did not create, even if one appears concurrently.
        with redirect.open("x", encoding="utf-8") as f:
            f.write(f"{venv_resolved}\n")
            created = os.fstat(f.fileno())
    except OSError:
        return False
    # Keep ownership evidence inside the environment so the redirect stays
    # a single path. Without a record, cleanup leaves the redirect alone.
    with contextlib.suppress(OSError):
        identity = _redirect_identity(redirect, created)
        if identity:
            with (venv_resolved / _REDIRECT_RECORD).open("x", encoding="ascii") as record:
                record.write(identity)
    _print_git_ignore_hint(project_dir)
    return True


def _print_git_ignore_hint(project_dir):
    """Hint once, at creation, when git is not ignoring the redirect.

    Never edits ``.gitignore`` or ``.git/info/exclude``; stays silent
    without git or outside a repository.
    """
    git = shutil.which("git")
    if not git:
        return
    try:
        inside = subprocess_run(
            [git, "-C", str(project_dir), "rev-parse", "--is-inside-work-tree"]
        )
        if inside.returncode != 0 or inside.stdout.strip() != "true":
            return
        ignored = subprocess_run(
            [git, "-C", str(project_dir), "check-ignore", "-q", "--", ".venv"]
        )
    except OSError:
        return
    if ignored.returncode == 0:
        return
    err.print("Created .venv pointing to this project's environment.")
    err.print('Git isn\'t ignoring it. Add ".venv" (no trailing slash) to .gitignore.')
    err.print('".venv/" would match only directories, not this redirect file.')


def _read_redirect_record(location):
    """Read the ownership record before the environment is removed."""
    record = Path(location) / _REDIRECT_RECORD
    try:
        if stat.S_ISREG(record.lstat().st_mode):
            return record.read_text(encoding="ascii")
    except (OSError, UnicodeError):
        pass
    return None


def remove_venv_redirect(project, venv_path, identity):
    """Only remove the original file if it still points at this environment."""
    project_directory = getattr(project.pipfile, "project_directory", None)
    if not identity or not project_directory:
        return False
    redirect = Path(project_directory) / ".venv"
    try:
        if _redirect_identity(redirect) != identity:
            return False
        if redirect.read_text(encoding="utf-8") != f"{Path(venv_path).resolve()}\n":
            return False
        redirect.unlink()
    except (OSError, UnicodeDecodeError, RuntimeError):
        return False
    return True


@traced("environment")
def do_create_virtualenv(project, python=None, site_packages=None, pypi_mirror=None):
    """Creates a virtualenv."""
    err.print("[bold]Creating a virtualenv for this project[/bold]")
    err.print(
        f"Pipfile: [bold][yellow]{rich_escape(str(project.pipfile.location))}[/yellow][/bold]"
    )

    # Default to using sys.executable, if Python wasn't provided.
    using_string = "Using"
    if not python:
        python = sys.executable
        using_string = "Using default python from"

    err.print(
        f"[bold]{using_string}[/bold] [bold][yellow]{rich_escape(str(python))}[/yellow][/bold] "
        f"[green]{python_version(python)}[/green] "
        "[bold]to create virtualenv...[/bold]"
    )

    if site_packages:
        err.print("[bold]Making site-packages available...[/bold]")

    if pypi_mirror:
        pip_config = {"PIP_INDEX_URL": pypi_mirror}
    else:
        pip_config = {}

    error = None
    with console.status(
        "Creating virtual environment...", spinner=project.s.PIPENV_SPINNER
    ):
        # A failed creator can leave files behind, changing the emptiness check.
        dest = _virtualenv_dest(project)
        if getattr(project.s, "PIPENV_VENV_IN_RAM", False) is True:
            from pipenv.utils.ram_venv import warn_if_low_memory

            warn_if_low_memory(dest.parent)
        cmd = _create_virtualenv_cmd(project, python, dest, site_packages=site_packages)

        # Issue: https://github.com/pypa/pipenv/issues/6568
        # Run virtualenv from an empty temporary directory so modules in the
        # project directory can't shadow its imports.  ``python -P`` is not a
        # substitute: it doesn't help when PYTHONPATH has an empty entry
        # (which also means the current directory).
        temp_dir = create_tracked_tempdir()
        c = subprocess_run(cmd, env=pip_config, cwd=temp_dir)

        err.print(f"[cyan]{rich_escape(c.stdout)}[/cyan]")
        if c.returncode != 0:
            virtualenv_error = (
                c.stderr if project.s.is_verbose() else exceptions.prettify_exc(c.stderr)
            )
            # Issue: https://github.com/pypa/pipenv/issues/5601
            # virtualenv may not support alternative Python implementations (e.g.
            # RustPython, GraalPy). Fall back to the target interpreter's own
            # built-in `venv` module, which those implementations are more likely
            # to ship. Only attempt the fallback when the user has not explicitly
            # chosen a virtualenv creator via PIPENV_VIRTUALENV_CREATOR.
            if not project.s.PIPENV_VIRTUALENV_CREATOR:
                err.print(
                    "[yellow]virtualenv failed; retrying with the interpreter's "
                    "built-in venv module...[/yellow]"
                )
                fallback_cmd = _create_builtin_venv_cmd(
                    project, python, dest, site_packages=site_packages
                )
                c2 = subprocess_run(fallback_cmd, env=pip_config, cwd=temp_dir)
                err.print(f"[cyan]{rich_escape(c2.stdout)}[/cyan]")
                if c2.returncode == 0:
                    err.print(
                        environments.PIPENV_SPINNER_OK_TEXT.format(
                            "Successfully created virtual environment!"
                        )
                    )
                    err.print(
                        "[bold yellow]Note:[/bold yellow] Created using the interpreter's "
                        "built-in [bold]venv[/bold] module because [bold]virtualenv[/bold] "
                        "was not able to use this interpreter directly. "
                        "Some virtualenv features (e.g. [bold]--copies[/bold]) may not be available."
                    )
                else:
                    # Both strategies failed — surface the original virtualenv error
                    # plus the venv error so the user has full context.
                    venv_error = (
                        c2.stderr
                        if project.s.is_verbose()
                        else exceptions.prettify_exc(c2.stderr)
                    )
                    error = f"{virtualenv_error}\n\nvenv fallback error:\n{venv_error}"
                    err.print(
                        environments.PIPENV_SPINNER_FAIL_TEXT.format(
                            "Failed creating virtual environment"
                        )
                    )
            else:
                error = virtualenv_error
                err.print(
                    environments.PIPENV_SPINNER_FAIL_TEXT.format(
                        "Failed creating virtual environment"
                    )
                )
        else:
            err.print(
                environments.PIPENV_SPINNER_OK_TEXT.format(
                    "Successfully created virtual environment!"
                )
            )
    if error is not None:
        raise exceptions.VirtualenvCreationException(extra=error)

    # Associate project directory with the environment.
    virtualenv_path = Path(project.venv_locator.location)
    project_file_path = virtualenv_path / ".project"
    project_file_path.write_text(project.pipfile.project_directory, encoding="utf-8")

    # PEP 832 stage 2: point editors at the new environment. Reusing an
    # existing environment never reaches here, so it gains no redirect.
    write_venv_redirect(project, virtualenv_path)

    from pipenv.environment import Environment

    sources = project.sources.pipfile_sources()
    # project.venv_locator.get_location is only for if we are creating a new
    # virtualenv whereas venv_locator.location is for the current path to the
    # runtime.
    project._environment = Environment(
        prefix=str(virtualenv_path),
        is_venv=True,
        sources=sources,
        pipfile=project.pipfile.parsed,
        project=project,
    )
    # Say where the virtualenv is.
    do_where(project, virtualenv=True, bare=False)


def _virtualenv_dest(project):
    """Return the path where the virtualenv has to be created.

    That's ``venv_locator.location``, the path that is used afterwards, too.
    ``get_location()`` can be a different one: it no longer knows about a
    ``.venv`` that was just removed. It's only right if ``VIRTUAL_ENV`` points
    to something that isn't a virtualenv, e.g. to /usr/local in a container.
    """
    # Resolve symlinks before ".." so the creator uses the directory we checked,
    # even when started from a temporary working directory.
    location = Path(project.venv_locator.location).resolve()
    if location.exists() and not _is_empty_dir(location):
        return project.venv_locator.get_location()
    return location


def _create_virtualenv_cmd(project, python, dest, site_packages=False):
    cmd = [
        Path(sys.executable).absolute().as_posix(),
        "-m",
        "virtualenv",
    ]
    if project.s.PIPENV_VIRTUALENV_CREATOR:
        cmd.append(f"--creator={project.s.PIPENV_VIRTUALENV_CREATOR}")
    cmd.append(f"--prompt={project.pipfile.name}")
    cmd.append(f"--python={python}")
    cmd.append(dest)
    if project.s.PIPENV_VIRTUALENV_COPIES:
        cmd.append("--copies")

    # Pass site-packages flag to virtualenv, if desired...
    if site_packages:
        cmd.append("--system-site-packages")

    return cmd


def _create_builtin_venv_cmd(project, python, dest, site_packages=False):
    """Build a command that uses the *target* interpreter's own built-in venv
    module (``python -m venv``).

    This is the fallback used when ``virtualenv`` fails for a given interpreter
    (e.g. RustPython, GraalPy) because those implementations may ship their own
    ``venv`` module even if they don't support all the C-extension hooks that
    virtualenv probes for.  See: https://github.com/pypa/pipenv/issues/5601
    """
    cmd = [
        python,
        "-m",
        "venv",
        f"--prompt={project.pipfile.name}",
    ]
    if site_packages:
        cmd.append("--system-site-packages")
    cmd.append(dest)
    return cmd


def _is_same_python(path, other):
    """Whether two paths lead to the same Python, for example a virtualenv's.

    ``sys.version`` also names the implementation and the build, so a PyPy or a
    free-threaded Python isn't mistaken for a CPython of the same version.
    """
    try:
        # Ignore Python environment settings and site startup hooks. Their
        # output could make identical interpreters look different.
        first, second = (
            subprocess_run([python, "-I", "-S", "-c", "import sys; print(sys.version)"])
            for python in (path, other)
        )
    except OSError:
        return False
    return (
        first.returncode == second.returncode == 0
        and bool(first.stdout)
        and first.stdout == second.stdout
    )


def ensure_virtualenv(project, python=None, site_packages=None, pypi_mirror=None):
    """Creates a virtualenv, if one doesn't exist."""

    # When --system is used, skip virtualenv creation entirely.
    # The user explicitly wants to install to the system Python.
    if project.s.PIPENV_USE_SYSTEM:
        return

    if not project.venv_locator.exists:
        try:
            # Ensure environment variables are set properly.
            ensure_environment()
            # Ensure Python is available.
            python = ensure_python(project, python=python)
            if python is not None and not isinstance(python, str):
                if hasattr(python, "path"):  # It's a PythonInfo object
                    python = python.path.as_posix()
                else:  # It's a Path object
                    python = python.as_posix()
            annotate("project", reason="created")
            do_create_virtualenv(
                project,
                python=python,
                site_packages=site_packages,
                pypi_mirror=pypi_mirror,
            )
        except KeyboardInterrupt:
            # If interrupted, cleanup the virtualenv.
            cleanup_virtualenv(project, bare=False)
            sys.exit(1)
    # If --python or was passed...
    elif (python) or (site_packages is not None):
        project.s.USING_DEFAULT_PYTHON = False
        # Ensure python is installed before deleting existing virtual env
        python = ensure_python(project, python=python)
        if python is not None and not isinstance(python, str):
            if hasattr(python, "path"):  # It's a PythonInfo object
                python = python.path.as_posix()
            else:  # It's a Path object
                python = python.as_posix()

        # A name like "python3" or "pypy3.11" never equals the version of the
        # virtualenv, although it can stand for the Python that is already used.
        # venv_locator.python() would be pipenv's own Python if the virtualenv's
        # is missing, and a broken virtualenv has to be replaced.
        venv_python = str(project.venv_locator.scripts_location / "python")
        if python and site_packages is None and _is_same_python(python, venv_python):
            return

        err.print(
            "[bold yellow]Virtualenv already exists but Python version differs. "
            "Recreating virtualenv...[/bold yellow]"
        )
        # If VIRTUAL_ENV is set, there is a possibility that we are
        # going to remove the active virtualenv that the user cares
        # about, so confirm first.
        if "VIRTUAL_ENV" in os.environ and not (
            project.s.PIPENV_YES
            or Confirm.ask("Recreate existing virtualenv?", default=True)
        ):
            sys.exit(1)
        # Partial removal can delete the activation script, making exists
        # false even though files from the old environment remain.
        if not cleanup_virtualenv(project, bare=True):
            sys.exit(1)
        # Call this function again.
        ensure_virtualenv(
            project,
            python=python,
            site_packages=site_packages,
            pypi_mirror=pypi_mirror,
        )


def cleanup_virtualenv(project, bare=True) -> bool:
    """Remove the virtualenv directory and report whether removal succeeded."""
    if not bare:
        console.print("[red]Environment creation aborted.[/red]")
    location = project.venv_locator.location
    identity = _read_redirect_record(location)
    try:
        # Delete the virtualenv.
        # Use onexc for Python 3.12+ and onerror for earlier versions
        if sys.version_info >= (3, 12):
            shutil.rmtree(location, onexc=_remove_read_only)
        else:
            shutil.rmtree(location, onerror=_remove_read_only)
    except OSError as e:
        err.print(
            "[bold][red]Error:[/red][/bold] An error occurred while removing "
            f"[green]{rich_escape(str(location))}[/green]!"
        )
        err.print(f"[cyan]{rich_escape(str(e))}[/cyan]")
        # A mounted volume stays, but a new virtualenv can be created in it once
        # everything in it is removed.
        removed = _is_empty_dir(location)
    else:
        removed = True
    if removed and identity:
        remove_venv_redirect(project, location, identity)
    return removed


def _remove_read_only(func, path, exc):
    """Error handler for shutil.rmtree that raises if *path* can't be removed.

    Windows doesn't delete read-only files, such as the objects of a git
    checkout in ``src``. ``funktools.handle_remove_readonly`` only warns about
    a file that stays, which hides the cause and can hide the failure.
    """
    if isinstance(exc, tuple):  # onerror, before Python 3.12
        exc = exc[1]
    # Only retry a deletion. Anything else, such as the check whether the
    # virtualenv is a link, can succeed without removing anything.
    if func not in (os.unlink, os.rmdir):
        raise exc
    # Only Windows has st_file_attributes. Elsewhere the permissions of the file
    # itself don't matter.
    attributes = getattr(os.lstat(path), "st_file_attributes", 0)
    if not attributes & stat.FILE_ATTRIBUTE_READONLY:
        raise exc
    # On Windows, os.chmod() doesn't follow links by default. Path.chmod() does
    # from Python 3.13, and would change files outside the virtualenv.
    os.chmod(path, stat.S_IWRITE)
    func(path)


def _is_empty_dir(path):
    try:
        return not os.listdir(path)
    except OSError:
        return False


def ensure_python(project, python=None):
    # Runtime import is necessary due to the possibility that the environments module may have been reloaded.
    if project.s.PIPENV_PYTHON and not python:
        python = project.s.PIPENV_PYTHON

    def abort(msg=""):
        err.print(msg, style="red", markup=False, emoji=False)
        err.print("You can specify specific versions of Python with:")
        err.print(
            f"[yellow]$ pipenv --python {os.sep.join(['path', 'to', 'python'])}[/yellow]"
        )
        sys.exit(1)

    project.s.USING_DEFAULT_PYTHON = not python
    # Find out which python is desired.
    if not python:
        python = project.pipfile.required_python_version
        if python:
            range_pattern = r"^\s*(?:===|==|!=|<=|>=|~=|<|>)"
            if re.search(range_pattern, python):
                # PEP 440 specifier like ">=3.8" — find the best installed match.
                path_to_python = _find_python_for_specifier(
                    python, pyenv_only=project.s.PIPENV_PYENV_ONLY
                )
                if path_to_python:
                    err.print(
                        f"Found Python satisfying [cyan]{rich_escape(python)}[/cyan]: "
                        f"[green]{rich_escape(str(path_to_python))}[/green]"
                    )
                    return path_to_python
                else:
                    err.print(
                        f"[bold red]Error[/bold red]: No installed Python satisfies "
                        f"[cyan]{rich_escape(python)}[/cyan]. "
                        "[yellow]Install a compatible Python via pyenv or asdf first.[/yellow]"
                    )
                    sys.exit(1)

    if not python:
        python = project.s.PIPENV_DEFAULT_PYTHON_VERSION
    # When no Python was explicitly requested and no default is configured,
    # return None so that do_create_virtualenv falls back to sys.executable
    # (the Python that is running pipenv).  Calling find_a_system_python(None)
    # would pick the *newest* Python on the system, which may differ from the
    # pipenv runner and produces non-deterministic behaviour across machines.
    if not python:
        return None
    # Try to find Python using system registry and default paths first
    path_to_python = find_a_system_python(python, pyenv_only=project.s.PIPENV_PYENV_ONLY)

    if project.s.is_verbose():
        err.print(f"Using python: {python}", markup=False, emoji=False)
        err.print(f"Path to python: {path_to_python}", markup=False, emoji=False)

    # If not found and we're on Windows, try using the py launcher
    if (
        not path_to_python
        and os.name == "nt"
        and python is not None
        and (python[0].isdigit() or python.startswith("python"))
    ):
        # Extract version number if it's in format like "python3.11" or "python_version = 3.11"
        if python.startswith("python"):
            version_match = re.search(r"(\d+\.\d+)", python)
            if version_match:
                python_version_str = version_match.group(1)
            else:
                python_version_str = python
        else:
            python_version_str = python

        python_path = find_python_from_py_launcher(python_version_str)
        if python_path:
            if project.s.is_verbose():
                err.print(
                    f"Found Python using py launcher: {python_path}",
                    markup=False,
                    emoji=False,
                )
            return python_path

    if not path_to_python and python is not None:
        # We need to install Python.
        err.print(
            "[bold][red]Warning:[/red][/bold] "
            f"Python [cyan]{rich_escape(str(python))}[/cyan] "
            "was not found on your system..."
        )
        # check for python installers
        from pipenv.installers import (
            Asdf,
            InstallerError,
            InstallerNotFound,
            Pyenv,
            PyManager,
        )

        # prefer pyenv if both pyenv and asdf are installed as it's
        # dedicated to python installs so probably the preferred
        # method of the user for new python installs.
        installer = None
        if not project.s.PIPENV_DONT_USE_PYENV:
            with contextlib.suppress(InstallerNotFound):
                installer = Pyenv(project)

        if installer is None and not project.s.PIPENV_DONT_USE_ASDF:
            with contextlib.suppress(InstallerNotFound):
                installer = Asdf(project)

        # On Windows, fall back to the Python Install Manager (pymanager) if
        # neither pyenv nor asdf are available. pymanager is the tool recommended
        # by the Python documentation for installing Python on Windows.
        # See: https://docs.python.org/3/using/windows.html#python-install-manager
        if (
            installer is None
            and os.name == "nt"
            and not project.s.PIPENV_DONT_USE_PYMANAGER
        ):
            with contextlib.suppress(InstallerNotFound):
                installer = PyManager(project)

        if not installer:
            if os.name == "nt":
                abort(
                    "Python was not found on your system and none of 'pyenv', 'asdf', "
                    "or 'pymanager' (Python Install Manager) could be found to install Python. "
                    "Install pymanager from https://www.python.org/downloads/ or via the Microsoft Store."
                )
            else:
                abort("Neither 'pyenv' nor 'asdf' could be found to install Python.")
        else:
            try:
                version = installer.find_version_to_install(python)
            except ValueError:
                abort()
            except InstallerError as e:
                abort(f"Something went wrong while installing Python:\n{e.err}")

            s = (
                "Would you like us to install ",
                f"[green]CPython {version}[/green] ",
                f"with {installer}?",
            )

            # Prompt the user to continue...
            # PIPENV_PYENV_AUTO_INSTALL allows automatic installation without prompting
            auto_install = project.s.PIPENV_YES or project.s.PIPENV_PYENV_AUTO_INSTALL
            if environments.SESSION_IS_INTERACTIVE:
                if not (auto_install or Confirm.ask("".join(s), default=True)):
                    abort()
            elif not auto_install:
                # Non-interactive session without auto-install enabled, aborting
                abort()

            # Tell the user we're installing Python.
            console.print(
                f"[bold]Installing [green]CPython[/green] {version} "
                f"with {rich_escape(str(installer.cmd))}[/bold]"
            )
            console.print("(this may take a few minutes)[bold]...[/bold]")
            with console.status("Installing python...", spinner=project.s.PIPENV_SPINNER):
                try:
                    c = installer.install(version)
                except InstallerError as e:
                    err.print(environments.PIPENV_SPINNER_FAIL_TEXT.format("Failed..."))
                    err.print("Something went wrong...")
                    err.print(e.err, style="cyan", markup=False, emoji=False)
                else:
                    console.print(environments.PIPENV_SPINNER_OK_TEXT.format("Success!"))
                    # Print the results, in a beautiful blue...
                    err.print(c.stdout, style="cyan", markup=False, emoji=False)
            # Find the newly installed Python, hopefully.
            version = str(version)
            path_to_python = find_a_system_python(
                version, pyenv_only=project.s.PIPENV_PYENV_ONLY
            )
            try:
                assert python_version(path_to_python) == version
            except AssertionError:
                err.print(
                    "[bold][red]Warning:[/red][/bold]"
                    " The Python you just installed is not available "
                    "on your [bold]PATH[/bold], apparently."
                )
                sys.exit(1)
    return path_to_python


def _is_pypy(python_info) -> bool:
    """Whether this interpreter is a PyPy (its executable path carries the name)."""
    return "pypy" in f"{python_info.path} {python_info.executable or ''}".lower()


def _find_python_for_specifier(specifier_str, pyenv_only=False):
    """Return the path to the highest installed Python satisfying *specifier_str*.

    *specifier_str* is a PEP 440 version-specifier string such as ``">=3.8"``
    or ``">=3.9,<4"``.  Returns ``None`` when no installed Python satisfies the
    constraint.
    """
    from pipenv.patched.pip._vendor.packaging.specifiers import (
        InvalidSpecifier,
        SpecifierSet,
    )
    from pipenv.vendor.pythonfinder import Finder

    try:
        spec = SpecifierSet(specifier_str)
    except InvalidSpecifier:
        return None

    finder = Finder(system=True, global_search=True, pyenv_only=pyenv_only)
    all_versions = finder.find_all_python_versions()

    candidates = []
    for python_info in all_versions:
        ver_str = python_info.version_str
        if ver_str:
            try:
                if ver_str in spec:
                    candidates.append(python_info)
            except Exception:
                pass  # Skip candidates whose version cannot satisfy this specifier.

    if not candidates:
        return None

    # version_sort ranks PythonCore first via company_sort, but company is only
    # populated for registry/py-launcher discoveries; PATH-found interpreters
    # (path_finder) have company=None, so version ties between CPython and
    # PyPy fall through to listing order and PyPy can win. Break ties explicitly.
    best = sorted(
        candidates,
        key=lambda x: (x.version_sort, 0 if _is_pypy(x) else 1),
        reverse=True,
    )[0]
    path = (
        best.path if best.path else (Path(best.executable) if best.executable else None)
    )
    return str(path) if path else None


def find_python_from_py_launcher(version):
    """Find a Python installation using the Windows py launcher.

    This uses the py --list-paths command to find Python installations on Windows.

    Args:
        version: A version string like "3.9" or "3.9.0"

    Returns:
        The path to the Python executable, or None if not found
    """
    if os.name != "nt":
        return None

    # Normalize version to major.minor format
    if version and version[0].isdigit():
        version_parts = version.split(".")
        if len(version_parts) >= 2:
            version = f"{version_parts[0]}.{version_parts[1]}"
        else:
            version = version_parts[0]
    else:
        return None

    try:
        # Run py --list-paths to get all installed Python versions
        c = subprocess_run(["py", "--list-paths"], capture_output=True, text=True)
        if c.returncode != 0:
            return None

        # Parse the output to find the requested version.
        # The format from `py --list-paths` is one of:
        #   -V:3.12 *        C:\...\python.exe   (default version, has *)
        #   -V:3.11          C:\...\python.exe   (non-default, no *)
        # split(None, 2) gives 3 parts for default entries and only 2 parts
        # for non-default entries, so we must NOT require exactly 3 parts.
        for line in c.stdout.splitlines():
            line = line.strip()
            if not line:
                continue

            parts = line.split(None, 2)
            if len(parts) < 2:
                continue

            # Extract version from -V:X.Y
            v_part = parts[0]
            if not v_part.startswith("-V:"):
                continue

            v = v_part[3:]  # Remove -V: prefix
            # Path is always the last token regardless of whether * is present
            path = parts[-1]
            if v == version:
                return path
    except Exception:
        # If anything goes wrong, fall back to other methods
        pass

    return None


def find_a_system_python(line, pyenv_only=False):
    """Find a Python installation from a given line.

    This tries to parse the line in various of ways:

    * Looks like an absolute path? Use it directly.
    * Looks like a py.exe call? Use py.exe to get the executable.
    * Starts with "py" something? Looks like a python command. Try to find it
      in PATH, and use it directly.
    * Search for "python" and "pythonX.Y" executables in PATH to find a match.
    * Nothing fits, return None.

    Note: The Windows py launcher is handled separately in ensure_python.

    Args:
        line: The python version or path string to search for.
        pyenv_only: If True, only search for pyenv-managed Python installations.
    """

    from pipenv.vendor.pythonfinder import Finder

    # Short-circuit: if an absolute path was given and it exists, use it
    # directly without scanning PATH (avoids PermissionError on restricted
    # Windows system directories such as C:\WINDOWS\system32\config\...).
    if line and os.path.isabs(line):
        path_obj = Path(line)
        if path_obj.is_file() and os.access(str(path_obj), os.X_OK):
            return str(path_obj)

    finder = Finder(system=True, global_search=True, pyenv_only=pyenv_only)
    if not line:
        return next(iter(finder.find_all_python_versions()), None)
    # Use the windows finder executable
    if (line.startswith(("py ", "py.exe "))) and os.name == "nt":
        line = line.split(" ", 1)[1].lstrip("-")

    # Try to find Python using the regular methods
    python_entry = find_python(finder, line)
    return python_entry


def do_where(project, virtualenv=False, bare=True):
    """Executes the where functionality."""
    if not virtualenv:
        if not project.pipfile.exists:
            err.print(
                "No Pipfile present at project home. Consider running "
                "[green]`pipenv install`[/green] first to automatically generate a Pipfile for you."
            )
            sys.exit(1)
        location = project.pipfile.location
        # Shorten the virtual display of the path to the virtualenv.
        if not bare:
            location = shorten_path(location)
            err.print(
                f"Pipfile found at [green]{rich_escape(str(location))}[/green].\n"
                "Considering this to be the project home."
            )
        else:
            # Plain print: Rich folds lines at 80 columns when stdout is not a
            # terminal, which would split a long path in `$(pipenv --where)`.
            print(project.pipfile.project_directory)
    else:
        location = project.venv_locator.location
        if not bare:
            _width = err.width
            err.width = 1000
            err.print(f"[green]Virtualenv location: {rich_escape(str(location))}[/green]")
            err.width = _width
        else:
            print(location)


def inline_activate_virtual_environment(project):
    root = project.venv_locator.location
    virtualenv_path = Path(root)

    if (virtualenv_path / "pyvenv.cfg").exists():
        _inline_activate_venv(project)
    else:
        _inline_activate_virtualenv(project)

    if "VIRTUAL_ENV" not in os.environ:
        os.environ["VIRTUAL_ENV"] = str(virtualenv_path)


def _inline_activate_venv(project):
    """Built-in venv doesn't have activate_this.py, but doesn't need it anyway.

    As long as we find the correct executable, built-in venv sets up the
    environment automatically.

    See: https://bugs.python.org/issue21496#msg218455
    """
    virtualenv_path = Path(project.venv_locator.location)
    components = []

    for name in ("bin", "Scripts"):
        bindir = virtualenv_path / name
        if bindir.exists():
            components.append(str(bindir))

    if "PATH" in os.environ:
        components.append(os.environ["PATH"])

    os.environ["PATH"] = os.pathsep.join(components)


def _inline_activate_virtualenv(project):
    try:
        activate_this = project.venv_locator._which("activate_this.py")
        activate_path = Path(activate_this) if activate_this else None

        if not activate_path or not activate_path.exists():
            raise exceptions.VirtualenvActivationException()

        code = compile(activate_path.read_text(), str(activate_path), "exec")
        exec(code, {"__file__": str(activate_path)})

    # Catch all errors, just in case.
    except Exception:
        err.print(
            "[bold][red]Warning: [/red][/bold]"
            "There was an unexpected error while activating your "
            "virtualenv. Continuing anyway..."
        )
