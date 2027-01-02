import logging
import os
import queue
import shutil
import sys
import tomllib
import warnings
from collections import defaultdict
from contextlib import contextmanager, nullcontext, suppress
from dataclasses import replace
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any

from pipenv import environments, exceptions
from pipenv.environment import Environment
from pipenv.patched.pip._internal.exceptions import PipError
from pipenv.patched.pip._vendor.packaging.utils import canonicalize_name
from pipenv.routines.context import RoutineContext
from pipenv.routines.lock import do_lock
from pipenv.routines.manifest_routing import (
    apply_edits,
    category_groups,
    edit_targets,
    group_categories,
    is_pyproject_backed,
    print_results,
    requirement_line,
    requirement_name,
    run_edit,
    validate_selection,
)
from pipenv.utils import console, err, fileutils
from pipenv.utils.benchmark_events import span, traced
from pipenv.utils.dependencies import (
    PackageNameError,
    add_index_to_pipfile_with_trust_check,
    expansive_install_req_from_line,
    get_lockfile_section_using_pipfile_category,
    import_requirements,
    install_req_from_pipfile,
    normalize_editable_path_for_pip,
    parse_categories,
    requirement_from_lockfile,
)
from pipenv.utils.dependencies import (
    python_version as _python_version_for_path,
)
from pipenv.utils.indexes import get_source_list
from pipenv.utils.internet import download_file, is_valid_url
from pipenv.utils.locking import (
    Lockfile,
    atomic_open_for_write,
    resolve_write_target,
)
from pipenv.utils.manifest_edits import EditRefusedError, add_requirement
from pipenv.utils.pip import (
    get_trusted_hosts,
    pip_install_deps,
)
from pipenv.utils.pipfile import ensure_pipfile
from pipenv.utils.project import ensure_project
from pipenv.utils.pylock import PylockError, PylockFile
from pipenv.utils.shell import expand_url_credentials, temp_environ

_LOGGER = logging.getLogger(__name__)


def _target_marker_environment(project, allow_global=False):
    """Build a marker environment dict reflecting the venv's Python version.

    ``dep.markers.evaluate()`` defaults to marker variables from the *currently
    running* interpreter.  When pipenv runs under a different Python than the
    virtualenv it manages (e.g. ``pipenv sync --python 3.12`` invoked by a
    system Python 3.10), evaluating markers in the host environment incorrectly
    filters out packages that actually apply to the target venv.  See #6647.

    When ``allow_global=True`` the installation target is the system interpreter
    (the same one running pipenv), so no override is needed.

    Returns a dict suitable for passing as ``environment=`` to ``Marker.evaluate``
    that overrides ``python_version`` and ``python_full_version``, or *None*
    if no override is needed (global install, venv matches host, or the venv's
    version can't be determined).
    """
    if allow_global:
        return None
    try:
        if not project.venv_locator.exists:
            return None
        venv_python = project.venv_locator._which("python")
    except Exception:
        return None
    if not venv_python:
        return None
    try:
        venv_full_version = _python_version_for_path(str(venv_python))
    except Exception:
        venv_full_version = None
    if not venv_full_version:
        return None
    running_full = (
        f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"
    )
    if venv_full_version == running_full:
        return None
    parts = venv_full_version.split(".")
    if len(parts) < 2:
        return None
    return {
        "python_version": ".".join(parts[:2]),
        "python_full_version": venv_full_version,
    }


def _uses_project_extras(project) -> bool:
    """Whether ``--extras`` selects PEP 751 optional-dependency extras."""
    if is_pyproject_backed(project):
        return True
    return not project.pipfile.exists and project.lockfile.uses_pylock


def _parse_requested_extras(raw_extras) -> tuple[str, ...]:
    if not raw_extras:
        return ()
    if isinstance(raw_extras, str):
        parsed = parse_categories(raw_extras)
    else:
        parsed = list(raw_extras)
    return tuple(dict.fromkeys(extra for extra in parsed if extra))


def _validate_requested_extras(requested, available, *, source_name):
    known = {canonicalize_name(extra) for extra in available}
    unknown = [extra for extra in requested if canonicalize_name(extra) not in known]
    if not unknown:
        return tuple(dict.fromkeys(canonicalize_name(extra) for extra in requested))
    missing = ", ".join(repr(extra) for extra in unknown)
    if available:
        avail = ", ".join(available)
        raise exceptions.PipenvUsageError(
            f"Unknown extra(s): {missing}. Available extras in {source_name}: {avail}."
        )
    raise exceptions.PipenvUsageError(
        f"Unknown extra(s): {missing}. No optional dependencies are defined in "
        f"{source_name}."
    )


def _resolve_selected_extras(project, raw_extras, *, use_pylock, skip_lock):
    """Parse and validate ``--extras`` for pyproject.toml / pylock.toml projects."""
    requested = _parse_requested_extras(raw_extras)
    if not requested or not _uses_project_extras(project):
        return ()
    if use_pylock and not skip_lock:
        path = project.lockfile.pylock_location
        try:
            pylock = PylockFile.from_path(path)
            pylock.raise_for_malformed_fields()
        except (OSError, PylockError) as e:
            raise exceptions.PipenvException(f"{path} can't be installed: {e}") from e
        return _validate_requested_extras(
            requested, pylock.extras, source_name=os.path.basename(path)
        )
    if is_pyproject_backed(project) and project.pipfile.exists:
        available = list(project.pipfile.get_optional_dependencies())
        return _validate_requested_extras(
            requested, available, source_name="pyproject.toml"
        )
    return ()


def _check_pylock_environment(project, categories, allow_global=False, extras=None):
    """Raise if ``pylock.toml`` doesn't apply to the target Python environment.

    PEP 751 requires installers to error when the lock's ``requires-python``,
    its ``environments``, or the ``requires-python`` of a package that would
    be installed excludes the environment being installed for.
    """
    path = project.lockfile.pylock_location
    environment = _target_marker_environment(project, allow_global=allow_global)
    selected_extras = {canonicalize_name(extra) for extra in (extras or ())}
    try:
        pylock = PylockFile.from_path(path)
        # Structural check first: reading extras or selecting groups
        # from a malformed lock crashes before conversion can reject it.
        pylock.raise_for_malformed_fields()
        pylock.check_environment(
            extras=selected_extras,
            dependency_groups=pylock.groups_for_categories(categories),
            environment=environment,
        )
    except (OSError, PylockError) as e:
        raise exceptions.PipenvException(f"{path} can't be installed: {e}") from e


def _should_use_no_binary(pkg_name, extra_pip_args):
    """Return True if --no-binary should be recorded in the Pipfile for pkg_name.

    Checks both ``extra_pip_args`` (e.g. ``["--no-binary", "cartopy"]``) and the
    ``PIP_NO_BINARY`` environment variable (e.g. ``PIP_NO_BINARY=cartopy``).
    """
    if not pkg_name:
        return False

    # Normalise the name the same way pip does internally so that
    # "Cartopy", "cartopy", and "cartopy" all match.
    def _normalise(name):
        return name.lower().replace("-", "_").replace(".", "_")

    pkg_norm = _normalise(pkg_name)

    def _name_matches(value):
        """Return True if value is ':all:' or contains pkg_name."""
        if value.strip() == ":all:":
            return True
        return any(
            _normalise(part.strip()) == pkg_norm
            for part in value.split(",")
            if part.strip()
        )

    # Check extra_pip_args
    if extra_pip_args:
        i = 0
        while i < len(extra_pip_args):
            arg = extra_pip_args[i]
            if arg == "--no-binary" and i + 1 < len(extra_pip_args):
                if _name_matches(extra_pip_args[i + 1]):
                    return True
                i += 2
            elif arg.startswith("--no-binary="):
                val = arg.split("=", 1)[1]
                if _name_matches(val):
                    return True
                i += 1
            else:
                i += 1

    # Check PIP_NO_BINARY environment variable
    pip_no_binary = os.environ.get("PIP_NO_BINARY", "")
    if pip_no_binary and _name_matches(pip_no_binary):
        return True

    return False


def _split_config_settings_pip_args(config_settings, extra_pip_args):
    """Separate package build settings from generic pip arguments.

    ``--config-settings`` is a per-package build option. Keep it separate
    from the generic passthrough arguments so it can be recorded in the
    package's Pipfile entry and replayed on later installs. Returning the
    remaining arguments prevents legacy ``--extra-pip-args`` forms from
    leaking the setting into every package in a later install phase.
    """
    pip_args = []
    passthrough_args = []
    for setting in config_settings or ():
        pip_args.extend(("--config-settings", setting))

    args = list(extra_pip_args or ())
    index = 0
    while index < len(args):
        arg = args[index]
        if arg == "--config-settings" and index + 1 < len(args):
            pip_args.extend((arg, args[index + 1]))
            index += 2
        elif arg.startswith("--config-settings="):
            pip_args.extend(("--config-settings", arg.split("=", 1)[1]))
            index += 1
        else:
            passthrough_args.append(arg)
            index += 1
    return pip_args, passthrough_args


def _config_settings_pip_args(config_settings, extra_pip_args):
    """Return normalized pip arguments for package build settings."""
    pip_args, _ = _split_config_settings_pip_args(config_settings, extra_pip_args)
    return pip_args


def _pip_args_for_dependency(dependency, lockfile_section, pip_line=None):
    """Read reproducible, package-scoped pip arguments from a lock entry."""
    dependency_name = getattr(dependency, "name", None)

    def normalize(name):
        return str(name).lower().replace("-", "_").replace(".", "_")

    normalized_dependency_name = normalize(dependency_name) if dependency_name else None
    for package_name, entry in lockfile_section.items():
        matches_name = normalized_dependency_name and (
            normalize(package_name) == normalized_dependency_name
        )
        matches_requirement = False
        if not matches_name and pip_line and isinstance(entry, dict):
            # The install line is built with hashes and markers (see
            # ``Lockfile.get_requirements``), so match either form.
            matches_requirement = any(
                requirement_from_lockfile(
                    package_name,
                    Lockfile.pip_entry(entry) if specified else entry,
                    include_hashes=specified,
                    include_markers=specified,
                )
                == pip_line
                for specified in (False, True)
            )
        if not (matches_name or matches_requirement):
            continue
        if not isinstance(entry, dict):
            return ()
        pip_args = entry.get("pip_args", ())
        if isinstance(pip_args, str):
            pip_args = (pip_args,)
        if isinstance(pip_args, (list, tuple)) and all(
            isinstance(arg, str) for arg in pip_args
        ):
            return tuple(pip_args)
        return ()
    return ()


def handle_new_packages(
    project,
    ctx: RoutineContext,
    *,
    perform_upgrades: bool = True,
):
    """Add user-requested packages to the Pipfile and optionally upgrade.

    Per T_C.6: consumes :class:`RoutineContext` for the bundled inputs
    (packages, editables, dev/pre/system/index/extra_pip_args/etc.).
    ``perform_upgrades`` stays as a per-call kwarg because it is a
    call-site intent flag (``do_install`` flips it off when
    ``skip_lock`` is set), not a property of the user's CLI invocation.
    """
    from pipenv.routines.update import do_update

    sel = ctx.package_selection
    target = ctx.target_env
    policy = ctx.install_policy
    exec_opts = ctx.execution_options

    packages = list(sel.packages) if sel.packages else []
    editable_packages = list(sel.editable_packages) if sel.editable_packages else []
    pipfile_categories = list(sel.categories) if sel.categories else []
    extra_pip_args = list(exec_opts.extra_pip_args) if exec_opts.extra_pip_args else []
    package_pip_args, extra_pip_args = _split_config_settings_pip_args(
        getattr(exec_opts, "config_settings", ()), extra_pip_args
    )
    index = sel.index
    pyproject_backed = is_pyproject_backed(project)
    manifest_path = Path(project.pipfile.location) if pyproject_backed else None
    pyproject_targets = (
        edit_targets(project, groups=sel.groups, optionals=sel.optionals, dev=sel.dev)
        if pyproject_backed
        else None
    )

    new_packages = []
    if packages or editable_packages:
        pkg_list = packages + [
            f"-e {normalize_editable_path_for_pip(pkg)}" for pkg in editable_packages
        ]

        for pkg_line in pkg_list:
            console.print(
                f"Installing {pkg_line}...",
                style="bold green",
                markup=False,
                emoji=False,
            )
            with temp_environ():
                if not target.system:
                    os.environ["PIP_USER"] = "0"
                    if "PYTHONHOME" in os.environ:
                        del os.environ["PYTHONHOME"]

                try:
                    pkg_requirement, _ = expansive_install_req_from_line(
                        pkg_line, expand_env=True
                    )
                    index_name = default_index = None
                    if index:
                        source = project.sources.get_index_by_name(index)
                        default_index = project.sources.get_default_index()["name"]
                        if source:
                            index_name = source["name"]
                        else:
                            index_name = add_index_to_pipfile_with_trust_check(
                                project, index
                            )
                        if index_name != default_index:
                            pkg_requirement.index = index_name
                except ValueError as e:
                    err.print(f"WARNING: {e}", style="red", markup=False, emoji=False)
                    err.print(
                        environments.PIPENV_SPINNER_FAIL_TEXT.format(
                            "Installation Failed"
                        )
                    )
                    sys.exit(1)

                try:
                    no_binary = _should_use_no_binary(
                        pkg_requirement.name if pkg_requirement else None,
                        extra_pip_args,
                    )
                    if pyproject_backed:
                        try:
                            line = requirement_line(pkg_line)
                        except EditRefusedError as exc:
                            err.print(str(exc))
                            sys.exit(2)

                        def edit(
                            target,
                            preview,
                            line=line,
                            index=index_name,
                            default_index=default_index,
                        ):
                            return add_requirement(
                                manifest_path,
                                line,
                                target,
                                index=index,
                                default_index=default_index,
                                preview=preview,
                            )

                        results = run_edit(lambda: apply_edits(pyproject_targets, edit))
                        print_results(results)
                        normalized_name = requirement_name(line)
                        assert pyproject_targets is not None
                        for tgt, result in zip(pyproject_targets, results, strict=True):
                            if result.changed:
                                new_packages.append(
                                    (normalized_name, tgt.name or "project")
                                )
                    elif pipfile_categories:
                        for category in pipfile_categories:
                            added, cat, normalized_name = project.pipfile.add_package(
                                pkg_requirement,
                                pkg_line,
                                sel.dev,
                                category,
                                no_binary=no_binary,
                                pip_args=package_pip_args or None,
                            )
                            if added:
                                new_packages.append((normalized_name, cat))
                    else:
                        added, cat, normalized_name = project.pipfile.add_package(
                            pkg_requirement,
                            pkg_line,
                            sel.dev,
                            no_binary=no_binary,
                            pip_args=package_pip_args or None,
                        )
                        if added:
                            new_packages.append((normalized_name, cat))
                except PackageNameError as exc:
                    err.print(str(exc), style="bold red", markup=False, emoji=False)
                    sys.exit(1)
                except ValueError:
                    import traceback

                    err.print(
                        f"Error: {traceback.format_exc()}",
                        style="bold red",
                        markup=False,
                        emoji=False,
                    )
                    err.print(
                        environments.PIPENV_SPINNER_FAIL_TEXT.format(
                            "Failed adding package to Pipfile"
                        )
                    )

                console.print(
                    environments.PIPENV_SPINNER_OK_TEXT.format("Installation Succeeded")
                )

        # Update project settings with pre-release preference.
        if policy.pre:
            project.settings.update({"allow_prereleases": policy.pre})

    # Use the update routine for new packages
    if perform_upgrades and (packages or editable_packages):
        # Post T_C.8 ``do_update`` consumes ``RoutineContext``. Build
        # a context that mirrors the pre-migration kwargs verbatim
        # (dev / pre / packages / editables / pypi_mirror / index /
        # extra_pip_args / categories) so the post-install upgrade
        # pass behaves identically.
        update_ctx = RoutineContext.from_cli(
            pypi_mirror=target.pypi_mirror,
            pre=policy.pre,
            packages=tuple(packages),
            editable_packages=tuple(editable_packages),
            categories=tuple(pipfile_categories),
            dev=sel.dev,
            index=index,
            resolver=exec_opts.resolver,
            extra_pip_args=tuple(extra_pip_args),
            groups=tuple(sel.groups),
            optionals=tuple(sel.optionals),
        )
        # On failure, do_install restores the Pipfile from its snapshot.
        do_update(project, update_ctx)
        return new_packages, True

    return new_packages, False


def _lockfile_display_name(project) -> str:
    """Return the user-facing name of the lockfile in use."""
    if project.lockfile.uses_pylock:
        return os.path.basename(project.lockfile.pylock_location or "pylock.toml")
    return "Pipfile.lock"


def handle_lockfile(project, ctx: RoutineContext):
    """Handle the lockfile, updating if necessary.

    Per T_C.6: consumes :class:`RoutineContext` for the bundled inputs
    (packages, install-policy flags, target-env flags). Per T_C.7,
    ``handle_outdated_lockfile`` and ``handle_missing_lockfile`` are
    now on ``RoutineContext`` too; only the call-state strings
    (``old_hash`` / ``new_hash``) remain as direct args.
    """
    sel = ctx.package_selection
    target = ctx.target_env
    policy = ctx.install_policy

    packages = list(sel.packages) if sel.packages else []

    if (
        (project.lockfile.any_exists and not policy.ignore_pipfile)
        and not policy.skip_lock
        and not packages
    ):
        if project.lockfile.uses_pylock:
            try:
                old_hash = project.lockfile.pylock_pipfile_hash
            except (OSError, PylockError) as exc:
                # An unreadable pylock.toml cannot be verified. Abort under
                # ``--deploy`` instead of overwriting or installing from it;
                # a normal install re-locks and repairs it.
                if policy.deploy:
                    console.print(
                        f"Your {_lockfile_display_name(project)} is corrupt"
                        f" or unreadable ({exc}).",
                        style="red",
                        markup=False,
                    )
                    raise exceptions.DeployException from exc
                handle_missing_lockfile(project, ctx)
                return
            if old_hash is None:
                if policy.deploy:
                    err.print(
                        f"{_lockfile_display_name(project)} has no recorded Pipfile hash. "
                        "Proceeding without checking for Pipfile changes.",
                        style="yellow",
                        markup=False,
                    )
                    return
                handle_missing_lockfile(project, ctx)
                return
        else:
            old_hash = project.lockfile.hash()
        new_hash = project.pipfile.calculate_hash()
        if new_hash != old_hash:
            if policy.deploy:
                lockfile_name = _lockfile_display_name(project)
                console.print(
                    f"Your {lockfile_name} ({old_hash}) is out of date."
                    f" Expected: ({new_hash}).",
                    style="red",
                )
                raise exceptions.DeployException
            elif not target.system:
                handle_outdated_lockfile(
                    project,
                    ctx,
                    old_hash=old_hash,
                    new_hash=new_hash,
                )
        elif policy.deploy and not project.lockfile.uses_pylock:
            from pipenv.utils.deploy_validation import lock_conflicts_with_manifest

            reason = lock_conflicts_with_manifest(
                project, project.lockfile.load_primary(repair=False)
            )
            if reason:
                err.print(f"Cannot deploy: {reason}.", style="red")
                raise exceptions.DeployException
    elif not project.lockfile.any_exists and not policy.skip_lock:
        handle_missing_lockfile(project, ctx)


def handle_outdated_lockfile(
    project,
    ctx: RoutineContext,
    *,
    old_hash,
    new_hash,
):
    """Handle an outdated lockfile.

    Per T_C.7: consumes :class:`RoutineContext` for target-env / policy
    flags. ``old_hash`` and ``new_hash`` stay as call-state strings
    (see design doc section 3, "other" group).
    """
    target = ctx.target_env
    policy = ctx.install_policy
    lockfile_name = _lockfile_display_name(project)

    if (target.system or target.allow_global) and not (project.s.PIPENV_VIRTUALENV):
        err.print(
            f"{lockfile_name} ({old_hash}) out of date, but installation uses"
            f" --system so re-building lockfile must happen in isolation."
            f" Please rebuild lockfile in a virtualenv. Continuing anyway...",
            style="yellow",
        )
    else:
        if old_hash:
            msg = "{0} ({1}) out of date: run `pipenv lock` to update to ({2})..."
        else:
            msg = "{0} is corrupt, replaced with ({2})..."
        err.print(
            msg.format(lockfile_name, old_hash, new_hash),
            style="bold yellow",
        )
        if not policy.skip_lock:
            # do_lock honours ctx.execution_options.write (defaults True).
            # Drop the categories selection so the lock spans every
            # configured Pipfile section, matching the pre-T_C.9 call
            # that passed ``categories=None`` explicitly.
            lock_ctx = replace(
                ctx,
                package_selection=replace(ctx.package_selection, categories=()),
            )
            do_lock(project, lock_ctx)


def handle_missing_lockfile(project, ctx: RoutineContext):
    """Handle a missing lockfile by creating one.

    Per T_C.7: consumes :class:`RoutineContext` for the bundled
    target-env / install-policy flags.
    """
    target = ctx.target_env

    if (target.system or target.allow_global) and not project.s.PIPENV_VIRTUALENV:
        raise exceptions.PipenvOptionsError(
            "--system",
            "--system is intended to be used for Pipfile installation, "
            "not installation of specific packages. Aborting.\n"
            "See also: --deploy flag.",
        )
    else:
        if not project.s.is_quiet():
            if project.lockfile.uses_pylock:
                err.print(
                    f"Re-locking because {_lockfile_display_name(project)} could not be verified.",
                    style="bold",
                    markup=False,
                )
            else:
                err.print("Pipfile.lock not found, creating...", style="bold")
        # do_lock honours ctx.execution_options.write (defaults True).
        # The pre-T_C.9 call here omitted ``categories`` so the lock
        # spans every configured Pipfile section; ensure ctx mirrors
        # that by clearing any category selection from the parent ctx.
        lock_ctx = replace(
            ctx,
            package_selection=replace(ctx.package_selection, categories=()),
        )
        do_lock(project, lock_ctx)


def _read_lock_bytes(path: Path) -> bytes | None:
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None


def snapshot_locks(project) -> dict[Path, bytes | None]:
    """Return the bytes of each lock file that a lock write replaces."""
    lock_paths = [Path(project.lockfile.location)]
    if project.settings.use_pylock:
        lock_paths.append(Path(project.lockfile.pylock_output_path))
    return {path: _read_lock_bytes(path) for path in lock_paths}


def restore_project_files(
    project, pipfile_snapshot, lock_snapshots, *, published=None
) -> None:
    """Put the Pipfile and the lock files back after a failed command."""
    try:
        project.pipfile.restore(pipfile_snapshot)
    except OSError as error:
        _LOGGER.warning("Could not restore the Pipfile: %s", error)
    except exceptions.PipenvException as error:
        # Somebody else saved it just now. Keep that, and the lock files with it.
        project.pipfile.keeps_edit = True
        _LOGGER.warning("Could not restore the Pipfile: %s", error)
        return
    for path, content in lock_snapshots.items():
        try:
            current = _read_lock_bytes(path)
            if published is not None and (
                path not in published or current != published[path]
            ):
                continue
            if current == content:
                continue
            if content is None:
                resolve_write_target(path).unlink(missing_ok=True)
            else:
                with atomic_open_for_write(path, binary=True) as f:
                    f.write(content)
        except OSError as error:
            _LOGGER.warning("Could not restore %s: %s", path, error)


@contextmanager
def restore_files_on_failure(project, *, skip_lock=False):
    """Put the Pipfile and the lock files back if the block does not finish.

    If something else saved the Pipfile meanwhile, leave all of them: the snapshot
    does not have that edit. Leave them too if pylock.toml could not be generated or
    written: the error can say to run `pipenv lock`, which needs the new entry.
    """
    pipfile_snapshot = project.pipfile.snapshot()
    lock_snapshots = {} if skip_lock else snapshot_locks(project)
    project.lockfile.published = {}
    project.pipfile.guard_writes = True
    project.pipfile.keeps_edit = False
    try:
        yield
    except BaseException as error:
        if isinstance(error, SystemExit) and isinstance(error.__context__, PylockError):
            raise
        edited = False
        # A failed read must not prevent the rollback.
        with suppress(OSError):
            edited = project.pipfile.edited_since_snapshot()
        if edited:
            project.pipfile.keeps_edit = True
            _LOGGER.warning(
                "The Pipfile was edited while pipenv was running, so pipenv did not "
                "restore it or the lock file. Check the Pipfile before you run "
                "pipenv lock."
            )
        else:
            restore_project_files(
                project,
                pipfile_snapshot,
                lock_snapshots,
                published=project.lockfile.published,
            )
        raise
    finally:
        project.pipfile.guard_writes = False
        project.lockfile.published = None


def _is_project_path(project, path, root):
    # Relative to the invocation directory, before Project changed cwd. A URL or
    # a path with extras does not exist as a path.
    try:
        return project.path_to(path).resolve(strict=True) == root
    except (OSError, RuntimeError, ValueError):
        return False


def _install_editable_project(project, ctx, root, requirements_dir):
    console.print(
        f"Installing -e {root}...", style="bold green", markup=False, emoji=False
    )
    target = ctx.target_env
    opts = ctx.execution_options
    sources = get_source_list(
        project,
        index=ctx.package_selection.index,
        trusted_hosts=get_trusted_hosts(),
        pypi_mirror=target.pypi_mirror,
        lockfile_sources=_pipfile_install_sources(project)
        if project.lockfile.pylock_exists
        else None,
    )
    package_pip_args, pip_args = _split_config_settings_pip_args(
        opts.config_settings, opts.extra_pip_args
    )
    pip_args.extend(f"--config-settings={setting}" for setting in package_pip_args[1::2])
    install_ctx = replace(
        ctx,
        execution_options=replace(
            opts, ignore_hashes=True, no_deps=True, extra_pip_args=pip_args
        ),
    )
    batch_install_iteration(
        project,
        install_ctx,
        [],
        sources,
        queue.Queue(),
        requirements_dir,
        editable_project=root.as_uri(),
    )


def do_install(project, ctx: RoutineContext) -> None:
    """Install user-requested packages and/or apply the Pipfile.

    Consumes a :class:`~pipenv.routines.context.RoutineContext` per the
    design doc (``docs/dev/initiative-c-design.md`` sections 2 and 6).
    Post T_C.7, every helper in this module is also on ``RoutineContext``.
    """
    pyproject_backed = is_pyproject_backed(project)
    validate_selection(
        "install",
        groups=ctx.package_selection.groups,
        optionals=ctx.package_selection.optionals,
        dev=ctx.package_selection.dev,
        extras=ctx.package_selection.extras,
        pyproject_backed=pyproject_backed,
    )
    requirements_directory = fileutils.create_tracked_tempdir(
        suffix="-requirements", prefix="pipenv-"
    )
    warnings.filterwarnings("ignore", category=ResourceWarning)

    # Normalize editable paths up front and fold them back into the
    # context so downstream readers see the canonicalised values.
    pkg_sel = ctx.package_selection
    editable_normalized = tuple(
        normalize_editable_path_for_pip(p) for p in pkg_sel.editable_packages if p
    )
    editable_root = None
    if pyproject_backed and editable_normalized:
        root = Path(project.pipfile.location).parent.resolve()
        remaining = tuple(
            p for p in editable_normalized if not _is_project_path(project, p, root)
        )
        if remaining != editable_normalized:
            try:
                manifest = tomllib.loads(project.pipfile.read())
            except ValueError as exc:
                raise exceptions.PipenvUsageError(
                    f"Invalid {project.pipfile.location}: {exc}"
                ) from exc
            if isinstance(manifest.get("project"), dict):
                editable_root = root
                editable_normalized = remaining
    ctx = replace(
        ctx,
        package_selection=replace(pkg_sel, editable_packages=editable_normalized),
    )
    if (
        editable_root is not None
        and pkg_sel.optionals
        and not ctx.package_selection.package_args
    ):
        raise exceptions.PipenvUsageError(
            "--optional chooses where to record packages. "
            f"Use --extras {pkg_sel.optionals[0]} to install an extra."
        )

    categories = pkg_sel.categories
    if (
        pyproject_backed
        and ctx.package_selection.package_args
        and not ctx.install_policy.deploy
    ):
        groups = category_groups(
            categories,
            groups=pkg_sel.groups,
            optionals=pkg_sel.optionals,
            dev=pkg_sel.dev,
        )
        pkg_sel = replace(ctx.package_selection, groups=groups)
        ctx = replace(ctx, package_selection=pkg_sel)
    if pyproject_backed and (pkg_sel.groups or not categories):
        targets = edit_targets(
            project, groups=pkg_sel.groups, optionals=pkg_sel.optionals, dev=pkg_sel.dev
        )
        categories = tuple(group_categories(targets))
    if not categories:
        categories = ("dev-packages",) if pkg_sel.dev else ("packages",)
    ctx = replace(
        ctx, package_selection=replace(ctx.package_selection, categories=categories)
    )

    # Local working copies of the flags / selections used below.
    target = ctx.target_env
    policy = ctx.install_policy
    sel = ctx.package_selection

    pipfile_categories = list(sel.categories)

    adding_packages = bool(sel.package_args) and not policy.deploy
    lock_snapshots = {}
    pipfile_snapshot = None
    restore_pipfile = adding_packages
    if adding_packages or sel.requirementstxt:
        # Setup can create the Pipfile and the first lock before the upgrade
        # or the import.
        pipfile_snapshot = project.pipfile.snapshot()
    if adding_packages and not policy.skip_lock:
        lock_snapshots = snapshot_locks(project)

    try:
        # A requirements import can wait for a download, so keep what others save.
        with (
            restore_files_on_failure(project, skip_lock=policy.skip_lock)
            if sel.requirementstxt and not adding_packages
            else nullcontext()
        ):
            with span(
                "project",
                reason="disabled" if target.system else "reuse",
            ):
                ensure_project(
                    project,
                    python=target.python,
                    system=target.system,
                    warn=True,
                    deploy=policy.deploy,
                    skip_requirements=False,
                    pypi_mirror=target.pypi_mirror,
                    site_packages=target.site_packages,
                    pipfile_categories=pipfile_categories,
                    lockfile_only=policy.ignore_pipfile,
                )

            do_install_validations(project, ctx, requirements_directory)
            if (
                pyproject_backed
                and sel.extras
                and project.pipfile.exists
                and not policy.deploy
                and not policy.ignore_pipfile
            ):
                _validate_requested_extras(
                    _parse_requested_extras(sel.extras),
                    project.pipfile.get_optional_dependency_names(),
                    source_name="pyproject.toml",
                )
            do_init(project, ctx)

            if not adding_packages and not sel.requirementstxt:
                # Keep the existing Pipfile rollback boundary for plain installs.
                pipfile_snapshot = project.pipfile.snapshot()
                restore_pipfile = True

            if not policy.deploy:
                handle_new_packages(
                    project,
                    ctx,
                    perform_upgrades=not policy.skip_lock,
                )
            # When --dev was requested, install both default and dev categories
            # from the Pipfile (the historical do_install behaviour), and any
            # other selected category.
            install_categories = tuple(pipfile_categories)
            if sel.dev:
                install_categories = tuple(
                    dict.fromkeys(("packages", "dev-packages", *install_categories))
                )
            elif editable_root is not None:
                install_categories = tuple(
                    dict.fromkeys(("packages", *install_categories))
                )
            deps_ctx = replace(
                ctx,
                package_selection=replace(
                    ctx.package_selection, categories=install_categories
                ),
            )
            do_install_dependencies(project, deps_ctx, requirements_directory)
            if editable_root is not None:
                _install_editable_project(
                    project, deps_ctx, editable_root, requirements_directory
                )
    except BaseException as exc:
        if isinstance(exc, SystemExit) and exc.code in (None, 0):
            raise
        if (
            sel.requirementstxt
            and not pipfile_snapshot
            and isinstance(
                exc,
                (exceptions.RequirementsConflictError, exceptions.RequirementsIndexError),
            )
        ):
            # Don't leave a new Pipfile without the requirements.
            restore_pipfile = True
        # do_update leaves the files alone when the Pipfile was edited meanwhile.
        if restore_pipfile and project.pipfile.keeps_edit is not True:
            restore_project_files(project, pipfile_snapshot, lock_snapshots)
        raise

    sys.exit(0)


def do_install_validations(
    project,
    ctx: RoutineContext,
    requirements_directory,
):
    """Validate Pipfile / lockfile presence and process a requirements file.

    Per T_C.7: consumes :class:`RoutineContext` for the bundled user-facing
    inputs (packages, dev/pre/deploy/skip_lock/system flags, categories,
    requirementstxt). ``requirements_directory`` stays as a per-call arg
    because it is a runtime-created temp dir, not a user input.
    """
    sel = ctx.package_selection
    target = ctx.target_env
    policy = ctx.install_policy

    package_args = list(sel.package_args)
    categories = list(sel.categories) if sel.categories else []
    requirementstxt = sel.requirementstxt

    # Don't attempt to install develop and default packages if Pipfile is missing
    if not project.pipfile.exists and not (package_args or sel.dev):
        if not (policy.ignore_pipfile or policy.deploy):
            raise exceptions.PipfileNotFound(project.path_to("Pipfile"))
        elif (
            (policy.skip_lock and policy.deploy) or policy.ignore_pipfile
        ) and not project.lockfile.any_exists:
            raise exceptions.LockfileNotFound(project.path_to("Pipfile.lock"))
    # NOTE: The pre-context implementation loaded ``allow_prereleases``
    # from ``project.settings`` into a local ``pre`` variable here, but the
    # value was never consumed further inside this validator. Downstream
    # helpers re-read ``project.settings`` themselves, so the dead read is
    # omitted in the context-based signature.
    # file:// is a valid index/source URL but isn't something to fetch
    # over the network the way an http(s) requirements.txt URL is -
    # convert it to a local filesystem path so project.path_to() below
    # resolves it correctly instead of treating the literal "file:///..."
    # string as a relative path.
    if requirementstxt and fileutils.is_file_url(requirementstxt):
        requirementstxt = str(fileutils.url_to_path(requirementstxt))
    remote = requirementstxt and is_valid_url(requirementstxt)
    if "default" in categories:
        raise exceptions.PipenvUsageError(
            message="Cannot install to category `default`-- did you mean `packages`?"
        )
    if "develop" in categories:
        raise exceptions.PipenvUsageError(
            message="Cannot install to category `develop`-- did you mean `dev-packages`?"
        )
    # Automatically use an activated virtualenv.
    system = target.system
    if project.s.PIPENV_USE_SYSTEM:
        system = True
    if system:
        project.s.PIPENV_USE_SYSTEM = True
        os.environ["PIPENV_USE_SYSTEM"] = "1"
    # Check if the file is remote or not
    if remote:
        err.print(
            "Remote requirements file provided! Downloading...",
            style="bold",
        )
        # Close the file before download_file() opens it by name (Windows
        # doesn't allow that while it is open) and keep it for
        # import_requirements(); requirements_directory is removed at exit.
        with NamedTemporaryFile(
            prefix="pipenv-",
            suffix="-requirement.txt",
            dir=requirements_directory,
            delete=False,
        ) as fd:
            temp_reqs = fd.name
        requirements_url = requirementstxt
        # Download requirements file
        try:
            download_file(requirements_url, temp_reqs, project.s.PIPENV_MAX_RETRIES)
        except OSError:
            os.unlink(temp_reqs)
            err.print(
                f"Unable to find requirements file at {requirements_url}.",
                style="red",
                markup=False,
                emoji=False,
            )
            sys.exit(1)
        # Replace the url with the temporary requirements file
        requirementstxt = temp_reqs
    if requirementstxt:
        error, traceback = None, None
        err.print(
            "Requirements file provided! Importing into Pipfile...",
            style="bold",
        )
        try:
            with span("import"):
                import_requirements(
                    project,
                    r=project.path_to(requirementstxt),
                    dev=sel.dev,
                    categories=categories,
                )
        except (UnicodeDecodeError, PipError) as e:
            # Don't print the temp file path if remote since it will be deleted.
            req_path = project.path_to(requirementstxt)
            error = f"Unexpected syntax in {req_path}. Are you sure this is a requirements.txt style file?"
            traceback = e
        except AssertionError as e:
            error = (
                "Requirements file doesn't appear to exist. Please ensure the file exists in your "
                "project directory or you provided the correct path."
            )
            traceback = e
        finally:
            if error and traceback:
                console.print(error, style="red", markup=False, emoji=False)
                err.print(str(traceback), style="yellow", markup=False, emoji=False)
                sys.exit(1)


def _pipfile_install_sources(project):
    return [
        project.sources.populate_source(source)
        for source in project.sources.pipfile_sources(apply_mirror=False)
    ]


def install_build_system_packages(
    project,
    allow_global=False,
    pypi_mirror=None,
    requirements_dir=None,
):
    """Install packages specified in [build-system].requires from the Pipfile.

    These packages are installed before any other packages are resolved or installed,
    so they are available when building packages that import non-standard tools in
    their setup.py (e.g. custom setuptools wrappers).

    Example Pipfile::

        [build-system]
        requires = ["stwrapper", "setuptools>=40.8.0", "wheel"]

    :param project: The pipenv project instance.
    :param allow_global: Whether to use the global Python environment.
    :param pypi_mirror: Optional PyPI mirror URL.
    :param requirements_dir: Optional temporary directory for requirements files.
    """
    build_requires = project.pipfile.build_requires
    if not build_requires:
        return

    if not requirements_dir:
        requirements_dir = fileutils.create_tracked_tempdir(
            suffix="-requirements", prefix="pipenv-"
        )

    if not project.s.is_quiet():
        err.print(
            "Installing \\[build-system] dependencies...",
            style="bold",
        )

    sources = get_source_list(
        project,
        index=None,
        extra_indexes=None,
        trusted_hosts=get_trusted_hosts(),
        pypi_mirror=pypi_mirror,
        lockfile_sources=_pipfile_install_sources(project)
        if project.lockfile.pylock_exists
        else None,
    )

    procs: queue.Queue = queue.Queue(maxsize=1)
    cmds = pip_install_deps(
        project,
        deps=build_requires,
        sources=sources,
        allow_global=allow_global,
        ignore_hashes=True,  # Build deps are not hashed
        no_deps=False,
        requirements_dir=requirements_dir,
        use_pep517=True,
        extra_pip_args=None,
    )

    for c in cmds:
        procs.put(c)
        _cleanup_procs(project, procs)


def do_install_dependencies(
    project,
    ctx: RoutineContext,
    requirements_dir,
):
    """
    Executes the installation functionality.

    Per T_C.7: consumes :class:`RoutineContext` for the bundled user-facing
    inputs (dev / categories / bare / allow_global / pypi_mirror /
    extra_pip_args / skip_lock / ignore_hashes). ``requirements_dir`` is
    a runtime-created temp dir, so it stays as a per-call arg.
    """
    sel = ctx.package_selection
    target = ctx.target_env
    policy = ctx.install_policy
    exec_opts = ctx.execution_options

    # Install any build-system packages first so they are available when
    # building packages that use non-standard setup.py tooling.
    install_build_system_packages(
        project,
        allow_global=target.allow_global,
        pypi_mirror=target.pypi_mirror,
        requirements_dir=requirements_dir,
    )
    procs: queue.Queue = queue.Queue(maxsize=1)
    categories = list(sel.categories) if sel.categories else []
    if not categories:
        if sel.dev:
            categories = ["packages", "dev-packages"]
        else:
            categories = ["packages"]

    has_pylock = project.lockfile.pylock_exists
    use_pylock = not policy.skip_lock and project.lockfile.uses_pylock
    selected_extras = _resolve_selected_extras(
        project, sel.extras, use_pylock=use_pylock, skip_lock=policy.skip_lock
    )
    if selected_extras and "packages" not in categories:
        categories.insert(0, "packages")
    if use_pylock:
        _check_pylock_environment(
            project,
            categories,
            allow_global=target.allow_global,
            extras=selected_extras,
        )

    # ``skip_lock`` implicitly forces ``ignore_hashes`` ON (you cannot hash
    # packages you never resolved). Compute the effective flag locally so
    # the frozen ``ctx`` is not mutated mid-loop.
    effective_ignore_hashes = exec_opts.ignore_hashes or policy.skip_lock

    for pipfile_category in categories:
        lockfile: Any = None
        pipfile: Any = None
        lockfile_sources = None
        if policy.skip_lock:
            if not exec_opts.bare and not project.s.is_quiet():
                console.print("Installing dependencies from Pipfile...", style="bold")
            pipfile = project.pipfile.get_section(pipfile_category)
            if (
                pipfile_category == "packages"
                and selected_extras
                and is_pyproject_backed(project)
            ):
                from pipenv.utils.project_formats import combine_default_and_extras

                all_extras = project.pipfile.get_optional_dependencies()
                chosen_extras = {
                    extra: all_extras[extra]
                    for extra in selected_extras
                    if extra in all_extras
                }
                pipfile = combine_default_and_extras(pipfile, chosen_extras)
            if has_pylock:
                lockfile_sources = _pipfile_install_sources(project)
        else:
            try:
                lockfile = project.get_or_create_lockfile(
                    categories=categories,
                    extras=selected_extras or None,
                )
            except PylockError as e:
                # Conversion of a malformed pylock.toml must surface as
                # a CLI error naming the field, not a traceback.
                path = project.lockfile.pylock_location or "pylock.toml"
                raise exceptions.PipenvException(f"{path} can't be installed: {e}") from e
            if use_pylock:
                lockfile_sources = lockfile["_meta"]["sources"]
            elif has_pylock:
                # Read sources from the same legacy lockfile that supplied the requirements.
                lockfile_sources = [
                    {**source, "url": expand_url_credentials(source["url"])}
                    for source in lockfile["_meta"].get("sources", [])
                ] or _pipfile_install_sources(project)
            if not exec_opts.bare and not project.s.is_quiet():
                lockfile_category = get_lockfile_section_using_pipfile_category(
                    pipfile_category
                )
                lockfile_type = "pylock.toml" if use_pylock else "Pipfile.lock"
                lockfile_hash = lockfile["_meta"].get("hash", {}).get("sha256", "") or ""
                hash_suffix = f"({lockfile_hash[-6:]})" if lockfile_hash else ""
                console.print(
                    f"Installing dependencies from {lockfile_type} "
                    f"\\[{lockfile_category}]{hash_suffix}...",
                    style="bold",
                )
        if policy.skip_lock:
            deps_list = []
            for req_name, pipfile_entry in pipfile.items():
                install_req, _, req_line = install_req_from_pipfile(
                    req_name, pipfile_entry
                )
                deps_list.append(
                    (
                        install_req,
                        req_line,
                    )
                )
        else:
            lockfile_category = get_lockfile_section_using_pipfile_category(
                pipfile_category
            )
            deps_list = list(
                lockfile.get_requirements(
                    dev=sel.dev, only=False, categories=[lockfile_category]
                )
            )
        editable_or_vcs_deps = [
            (dep, pip_line) for dep, pip_line in deps_list if (dep.link and dep.editable)
        ]
        normal_deps = [
            (dep, pip_line)
            for dep, pip_line in deps_list
            if not (dep.link and dep.editable)
        ]

        # Fold the call-site overrides (sequential_deps, effective
        # ignore_hashes, no_deps derived from policy.skip_lock) back into
        # a per-iteration ctx for batch_install.
        iter_ctx = replace(
            ctx,
            install_policy=replace(policy, skip_lock=policy.skip_lock),
            execution_options=replace(
                exec_opts,
                ignore_hashes=effective_ignore_hashes,
                no_deps=not policy.skip_lock,
            ),
        )

        if policy.skip_lock:
            lockfile_section = pipfile
        else:
            lockfile_category = get_lockfile_section_using_pipfile_category(
                pipfile_category
            )
            lockfile_section = lockfile[lockfile_category]
        batch_install(
            project,
            iter_ctx,
            normal_deps,
            lockfile_section,
            procs,
            requirements_dir,
            sequential_deps=editable_or_vcs_deps,
            lockfile_sources=lockfile_sources,
        )

        if not procs.empty():
            _cleanup_procs(project, procs)


@traced("pip")
def batch_install_iteration(
    project,
    ctx: RoutineContext,
    deps_to_install,
    sources,
    procs,
    requirements_dir,
    *,
    editable_project=None,
):
    """Run a single pip-install iteration for a batch of deps.

    Per T_C.7: consumes :class:`RoutineContext` for the install flags
    (``allow_global`` / ``no_deps`` / ``ignore_hashes`` / ``extra_pip_args``).
    The data-flow args (``deps_to_install``, ``sources``, ``procs``,
    ``requirements_dir``) are call-state. ``editable_project`` selects a direct
    editable install for the current project.

    TODO(swarm): Design doc section 3 names a future ``BatchInstall``
    object to bundle these call-state args. Out of scope for T_C.7
    (T_C.4 sign-off deferred richer per-routine operation types).
    """
    target = ctx.target_env
    exec_opts = ctx.execution_options

    with temp_environ():
        if not target.allow_global:
            os.environ["PIP_USER"] = "0"
            if "PYTHONHOME" in os.environ:
                del os.environ["PYTHONHOME"]
        if "GIT_CONFIG" in os.environ:
            del os.environ["GIT_CONFIG"]
        cmds = pip_install_deps(
            project,
            deps=deps_to_install,
            sources=sources,
            allow_global=target.allow_global,
            ignore_hashes=exec_opts.ignore_hashes,
            no_deps=exec_opts.no_deps,
            requirements_dir=requirements_dir,
            use_pep517=True,
            extra_pip_args=list(exec_opts.extra_pip_args)
            if exec_opts.extra_pip_args
            else None,
            editable_project=editable_project,
        )

        for c in cmds:
            procs.put(c)
            _cleanup_procs(project, procs)


def batch_install(
    project,
    ctx: RoutineContext,
    deps_list,
    lockfile_section,
    procs,
    requirements_dir,
    *,
    sequential_deps=None,
    lockfile_sources=None,
):
    """Install a batch of deps, sharding by index where appropriate.

    Per T_C.7: consumes :class:`RoutineContext` for the install flags
    (``allow_global`` / ``no_deps`` / ``ignore_hashes`` / ``extra_pip_args`` /
    ``pypi_mirror``). The data-flow args (``deps_list``, ``lockfile_section``,
    ``procs``, ``requirements_dir``, ``sequential_deps``, ``lockfile_sources``)
    stay as direct params (design doc section 3, "other" group).
    """
    target = ctx.target_env
    exec_opts = ctx.execution_options
    policy = ctx.install_policy

    if sequential_deps is None:
        sequential_deps = []

    # Collect packages that require --no-binary from the lockfile / pipfile section.
    # This ensures that packages installed via "pipenv install" from an existing
    # Pipfile/lockfile honour the no_binary flag that was recorded at install time.
    no_binary_packages = [
        pkg_name
        for pkg_name, entry in lockfile_section.items()
        if isinstance(entry, dict) and entry.get("no_binary")
    ]
    _, extra_pip_args = _split_config_settings_pip_args(
        getattr(exec_opts, "config_settings", ()), exec_opts.extra_pip_args
    )
    if no_binary_packages:
        extra_pip_args = list(extra_pip_args)
        extra_pip_args += ["--no-binary", ",".join(no_binary_packages)]

    deps_to_install = deps_list[:]
    deps_to_install.extend(sequential_deps)
    # Evaluate markers against the target venv's Python version rather than
    # the interpreter pipenv itself runs under.  See #6647.
    marker_env = _target_marker_environment(project, allow_global=target.allow_global)
    filtered_deps = []
    is_satisfied = None
    for dep, pip_line in deps_to_install:
        # Skip packages whose environment markers don't match the target
        # venv's Python environment (e.g. python_version < '3.11' when
        # targeting Python 3.11).  This keeps pipenv install -r and pipenv
        # sync consistent and avoids false-positive "Ignoring …" warnings
        # when the host python differs from the venv python.
        # KeyError can occur for pylock.toml markers that use non-PEP-508
        # variables like 'dependency_groups'; those are already filtered at
        # the lockfile level so we simply include the package here.
        try:
            markers_match = not dep.markers or dep.markers.evaluate(
                environment=marker_env
            )
        except KeyError:
            markers_match = True
        if not markers_match:
            err.print(
                f"Ignoring [bold]{dep.name}[/bold]: markers "
                f"[yellow]{dep.markers!r}[/yellow] don't match your environment",
                style="dim",
            )
            continue
        if is_satisfied is None:
            environment = project.environment
            is_satisfied = environment.is_satisfied
            # Custom environments may provide their own satisfaction policy.
            if (
                len(deps_to_install) > 1
                and getattr(is_satisfied, "__func__", None) is Environment.is_satisfied
            ):
                is_satisfied = environment.satisfaction_checker()
        if not is_satisfied(dep):
            filtered_deps.append((dep, pip_line))
    deps_to_install = filtered_deps
    search_all_sources = project.settings.get("install_search_all_sources", False)
    sources = get_source_list(
        project,
        index=None,
        extra_indexes=None,
        trusted_hosts=get_trusted_hosts(),
        pypi_mirror=target.pypi_mirror,
        lockfile_sources=lockfile_sources,
        preserve_names=not search_all_sources,
    )

    # Parallel wheel pre-fetch — fan out the wheel downloads across a
    # 16-connection urllib3 pool BEFORE handing the requirements list
    # to pip.  Pip downloads serially, so on a cold cache the sentry-
    # base bench's 151 wheels cost ~12 s of network in the install
    # subprocess; doing them in parallel here cuts that to ~3 s and
    # pip's extra local index lets it reuse verified wheels on equal candidates.
    # Best-effort: a ``None`` return (no successful pre-fetches —
    # nothing to share, network down, lockfile lacks hashes, etc.)
    # leaves the regular index-driven pip-install path untouched.
    #
    # Only honour the pre-fetch when we're running from a hash-pinned
    # lockfile (``policy.skip_lock`` is False) — without hashes there
    # is no authoritative match key to verify the downloaded bytes
    # against, and we MUST NOT mutate pip's install with unverified
    # wheel files.
    # Keep custom pip invocations intact. Splitting the batch can change
    # option semantics even if both passes get the same flags (e.g. --report
    # would overwrite the first pass's results).
    find_links_dir: str | None = None
    if (
        not policy.skip_lock
        and isinstance(lockfile_section, dict)
        and len(sources) == 1
        and not extra_pip_args
    ):
        try:
            from pipenv.utils.prefetch import prefetch_wheels

            find_links_dir = prefetch_wheels(
                project,
                deps_to_install,
                lockfile_section,
                sources,
                allow_global=target.allow_global,
            )
        except Exception as exc:  # noqa: BLE001 — defensive; never block install
            _LOGGER.debug("prefetch_wheels raised, skipping: %s", exc)
            find_links_dir = None

    iter_extra_pip_args = list(extra_pip_args)
    if find_links_dir:
        iter_extra_pip_args += [
            "--extra-index-url",
            (Path(find_links_dir) / "simple").as_uri(),
        ]

    # Build a per-call ctx that carries the (possibly-augmented)
    # ``extra_pip_args`` down to ``batch_install_iteration``.
    iter_ctx = replace(
        ctx,
        execution_options=replace(exec_opts, extra_pip_args=tuple(iter_extra_pip_args)),
    )

    # A locked install already passes --no-deps. Install wheels verified by
    # prefetch from the local directory without visiting the public index.
    # Any missing or rejected local artifact falls back to the normal pass.
    prefetched_lines = set()
    if find_links_dir and exec_opts.no_deps:
        prefetched_lines = {
            pip_line
            for dep, pip_line in deps_to_install
            if dep.name
            and not dep.link
            and (
                Path(find_links_dir) / "single-wheel" / canonicalize_name(dep.name)
            ).is_file()
        }

    try:
        if search_all_sources:
            deps_by_pip_args = defaultdict(list)
            for dependency, pip_line in deps_to_install:
                deps_by_pip_args[
                    _pip_args_for_dependency(dependency, lockfile_section, pip_line)
                ].append(pip_line)
            for package_pip_args, dependencies in deps_by_pip_args.items():
                phase_ctx = replace(
                    iter_ctx,
                    execution_options=replace(
                        iter_ctx.execution_options,
                        extra_pip_args=tuple(iter_extra_pip_args) + package_pip_args,
                    ),
                )
                batch_install_iteration(
                    project,
                    phase_ctx,
                    dependencies,
                    sources,
                    procs,
                    requirements_dir,
                )
        else:
            # Sort the dependencies out by index -- include editable/vcs in the default group
            deps_by_index: defaultdict[str, defaultdict[Any, list]] = defaultdict(
                lambda: defaultdict(list)
            )
            for dependency, pip_line in deps_to_install:
                index = str((sources[0] if sources else project.sources.default)["name"])
                if dependency.name and dependency.name in lockfile_section:
                    entry = lockfile_section[dependency.name]
                    if isinstance(entry, dict) and "index" in entry:
                        index = entry["index"]
                package_pip_args = _pip_args_for_dependency(
                    dependency, lockfile_section, pip_line
                )
                deps_by_index[index][package_pip_args].append(pip_line)
            # Treat each index as its own pip install phase
            for index_name, dependencies_by_args in deps_by_index.items():
                try:
                    install_source = next(
                        filter(lambda s: s["name"] == index_name, sources)
                    )
                    for package_pip_args, dependencies in dependencies_by_args.items():
                        local_dependencies = (
                            [line for line in dependencies if line in prefetched_lines]
                            if not package_pip_args
                            else []
                        )
                        regular_dependencies = [
                            line
                            for line in dependencies
                            if line not in local_dependencies
                        ]
                        if local_dependencies:
                            assert find_links_dir is not None
                            local_ctx = replace(
                                iter_ctx,
                                execution_options=replace(
                                    iter_ctx.execution_options,
                                    extra_pip_args=(
                                        "--no-index",
                                        "--find-links",
                                        find_links_dir,
                                    ),
                                ),
                            )
                            try:
                                batch_install_iteration(
                                    project,
                                    local_ctx,
                                    local_dependencies,
                                    [install_source],
                                    procs,
                                    requirements_dir,
                                )
                            except exceptions.InstallError:
                                regular_dependencies = dependencies
                        if not regular_dependencies:
                            continue
                        phase_ctx = replace(
                            iter_ctx,
                            execution_options=replace(
                                iter_ctx.execution_options,
                                extra_pip_args=tuple(iter_extra_pip_args)
                                + package_pip_args,
                            ),
                        )
                        batch_install_iteration(
                            project,
                            phase_ctx,
                            regular_dependencies,
                            [install_source],
                            procs,
                            requirements_dir,
                        )
                except StopIteration:  # noqa: PERF203
                    missing_dependencies = [
                        dependency
                        for dependencies in dependencies_by_args.values()
                        for dependency in dependencies
                    ]
                    console.print(
                        f"Unable to find {index_name} in sources, please check dependencies: {missing_dependencies}",
                        style="bold red",
                        markup=False,
                        emoji=False,
                    )
                    sys.exit(1)
    finally:
        # Clean up the prefetch temp directory after pip has consumed it.
        # The directory is created by prefetch_wheels() with tempfile.mkdtemp()
        # and must be removed to avoid leaving pipenv-prefetch-* dirs in /tmp.
        if find_links_dir:
            shutil.rmtree(find_links_dir, ignore_errors=True)


def _cleanup_procs(project, procs):
    while not procs.empty():
        c = procs.get()
        try:
            out, err = c.communicate()
        except AttributeError:
            out, err = c.stdout, c.stderr
        failed = c.returncode != 0
        if project.s.is_verbose():
            console.print(
                out.strip() or err.strip(), style="yellow", markup=False, emoji=False
            )
        # The Installation failed...
        if failed:
            # The Installation failed...
            # We echo both c.stdout and c.stderr because pip returns error details on out.
            err = err.strip().splitlines() if err else []
            out = out.strip().splitlines() if out else []
            err_lines = [line for message in [out, err] for line in message]
            deps = getattr(c, "deps", {}).copy()
            # Return the subprocess' return code.
            raise exceptions.InstallError(
                deps,
                extra=[
                    console.render_str(line, markup=False, emoji=False)
                    for line in err_lines
                ],
            )


def do_init(project, ctx: RoutineContext):
    """Initialize the project, ensuring that the Pipfile and Pipfile.lock are in place.

    Per T_C.7: consumes :class:`RoutineContext`. This collapses the
    inline ``RoutineContext.from_cli(...)`` bridge that T_C.6 left at
    ``do_init``'s call to ``handle_lockfile``.
    """
    target = ctx.target_env
    policy = ctx.install_policy

    if not policy.deploy and not policy.ignore_pipfile:
        ensure_pipfile(project, system=target.system)

    handle_lockfile(project, ctx)

    if (
        not target.allow_global
        and not policy.deploy
        and "PIPENV_ACTIVE" not in os.environ
        and not project.s.is_quiet()
    ):
        console.print(
            "To activate this project's virtualenv, run [yellow]pipenv shell[/yellow].\n"
            "Alternatively, run a command inside the virtualenv with [yellow]pipenv run[/yellow]."
        )
