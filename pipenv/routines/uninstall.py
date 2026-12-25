import shutil
import sys
from contextlib import suppress
from dataclasses import replace
from pathlib import Path

from pipenv import exceptions
from pipenv.patched.pip._internal.utils.misc import get_runnable_pip
from pipenv.patched.pip._vendor.rich.markup import escape as rich_escape
from pipenv.project import Project
from pipenv.routines.context import RoutineContext
from pipenv.routines.install import restore_project_files, snapshot_locks
from pipenv.routines.lock import do_lock
from pipenv.routines.manifest_routing import (
    apply_edits,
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
        c = run_command(
            cmd, is_verbose=project.s.is_verbose(), catch_exceptions=False
        )
        console.print(rich_escape(c.stdout), style="cyan")
        if c.returncode != 0:
            if c.stderr:
                console.print(rich_escape(c.stderr), style="yellow")
            console.print(f"Error occurred while uninstalling package {rich_escape(str(package))}.")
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
):
    """Remove named packages from the Pipfile and their stale lock entries.

    Returns a mapping of the raw CLI package argument to the normalized name.
    """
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
            if project.pipfile.remove_package(
                normalized_name, category=pipfile_category
            ):
                console.print(f"Removed {normalized_name} from Pipfile.")

        if not package_args:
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
                deps_to_remove = [
                    dep for dep in current_lock_data if dep not in resolved_lock_data
                ]
                # Remove unnecessary dependencies from Pipfile and lockfile
                for dep in deps_to_remove:
                    if (
                        category in lockfile_content
                        and dep in lockfile_content[category]
                    ):
                        del lockfile_content[category][dep]
        except KeyError:
            pass  # No lockfile data for this category

    return package_names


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


def do_uninstall(project: Project, ctx: RoutineContext):
    """Uninstall packages from the project.

    Per T_C.9: consumes :class:`~pipenv.routines.context.RoutineContext`
    for every user-facing input (``packages`` / ``editable_packages`` /
    ``python`` / ``system`` / ``lock`` / ``all_dev`` / ``all`` / ``pre`` /
    ``pypi_mirror`` / ``categories``).

    The old ``ctx`` keyword (a Click context, distinct from
    :class:`RoutineContext`) was a CLI-error-rendering passthrough that
    ``cmd_uninstall`` never supplied; it has been dropped per design doc
    section 3, and CLI usage errors at the click layer will fall back to
    Click's default presentation.
    """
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
    resolver = exec_opts.resolver
    all_dev = sel.all_dev
    all = sel.all
    categories = list(sel.categories) if sel.categories else None

    # Initialization similar to the upgrade function
    if not any([packages, editable_packages, all_dev, all]):
        raise exceptions.PipenvUsageError("No package provided!")

    lockfile_content = None
    stale_hash = None
    if all_dev:
        if not project.pipfile.exists:
            raise exceptions.PipfileNotFound
        # Use the same primary lock for the check and both writes. Reading
        # lockfile.content here could import an unrelated pylock.toml.
        try:
            if project.lockfile.pylock_is_primary is True:
                # load_primary synthesizes _meta from today's Pipfile. Use
                # the recorded hash and packages from the same file instead.
                path = project.lockfile.pylock_location
                if path is None:
                    raise FileNotFoundError("No pylock.toml found")
                pylock = PylockFile.from_path(path)
                lockfile_content = project.lockfile.load_pylock(
                    validate=True, pylock_file=pylock
                )
                recorded = pylock.pipfile_hash
            else:
                lockfile_content = project.lockfile.load_primary(repair=False)
                recorded = lockfile_content.get("_meta", {}).get("hash", {}).get("sha256")
        except (OSError, PylockError) as exc:
            raise exceptions.PipenvException(
                f"Cannot read the lockfile for uninstall: {exc}"
            ) from exc

        dev_packages = project.pipfile.get_section("dev-packages")
        if not dev_packages and not lockfile_content.get("develop"):
            console.print("No \\[dev-packages] to uninstall.")
            all_dev = False
            if not any([packages, editable_packages, all]):
                return

        # Removing dev packages cannot verify unrelated edits to the Pipfile.
        # A combined named uninstall also resolves only the selected categories.
        if recorded != project.pipfile.calculate_hash():
            stale_hash = recorded or ""
            err.print(
                "Lockfile is out of date. Run pipenv lock to refresh it.", style="yellow"
            )

    def write_lock(content):
        meta = project.lockfile.meta()
        if stale_hash is not None:
            meta["hash"] = {"sha256": stale_hash}
        content["_meta"] = meta
        try:
            project.lockfile.write(content)
        except PylockError:
            sys.exit(1)

    if not categories:
        categories = ["default"]

    # Reading a missing Pipfile.lock creates it, so take the snapshots first.
    pipfile_snapshot = project.pipfile.snapshot()
    lock_snapshots = snapshot_locks(project)
    can_restore = True
    failure = False

    try:
        if not pyproject_backed and lockfile_content is None:
            lockfile_content = project.lockfile.content

        if all_dev:
            if pyproject_backed:
                err.print(
                    "pipenv uninstall --all-dev is a Pipfile-era flag; on "
                    "pyproject.toml-backed projects, remove dev packages with "
                    "'pipenv uninstall --group dev <package>' instead."
                )
                sys.exit(2)
            assert lockfile_content is not None
            console.print(
                "Un-installing all [yellow]\\[dev-packages][/yellow]...",
                style="bold",
            )
            # Uninstall all dev-packages from environment
            for package in dev_packages:
                if not _uninstall_from_environment(project, package, system=system):
                    failure = True
            # Remove the package from the Pipfile
            if dev_packages and project.pipfile.reset_category(category="dev-packages"):
                console.print("Removed \\[dev-packages] from Pipfile.")
            # Finalize changes to lockfile
            if lockfile_content:
                lockfile_content["develop"] = {}
                write_lock(lockfile_content)
            # The dev packages are now gone from the environment and from both files,
            # so a later failure must not bring them back. Until both snapshots are
            # taken again there is nothing to restore.
            can_restore = False
            pipfile_snapshot = project.pipfile.snapshot()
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
            # The resolution below runs in the project's interpreter.
            ensure_project(
                project, python=target.python, system=system, pypi_mirror=pypi_mirror
            )

        if pyproject_backed:
            package_names = _remove_from_pyproject(
                manifest_path, pyproject_targets, package_args
            )
            # Refresh an existing lock before touching the environment so
            # a resolution failure rolls back both files. Optional extras
            # are distribution metadata outside the lock's categories.
            if (
                package_names
                and not sel.optionals
                and not policy.skip_lock
                and project.lockfile.any_exists
            ):
                do_lock(
                    project, replace(ctx, package_selection=replace(sel, categories=()))
                )
                lock = False
        else:
            assert lockfile_content is not None
            package_names = _remove_from_pipfile_sections(
                project,
                lockfile_content,
                package_args,
                categories,
                pre=pre,
                system=system,
                pypi_mirror=pypi_mirror,
                resolver=resolver,
            )

        # The dev-only path already committed the lock above via write_lock.
        if lockfile_content is not None and package_args:
            write_lock(lockfile_content)
    except BaseException:
        if can_restore:
            # A failed diagnostic read or write must not prevent rollback. Rich raises
            # SystemExit when stderr is a closed pipe.
            with suppress(BaseException):
                if project.pipfile.snapshot() != pipfile_snapshot:
                    err.print("Restoring the Pipfile and lockfiles...", style="yellow")
            restore_project_files(project, pipfile_snapshot, lock_snapshots)
        raise

    # Perform uninstallation of packages and dependencies
    for package in package_names.values():
        if not _uninstall_from_environment(project, package, system=system):
            failure = True

    if lock:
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
