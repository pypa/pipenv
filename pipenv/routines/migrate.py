"""Explicit, reversible migration of a Pipfile checkout."""

import json
import re
import stat
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory

from pipenv.exceptions import PipenvUsageError
from pipenv.patched.pip._vendor.packaging.markers import Marker
from pipenv.patched.pip._vendor.packaging.specifiers import SpecifierSet
from pipenv.patched.pip._vendor.packaging.utils import canonicalize_name
from pipenv.utils import console
from pipenv.utils.dependencies import COMPARE_OP
from pipenv.utils.project_formats import (
    optional_dependency_refs,
    pop_vcs_url,
    read_manifest,
    read_optional_dependencies,
    write_manifest,
)
from pipenv.utils.pylock import PylockFile, _lockfile_path
from pipenv.vendor import tomlkit


def _check_pins(original, staged):
    converted = staged.convert_to_pipenv_lockfile()
    for category, entries in original.items():
        if category == "_meta":
            continue
        actual = {canonicalize_name(k): v for k, v in converted.get(category, {}).items()}
        for name, item in entries.items():
            target = actual.get(canonicalize_name(name))
            # A marker-excluded placeholder has no artifact to export.
            if (
                item.get("version") == "*"
                and item.get("markers")
                and not item.get("hashes")
            ):
                continue
            keys = (
                "version",
                "git",
                "svn",
                "hg",
                "bzr",
                "ref",
                "editable",
                "path",
                "file",
            )
            # The converted entry spells local paths with a leading ``./``.
            pin = {k: item[k] for k in keys if k in item}
            if isinstance(pin.get("path"), str):
                pin["path"] = _lockfile_path(pin["path"])
            if target is None or any(v != target.get(k) for k, v in pin.items()):
                raise PipenvUsageError(f"Cannot preserve the pin for {category}.{name}.")
            if set(item.get("hashes", [])) != set(target.get("hashes", [])):
                raise PipenvUsageError(f"Cannot preserve hashes for {category}.{name}.")


def _comparable(entry):
    spec = {"version": entry} if isinstance(entry, str) else dict(entry)
    version = spec.pop("version", "*")
    if version and version != "*":
        # A Pipfile version without an operator is an exact pin.
        if not COMPARE_OP.match(version):
            version = f"=={version}"
        spec["version"] = SpecifierSet(version)
    if "markers" in spec:
        spec["markers"] = Marker(spec["markers"])
    if "extras" in spec:
        spec["extras"] = sorted(spec["extras"])
    if vcs_url := pop_vcs_url(spec):
        spec["vcs_url"] = vcs_url
    return spec


def _prepare_manifest(project, dest, *, has_legacy_lock):
    doc = (
        tomlkit.parse(dest.read_text(encoding="utf-8-sig"))
        if dest.exists()
        else tomlkit.document()
    )
    data = project.pipfile.parsed.unwrap()
    settings = data.setdefault("pipenv", {})
    for key in ("lock_format", "use_pylock", "pylock_name"):
        settings.pop(key, None)
    if "build-system" in data:
        if "build-system" in doc and doc["build-system"] != data["build-system"]:
            raise PipenvUsageError("Conflicting build-system settings.")
        doc["build-system"] = data["build-system"]
    if "dev" in data:
        raise PipenvUsageError("Rename the custom dev category before migrating.")
    if "pipenv" in doc.get("tool", {}) or doc.get("dependency-groups"):
        raise PipenvUsageError(
            "Existing Pipenv settings or dependency groups need a manual merge."
        )
    if "project" not in doc:
        # Migration produces a package manifest, so synthesize [project] here
        # (write_manifest classifies non-empty tool-only manifests as
        # applications and will not synthesize it).
        name = re.sub(r"[^a-zA-Z0-9]+", "-", dest.parent.name).strip("-")
        doc["project"] = {"name": name or "application", "version": "0.1.0"}
    metadata = doc.get("project", {})
    if metadata.get("dependencies") or "dependencies" in metadata.get("dynamic", []):
        raise PipenvUsageError("Existing project dependencies need a manual merge.")
    before = metadata.get("requires-python")
    scripts = data.get("scripts")
    if isinstance(scripts, dict):
        for name, script in scripts.items():
            # Only an inline table is accepted for a callable script.
            if isinstance(script, dict):
                scripts[name] = tomlkit.inline_table()
                scripts[name].update(script)
    text = write_manifest(doc, data, dest.parent)
    if before and before != doc["project"].get("requires-python"):
        raise PipenvUsageError("The projects specify different Python requirements.")
    parsed_dest = tomlkit.parse(text)
    optional_dependencies = read_optional_dependencies(parsed_dest)
    optional_refs = optional_dependency_refs(parsed_dest)
    if has_legacy_lock and (any(optional_dependencies.values()) or optional_refs):
        raise PipenvUsageError(
            "Pipfile.lock does not record the project's own optional dependency groups. "
            "It records extras requested on individual dependencies, such as requests[socks]. "
            "Move Pipfile.lock out of the project and set aside any existing Pipfile.bak. "
            "Run pipenv migrate without --dry-run or --keep-legacy, then run pipenv lock "
            "to include the extras. The new lock may choose different versions."
        )
    normalized = read_manifest(parsed_dest)
    for key in ("scripts", "source", "pipenv", "requires"):
        if data.get(key) and data[key] != normalized.get(key):
            raise PipenvUsageError(f"Cannot preserve the Pipfile {key} section.")
    for category in project.pipfile.get_package_categories():
        before_deps = {k: _comparable(v) for k, v in data.get(category, {}).items()}
        after_deps = {k: _comparable(v) for k, v in normalized.get(category, {}).items()}
        if before_deps != after_deps:
            raise PipenvUsageError(f"Cannot preserve {category} dependencies.")
    digest = project.pipfile.hash_data(
        normalized,
        optional_dependencies=optional_dependencies,
        optional_refs=optional_refs,
    )
    return text, digest, {name: {} for name in optional_dependencies}


def migrate(project, *, dry_run=False, keep_legacy=False):
    manifest = Path(project.pipfile.location)
    if manifest.name != "Pipfile" or not manifest.is_file():
        raise PipenvUsageError("A Pipfile is required for migration.")
    directory = manifest.parent
    lock = directory / "Pipfile.lock"
    dest = directory / "pyproject.toml"
    pylock = directory / "pylock.toml"
    legacy = [manifest] + ([lock] if lock.exists() else [])
    if any(p.is_symlink() for p in (manifest, lock, dest, pylock)):
        raise PipenvUsageError("Migration requires regular project files.")
    if project.lockfile.pylock_exists:
        raise PipenvUsageError("An existing pylock file needs a manual merge.")
    backups = {p: p.with_name(p.name + ".bak") for p in legacy} if not keep_legacy else {}
    if any(p.exists() or p.is_symlink() for p in backups.values()):
        raise PipenvUsageError("Move existing .bak files before migrating.")

    # Reading artifact metadata can take some time. Check for concurrent
    # edits again before publishing the staged pair.
    originals = {
        p: p.read_bytes() if p.exists() else None for p in (manifest, lock, dest, pylock)
    }
    has_legacy_lock = originals[lock] is not None
    text, digest, extras_data = _prepare_manifest(
        project, dest, has_legacy_lock=has_legacy_lock
    )
    with TemporaryDirectory(dir=directory) as tmp:
        stage = Path(tmp)
        new_manifest = stage / dest.name
        new_manifest.write_text(text, encoding="utf-8")
        new_manifest.chmod(
            stat.S_IMODE(manifest.stat().st_mode)
            & (dest.stat().st_mode if dest.exists() else 0o666)
        )
        outputs = {dest: new_manifest}
        if has_legacy_lock:
            data = json.loads(lock.read_text(encoding="utf-8-sig"))
            if not isinstance(data, dict) or not all(
                isinstance(entries, dict) for entries in data.values()
            ):
                raise PipenvUsageError("Malformed Pipfile.lock. Run pipenv lock first.")
            if (
                data.get("_meta", {}).get("hash", {}).get("sha256")
                != project.pipfile.calculate_hash()
            ):
                raise PipenvUsageError("Pipfile.lock is stale. Run pipenv lock first.")
            data["_meta"]["hash"]["sha256"] = digest
            staged = PylockFile.from_lockfile(
                lock,
                pylock_path=stage / pylock.name,
                lockfile_data=data,
                extras_data=extras_data,
            )
            staged.write()
            loaded = PylockFile.from_path(staged.path)
            loaded.validate()
            _check_pins(data, loaded)
            staged.path.chmod(stat.S_IMODE(lock.stat().st_mode))
            outputs[pylock] = staged.path

        summary = ", ".join(p.name for p in outputs)
        if dry_run:
            console.print(f"Would write {summary}. No files changed.")
        else:
            # Install validated files on the same filesystem. Undo each
            # successful rename if a later operation fails.
            for path, original in originals.items():
                if (
                    path.is_symlink()
                    or (path.read_bytes() if path.exists() else None) != original
                ):
                    raise PipenvUsageError(f"{path.name} changed during migration.")
            with ExitStack() as rollback:
                if dest.exists():
                    saved = stage / "original.toml"
                    dest.replace(saved)
                    rollback.callback(saved.replace, dest)
                for path, source in outputs.items():
                    source.replace(path)
                    rollback.callback(path.unlink)
                for path, backup in backups.items():
                    if backup.exists() or backup.is_symlink():
                        raise PipenvUsageError(f"{backup.name} already exists.")
                    path.replace(backup)
                    rollback.callback(backup.replace, path)
                rollback.pop_all()
            console.print(f"Wrote {summary}.")
        if keep_legacy:
            console.print("Pipfile remains active until you move the legacy files.")
        else:
            console.print(
                "Legacy backups: " + ", ".join(p.name for p in backups.values())
            )
