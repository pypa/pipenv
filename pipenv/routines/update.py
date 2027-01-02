import json
import os
import re
import subprocess
import sys
from collections import defaultdict
from collections.abc import Mapping
from contextlib import nullcontext
from dataclasses import replace
from pathlib import Path

from pipenv.exceptions import JSONParseError, ResolutionFailure
from pipenv.patched.pip._vendor.packaging.markers import Marker
from pipenv.patched.pip._vendor.packaging.requirements import Requirement
from pipenv.patched.pip._vendor.packaging.specifiers import SpecifierSet
from pipenv.patched.pip._vendor.packaging.utils import canonicalize_name
from pipenv.patched.pip._vendor.packaging.version import InvalidVersion, Version
from pipenv.patched.pip._vendor.rich.markup import escape as rich_escape
from pipenv.routines.context import RoutineContext
from pipenv.routines.install import restore_files_on_failure
from pipenv.routines.lock import do_lock, overwrite_with_default
from pipenv.routines.manifest_routing import (
    apply_edits,
    category_groups,
    edit_targets,
    group_categories,
    is_pyproject_backed,
    print_results,
    run_edit,
    split_requirement_arg,
    validate_selection,
)
from pipenv.routines.outdated import do_outdated
from pipenv.routines.sync import do_sync
from pipenv.utils import console, err
from pipenv.utils.constants import VCS_LIST
from pipenv.utils.dependencies import (
    COMPARE_OP,
    add_index_to_pipfile_with_trust_check,
    disjoint_platforms,
    expansive_install_req_from_line,
    filter_disjoint_platform_constraints,
    get_default_pins,
    get_lockfile_section_using_pipfile_category,
    get_pipfile_category_using_lockfile_section,
    translate_markers,
)
from pipenv.utils.dependency_tree import graph_command
from pipenv.utils.manifest_edits import EditRefusedError, upgrade_requirement
from pipenv.utils.processes import run_command, subprocess_run
from pipenv.utils.project import ensure_project
from pipenv.utils.project_formats import _entry_from_requirement
from pipenv.utils.pylock import is_exact_version
from pipenv.utils.resolver import _resolution_cache, venv_resolve_deps
from pipenv.utils.shell import expand_url_credentials


def do_update(project, ctx: RoutineContext):
    """Update the virtualenv.

    Per T_C.8: consumes :class:`~pipenv.routines.context.RoutineContext`
    for the bundled user-facing inputs (packages / editables / target-env
    flags / install-policy flags / categories / extra_pip_args /
    pypi_mirror / index / bare / quiet / dry_run / lock_only). The
    ``outdated`` intent (CLI ``--outdated``) is overloaded with
    ``dry_run`` and travels via ``ctx.install_policy.dry_run`` plus the
    derived bool below.

    Post T_C.9: ``do_sync`` consumes :class:`RoutineContext`; the
    pre-T_C.9 inline ``RoutineContext.from_cli(...)`` bridge for the
    ``do_sync`` calls below has collapsed into a single
    ``dataclasses.replace`` on the incoming ctx. ``upgrade`` (also
    invoked from ``cmd_upgrade``) and ``do_outdated`` retain their
    existing wide signatures; args are unpacked from ``ctx`` at the call
    site.
    """
    target = ctx.target_env
    policy = ctx.install_policy
    sel = ctx.package_selection
    exec_opts = ctx.execution_options

    validate_selection(
        "update",
        groups=sel.groups,
        optionals=sel.optionals,
        dev=sel.dev,
        extras=sel.extras,
        pyproject_backed=is_pyproject_backed(project),
    )

    packages = [p for p in (sel.packages or []) if p]
    editable = [p for p in (sel.editable_packages or []) if p]
    categories = list(sel.categories) if sel.categories else None
    extra_pip_args = list(exec_opts.extra_pip_args) if exec_opts.extra_pip_args else None

    # CLI ``--outdated`` and ``--dry-run`` collapse to a single
    # downstream intent. Historical behaviour: outdated || bool(dry_run).
    outdated = bool(policy.dry_run)

    sync_sel = sel
    if is_pyproject_backed(project) and (packages or editable) and not outdated:
        groups = category_groups(
            categories, groups=sel.groups, optionals=sel.optionals, dev=sel.dev
        )
        if groups != sel.groups:
            # Sync the group that upgrade() edits.
            targets = edit_targets(project, groups=groups, optionals=())
            sync_sel = replace(sel, categories=tuple(group_categories(targets)))

    system = target.system

    # Handle --system flag — env propagation mirrors the pre-migration shape.
    if project.s.PIPENV_USE_SYSTEM:
        system = True
    if system:
        project.s.PIPENV_USE_SYSTEM = True
        os.environ["PIPENV_USE_SYSTEM"] = "1"

    # Without a package nothing is added to the Pipfile, nor with --lock-only unless
    # there is an index to add, so there is no entry to undo. Setup can create the
    # Pipfile, so it runs after the snapshots; the sync after the upgrade is outside.
    changes_pipfile = (packages or editable) and (sel.index or not policy.lock_only)
    with (
        restore_files_on_failure(project)
        if changes_pipfile and not outdated
        else nullcontext()
    ):
        ensure_project(
            project,
            python=target.python,
            pypi_mirror=target.pypi_mirror,
            warn=(not exec_opts.quiet),
            site_packages=target.site_packages,
            clear=policy.clear,
            system=system,
        )

        if not outdated:
            # Build a ctx for do_sync that mirrors the pre-T_C.9 keyword
            # forwarding: the do_update ctx's target_env (with the possibly
            # PIPENV_USE_SYSTEM-overridden ``system``), policy.clear,
            # selection (dev + categories), and execution (bare +
            # extra_pip_args). All other fields default appropriately;
            # do_sync itself pins ignore_pipfile/skip_lock via replace().
            sync_ctx = replace(
                ctx,
                target_env=replace(target, system=system, allow_global=system),
                package_selection=sync_sel,
            )
            if not packages and not editable:
                # Documented behavior of `pipenv update` (no args) is `lock + sync`:
                # re-resolve every package against the Pipfile, then sync. The
                # partial-upgrade path in `upgrade()` only re-resolves Pipfile
                # entries whose locked version no longer satisfies the spec, which
                # silently skips picking up newer allowed releases (gh-6672).
                lock_ctx = replace(
                    sync_ctx,
                    package_selection=replace(
                        sel,
                        categories=_prepare_categories(categories, sel.dev, packages=[]),
                    ),
                )
                do_lock(project, lock_ctx)
            else:
                # Sync before inspecting the installed dependency graph.
                if project.lockfile.any_exists:
                    do_sync(project, sync_ctx)
                upgrade(
                    project,
                    pre=policy.pre,
                    system=system,
                    packages=packages,
                    editable_packages=editable,
                    pypi_mirror=target.pypi_mirror,
                    categories=categories,
                    index_url=sel.index,
                    dev=sel.dev,
                    lock_only=policy.lock_only,
                    extra_pip_args=extra_pip_args,
                    resolver=exec_opts.resolver,
                    groups=sel.groups,
                    optionals=sel.optionals,
                    extras=sel.extras,
                )

    if outdated:
        do_outdated(
            project,
            clear=policy.clear,
            pre=policy.pre,
            pypi_mirror=target.pypi_mirror,
        )
    elif not policy.lock_only:
        do_sync(project, sync_ctx)


def get_reverse_dependencies(project) -> dict[str, set[tuple[str, str]]]:
    """Get reverse dependencies from the project interpreter's installed metadata."""
    cmd_args = graph_command(project.venv_locator.python(), "dependents")
    result = run_command(cmd_args, is_verbose=project.s.is_verbose())
    try:
        dependents = json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        raise JSONParseError(result.stdout, result.stderr) from exc

    return {
        name: {(dependent, spec) for dependent, spec in entries}
        for name, entries in dependents.items()
    }


def check_version_conflicts(
    package_name: str,
    new_version: str,
    reverse_deps: dict[str, set[tuple[str, str]]],
    lockfile: dict,
) -> set[str]:
    """
    Check if updating a package would create version conflicts with its dependents.
    Returns set of conflicting packages.
    """
    conflicts: set[str] = set()

    # Handle various wildcard patterns
    if new_version == "*":
        # Full wildcard - matches any version
        # We'll use a very permissive specifier
        new_version_obj = SpecifierSet(">=0.0.0")
    elif new_version.endswith(".*"):
        # Major version wildcard like '2.*'
        try:
            major = int(new_version[:-2])
            new_version_obj = SpecifierSet(f">={major},<{major + 1}")
        except (ValueError, TypeError):
            # If we can't parse the major version, use a permissive specifier
            new_version_obj = SpecifierSet(">=0.0.0")
    else:
        try:
            new_version_obj = Version(new_version)
        except InvalidVersion:
            try:
                # Try to parse as a specifier set
                new_version_obj = SpecifierSet(new_version)
            except Exception:  # noqa: PERF203
                # If we can't parse the version at all, return no conflicts
                # This allows the installation to proceed and let pip handle it
                return conflicts

    for dependent, req_version in reverse_deps.get(package_name, set()):
        if req_version == "Any":
            continue

        specifier_set = SpecifierSet(req_version)
        # For Version objects, we check if the specifier contains the version
        # For SpecifierSet objects, we need to check compatibility differently
        if isinstance(new_version_obj, Version):
            if not specifier_set.contains(new_version_obj):
                conflicts.add(dependent)
        # Otherwise this is a complex case where we have a specifier vs specifier ...
        # We'll let the resolver figure those out

    return conflicts


def _locked_version_satisfies_pipfile_specifier(pipfile_specifier, locked_version):
    """
    Check if the locked version satisfies the Pipfile specifier.

    Args:
        pipfile_specifier: Version specifier from Pipfile (e.g., "*", ">=2.25.1", "==1.0.0")
        locked_version: Version string from lockfile (e.g., "==2.31.0")

    Returns:
        True if the locked version satisfies the Pipfile specifier, False otherwise.
    """
    # Handle wildcard - any version is acceptable
    if pipfile_specifier == "*":
        return True

    # Extract the actual version number from the locked version (remove "==")
    if locked_version.startswith("=="):
        version_str = locked_version[2:]
    else:
        version_str = locked_version

    try:
        # Parse the Pipfile specifier and check if locked version satisfies it
        specifier_set = SpecifierSet(pipfile_specifier)
        version = Version(version_str)
        return version in specifier_set
    except (InvalidVersion, ValueError):
        # If we can't parse, fall back to string comparison
        return pipfile_specifier == locked_version


def _names_index(project, package_name, pipfile_entry, pipfile_category, index):
    """Whether locking a Pipfile entry again can give it the same index."""
    if isinstance(pipfile_entry, Mapping) and pipfile_entry.get("index"):
        return pipfile_entry["index"] == index
    if index == project.sources.get_default_index()["name"]:
        return True
    if pipfile_category == "packages":
        return False
    # Categories other than packages also use an index named in another category.
    key = canonicalize_name(package_name)
    return any(
        canonicalize_name(name) == key
        and isinstance(entry, Mapping)
        and entry.get("index") == index
        for category in project.pipfile.get_package_categories()
        for name, entry in project.pipfile.parsed.get(category, {}).items()
    )


def _has_new_source(project, package_name, pipfile_entry, locked_entry, pipfile_category):
    """Whether a Pipfile entry names another path, file or index than the lock.

    Changes from one VCS source to another are left to the caller.
    """
    sources = (*VCS_LIST, "path", "file")
    entry = pipfile_entry if isinstance(pipfile_entry, Mapping) else {}
    if not any(key in entry for key in sources):
        if any(key in locked_entry for key in sources):
            # With an index, the lock already had a plain version from the Pipfile,
            # and another package asked for the repository or file.
            return "index" not in locked_entry
        index = locked_entry.get("index")
        if not index:
            # Transitive pins can lack an index. A new direct requirement
            # may explicitly select a different source.
            requested = entry.get("index")
            return (
                bool(requested)
                and requested != project.sources.get_default_index()["name"]
            )
        return not _names_index(
            project, package_name, pipfile_entry, pipfile_category, index
        )
    return any(
        entry[key] != locked_entry.get(key) for key in ("path", "file") if key in entry
    )


def get_modified_pipfile_entries(project, pipfile_categories):
    """
    Detect Pipfile entries that have been modified since the last lock.
    Returns a dict mapping categories to sets of InstallRequirement objects.

    A package is considered "modified" if:
    - It's new (not in lockfile)
    - Its version specifier has changed such that the locked version no longer satisfies it
    - Its VCS URL, ref, or extras have changed
    - Its path, file or index has changed, or it is no longer installed from a
      repository, path or file
    """
    modified = defaultdict(dict)
    lockfile = project.lockfile.as_dict()
    default_pins = {}
    if project.settings.get("use_default_constraints", True):
        default_pins = {
            canonicalize_name(name): entry
            for name, entry in lockfile.get("default", {}).items()
        }

    for pipfile_category in pipfile_categories:
        lockfile_category = get_lockfile_section_using_pipfile_category(pipfile_category)
        pipfile_packages = project.pipfile.get_section(pipfile_category)
        locked_packages = lockfile.get(lockfile_category, {})
        # Lockfile keys are normalized, Pipfile keys may not be (e.g. "Django").
        normalized_locked = {canonicalize_name(name): name for name in locked_packages}

        for package_name, pipfile_entry in pipfile_packages.items():
            locked_name = normalized_locked.get(canonicalize_name(package_name))
            if locked_name is None:
                # New package
                modified[lockfile_category][package_name] = pipfile_entry
                continue

            locked_entry = locked_packages[locked_name]
            # Pins from default replace those of other categories, so their source
            # says nothing about this Pipfile entry.
            is_default_pin = (
                lockfile_category != "default"
                and default_pins.get(canonicalize_name(package_name)) == locked_entry
            )
            is_modified = not is_default_pin and _has_new_source(
                project, package_name, pipfile_entry, locked_entry, pipfile_category
            )
            locked_version = locked_entry.get("version", "")

            # For string entries (version specifier only)
            if isinstance(pipfile_entry, str):
                # Check if locked version still satisfies the Pipfile specifier
                if not _locked_version_satisfies_pipfile_specifier(
                    pipfile_entry, locked_version
                ):
                    is_modified = True

            # For dict entries, need to compare relevant fields
            elif isinstance(pipfile_entry, dict):
                if "version" in pipfile_entry:
                    # Check if locked version still satisfies the Pipfile specifier
                    if not _locked_version_satisfies_pipfile_specifier(
                        pipfile_entry["version"], locked_version
                    ):
                        is_modified = True

                # Compare VCS fields
                for key in VCS_LIST:
                    if key in pipfile_entry:
                        if (
                            key not in locked_entry
                            or pipfile_entry[key] != locked_entry[key]
                        ):
                            is_modified = True

                # Compare ref for VCS packages
                if "ref" in pipfile_entry:
                    if (
                        "ref" not in locked_entry
                        or pipfile_entry["ref"] != locked_entry["ref"]
                    ):
                        is_modified = True

                # Compare extras
                if "extras" in pipfile_entry:
                    pipfile_extras = set(pipfile_entry["extras"])
                    locked_extras = set(locked_entry.get("extras", []))
                    if pipfile_extras != locked_extras:
                        is_modified = True

            if is_modified:
                modified[lockfile_category][package_name] = pipfile_entry

    return modified


def _contradicts_specifier(specifier, locked_version):
    """Whether a pin is certainly not allowed by a specifier.

    False for anything that is not a specifier and a pin: ``*``, or an entry skipped
    on this platform, which is locked with its own specifier.
    """
    if COMPARE_OP.match(specifier) is None:
        specifier = f"=={specifier}"  # A bare version is a pin.
    try:
        version = Version(locked_version.removeprefix("=="))
        return not SpecifierSet(specifier).contains(version, prereleases=True)
    except ValueError:
        return False


def _is_excluded_by_marker(project, entry):
    """Whether the marker of a Pipfile or lock entry excludes the target environment."""
    marker = isinstance(entry, Mapping) and translate_markers(entry).get("markers")
    if not marker:
        return False
    environment = project.lockfile._pylock_marker_environment()
    return not Marker(marker).evaluate(environment=environment)


def _get_active_pins(project, *sections):
    """Each lock section without the pins that a marker excludes here."""
    # This starts the Python of the virtualenv, so do not repeat it for every pin.
    environment = project.lockfile._pylock_marker_environment()

    def is_active(pin):
        marker = isinstance(pin, Mapping) and translate_markers(pin).get("markers")
        return not marker or Marker(marker).evaluate(environment=environment)

    return [
        {name: pin for name, pin in section.items() if is_active(pin)}
        for section in sections
    ]


def get_outdated_default_pins(project, lockfile):
    """Names of ``[packages]`` entries that do not allow their locked version.

    Like _get_unlocked_names, this must not report anything right after
    ``pipenv lock``. So it ignores entries that a marker excludes: their pin can
    be there because another package requires it.
    """
    pins = {
        canonicalize_name(name): pin
        for name, pin in lockfile.get("default", {}).items()
        if isinstance(pin, Mapping)
    }
    names = []
    for name, entry in project.pipfile.packages.items():
        pin = pins.get(canonicalize_name(name), {})
        specifier = entry.get("version") if isinstance(entry, Mapping) else entry
        locked_version = pin.get("version")
        if (
            isinstance(specifier, str)
            and isinstance(locked_version, str)
            and _contradicts_specifier(specifier, locked_version)
            and not _is_excluded_by_marker(project, entry)
            and not _is_excluded_by_marker(project, pin)
        ):
            names.append(name)
    return sorted(names)


def get_retained_default_pins(project, lockfile):
    """The constraints for other categories while "default" stays as it is locked.

    A resolved transitive dependency can inherit the marker of an inactive
    direct requirement. Keep its artifact pin when both markers exclude it.
    A skipped specifier without artifacts still falls back to the Pipfile.
    """
    packages = project.pipfile.packages
    entries = {canonicalize_name(name): entry for name, entry in packages.items()}
    pins = {}
    for name, pin in lockfile.get("default", {}).items():
        entry = entries.get(canonicalize_name(name))
        if entry is not None:
            entry_excluded = _is_excluded_by_marker(project, entry)
            pin_excluded = _is_excluded_by_marker(project, pin)
            if entry_excluded != pin_excluded:
                continue
            if pin_excluded and not pin.get("hashes"):
                continue
        pins[name] = pin
    return get_default_pins({"default": pins}, packages)


def _is_left_out_of_pylock(project, entry):
    """Whether ``pylock.toml`` cannot record this Pipfile entry.

    An entry that its marker excludes is locked with its own specifier. Only an
    exact version can be recorded, not ``*`` or a range.
    """
    if not project.lockfile.pylock_is_primary or is_exact_version(entry.get("version")):
        return False
    return _is_excluded_by_marker(project, entry)


def _is_commit(ref):
    """Whether a manifest ``ref`` looks like a commit. A tag ``20240101`` does too."""
    return isinstance(ref, str) and bool(re.fullmatch("[0-9a-fA-F]{7,64}", ref))


def _list_git_refs(url):
    """Map the refs of a repository to their hashes, or None if it cannot be read."""
    url = expand_url_credentials(url).removeprefix("git+")
    try:
        result = subprocess_run(
            ["git", "ls-remote", "--", url],
            env={"GIT_TERMINAL_PROMPT": "0"},
            # Git ref names can contain arbitrary non-UTF-8 bytes.
            errors="surrogateescape",
            stdin=subprocess.DEVNULL,
            timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode:
        return None
    lines = (line.split("\t", 1) for line in result.stdout.splitlines() if "\t" in line)
    return {name: commit for commit, name in lines}


def _is_edited_commit(entry, locked_ref):
    """Whether the commit-like ``ref`` of ``entry`` is not the locked commit."""
    ref = entry["ref"].lower()
    locked_ref = (locked_ref or "").lower()
    if locked_ref.startswith(ref):
        return False
    if not locked_ref:
        return True  # It was not locked from a repository.
    refs = _list_git_refs(entry["git"]) if entry.get("git") else None
    if refs is None:
        # Only a full hash is unlikely to be the name of a branch or tag.
        return len(ref) in (40, 64)
    if f"refs/heads/{entry['ref']}" in refs:
        return False  # A branch can have moved since it was locked.
    for name, commit in refs.items():
        # An annotated tag has its own hash, and lists its commit as "<tag>^{}".
        if name.startswith("refs/tags/") and (
            name == f"refs/tags/{entry['ref']}" or commit.startswith(ref)
        ):
            return refs.get(f"{name}^{{}}", commit) != locked_ref
    return True


def _get_unlocked_entries(project, entries, locked, *, default, resolved=None):
    """Names of the manifest ``entries`` that ``locked`` certainly does not cover."""
    names = set()
    locked = {canonicalize_name(name): entry for name, entry in locked.items()}
    resolved = {
        canonicalize_name(name): entry for name, entry in (resolved or {}).items()
    }

    for name, entry in entries.items():
        key = canonicalize_name(name)
        is_table = isinstance(entry, Mapping)
        if isinstance(locked.get(key), Mapping):
            specifier = entry.get("version") if is_table else entry
            locked_version = locked[key].get("version")
            resolved_pin = resolved.get(key) or {}
            is_default_pin = locked[key] == default.get(key)
            if (
                isinstance(specifier, str)
                and isinstance(locked_version, str)
                and _contradicts_specifier(specifier, locked_version)
                and not (is_default_pin and _is_excluded_by_marker(project, entry))
            ):
                names.add(name)
            elif (
                is_table
                and not is_default_pin
                and "git" in entry
                and "git" in locked[key]
                and resolved_pin.get("git", entry["git"]) != locked[key]["git"]
            ):
                # A moving branch can explain a different commit only in the
                # same repository. Prefer the resolver's normalized URL.
                names.add(name)
            elif is_table and not is_default_pin and _is_commit(entry.get("ref")):
                locked_ref = locked[key].get("ref")
                resolved_ref = resolved_pin.get("ref")
                # An untouched category has no resolution to compare with. In others,
                # a branch with a hexadecimal name can have moved since it was locked.
                if (
                    resolved_ref != locked_ref and not _can_retain_vcs_ref(entry)
                    if resolved_ref
                    else _is_edited_commit(entry, locked_ref)
                ):
                    names.add(name)
        elif resolved and key not in resolved:
            continue  # A new lock would not have this name either.
        elif is_table and any(
            source in entry and locked_entry.get(source) == entry[source]
            for source in (*VCS_LIST, "path", "file")
            for locked_entry in locked.values()
            if isinstance(locked_entry, Mapping)
        ):
            continue  # Locked with the real name of the project.
        elif not (is_table and _is_left_out_of_pylock(project, entry)):
            names.add(name)
    return names


def _get_default_entries(project, lockfile):
    if not project.settings.get("use_default_constraints", True):
        return {}
    return {
        canonicalize_name(name): entry
        for name, entry in lockfile.get("default", {}).items()
    }


def _get_unlocked_names(project, lockfile, resolutions):
    """Names of Pipfile entries that ``lockfile`` certainly does not cover.

    Unlike get_modified_pipfile_entries, this must not report anything right after
    ``pipenv lock``: the lock would stay out of date for no reason. So it ignores
    branches and tags (they are locked as a commit), extras and markers.
    """
    names = set()
    default = _get_default_entries(project, lockfile)
    for category in project.pipfile.get_package_categories():
        section = get_lockfile_section_using_pipfile_category(category)
        names |= _get_unlocked_entries(
            project,
            project.pipfile.parsed.get(category, {}),
            lockfile.get(section, {}),
            default=default if section != "default" else {},
            resolved=resolutions.get(section),
        )
    return sorted(names)


def _name_locked_index_like_entry(project, entry, pin):
    """Sources can share a URL, and the lock may have the name of either one."""
    urls = {
        source["name"]: source["url"].rstrip("/")
        for source in project.sources.pipfile_sources(
            expand_vars=False, apply_mirror=False
        )
    }
    wanted = isinstance(entry, Mapping) and entry.get("index")
    wanted = wanted or project.sources.get_default_index()["name"]
    if pin.get("index") in urls and urls[pin["index"]] == urls.get(wanted):
        return {**pin, "index": wanted}
    return pin


def get_stale_names(project, lockfile, locked_sections, *, manifest_changed):
    """Names that a partial lock leaves missing or outdated in the other sections.

    Like _get_unlocked_names, this must not report anything right after
    ``pipenv lock``.
    """
    from pipenv.utils.pylock import PylockError

    names = set()
    default = _get_default_entries(project, lockfile)
    for category in project.pipfile.get_package_categories():
        section = get_lockfile_section_using_pipfile_category(category)
        if section in locked_sections:
            continue
        locked = lockfile.get(section, {})
        pins = {
            canonicalize_name(name): pin
            for name, pin in locked.items()
            if isinstance(pin, Mapping)
        }
        if "default" in locked_sections:
            names.update(
                name
                for name in pins.keys() & default.keys()
                if pins[name].get("version") != default[name].get("version")
                and not disjoint_platforms(default[name], pins[name])
            )
        if not manifest_changed:
            continue
        entries = project.pipfile.parsed.get(category, {})
        replaced = default if section != "default" else {}
        names |= _get_unlocked_entries(project, entries, locked, default=replaced)
        for name, entry in entries.items():
            pin = pins.get(canonicalize_name(name))
            if pin is None:
                continue
            if isinstance(entry, Mapping):
                requested_extras = set(entry.get("extras", ()))
                if not requested_extras.issubset(pin.get("extras", ())):
                    names.add(name)
                # A locked VCS revision is a commit, so it cannot prove which
                # symbolic ref was requested after the manifest hash changes.
                if any(source in entry for source in VCS_LIST):
                    names.add(name)
                # A changed marker can make a previously inactive requirement
                # active without changing the package's version or source.
                if "markers" in entry or "markers" in pin:
                    if entry.get("markers") != pin.get("markers"):
                        names.add(name)
            if pin == replaced.get(canonicalize_name(name)):
                continue
            pin = _name_locked_index_like_entry(project, entry, pin)
            if _has_new_source(project, name, entry, pin, category) or (
                isinstance(entry, Mapping)
                and any(key in entry and entry[key] != pin.get(key) for key in VCS_LIST)
            ):
                names.add(name)

    # Optional dependencies are only locked together with default, in pylock.toml.
    if (
        manifest_changed
        and "default" not in locked_sections
        and project.settings.use_pylock
        and (extras := project.pipfile.get_optional_dependencies())
    ):
        try:
            locked_extras = project.lockfile.load_pylock_extras()
        except (OSError, PylockError):
            locked_extras = {}
        names |= extras.keys() - locked_extras.keys()
        for extra, entries in extras.items():
            names |= _get_unlocked_entries(
                project, entries, locked_extras.get(extra, {}), default={}
            )
    return sorted(names)


def _prepare_categories(categories, dev, packages):
    """Prepare and normalize categories for upgrade."""
    if not categories:
        if dev and not packages:
            return ["default", "develop"]
        elif dev and packages:
            return ["develop"]
        else:
            return ["default"]

    # Every name has to be a lockfile section: a leftover "packages" would be
    # written to the lock as a section of its own, and "default" not updated.
    sections = dict.fromkeys(
        get_lockfile_section_using_pipfile_category(category) for category in categories
    )
    # The other sections are resolved against the pins of "default".
    return sorted(sections, key=lambda section: section != "default")


_REQUIREMENT_NAME_RE = re.compile(
    r"^\s*(?P<name>[A-Za-z0-9][A-Za-z0-9._-]*)\s*(?:\[[^\]]*\])?\s*(?=[<>=!~;@]|$)"
)
_PINNED_REQUIREMENT_RE = re.compile(
    r"^\s*(?P<name>[A-Za-z0-9][A-Za-z0-9._-]*)\s*(?:\[[^\]]*\])?\s*"
    r"={1,2}\s*(?P<version>[^=<>!~,;\s][^,;\s]*)\s*$"
)


def _requirement_name(package):
    """Normalized distribution name of a package argument such as ``requests[socks]>=2``.

    Keep URLs, paths and VCS references intact, including query parameters.
    """
    match = _REQUIREMENT_NAME_RE.match(package)
    if match:
        return canonicalize_name(match.group("name"))
    return package


def _find_additional_categories(packages, lockfile, current_categories):
    """Find additional categories where packages exist."""
    if not packages:
        return []

    # Get all available categories from the lockfile
    all_lockfile_categories = [cat for cat in lockfile.keys() if not cat.startswith("_")]

    requested_names = [_requirement_name(package) for package in packages]
    # Check if any of the packages to upgrade are also in other categories
    additional_categories = []
    for category in all_lockfile_categories:
        if category in current_categories:
            continue  # Skip categories already in the list

        category_names = {canonicalize_name(name) for name in lockfile[category]}
        for package_name in requested_names:
            if package_name in category_names:
                # If the package is also in this category, add it to categories
                additional_categories.append(category)
                err.print(
                    f"[bold][green]Package {package_name} found in {category}"
                    " section, will update there too.[/bold][/green]"
                )
                break

    return additional_categories


def _detect_conflicts(package_args, reverse_deps, lockfile):
    """Detect version conflicts in package arguments."""
    conflicts_found = False
    for package in package_args:
        # Only an exact pin (== or the legacy single =) names the version to check;
        # ranges such as >=2 or ~=2.1 are left to the resolver.
        pinned = _PINNED_REQUIREMENT_RE.match(package)
        if not pinned:
            continue
        name = canonicalize_name(pinned.group("name"))
        version = pinned.group("version")

        conflicts = check_version_conflicts(name, version, reverse_deps, lockfile)
        if conflicts:
            conflicts_found = True
            err.print(
                f"[yellow bold]Warning[/yellow bold]: [bold]{name}[/bold] {version} "
                f"conflicts with the installed versions of {', '.join(sorted(conflicts))}. "
                "The resolver will look for compatible versions."
            )

    return conflicts_found


def _process_package_args_pyproject(
    project,
    *,
    package_args,
    index_name,
    lock_only,
    explicitly_requested,
    category,
    has_package_args,
    reverse_deps,
    requested_packages,
    pipfile_category,
    pyproject_targets,
    manifest_path,
):
    """pyproject.toml equivalent of the manifest-write step of
    ``_process_package_args``.

    Requirement lines are rewritten in place via the T10 edit engine
    (``upgrade_requirement``); entries keep existing specifiers unless the
    user passed one explicitly (``pipenv upgrade pytest`` leaves the
    specifier as-is while the lock still re-resolves). Cross-category
    contamination guards do not apply: the targets are explicit
    (``--group`` / ``--optional`` / the default target).
    """
    default_index = project.sources.get_default_index()["name"]
    parsed = []
    for package in package_args:
        try:
            name, specifier_line = split_requirement_arg(package)
        except EditRefusedError as exc:
            err.print(str(exc))
            sys.exit(2)
        parsed.append((package, name, specifier_line))

    for _package, normalized_name, specifier_line in parsed:
        if (
            not lock_only
            and has_package_args
            and (
                normalized_name not in explicitly_requested
                or category in explicitly_requested.get(normalized_name, [])
            )
        ):

            def edit(target, preview, name=normalized_name, line=specifier_line):
                return upgrade_requirement(
                    manifest_path,
                    name,
                    line,
                    target,
                    index=index_name,
                    default_index=default_index,
                    preview=preview,
                )

            results = run_edit(lambda: apply_edits(pyproject_targets, edit))
            print_results(results)

        # Resolve what the manifest says now: without the extras or the URL, their
        # dependencies are missing from the lock.
        entry = project.pipfile.get_entry(normalized_name, pipfile_category)
        if specifier_line is not None and (lock_only or not entry):
            index = entry.get("index") if isinstance(entry, Mapping) else None
            _, entry = _entry_from_requirement(Requirement(specifier_line))
            if index and isinstance(entry, str):
                entry = {"version": entry}
            # Packages from Git, a URL or a path do not come from an index.
            if index and "version" in entry:
                entry["index"] = index
        requested_packages[pipfile_category][normalized_name] = entry or "*"

        # Handle reverse dependencies
        if normalized_name in reverse_deps:
            for dependency, _ in reverse_deps[normalized_name]:
                pipfile_entry = project.pipfile.get_entry(
                    dependency, category=pipfile_category
                )
                if not pipfile_entry:
                    requested_packages[pipfile_category][dependency] = {
                        normalized_name: "*"
                    }
                    continue
                requested_packages[pipfile_category][dependency] = pipfile_entry


def _process_package_args(
    project,
    ctx: RoutineContext,
    *,
    package_args,
    pipfile_category,
    index_name,
    reverse_deps,
    explicitly_requested,
    category,
    has_package_args,
    requested_packages,
    pyproject_targets=None,
    manifest_path=None,
):
    """Process package arguments and update requested_packages.

    Per T_C.8: consumes :class:`RoutineContext` for the single
    user-facing input (``lock_only``). The rest of the args are
    upgrade-internal data flow (``package_args`` / ``pipfile_category`` /
    ``index_name`` / ``reverse_deps`` / ``explicitly_requested`` /
    ``category`` / ``has_package_args`` / ``requested_packages``) and stay
    as keyword-only direct params (design doc section 3, "other" group).
    """
    lock_only = ctx.install_policy.lock_only

    if pyproject_targets is not None:
        # pyproject.toml-backed project: rewrite the requirement lines via
        # the T10 engine instead of Pipfile-style entries. The resolution
        # still runs below, so the lock is refreshed from the edited manifest.
        _process_package_args_pyproject(
            project,
            package_args=package_args,
            index_name=index_name,
            lock_only=lock_only,
            explicitly_requested=explicitly_requested,
            category=category,
            has_package_args=has_package_args,
            reverse_deps=reverse_deps,
            requested_packages=requested_packages,
            pipfile_category=pipfile_category,
            pyproject_targets=pyproject_targets,
            manifest_path=manifest_path,
        )
        return

    for package in package_args[:]:
        install_req, _ = expansive_install_req_from_line(package, expand_env=True)

        name, normalized_name, pipfile_entry = project.pipfile.generate_entry(
            install_req, package, category=pipfile_category, index_name=index_name
        )

        # A bare package name asks for a newer version of what the Pipfile already
        # describes, so keep its specifier, extras, markers, index or VCS source.
        existing_entry = None
        key = canonicalize_name(normalized_name)
        if not index_name and canonicalize_name(package.strip()) == key:
            existing_entry = project.pipfile.get_entry(normalized_name, pipfile_category)
            # Leave out invalid entries such as the number in ``six = 1.11``.
            if not isinstance(existing_entry, (str, Mapping)):
                existing_entry = None
        if existing_entry:
            pipfile_entry = existing_entry
        # The section is still rewritten when the Pipfile has to be kept sorted.
        pipfile_up_to_date = existing_entry and not project.settings.get("sort_pipfile")

        # Only add to Pipfile if this category was explicitly requested for this package
        # and lock_only is not set
        if (
            not pipfile_up_to_date
            and not lock_only
            and has_package_args
            and (
                key not in explicitly_requested
                or category in explicitly_requested.get(key, [])
            )
        ):
            # Guard against cross-category contamination: if the package already
            # exists in a *different* Pipfile section (e.g. [dev-packages]) but
            # NOT in the current section (e.g. [packages]), skip the Pipfile write.
            # Example: `pipenv upgrade mypy==1.5.1` without --dev must not silently
            # add mypy to [packages] when it already lives in [dev-packages].
            package_in_current_category = bool(
                project.pipfile.get_entry(normalized_name, pipfile_category)
            )
            package_in_other_category = any(
                project.pipfile.get_entry(normalized_name, cat)
                for cat in project.pipfile.get_package_categories()
                if cat != pipfile_category
            )
            if not package_in_current_category and package_in_other_category:
                # The package lives in a different section; only update the
                # lockfile, do not modify the Pipfile entry.
                err.print(
                    f"[bold][yellow]Package {normalized_name!r} found in a different "
                    f"Pipfile section than {pipfile_category!r}; skipping Pipfile update "
                    f"to avoid cross-category contamination. "
                    f"Use --dev or --categories to target the correct section.[/bold][/yellow]"
                )
            else:
                project.pipfile.add_entry(
                    name, normalized_name, pipfile_entry, category=pipfile_category
                )

        requested_packages[pipfile_category][normalized_name] = pipfile_entry

        # Handle reverse dependencies
        for dependency, _ in reverse_deps.get(key, ()):
            entry = project.pipfile.get_entry(dependency, category=pipfile_category)
            requested_packages[pipfile_category][dependency] = entry or {
                normalized_name: "*"
            }


# Each rejected group costs two more resolutions, so many conflicts could
# otherwise keep a large project resolving for a very long time.
_MAX_RETAIN_ATTEMPTS = 32


def _retain_pins(resolve, packages, resolution, fixed, preferred):
    """Keep compatible pins without making transitive dependencies into roots.

    Try all preferences together. Split a rejected group so one conflict
    cannot release unrelated pins. Every successful solve includes all pins
    accepted so far. The original resolution is always a valid fallback.

    A preference is either a ``version``, passed as a constraint, or the
    ``ref`` of a VCS entry in ``packages``, which a constraint cannot express.
    """
    # If two preferences cannot coexist, try the direct dependency first.
    direct = {canonicalize_name(name) for name in packages}
    pending = [sorted(preferred, key=lambda name: (name not in direct, name))]
    refs = {}
    attempts = 0
    while pending:
        names = pending.pop()
        trial = {name: preferred[name] for name in names}
        trial_refs = {name: pin for name, pin in trial.items() if "ref" in pin}
        versions = {name: pin for name, pin in trial.items() if "ref" not in pin}
        current = {canonicalize_name(k): v for k, v in resolution.items() if v}
        if any(
            name in current and current[name].get(field) != value
            for name, pin in trial.items()
            for field, value in pin.items()
        ):
            if attempts == _MAX_RETAIN_ATTEMPTS:
                err.print(
                    "Too many locked versions conflict. Not trying to keep the rest.",
                    style="yellow",
                )
                break
            if not attempts:
                # The output of the attempts is hidden, and they can take a while.
                err.print("Trying to keep the other locked versions...")
            attempts += 1
            pinned = {**refs, **trial_refs}
            trial_packages = {
                name: {**spec, **pinned[canonicalize_name(name)]}
                if canonicalize_name(name) in pinned
                else spec
                for name, spec in packages.items()
            }
            try:
                # A rejected preference is expected during backtracking.
                with console.capture(), err.capture():
                    resolution = resolve(trial_packages, {**fixed, **versions})
            except ResolutionFailure:
                if len(names) > 1:
                    mid = len(names) // 2
                    pending.extend((names[mid:], names[:mid]))
                continue
        fixed.update(versions)
        refs.update(trial_refs)
    return resolution


def _can_retain_vcs_ref(spec):
    """Do not override an explicit commit, including an abbreviated one."""
    ref = spec.get("ref")
    if not _is_commit(ref):
        return True
    if not spec.get("git") or len(ref) in (40, 64):
        return False
    # A short hex ref can name a moving branch. Only retain the old commit
    # when Git confirms the branch, never on an ambiguous or failed lookup.
    refs = _list_git_refs(spec["git"])
    return refs is not None and f"refs/heads/{ref}" in refs


def _get_preferred_pins(packages, old, skip):
    """Exact versions and VCS commits of the lock entries to keep if possible."""
    specs = {canonicalize_name(name): spec for name, spec in packages.items()}
    preferred = {}
    for name, pin in old.items():
        if name in skip:
            continue
        vcs = next((key for key in VCS_LIST if key in pin), None)
        if vcs:
            # Only the manifest entry can carry the commit, and only if it still
            # points to the same repository. A commit in the manifest is explicit,
            # so it is never replaced by the locked one.
            spec = specs.get(name)
            if (
                pin.get("ref")
                and isinstance(spec, Mapping)
                and spec.get(vcs) == pin[vcs]
                and _can_retain_vcs_ref(spec)
            ):
                preferred[name] = {"ref": pin["ref"]}
        elif is_exact_version(pin.get("version")):
            preferred[name] = {"version": pin["version"]}
    return preferred


def _is_environment_synced(project, old):
    """Whether the locked versions are installed, so that their parents are known."""
    installed = {
        canonicalize_name(dist.name): dist.version
        for dist in project.installed_packages
        if dist.name and dist.version
    }
    return all(
        name in installed
        and _locked_version_satisfies_pipfile_specifier(pin["version"], installed[name])
        for name, pin in old.items()
        if is_exact_version(pin.get("version"))
    )


def _get_explicit_names(package_args, requested):
    """Canonical names of the packages that the user asked to change."""
    if not package_args:
        return {canonicalize_name(name) for name in requested}
    names = {_requirement_name(arg) for arg in package_args}
    for name, entry in requested.items():
        # An argument such as ``-e git+https://...`` does not start with the name.
        if isinstance(entry, Mapping) and any(
            entry.get(vcs) and entry[vcs] in arg
            for vcs in VCS_LIST
            for arg in package_args
        ):
            names.add(canonicalize_name(name))
    return names


def _get_outdated_shared_pins(project, default, pins, original_default=None):
    """The "default" pins of packages that ``pins`` has at another version.

    With ``original_default``, only those that changed since then. Pins for other
    platforms do not count, as they are never installed together in this one.
    """

    def get_versions(section):
        return {
            canonicalize_name(name): pin
            for name, pin in section.items()
            if isinstance(pin, Mapping) and is_exact_version(pin.get("version"))
        }

    default, pins, before = map(
        get_versions, _get_active_pins(project, default, pins, original_default or {})
    )
    return {
        name: default[name]
        for name, pin in pins.items()
        if name in default
        and pin["version"] != default[name]["version"]
        and before.get(name, {}).get("version") != default[name]["version"]
    }


def _explain_conflict(category, exc):
    if "conflict" in str(exc).lower():
        err.print(
            f"\\[{rich_escape(category)}] has to work with the versions locked for "
            "\\[packages]. If one of them is too old, run pipenv lock and try again.",
            style="yellow",
        )


def _follow_default_pins(project, default, pins):
    """Like overwrite_with_default, for a section that the user did not name.

    "default" can need a package on fewer platforms. With its marker, this
    section would lose the package on the others. What either section has only
    for other platforms was not resolved together, so it changes nothing.
    """
    default, own = _get_active_pins(project, default, pins)
    followed = overwrite_with_default(default, dict(own))
    for name, pin in own.items():
        if followed[name] is not pin:
            entry = {k: v for k, v in followed[name].items() if k != "markers"}
            if pin.get("markers"):
                entry["markers"] = pin["markers"]
            followed[name] = entry
    return {**pins, **followed}


def _keep_pins_for_other_platforms(project, old, new):
    """Keep what a section, which the user did not name, has for other platforms.

    The resolver cannot see those packages here. It drops them, or returns a
    direct dependency without its version and hashes.
    """
    active_old, active_new = _get_active_pins(project, old, new)
    active = {canonicalize_name(name) for name in active_new}
    kept = {
        name: pin
        for name, pin in old.items()
        if name not in active_old and canonicalize_name(name) not in active
    }
    replaced = {canonicalize_name(name) for name in kept}
    return {
        **{k: v for k, v in new.items() if canonicalize_name(k) not in replaced},
        **kept,
    }


def _resolve_and_update_lockfile(
    project,
    ctx: RoutineContext,
    *,
    requested_packages,
    pipfile_category,
    category,
    package_args,
    lockfile,
    resolved_default_deps=None,
    shared_pins=None,
    complete_packages=None,
    edited=(),
):
    """Resolve dependencies and update lockfile.

    ``shared_pins`` are "default" pins that this category has to follow.
    ``complete_packages`` are its manifest entries, if not ``pipfile_category``.

    Per T_C.8: consumes :class:`RoutineContext` for the user-facing
    inputs (``pre`` / ``system`` / ``pypi_mirror``). Upgrade-internal
    data flow (``requested_packages`` / ``pipfile_category`` /
    ``category`` / ``package_args`` / ``lockfile`` /
    ``resolved_default_deps``) stays as keyword-only direct params
    (design doc section 3, "other" group).
    """
    pre = ctx.install_policy.pre
    system = ctx.target_env.system
    pypi_mirror = ctx.target_env.pypi_mirror
    resolver = ctx.execution_options.resolver
    if not requested_packages[pipfile_category] and not shared_pins:
        return None

    # Use package_args if provided, otherwise use the keys from requested_packages
    package_names = (
        package_args
        if package_args
        else list(requested_packages[pipfile_category].keys() or shared_pins)
    )
    err.print(
        f"[bold][green]Upgrading[/bold][/green] {rich_escape(', '.join(package_names))} "
        f"in \\[{category}] dependencies."
    )

    # Groups which can't be combined should fail here, not in the resolver process.
    if complete_packages is None:
        complete_packages = project.pipfile.get_section(pipfile_category)

    def resolve(packages, constraints=resolved_default_deps):
        return venv_resolve_deps(
            packages,
            which=project.venv_locator._which,
            project=project,
            lockfile={},
            pipfile_category=pipfile_category,
            pre=pre,
            allow_global=system,
            pypi_mirror=pypi_mirror,
            pipfile=packages,
            resolved_default_deps=constraints,
            resolver_backend=resolver,
        )

    upgrade_lock_data = dict(shared_pins or {})
    if requested_packages[pipfile_category]:
        upgrade_lock_data.update(resolve(requested_packages[pipfile_category]) or {})
    if not upgrade_lock_data:
        err.print("Nothing to upgrade!")
        return None

    full_lock_resolution = resolve(complete_packages)
    # A subset resolution may spell a name differently from the full
    # resolution or existing lock. Update the original key instead of leaving
    # the old pin beside a second entry for the same distribution.
    requested = {canonicalize_name(name) for name in upgrade_lock_data}
    locked = {canonicalize_name(name): name for name in lockfile.get(category, {})}
    old = {
        canonicalize_name(name): entry
        for name, entry in lockfile.get(category, {}).items()
        if isinstance(entry, Mapping)
    }
    pins = {canonicalize_name(k): v for k, v in full_lock_resolution.items() if v}
    # A different release can have dependencies absent from the subset.
    # A changed transitive dependency can also inherit extras or constraints
    # from a retained parent. A simple direct upgrade needs neither retry: the
    # installed parents of a named package are requested too. But installed
    # metadata alone cannot tell us which extras the manifest activated.
    # Read selections from the manifest: pylock.toml omits per-package extras.
    retained_extras = any(
        isinstance(spec, Mapping)
        and spec.get("extras")
        and canonicalize_name(name) not in requested
        for name, spec in complete_packages.items()
    )
    roots = set()
    synced = bool(old) and _is_environment_synced(project, old)
    if package_args and not retained_extras and synced:
        roots = {canonicalize_name(name) for name in requested_packages[pipfile_category]}
    different = any(
        entry
        and entry.get("version") != pins.get(canonicalize_name(name), {}).get("version")
        for name, entry in upgrade_lock_data.items()
    )
    shared = (requested & old.keys() & pins.keys()) - roots
    if old and (
        different
        # Without installed parents, cleanup cannot tell whether an old pin
        # missing from the latest solution is still needed by a retained release.
        or (not synced and old.keys() - pins.keys())
        or any(
            old[key].get(field) != pins[key].get(field)
            for key in shared
            for field in ("version", "extras")
        )
    ):
        selected = {
            name: {"version": pin["version"]}
            for name, pin in pins.items()
            if is_exact_version(pin.get("version"))
        }
        default_pins = {
            canonicalize_name(k): v for k, v in (resolved_default_deps or {}).items()
        }
        if different and requested_packages[pipfile_category]:
            # The subset can contain dependencies of a release that the category
            # rejected. Find those of the selected releases instead.
            try:
                with console.capture(), err.capture():
                    subset = resolve(
                        requested_packages[pipfile_category], {**selected, **default_pins}
                    )
                requested = {canonicalize_name(name) for name in subset}
            except ResolutionFailure:
                # With --lock-only, the arguments need not match the manifest.
                pass
        fixed = {name: pin for name, pin in selected.items() if name in requested}
        fixed.update(default_pins)
        # The lock does not tell whether its commit is from another branch or tag.
        edited_refs = {
            name
            for name in map(canonicalize_name, edited)
            if any(vcs in old.get(name, {}) for vcs in VCS_LIST)
        }
        preferred = _get_preferred_pins(
            complete_packages, old, requested | fixed.keys() | edited_refs
        )
        result = _retain_pins(
            resolve, complete_packages, full_lock_resolution, fixed, preferred
        )
        final = {canonicalize_name(k): v for k, v in result.items() if v}
        if not requested_packages[pipfile_category]:
            result = _keep_pins_for_other_platforms(project, lockfile[category], result)
            final = {canonicalize_name(k): v for k, v in result.items() if v}
        explicit = _get_explicit_names(package_args, requested_packages[pipfile_category])
        others = old.keys() - explicit
        changed = sorted(
            name
            for name in others & final.keys()
            if any(
                final[name].get(key) != old[name].get(key) for key in ("version", "ref")
            )
        )
        if changed:
            err.print(
                f"Also updating {', '.join(changed)} to keep dependencies compatible."
            )
        # This includes packages that were locked for another platform.
        removed = sorted(others - final.keys())
        if removed:
            err.print(
                f"Also removing {', '.join(removed)}, not required in this environment."
            )
        lockfile[category] = result
        return result

    for name, entry in full_lock_resolution.items():
        key = canonicalize_name(name)
        if key in requested and entry:
            lockfile.setdefault(category, {})[locked.get(key, name)] = entry

    return full_lock_resolution


def _update_shared_pins_in_extras(project, ctx, default, original_default):
    """Let the locked optional dependencies follow the new "default" pins.

    pylock.toml has them, but they are not among the sections of the lock.
    """
    from pipenv.utils.pylock import PylockError

    declared = project.pipfile.get_optional_dependencies()
    try:
        extras = project.lockfile.load_pylock_extras() if declared else {}
    except (OSError, PylockError):
        return  # Writing the lock cannot keep them either.
    updated = False
    for extra, pins in list(extras.items()):
        shared_pins = _get_outdated_shared_pins(project, default, pins, original_default)
        if not shared_pins or not declared.get(extra):
            continue
        try:
            _resolve_and_update_lockfile(
                project,
                ctx,
                requested_packages={"packages": {}},
                pipfile_category="packages",
                category=extra,
                package_args=[],
                lockfile=extras,
                resolved_default_deps=filter_disjoint_platform_constraints(
                    default, declared[extra]
                ),
                shared_pins=shared_pins,
                complete_packages=declared[extra],
            )
        except ResolutionFailure as exc:
            _explain_conflict(extra, exc)
            raise
        extras[extra] = _follow_default_pins(project, default, extras[extra])
        updated = True
    if updated:
        project.lockfile.remember_extras_data(extras)


def _clean_unused_dependencies(
    project,
    lockfile,
    category,
    full_lock_resolution,
    original_lockfile,
    reverse_deps=None,
):
    """
    Remove dependencies that are no longer needed after an upgrade.

    Args:
        project: The project instance
        lockfile: The current lockfile being built
        category: The category to clean (e.g., 'default', 'develop')
        full_lock_resolution: The complete resolution of dependencies
        original_lockfile: The original lockfile before the upgrade
        reverse_deps: Optional mapping of package -> set of (requiring_package, version_constraint)
            built from the installed environment.  When provided it is used to
            detect transitive dependencies that are still required by packages
            whose pinned version was NOT changed by this upgrade.
    """
    if category not in lockfile or category not in original_lockfile:
        return

    # Guard against an empty resolution which would indicate a resolution failure.
    # Without this guard every package in the original lockfile would be incorrectly
    # treated as unused and deleted.
    if not full_lock_resolution:
        return

    # Get the set of packages in the new resolution
    resolved_packages = {canonicalize_name(name) for name in full_lock_resolution}
    original_entries = {
        canonicalize_name(name): entry
        for name, entry in original_lockfile[category].items()
    }
    current_names = {canonicalize_name(name): name for name in lockfile[category]}

    # Compare canonical keys, preserving the spelling in each lockfile.
    unused_packages = original_entries.keys() - resolved_packages

    # Remove unused packages from the lockfile
    for key in unused_packages:
        package_name = current_names.get(key)
        if package_name in lockfile[category]:
            # Before removing, check whether this package is still needed as a
            # transitive dependency of a package whose version was NOT changed by
            # this upgrade.  full_lock_resolution resolves every Pipfile entry to
            # its *latest* available version, so its transitive closure only
            # reflects the latest versions – not the versions currently pinned in
            # the lockfile.  If a requiring package stayed at its original pinned
            # version its own dependencies have not changed, so we must keep P.
            if reverse_deps is not None:
                still_needed = False
                for parent, _ in reverse_deps.get(key, ()):
                    current = lockfile[category].get(current_names.get(parent), {})
                    current_version = current.get("version")
                    original_version = original_entries.get(parent, {}).get("version")
                    # If the requiring package's version is unchanged, its
                    # transitive dependencies haven't changed either – keep P.
                    if (
                        current_version is not None
                        and current_version == original_version
                    ):
                        still_needed = True
                        break
                if still_needed:
                    if project.s.is_verbose():
                        err.print(
                            f"Keeping {package_name} (still needed by a package at its pinned version)"
                        )
                    continue

            if project.s.is_verbose():
                err.print(f"Removing unused dependency: {package_name}")
            del lockfile[category][package_name]


def upgrade(
    project,
    pre=False,
    system=False,
    packages=None,
    editable_packages=None,
    pypi_mirror=None,
    index_url=None,
    categories=None,
    dev=False,
    lock_only=False,
    extra_pip_args=None,
    resolver=None,
    groups=None,
    optionals=None,
    extras=None,
):
    """Enhanced upgrade command with dependency conflict detection.

    Retains its pre-T_C.8 wide signature because ``cmd_upgrade`` (out of
    scope for T_C.8) still calls it positionally. The migrated helpers
    ``_process_package_args`` and ``_resolve_and_update_lockfile``
    consume :class:`RoutineContext`; ``upgrade`` constructs a ctx from
    its own params and threads it through.

    ``groups``/``optionals`` are the T12 ``--group``/``--optional``
    selectors for pyproject.toml-backed projects; they are validated and
    routed to the T10 edit engine (the manifest is edited in place
    instead of the Pipfile). They are ignored for Pipfile-backed
    projects only in the sense that passing them there exits 2.

    Requirement-line semantics for pyproject.toml-backed projects:
    the user's argument is stored verbatim when it carries a specifier
    (``pytest>=8``); a bare name keeps the existing specifier (or none).
    The lock is re-resolved either way by the normal upgrade flow.

    TODO(swarm): A follow-up task can migrate ``upgrade`` itself once
    ``cmd_upgrade`` is updated to construct ``RoutineContext`` from
    ``state``.
    """
    pyproject_backed = is_pyproject_backed(project)
    validate_selection(
        "upgrade",
        groups=groups,
        optionals=optionals,
        dev=dev,
        extras=extras,
        pyproject_backed=pyproject_backed,
    )
    if pyproject_backed and (packages or editable_packages):
        groups = category_groups(categories, groups=groups, optionals=optionals, dev=dev)
    pyproject_targets = (
        edit_targets(project, groups=groups, optionals=optionals, dev=dev)
        if pyproject_backed
        else None
    )
    manifest_path = Path(project.pipfile.location) if pyproject_backed else None

    lockfile = project.lockfile.as_dict()
    # Store the original lockfile for comparison later
    original_lockfile = {
        k: v.copy() if isinstance(v, dict) else v for k, v in lockfile.items()
    }

    was_stale = project.lockfile.hash() != project.pipfile.calculate_hash()

    if not pre:
        pre = project.settings.get("allow_prereleases")

    # Build a RoutineContext for the migrated helpers
    # (``_process_package_args`` / ``_resolve_and_update_lockfile``).
    # The pre-resolved ``pre`` (with ``allow_prereleases`` folded in) is
    # threaded through, matching the pre-migration behaviour.
    helper_ctx = RoutineContext.from_cli(
        system=system,
        pypi_mirror=pypi_mirror,
        pre=pre,
        lock_only=lock_only,
        resolver=resolver,
    )

    if pyproject_targets and any(t.kind == "optional" for t in pyproject_targets):
        package_args = list(packages or []) + [
            f"-e {pkg}" for pkg in (editable_packages or [])
        ]
        if package_args and not lock_only:
            # upgrade_requirement refuses an index for optional dependencies.
            index_name = default_index = None
            if index_url:
                index_name = add_index_to_pipfile_with_trust_check(project, index_url)
                default_index = project.sources.get_default_index()["name"]
            for pkg_arg in package_args:
                try:
                    name, line = split_requirement_arg(pkg_arg)
                except EditRefusedError as exc:
                    err.print(str(exc))
                    sys.exit(2)

                def edit(target, preview, name=name, line=line):
                    return upgrade_requirement(
                        manifest_path,
                        name,
                        line,
                        target,
                        index=index_name,
                        default_index=default_index,
                        preview=preview,
                    )

                results = run_edit(lambda: apply_edits(pyproject_targets, edit))
                print_results(results)
        do_lock(
            project,
            replace(
                helper_ctx,
                execution_options=replace(
                    helper_ctx.execution_options,
                    extra_pip_args=tuple(extra_pip_args or ()),
                    write=True,
                ),
            ),
        )
        return

    if pyproject_targets:
        categories = group_categories(pyproject_targets) or categories
    categories = _prepare_categories(categories, dev, packages or editable_packages)

    # Get current dependency graph
    reverse_deps = get_reverse_dependencies(project)

    # Set up index and environment
    index_name = None
    if index_url:
        index_name = add_index_to_pipfile_with_trust_check(project, index_url)

    if extra_pip_args:
        os.environ["PIPENV_EXTRA_PIP_ARGS"] = json.dumps(extra_pip_args)

    # Prepare package arguments
    package_args = list(packages or []) + [
        f"-e {pkg}" for pkg in (editable_packages or [])
    ]

    # Track which packages were explicitly requested for which categories
    explicitly_requested = {}
    for package in packages or []:
        package_name = _requirement_name(package)
        explicitly_requested[package_name] = categories[:]  # Copy the original categories

    # Find additional categories where packages exist (Pipfile-era behaviour;
    # pyproject.toml-backed projects target explicit --group/--optional
    # selections and the groups that include them).
    if pyproject_backed:
        selected = [get_pipfile_category_using_lockfile_section(c) for c in categories]
        additional_categories = [
            get_lockfile_section_using_pipfile_category(category)
            for category in project.pipfile.get_including_categories(selected)
        ]
    else:
        additional_categories = _find_additional_categories(
            packages, lockfile, categories
        )
    categories.extend(additional_categories)
    # The other sections are resolved against the pins of "default".
    categories.sort(key=lambda section: section != "default")

    # Installed requirements can change when dependents are upgraded together.
    # Only the resolver can decide whether the Pipfile permits that upgrade.
    _detect_conflicts(package_args, reverse_deps, lockfile)

    # Flag for tracking if we have package arguments
    has_package_args = bool(package_args)

    # Determine whether to enforce default constraints on non-default categories.
    use_default_constraints = project.settings.get("use_default_constraints", True)

    # Process each category
    requested_packages = defaultdict(dict)
    category_resolutions = {}
    # When "default" is not upgraded, its locked pins still constrain the others.
    # Without a lock, as_dict() has raw Pipfile entries here instead of pins.
    resolved_default_deps = (
        get_retained_default_pins(project, lockfile)
        if project.lockfile.any_exists
        else None
    )

    # Sections are added to this list while "default" is processed.
    following = set()
    for category in categories:
        pipfile_category = get_pipfile_category_using_lockfile_section(category)
        category_args = [] if category in following else package_args

        # Get modified entries if no explicit packages specified. In a section that
        # only follows "default", they are not a request to upgrade the section.
        edited = {}
        if not package_args and project.lockfile.any_exists:
            edited = get_modified_pipfile_entries(project, [pipfile_category])[category]
            if category not in following:
                requested_packages[pipfile_category].update(edited)

        # Process package arguments
        if category_args:
            _process_package_args(
                project,
                helper_ctx,
                package_args=category_args,
                pipfile_category=pipfile_category,
                index_name=index_name,
                reverse_deps=reverse_deps,
                explicitly_requested=explicitly_requested,
                category=category,
                has_package_args=has_package_args,
                requested_packages=requested_packages,
                pyproject_targets=pyproject_targets,
                manifest_path=manifest_path,
            )

        # For non-default categories, pass resolved default deps as constraints
        category_default_deps = shared_pins = None
        if (
            category != "default"
            and use_default_constraints
            and resolved_default_deps is not None
        ):
            # These are replaced with the "default" pins below, so the packages
            # that depend on them have to accept those versions.
            if project.lockfile.any_exists:
                shared_pins = _get_outdated_shared_pins(
                    project, lockfile.get("default", {}), lockfile.get(category, {})
                )
            category_default_deps = filter_disjoint_platform_constraints(
                resolved_default_deps,
                project.pipfile.get_section(pipfile_category),
            )

        # Resolve dependencies and update lockfile
        try:
            full_lock_resolution = _resolve_and_update_lockfile(
                project,
                helper_ctx,
                requested_packages=requested_packages,
                pipfile_category=pipfile_category,
                category=category,
                package_args=category_args,
                lockfile=lockfile,
                resolved_default_deps=category_default_deps,
                shared_pins=shared_pins,
                edited=edited,
            )
        except ResolutionFailure as exc:
            if category_default_deps:
                _explain_conflict(pipfile_category, exc)
            raise

        # Store the full resolution for this category
        if full_lock_resolution:
            category_resolutions[category] = full_lock_resolution
            if category in following:
                # Pins kept for other platforms were not resolved. Compared with
                # themselves, they would always look up to date.
                [category_resolutions[category]] = _get_active_pins(
                    project, full_lock_resolution
                )

            # Clean up unused dependencies, passing the reverse-dependency map so
            # that transitive deps of un-upgraded (pinned) packages are preserved.
            _clean_unused_dependencies(
                project,
                lockfile,
                category,
                full_lock_resolution,
                original_lockfile,
                reverse_deps,
            )

        # After resolving default, capture resolved pins for constraining
        # subsequent categories.
        if category == "default":
            resolved_default_deps = lockfile.get("default", {})
            # Another section can have a shared dependency at its old version.
            # Installing both sections would then fail or break one of them.
            if use_default_constraints and project.lockfile.any_exists:
                following.update(
                    section
                    for section in lockfile
                    if not section.startswith("_")
                    and section not in categories
                    and _get_outdated_shared_pins(
                        project,
                        resolved_default_deps,
                        lockfile[section],
                        original_lockfile.get("default"),
                    )
                )
                categories.extend(sorted(following))

        # Reset package args for next category if needed
        if not has_package_args:
            package_args = []

    if not project.lockfile.any_exists:
        # Only the requested packages were resolved. Without a lock, as_dict() fills
        # the rest with raw Pipfile entries, which cannot be installed.
        # Rebuild every section when creating the first lock.
        _resolution_cache.clear()
        do_lock(project, helper_ctx)
        return

    # Overwrite any non-default category packages with default packages,
    # but only when use_default_constraints is enabled.
    if use_default_constraints:
        for category in categories:
            if category in following:
                lockfile[category] = _follow_default_pins(
                    project, lockfile["default"], lockfile[category]
                )
            elif category != "default" and lockfile.get(category):
                lockfile[category].update(
                    overwrite_with_default(
                        lockfile.get("default", {}), lockfile[category]
                    )
                )
        if pyproject_backed and "default" in categories and project.settings.use_pylock:
            _update_shared_pins_in_extras(
                project, helper_ctx, lockfile["default"], original_lockfile["default"]
            )

    # Update and write lockfile
    meta = project.lockfile.meta()
    if was_stale:
        # Only the requested packages were resolved. With other Pipfile edits left,
        # the current hash would make verify and --deploy accept an incomplete lock.
        unlocked = _get_unlocked_names(project, lockfile, category_resolutions)
        if unlocked:
            err.print(
                f"Lockfile is out of date for {rich_escape(', '.join(unlocked))}. "
                "Run pipenv lock to refresh it.",
                style="yellow",
            )
            # The recorded hash would match again if the Pipfile edits are undone,
            # but this lock has changed since.
            meta["hash"] = {"sha256": "stale"}
    lockfile["_meta"] = meta
    from pipenv.utils.pylock import PylockError

    try:
        project.lockfile.write(lockfile)
    except PylockError:
        sys.exit(1)
