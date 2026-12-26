"""Select audit inputs and persist verified replacement locks."""

from pathlib import Path

from pipenv.utils import err
from pipenv.utils.supply_chain import requirement_lines


def locked_requirements(
    lock, categories, environment, skip_editable, require_hashes, no_deps=False
):
    """Return applicable pins without consulting package indexes or builds."""
    return requirement_lines(
        lock,
        categories,
        environment,
        skip_editable,
        require_hashes=require_hashes,
        no_deps=no_deps,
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
