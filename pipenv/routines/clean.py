import sys

from pipenv.exceptions import PipenvException
from pipenv.patched.pip._internal.utils.misc import get_runnable_pip
from pipenv.routines.context import RoutineContext
from pipenv.routines.lock import do_lock
from pipenv.utils import console, err
from pipenv.utils.dependencies import BAD_PACKAGES
from pipenv.utils.processes import run_command
from pipenv.utils.project import ensure_project
from pipenv.utils.pylock import PylockError, PylockFile
from pipenv.utils.shell import project_python


def do_clean(
    project,
    python=None,
    dry_run=False,
    bare=False,
    pypi_mirror=None,
    system=False,
):
    # Ensure that virtualenv is available.
    ensure_project(project, python=python, validate=False, pypi_mirror=pypi_mirror)
    ensure_lockfile(project, pypi_mirror=pypi_mirror)
    failure = remove_extraneous_packages(
        project, dry_run=dry_run, bare=bare, system=system
    )
    sys.exit(int(failure))


def remove_extraneous_packages(project, dry_run=False, bare=False, system=False):
    """Uninstall installed packages that are not in any lockfile category.

    Returns ``True`` if any uninstall failed.
    """
    from pipenv.patched.pip._vendor.packaging.utils import canonicalize_name

    # Read sync's chosen lock before inspecting the environment. Looking up
    # installed packages reads sources, which can fall back to an empty
    # Pipfile.lock and create it on disk if the pylock is unreadable.
    lockfile = project.lockfile
    group_selectable = set()
    if lockfile.uses_pylock:
        try:
            # Parse once: the conversion below and the group-selectable
            # set both read this pylock.
            pylock_file = PylockFile.from_path(lockfile.pylock_location)
            # a pylock that lost its ``packages`` array parses but locks nothing,
            # and every installed package would look extraneous to this routine
            locked = lockfile.load_pylock(validate=True, pylock_file=pylock_file)
            group_selectable = pylock_file.group_selectable_package_names()
        except (OSError, PylockError) as exc:
            raise PipenvException(
                f"Cannot clean using {lockfile.pylock_location}: {exc}"
            ) from exc
    else:
        locked = lockfile.load(expand_env_vars=False)

    # Make sure that the virtualenv's site packages are configured correctly
    # otherwise we may end up removing from the global site packages directory
    installed_package_names = project.installed_package_names.copy()
    # Remove known "bad packages" from the list.
    for bad_package in BAD_PACKAGES:
        if canonicalize_name(bad_package) in installed_package_names:
            if project.s.is_verbose():
                err.print(f"Ignoring {bad_package}.")
            installed_package_names.remove(canonicalize_name(bad_package))
    # Keep everything in every section of the lockfile itself. The Pipfile's
    # categories aren't enough: sync works without a Pipfile, and a lock
    # section may not (or no longer) be declared there.
    # The per-category pylock conversion above drops packages whose
    # marker needs several groups at once, which a combined sync
    # selection installs. Standalone clean has no selected categories,
    # so also keep every pylock package some group combination could
    # select; the conversion itself stays unchanged for lock write-back.
    locked_packages = {
        canonicalize_name(pkg)
        for section, packages in locked.items()
        if section not in {"_meta", "_extras"} and isinstance(packages, dict)
        for pkg in packages
    } | group_selectable
    for used_package in locked_packages:
        if used_package in installed_package_names:
            installed_package_names.remove(used_package)
    failure = False
    for apparent_bad_package in installed_package_names:
        if dry_run:
            if not bare:
                console.print(apparent_bad_package)
        else:
            if not bare:
                console.print(
                    f"Uninstalling {apparent_bad_package}...", style="white bold"
                )
            # Uninstall the package.
            cmd = [
                project_python(project, system=system),
                get_runnable_pip(),
                "uninstall",
                apparent_bad_package,
                "-y",
            ]
            c = run_command(
                cmd, is_verbose=project.s.is_verbose(), catch_exceptions=False
            )
            if c.returncode != 0:
                if c.stderr:
                    err.print(c.stderr, markup=False)
                failure = True
    return failure


def ensure_lockfile(project, pypi_mirror=None):
    """Ensures that a lockfile exists. If one exists but is out of date, warn
    the user but do NOT re-lock -- ``pipenv clean`` should use the current
    lockfile as-is. Only create a new lock file when none exists at all.

    ``pylock.toml`` counts as a lockfile. Re-locking when it is the only
    lock would resolve again and overwrite the pinned versions.
    """
    # Pipfile.lock and pylock.toml are both locks. ``exists`` is only the
    # former, so a pylock-only project used to fall through into do_lock.
    if project.lockfile.any_exists:
        if project.lockfile.exists:
            old_hash = project.lockfile.hash()
            new_hash = project.pipfile.calculate_hash()
            if new_hash != old_hash:
                err.print(
                    f"Pipfile.lock ({old_hash[-6:]}) out of date. "
                    "Run `pipenv lock` to update.",
                    style="bold yellow",
                )
    else:
        lock_ctx = RoutineContext.from_cli(pypi_mirror=pypi_mirror)
        do_lock(project, lock_ctx)
