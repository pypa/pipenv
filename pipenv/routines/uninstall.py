import json
import shutil
import sys
from contextlib import suppress
from dataclasses import replace
from pathlib import Path

from pipenv import exceptions
from pipenv.patched.pip._internal.utils.misc import get_runnable_pip
from pipenv.patched.pip._vendor.packaging.specifiers import SpecifierSet
from pipenv.patched.pip._vendor.packaging.utils import canonicalize_name
from pipenv.patched.pip._vendor.rich.markup import escape as rich_escape
from pipenv.project import Project
from pipenv.routines.context import RoutineContext
from pipenv.routines.install import restore_project_files, snapshot_locks
from pipenv.routines.lock import do_lock
from pipenv.routines.manifest_routing import (
    apply_edits,
    category_groups,
    edit_targets,
    is_pyproject_backed,
    print_results,
    requirement_name,
    run_edit,
    validate_selection,
)
from pipenv.utils import console, err
from pipenv.utils.dependencies import (
    BAD_PACKAGES,
    expansive_install_req_from_line,
    get_lockfile_section_using_pipfile_category,
    get_pipfile_category_using_lockfile_section,
    pep423_name,
)
from pipenv.utils.dependency_tree import graph_command
from pipenv.utils.exceptions import LockfileCorruptException
from pipenv.utils.manifest_edits import EditRefusedError, remove_requirement
from pipenv.utils.processes import run_command, subprocess_run
from pipenv.utils.project import ensure_project
from pipenv.utils.pylock import PylockError, PylockFile
from pipenv.utils.resolver import venv_resolve_deps
from pipenv.utils.shell import cmd_list_to_shell, project_python


def _uninstall_from_environment(project: Project, package, system=False):
    # Execute the uninstall command for the package
    with project.environment.activated() as is_active:
        if not is_active:
            console.print(
                f"No virtualenv found; {rich_escape(str(package))} was removed from the Pipfile but not uninstalled.",
                style="yellow",
            )
            return False

        console.print(f"Uninstalling {rich_escape(str(package))}...", style="bold green")
        cmd = [
            project_python(project, system=system),
            get_runnable_pip(),
            "uninstall",
            package,
            "-y",
        ]
        c = run_command(cmd, is_verbose=project.s.is_verbose(), catch_exceptions=False)
        console.print(rich_escape(c.stdout), style="cyan")
        if c.returncode != 0:
            if c.stderr:
                console.print(rich_escape(c.stderr), style="yellow")
            console.print(
                f"Error occurred while uninstalling package {rich_escape(str(package))}."
            )
            return False
    return True


def _remove_from_pipfile_sections(
    project,
    lockfile_content,
    package_args,
    categories,
    *,
    pre,
    system,
    pypi_mirror,
    resolver,
    skip_lock,
):
    """Remove named packages from the Pipfile and their stale lock entries.

    Return requested names, removed direct pins and whether the lock shrank.
    """
    shortened = False
    removed = set()
    package_names = {}
    for category in categories:
        category = get_lockfile_section_using_pipfile_category(
            category
        )  # In case they passed pipfile category
        pipfile_category = get_pipfile_category_using_lockfile_section(category)

        for package in package_args[:]:
            install_req, _ = expansive_install_req_from_line(package, expand_env=True)
            name, normalized_name, _ = project.pipfile.generate_entry(
                install_req, package, category=pipfile_category
            )
            # pip uninstall accepts distribution names, not editable install arguments.
            package_names[package] = normalized_name

            # Remove the package from the Pipfile
            if project.pipfile.remove_package(normalized_name, category=pipfile_category):
                removed.add(canonicalize_name(normalized_name))
                console.print(f"Removed {normalized_name} from Pipfile.")

        if skip_lock or not package_args:
            continue

        # Resolve once, after every named package is gone from the Pipfile: one of
        # them may be the reason why the others do not resolve.
        updated_packages = project.pipfile.get_section(pipfile_category)
        resolved_lock_data = venv_resolve_deps(
            updated_packages,
            which=project.venv_locator._which,
            project=project,
            lockfile={},
            pipfile_category=pipfile_category,
            pre=pre,
            allow_global=system,
            pypi_mirror=pypi_mirror,
            resolver_backend=resolver,
        )

        # Determine which dependencies are no longer needed
        try:
            current_lock_data = lockfile_content[category]
            if current_lock_data:
                deps_to_remove = _unused_dependencies(
                    project, current_lock_data, resolved_lock_data, system=system
                )
                # Remove unnecessary dependencies from Pipfile and lockfile
                for dep in deps_to_remove:
                    if category in lockfile_content and dep in lockfile_content[category]:
                        del lockfile_content[category][dep]
                        shortened = True
        except KeyError:
            pass  # No lockfile data for this category

    return package_names, removed, shortened


def _remove_from_pyproject(manifest_path, pyproject_targets, package_args):
    """Only uninstall packages actually removed from the selected targets."""
    package_names = {}
    for package in package_args:
        try:
            name = requirement_name(package)
        except EditRefusedError as exc:
            err.print(str(exc))
            sys.exit(2)

        def edit(target, preview, name=name):
            return remove_requirement(manifest_path, name, target, preview=preview)

        results = run_edit(lambda: apply_edits(pyproject_targets, edit))
        print_results(results)
        if any(result.changed for result in results):
            package_names[package] = name
    return package_names


def _read_pylock(project: Project):
    # load_primary synthesizes _meta from today's Pipfile. Use the recorded
    # hash and packages from the same file instead.
    path = project.lockfile.pylock_location
    if path is None:
        raise FileNotFoundError("No pylock.toml found")
    pylock = PylockFile.from_path(path)
    content = project.lockfile.load_pylock(validate=True, pylock_file=pylock)
    return content, pylock.pipfile_hash


def _read_pipfile_lock(project: Project):
    content = project.lockfile.load_primary(repair=False)
    if not content and project.lockfile.exists:
        content = {"default": {}}  # an empty lock is not a missing one
    meta = content.get("_meta") or {}
    return content, (meta.get("hash") or {}).get("sha256")


def _read_lock(project: Project, all_dev: bool):
    """Return the lock to update, empty if there is none, and its recorded hash.

    ``lockfile.content`` could import an unrelated ``pylock.toml``, and would
    write a missing ``Pipfile.lock`` with no packages in it.
    """
    lockfile = project.lockfile
    if lockfile.pylock_is_primary is True:
        return _read_pylock(project)
    if all_dev or lockfile.uses_pylock is not True:
        return _read_pipfile_lock(project)
    # With both formats, install reads pylock.toml. Do the same, unless it is
    # another tool's (no hash) or older than a Pipfile.lock that is current.
    try:
        pylock = _read_pylock(project)
    except (OSError, PylockError) as exc:
        err.print(
            f"Error loading pylock.toml: {exc}\n"
            "Using Pipfile.lock. pylock.toml will be written again from it.",
            style="bold yellow",
            markup=False,
            emoji=False,
        )
        return _read_pipfile_lock(project)
    current = project.pipfile.calculate_hash()
    if pylock[1] == current:
        return pylock
    try:
        pipfile_lock = _read_pipfile_lock(project)
    except LockfileCorruptException:
        return pylock
    return pipfile_lock if pylock[1] is None or pipfile_lock[1] == current else pylock


def _installed_requirements(project: Project, locked, system=False):
    """Map the locked packages to what their installed releases require.

    Another installed version says nothing about the pinned one. A requirement of
    an extra is left out: the package that asked for the extra may be going away.
    """
    try:
        result = run_command(
            graph_command(project_python(project, system=system), "json"),
            is_verbose=project.s.is_verbose(),
        )
        installed = json.loads(result.stdout)
    except (
        exceptions.PipenvCmdError,
        json.JSONDecodeError,
        OSError,
        RuntimeError,
    ) as exc:
        err.print(
            f"Cannot read the installed packages: {exc}\n"
            "Packages that only a pinned release needs may be missing from the lock. "
            "Run pipenv lock to refresh it.",
            style="yellow",
            markup=False,
            emoji=False,
        )
        return {}

    pins = {
        canonicalize_name(name): entry.get("version") for name, entry in locked.items()
    }
    requirements = {}
    for node in installed:
        key = node["package"]["key"]
        if key not in pins:
            continue
        try:
            matches = not pins[key] or SpecifierSet(pins[key]).contains(
                node["package"]["installed_version"], prereleases=True
            )
        except ValueError:  # an invalid specifier or version
            matches = False
        if matches:
            requirements[key] = {
                dep["key"] for dep in node["dependencies"] if "extra" not in dep
            }
    return requirements


def _unused_dependencies(project: Project, locked, resolved, system=False):
    """Return the locked packages that nothing left in the lock needs.

    ``resolved`` has the newest versions the Pipfile allows, but the lock keeps its
    pins. A pinned version can need packages that the newest one no longer does.
    """
    # An older lock can have "dot.pkg" where the resolver returns "dot-pkg".
    resolved_names = {canonicalize_name(name) for name in resolved}
    unused = {canonicalize_name(name): name for name in locked}
    pending = [name for name in unused if name in resolved_names]
    for name in pending:
        del unused[name]
    if not unused or not pending:
        return list(unused.values())
    requirements = _installed_requirements(project, locked, system=system)
    while pending:
        needed = unused.keys() & requirements.get(pending.pop(), ())
        for key in needed:
            del unused[key]
        pending.extend(needed)
    return list(unused.values())


def _still_required(project: Project, lock, removed, requested, system):
    """Only packages staying installed can keep a dependency installed."""
    keep: set[str] = set()
    # Explicit requests without a direct pin still go straight to pip.
    unconditional = {canonicalize_name(name) for name in requested} - removed
    for section, locked in lock.items():
        if section == "_meta" or not isinstance(locked, dict):
            continue
        names = {canonicalize_name(name) for name in locked} - unconditional
        if not names & removed or any(not isinstance(v, dict) for v in locked.values()):
            continue
        # Walk from the other packages, using installed versions even if the
        # lock selected newer releases. A kept dependency can itself need another.
        unused = _unused_dependencies(
            project, dict.fromkeys(names, {}), names - removed, system=system
        )
        keep.update((names & removed).difference(unused))
    return keep


def do_uninstall(project: Project, ctx: RoutineContext):
    """Uninstall packages from the project.

    Per T_C.9: consumes :class:`~pipenv.routines.context.RoutineContext`
    for every user-facing input (``packages`` / ``editable_packages`` /
    ``python`` / ``system`` / ``lock`` / ``skip_lock`` / ``all_dev`` / ``all`` / ``pre`` /
    ``pypi_mirror`` / ``categories``).

    The old ``ctx`` keyword (a Click context, distinct from
    :class:`RoutineContext`) was a CLI-error-rendering passthrough that
    ``cmd_uninstall`` never supplied; it has been dropped per design doc
    section 3, and CLI usage errors at the click layer will fall back to
    Click's default presentation.
    """
    if ctx.install_policy.skip_lock:
        with project.lockfile.without_persisting_repairs():
            return _do_uninstall(project, ctx)
    return _do_uninstall(project, ctx)


def _do_uninstall(project: Project, ctx: RoutineContext):
    target = ctx.target_env
    policy = ctx.install_policy
    sel = ctx.package_selection
    exec_opts = ctx.execution_options

    pyproject_backed = is_pyproject_backed(project)
    validate_selection(
        "uninstall",
        groups=sel.groups,
        optionals=sel.optionals,
        dev=sel.dev,
        extras=sel.extras,
        pyproject_backed=pyproject_backed,
    )
    if pyproject_backed and sel.package_args and not (sel.all or sel.all_dev):
        groups = category_groups(
            sel.categories,
            groups=sel.groups,
            optionals=sel.optionals,
            dev=sel.dev,
        )
        sel = replace(sel, groups=groups)
    manifest_path = Path(project.pipfile.location) if pyproject_backed else None
    pyproject_targets = (
        edit_targets(project, groups=sel.groups, optionals=sel.optionals, dev=sel.dev)
        if pyproject_backed
        else None
    )

    packages = list(sel.packages) if sel.packages else []
    editable_packages = list(sel.editable_packages) if sel.editable_packages else []
    system = target.system
    pypi_mirror = target.pypi_mirror
    pre = policy.pre
    lock = policy.lock
    skip_lock = policy.skip_lock
    resolver = exec_opts.resolver
    all_dev = sel.all_dev
    all = sel.all
    categories = list(sel.categories) if sel.categories else None

    # Initialization similar to the upgrade function
    if not any([packages, editable_packages, all_dev, all]):
        raise exceptions.PipenvUsageError("No package provided!")

    if pyproject_backed and all_dev:
        err.print(
            "pipenv uninstall --all-dev is a Pipfile-era flag; on "
            "pyproject.toml-backed projects, remove dev packages with "
            "'pipenv uninstall --group dev <package>' instead."
        )
        sys.exit(2)

    lockfile_content = {}
    if all_dev and not project.pipfile.exists:
        raise exceptions.PipfileNotFound
    if not skip_lock and not pyproject_backed and (all_dev or not all):
        # Use the same primary lock for the check and both writes.
        try:
            lockfile_content, recorded = _read_lock(project, all_dev)
        except (OSError, PylockError) as exc:
            raise exceptions.PipenvException(
                f"Cannot read the lockfile for uninstall: {exc}"
            ) from exc

    if all_dev:
        dev_packages = project.pipfile.get_section("dev-packages")
        if not dev_packages and not lockfile_content.get("develop"):
            console.print("No \\[dev-packages] to uninstall.")
            all_dev = False
            if not any([packages, editable_packages, all]):
                return

    # Removing packages cannot verify unrelated edits to the Pipfile: a named
    # uninstall resolves only the selected categories and adds nothing to the lock.
    stale = bool(lockfile_content) and (
        not project.pipfile.exists or recorded != project.pipfile.calculate_hash()
    )
    if stale:
        err.print(
            "Lockfile is out of date. Run pipenv lock to refresh it.", style="yellow"
        )

    shortened = False

    def write_lock(content):
        meta = project.lockfile.meta()
        if stale:
            # The recorded hash matches again if the edits to the Pipfile are
            # undone, so a lock that lost packages must not keep it.
            kept = "stale" if recorded and shortened else recorded
            meta["hash"] = {"sha256": kept or ""}
        content["_meta"] = meta
        try:
            project.lockfile.write(content)
        except PylockError:
            sys.exit(1)

    if not categories:
        categories = ["default"]

    # Setup can create the Pipfile and its lock, so take the snapshots first.
    pipfile_snapshot = project.pipfile.snapshot()
    lock_snapshots = {} if skip_lock else snapshot_locks(project)
    can_restore = True
    failure = False

    try:
        if all_dev:
            console.print(
                "Un-installing all [yellow]\\[dev-packages][/yellow]...",
                style="bold",
            )
            other_locked_packages = {
                canonicalize_name(name)
                for section, entries in lockfile_content.items()
                if section not in {"_meta", "develop"} and isinstance(entries, dict)
                for name in entries
            }
            for package in dev_packages:
                if canonicalize_name(package) in other_locked_packages:
                    console.print(
                        f"Keeping {rich_escape(str(package))}: another section of the lock needs it."
                    )
                    continue
                if not _uninstall_from_environment(project, package, system=system):
                    failure = True
            # Remove the package from the Pipfile
            if dev_packages and project.pipfile.reset_category(category="dev-packages"):
                console.print("Removed \\[dev-packages] from Pipfile.")
            # Finalize changes to lockfile
            if lockfile_content:
                shortened = bool(lockfile_content.get("develop"))
                lockfile_content["develop"] = {}
                write_lock(lockfile_content)
            # Keep the completed dev removal if a later named removal fails.
            # Only enable rollback again once the snapshots are refreshed.
            can_restore = False
            pipfile_snapshot = project.pipfile.snapshot()
            if not skip_lock:
                lock_snapshots = snapshot_locks(project)
            can_restore = True

        if all:
            console.print(
                "Un-installing all packages...",
                style="bold",
            )
            # Purge all packages from the virtualenv without touching Pipfile or
            # Pipfile.lock.  The --all flag is documented as "Purge all package(s)
            # from virtualenv. Does not edit Pipfile." — the lockfile must also be
            # left intact so that a subsequent `pipenv install` (or `pipenv sync`)
            # can restore exactly the same environment from the existing lock data.
            do_purge(project, bare=False, downloads=False, allow_global=system)
            return

        package_args = list(packages) + [f"-e {pkg}" for pkg in editable_packages]
        package_names = {}

        if package_args:
            # Use the project's interpreter for resolution and uninstall.
            ensure_project(
                project, python=target.python, system=system, pypi_mirror=pypi_mirror
            )
            if skip_lock:
                # Setting up the environment reads the lock for the sources. An
                # unreadable one must fail before the Pipfile changes.
                project.environment  # noqa: B018

        if pyproject_backed:
            package_names = _remove_from_pyproject(
                manifest_path, pyproject_targets, package_args
            )
            removed = {canonicalize_name(name) for name in package_names.values()}
            # Refresh an existing lock before touching the environment so
            # a resolution failure rolls back both files.
            if package_names and not policy.skip_lock and project.lockfile.any_exists:
                do_lock(
                    project, replace(ctx, package_selection=replace(sel, categories=()))
                )
                lockfile_content = project.lockfile.load_primary(repair=False)
                lock = False
        else:
            package_names, removed, removed_from_lock = _remove_from_pipfile_sections(
                project,
                lockfile_content,
                package_args,
                categories,
                pre=pre,
                system=system,
                pypi_mirror=pypi_mirror,
                resolver=resolver,
                skip_lock=skip_lock,
            )

            shortened |= removed_from_lock
            if package_args and lockfile_content:
                write_lock(lockfile_content)

        keep_installed = set()
        if removed and not stale:
            keep_installed = _still_required(
                project, lockfile_content, removed, package_names.values(), system
            )
    except BaseException:
        if can_restore:
            # A failed diagnostic read or write must not prevent rollback. Rich raises
            # SystemExit when stderr is a closed pipe.
            with suppress(BaseException):
                if project.pipfile.snapshot() != pipfile_snapshot:
                    message = (
                        "Restoring the Pipfile..."
                        if skip_lock
                        else "Restoring the Pipfile and lockfiles..."
                    )
                    err.print(message, style="yellow")
            restore_project_files(project, pipfile_snapshot, lock_snapshots)
        raise

    # Perform uninstallation of packages and dependencies
    for package in package_names.values():
        if canonicalize_name(package) in keep_installed:
            console.print(
                f"Keeping {rich_escape(str(package))}: an installed package still needs it."
            )
            continue
        if not _uninstall_from_environment(project, package, system=system):
            failure = True

    if lock and not skip_lock:
        # Build a lock-only ctx carrying the target env + pre flag from
        # the uninstall ctx; clear the package selection so do_lock
        # spans every configured Pipfile section.
        lock_ctx = replace(
            ctx,
            install_policy=replace(policy, pre=pre, lock=False),
            package_selection=replace(sel, categories=()),
        )
        do_lock(project, lock_ctx)

    sys.exit(int(failure))


def do_purge(project, bare=False, downloads=False, allow_global=False):
    """Executes the purge functionality."""

    if downloads:
        if not bare:
            console.print("Clearing out downloads directory...", style="bold")
        shutil.rmtree(project.venv_locator.download_location)
        return None

    # Remove comments from the output, if any.
    installed = {
        pkg._normalized_name for pkg in project.environment.get_installed_packages()
    }
    bad_pkgs = {pep423_name(pkg) for pkg in BAD_PACKAGES}
    # Remove setuptools, pip, etc from targets for removal
    to_remove = installed - bad_pkgs

    # Skip purging if there is no packages which needs to be removed
    if not to_remove:
        if not bare:
            console.print("Found 0 installed package, skip purging.")
            console.print("Environment now purged and fresh!", style="green")
        return installed

    if not bare:
        console.print(f"Found {len(to_remove)} installed package(s), purging...")

    command = [
        project_python(project, system=allow_global),
        get_runnable_pip(),
        "uninstall",
        "-y",
    ] + list(to_remove)
    if project.s.is_verbose():
        console.print(f"$ {rich_escape(cmd_list_to_shell(command))}")
    c = subprocess_run(command)
    if c.returncode != 0:
        raise exceptions.UninstallError(
            installed, cmd_list_to_shell(command), c.stdout + c.stderr, c.returncode
        )
    if not bare:
        console.print(rich_escape(c.stdout), style="cyan")
        console.print("Environment now purged and fresh!", style="green")
    return installed
