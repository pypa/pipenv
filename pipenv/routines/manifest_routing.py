"""Shared routing for the ``--group`` / ``--optional`` selectors (T12).

Maps the repeatable ``--group`` / ``--optional`` CLI flags (and the
``--dev`` shortcut) to the :mod:`pipenv.utils.manifest_edits` edit targets
used on pyproject.toml-backed projects, and validates the flag
combinations. Pipfile-backed projects keep their legacy behaviour; the
call sites decide which path to take via :func:`is_pyproject_backed`.

Exit codes follow the authoring conventions: usage-ish refusals print a
message and exit 2, unexpected edit failures exit 1.
"""

import os
import sys
from pathlib import Path

from pipenv.patched.pip._vendor.packaging.requirements import (
    InvalidRequirement,
    Requirement,
)
from pipenv.patched.pip._vendor.packaging.utils import canonicalize_name
from pipenv.utils import console, err
from pipenv.utils.manifest_edits import (
    _GROUP_NAME_RE,
    _RESERVED_GROUP_NAMES,
    EditError,
    EditRefusedError,
    EditTarget,
    _normalize_group_name,
)
from pipenv.utils.project_formats import APPLICATION_GROUP, is_application_manifest


def is_pyproject_backed(project) -> bool:
    """True when the project's manifest is a ``pyproject.toml``."""
    location = getattr(getattr(project, "pipfile", None), "location", None)
    if not isinstance(location, (str, os.PathLike)):
        # Be conservative with projects whose manifest location is not a
        # filesystem path (stubbed/mocked projects default to "not pyproject").
        return False
    return Path(location).name == "pyproject.toml"


def _fail(message):
    err.print(message, style="bold red", markup=False, emoji=False)
    sys.exit(2)


def _check_names(names, flag):
    for name in names:
        if not name or not _GROUP_NAME_RE.fullmatch(name):
            _fail(
                f"Invalid {flag} name {name!r}: only ASCII letters, digits, "
                "'-', '.', '_' are allowed, with no leading or trailing "
                "separator."
            )
        if flag == "--group" and _normalize_group_name(name) in _RESERVED_GROUP_NAMES:
            _fail(f"Reserved dependency group name: {name}")


def validate_selection(
    command, *, groups, optionals, dev=False, extras=None, pyproject_backed
):
    """Validate ``--group``/``--optional`` combinations.

    Exits 2 (usage error) on any violation. ``extras`` is the raw ``--extras``
    value (uninstall only); every other command passes ``None``.
    """
    groups = list(groups or ())
    optionals = list(optionals or ())
    if groups and optionals:
        _fail(
            "--group and --optional cannot be used together "
            f"(got --group {' '.join(groups)} and --optional {' '.join(optionals)})."
        )
    if (groups or optionals) and dev:
        _fail("--dev is a Pipfile-era flag; use --group dev")
    if groups and extras:
        _fail(
            f"--group cannot be combined with --extras "
            f"(got --group {' '.join(groups)} --extras {extras})."
        )
    if optionals and extras:
        _fail(
            f"--optional cannot be combined with --extras "
            f"(got --optional {' '.join(optionals)} --extras {extras})."
        )
    _check_names(groups, "--group")
    _check_names(optionals, "--optional")
    if (groups or optionals) and not pyproject_backed:
        _fail(
            f"pipenv {command} --group/--optional require a pyproject.toml-backed project"
        )


def category_groups(categories, *, groups, optionals, dev):
    """Treat one ``--categories NAME`` as ``--group NAME`` for a named package.

    Other selectors win, and several categories keep the default target.
    """
    if groups or optionals or dev or len(categories or ()) != 1:
        return groups
    (name,) = categories
    if name in ("packages", "default"):
        return groups
    if name in ("dev-packages", "develop"):
        return ("dev",)
    _check_names((name,), "--group")
    return (name,)


def edit_targets(project, *, groups, optionals, dev=False):
    """Resolve the T10 edit targets for a selector set.

    Groups/optionals win over ``--dev`` and the default target; the caller
    must run :func:`validate_selection` first (mutual exclusion and the
    pyproject.toml requirement live there).
    """
    groups = list(groups or ())
    optionals = list(optionals or ())
    if groups:
        return [EditTarget("group", group) for group in groups]
    if optionals:
        return [EditTarget("optional", optional) for optional in optionals]
    if dev:
        return [EditTarget("group", "dev")]
    if is_application_manifest(project.pipfile.location):
        # Default installs into an application manifest go to the app group.
        return [EditTarget("group", APPLICATION_GROUP)]
    # Package manifest: dependencies or the half-configured error from T10.
    return [EditTarget("project", None)]


def group_categories(targets):
    """Use the same groups for resolving and installing as for manifest edits."""
    return list(
        dict.fromkeys(
            "dev-packages" if _normalize_group_name(target.name) == "dev" else target.name
            for target in targets
            if target.kind == "group"
        )
    )


def requirement_line(arg):
    """Normalize a CLI requirement argument to a PEP 508 line for storage.

    Strips a leading ``-e `` (editable markers are not representable in
    PEP 508; the install proceeds, the flag is dropped from the stored
    line). Raises :class:`EditRefusedError` for anything that is not a PEP
    508 requirement.
    """
    line = (arg or "").strip()
    if line == "-e":
        raise EditRefusedError(
            f"Cannot record {arg!r} in pyproject.toml: pass a PEP 508 requirement "
            "such as 'name>=1.0' or 'name @ https://...'."
        )
    if line.startswith("-e "):
        line = line[3:].strip()
    try:
        Requirement(line)
    except InvalidRequirement as exc:
        raise EditRefusedError(
            f"Cannot record {arg!r} in pyproject.toml: {exc}. "
            "Pass a PEP 508 requirement such as 'name>=1.0' or "
            "'name @ https://...'."
        ) from exc
    return line


def requirement_name(arg):
    """Return the canonical package name from a CLI argument."""
    line = (arg or "").strip()
    if line.startswith("-e "):
        line = line[3:].strip()
    try:
        req = Requirement(line)
    except InvalidRequirement as exc:
        raise EditRefusedError(
            f"Cannot determine the package name from {arg!r}: {exc}. "
            "Pass a PEP 508 requirement such as 'name>=1.0'."
        ) from exc
    return canonicalize_name(req.name)


def split_requirement_arg(arg):
    """Split an upgrade argument into ``(canonical_name, line_or_None)``.

    A bare name yields ``(name, None)`` — the existing specifier (or none)
    is kept. Anything with a specifier/extras/marker/direct URL is returned
    verbatim as the replacement line.
    """
    line = (arg or "").strip()
    if line.startswith("-e "):
        line = line[3:].strip()
    try:
        req = Requirement(line)
    except InvalidRequirement as exc:
        raise EditRefusedError(
            f"Cannot record {arg!r} in pyproject.toml: {exc}. "
            "Pass a name or a PEP 508 requirement such as 'name>=1.0'."
        ) from exc
    if req.specifier or req.extras or req.marker or req.url:
        return canonicalize_name(req.name), line
    return canonicalize_name(req.name), None


def apply_edits(targets, edit):
    """Preview all targets, then apply. ``edit(target, preview) -> EditResult``.

    The preview pass surfaces validation/refusal errors before any file is
    touched, so a failure on target N does not leave targets 1..N-1 edited.
    """
    for target in targets:
        edit(target, True)
    return [edit(target, False) for target in targets]


def run_edit(fn):
    """Run a T10 edit closure, exiting 2 on refusal and 1 on failure."""
    try:
        return fn()
    except EditRefusedError as exc:
        err.print(str(exc))
        sys.exit(2)
    except EditError as exc:
        err.print(str(exc))
        sys.exit(1)
    except Exception as exc:
        err.print(f"Failed to update pyproject.toml: {exc}", markup=False)
        sys.exit(1)


def print_results(results):
    for result in results:
        console.print(result.message)
