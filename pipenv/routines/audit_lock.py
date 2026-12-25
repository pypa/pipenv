"""Select audit inputs and persist verified replacement locks."""

import re
import shutil
import tempfile
from pathlib import Path

from pipenv.patched.pip._vendor.packaging.markers import Marker
from pipenv.patched.pip._vendor.packaging.utils import canonicalize_name
from pipenv.patched.pip._vendor.packaging.version import Version
from pipenv.utils import err
from pipenv.utils.dependencies import (
    get_lockfile_section_using_pipfile_category,
    parse_categories,
    requirement_from_lockfile,
)


def _sections(lock, categories):
    available = [key for key in lock if key != "_meta"]
    if not available:
        raise ValueError("Lock contains no dependency categories.")
    selected = [
        get_lockfile_section_using_pipfile_category(key)
        for key in parse_categories(categories)
    ]
    if categories and not selected:
        raise ValueError("Select at least one lock category.")
    for key in dict.fromkeys(selected or available):
        if key not in available or not isinstance(lock[key], dict):
            raise ValueError(f"Unknown or invalid lock category: {key}")
        yield lock[key]


def locked_requirements(
    lock, categories, environment, skip_editable, require_hashes, no_deps=False
):
    """Return applicable pins without consulting package indexes or executing builds."""
    include_hashes = require_hashes or not no_deps
    pins = {}
    for section in _sections(lock, categories):
        for name, entry in section.items():
            if isinstance(entry, str):
                entry = {"version": "==" + entry.removeprefix("==")}
            if skip_editable and entry.get("editable"):
                continue
            if any(
                entry.get(key) and not Marker(entry[key]).evaluate(environment)
                for key in ("markers", "os_markers")
            ):
                continue
            version = entry.get("version", "")
            if not version.startswith("==") or "*" in version:
                raise ValueError(
                    f"Cannot audit {name} without an exact locked version. "
                    "Select other categories or audit the installed environment."
                )
            key = canonicalize_name(name, validate=True)
            pin = Version(version[2:])
            if key in pins and pins[key]["version"] != pin:
                raise ValueError(
                    f"Conflicting locked versions of {name}. "
                    "Audit each category separately with --categories."
                )
            hashes = pins.setdefault(key, {"version": pin, "hashes": set()})["hashes"]
            values = entry.get("hashes", [])
            if not isinstance(values, list) or any(
                not isinstance(value, str)
                or not re.fullmatch(r"[a-zA-Z0-9_-]+:[a-fA-F0-9]+", value)
                for value in values
            ):
                raise ValueError(f"Invalid locked hashes for {name}.")
            if require_hashes and not values:
                raise ValueError(f"Missing locked hashes for {name}.")
            if include_hashes:
                hashes.update(values)

    # pip-audit treats any hash as enabling hash mode for the entire input.
    hashed = include_hashes and all(entry["hashes"] for entry in pins.values())
    if not hashed and any(entry["hashes"] for entry in pins.values()):
        err.print("Some pins have no hashes. Auditing exact versions only.")

    lines = []
    for name, pin_data in pins.items():
        entry = {"version": f"=={pin_data['version']}"}
        if hashed:
            entry["hashes"] = sorted(pin_data["hashes"])
        lines.append(requirement_from_lockfile(name, entry))
    return lines, hashed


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


def resolve_candidate(project, system, pypi_mirror, original):
    """Only re-lock a project whose Pipfile describes the current primary lock."""
    from pipenv.routines.context import RoutineContext
    from pipenv.routines.lock import do_lock

    lock = project.lockfile
    recorded = (
        lock.pylock_pipfile_hash
        if lock.pylock_is_primary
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
    if not lock.pylock_is_primary and not {"default", "develop"} <= original.keys():
        raise ValueError("Run pipenv lock to repair missing lock sections before --fix.")
    if lock.pylock_is_primary and (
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
    if not any(entries for key, entries in candidate.items() if key != "_meta"):
        raise ValueError("Refusing to replace the lock with an empty resolution.")
    candidate["_meta"] = lock.meta()
    if candidate["_meta"]["hash"]["sha256"] != recorded:
        raise ValueError("Pipfile changed during resolution. Run pipenv lock again.")
    return candidate


def write_candidate(project, candidate):
    """Undo the first atomic replacement if the second lock cannot be written."""
    from pipenv.utils.pylock import PylockError

    lock = project.lockfile
    if project.settings.lock_format != "both":
        lock.write(candidate)
        return

    # Prepare the rollback on the same filesystem before committing either file.
    path = Path(lock.location)
    with tempfile.TemporaryDirectory(dir=path.parent) as directory:
        backup = Path(directory) / path.name
        existed = path.exists()
        if existed:
            shutil.copy2(path, backup, follow_symlinks=False)
        try:
            lock.write(candidate)
        except PylockError:
            # The writer only enters pylock generation after replacing Pipfile.lock.
            if existed:
                backup.replace(path)
            else:
                path.unlink(missing_ok=True)
            raise


def show_pin_changes(original, candidate):
    """Preview all changed pins, including unrelated updates from a full lock."""
    for category in sorted((original.keys() | candidate.keys()) - {"_meta"}):
        before = original.get(category, {})
        after = candidate.get(category, {})
        for name in sorted(before.keys() | after.keys()):
            old = before.get(name, {})
            new = after.get(name, {})
            old_pin = old if isinstance(old, str) else old.get("version")
            new_pin = new if isinstance(new, str) else new.get("version")
            if old_pin != new_pin:
                err.print(
                    f"{category}: {name} {old_pin or '(absent)'} -> {new_pin or '(absent)'}",
                    markup=False,
                )
