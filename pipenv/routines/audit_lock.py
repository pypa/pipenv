"""Select audit inputs and persist verified replacement locks."""

from pathlib import Path

from pipenv.patched.pip._vendor.packaging.version import InvalidVersion, Version
from pipenv.utils import err
from pipenv.utils.dependencies import requirement_from_lockfile
from pipenv.utils.supply_chain import (
    SUPPORTED_DIGEST_ALGORITHMS,
    SupplyChainError,
    requirement_lines,
    select_inventory,
)


def locked_requirements(
    lock,
    categories,
    environment,
    skip_editable,
    require_hashes,
    no_deps=False,
    *,
    extra_sections=None,
):
    """Return applicable pins without consulting package indexes or builds."""
    return requirement_lines(
        lock,
        categories,
        environment,
        skip_editable,
        require_hashes=require_hashes,
        no_deps=no_deps,
        extra_sections=extra_sections,
    )


def locked_command(command, path, lock, **options):
    lines, hashed = locked_requirements(lock, **options)
    path.write_text("\n".join(lines), encoding="utf-8")
    return [
        *command,
        "-r",
        str(path),
        "--disable-pip",
        "--require-hashes" if hashed else "--no-deps",
    ]


def inventory_requirement_lines(inventory, require_hashes, no_deps=False):
    """Render requirement lines from an inventory, pip-hash style.

    Mirrors ``requirement_lines`` semantics: when hash mode is requested and
    every selected entry carries at least one usable (sha256/384/512) digest,
    every line carries ``--hash=`` and the result reports ``hashed=True``; if
    any digest is missing or unsupported, none do and the caller audits exact
    pins only. Selection errors raise :class:`SupplyChainError` (exit-2
    family) instead of the ``ValueError`` used by the Pipfile.lock path.
    """
    include_hashes = require_hashes or not no_deps
    per_entry = []
    for entry in inventory.entries:
        digests = sorted(
            f"{algo}:{digest}"
            for algo, values in entry.hashes.items()
            if algo in SUPPORTED_DIGEST_ALGORITHMS
            for digest in values
        )
        per_entry.append((entry, digests))
    hashed = include_hashes and all(digests for _, digests in per_entry)
    if include_hashes and not hashed and any(digests for _, digests in per_entry):
        err.print("Some pins have no hashes. Auditing exact versions only.")
    lines = []
    for entry, digests in per_entry:
        version = entry.version or ""
        try:
            Version(version)
        except InvalidVersion:
            raise SupplyChainError(
                f"Cannot audit {entry.name}: locked version {version!r} is not "
                "an exact version. Audit each category separately or pin an "
                "exact version in the lock file."
            ) from None
        info = {"version": f"=={version}"}
        if entry.markers:
            info["markers"] = entry.markers
        if hashed:
            info["hashes"] = digests
        lines.append(requirement_from_lockfile(entry.name, info))
    return lines, hashed


def locked_requirements_for_lockfile(
    lock_path, categories, environment, skip_editable, require_hashes, no_deps=False
):
    """Return requirement lines for an explicit lock file (no project needed).

    Format detection and selection are delegated to ``select_inventory``;
    failures there (missing file, directory, ``-``, unknown group,
    environment mismatch, unparseable lock) raise ``SupplyChainError``.
    """
    inventory = select_inventory(
        lock_path=lock_path,
        environment=environment,
        categories=categories or None,
        skip_editable=skip_editable,
    )
    return inventory_requirement_lines(inventory, require_hashes, no_deps=no_deps)


def locked_command_for_lockfile(
    command,
    path,
    lock_path,
    *,
    categories,
    environment,
    skip_editable,
    require_hashes,
    no_deps=False,
):
    """Build the pip-audit command for an explicit lock file."""
    lines, hashed = locked_requirements_for_lockfile(
        lock_path,
        categories,
        environment,
        skip_editable,
        require_hashes,
        no_deps=no_deps,
    )
    path.write_text("\n".join(lines), encoding="utf-8")
    return [
        *command,
        "-r",
        str(path),
        "--disable-pip",
        "--require-hashes" if hashed else "--no-deps",
    ]


def resolve_candidate(project, system, pypi_mirror, original, original_extras):
    """Only re-lock a project whose Pipfile describes the current primary lock."""
    from pipenv.routines.context import RoutineContext
    from pipenv.routines.lock import do_lock
    from pipenv.routines.manifest_routing import is_pyproject_backed

    lock = project.lockfile
    pylock_is_primary = lock.pylock_is_primary
    recorded = (
        lock.pylock_pipfile_hash
        if pylock_is_primary
        else original.get("_meta", {}).get("hash", {}).get("sha256")
    )
    if (
        not project.pipfile.exists
        or not recorded
        or recorded != project.pipfile.calculate_hash()
    ):
        raise ValueError(
            "Run pipenv lock with the current Pipfile before --locked --fix."
        )
    if not pylock_is_primary and not {"default", "develop"} <= original.keys():
        raise ValueError("Run pipenv lock to repair missing lock sections before --fix.")
    if pylock_is_primary and (
        project.settings.lock_format == "pipfile"
        or Path(lock.pylock_location) != Path(lock.pylock_output_path)
    ):
        raise ValueError(
            "Configure lock_format and pylock_name to match the active pylock."
        )
    ctx = RoutineContext.from_cli(
        system=system,
        pypi_mirror=pypi_mirror,
        pre=project.settings.get("allow_prereleases", False),
        quiet=True,
        write=False,
    )
    candidate = do_lock(project, ctx)
    extras = {}
    if pylock_is_primary:
        extras = lock.pending_extras_data
        if extras is None:
            # A pyproject write preserves locked extras when none were resolved.
            extras = original_extras if is_pyproject_backed(project) else {}
    has_category_pins = any(
        entries for key, entries in candidate.items() if key != "_meta"
    )
    if not has_category_pins and not any(extras.values()):
        raise ValueError("Refusing to replace the lock with an empty resolution.")
    candidate["_meta"] = lock.meta()
    if candidate["_meta"]["hash"]["sha256"] != recorded:
        raise ValueError("Pipfile changed during resolution. Run pipenv lock again.")
    return candidate, extras


def show_pin_changes(original, candidate, *, prefix=""):
    """Preview all changed pins, including unrelated updates from a full lock."""
    for category in sorted((original.keys() | candidate.keys()) - {"_meta"}):
        label = f"{prefix}{category}"
        before = original.get(category, {})
        after = candidate.get(category, {})
        for name in sorted(before.keys() | after.keys()):
            old = before.get(name, {})
            new = after.get(name, {})
            old_pin = old if isinstance(old, str) else old.get("version")
            new_pin = new if isinstance(new, str) else new.get("version")
            if old_pin != new_pin:
                err.print(
                    f"{label}: {name} {old_pin or '(absent)'} -> {new_pin or '(absent)'}",
                    markup=False,
                )
