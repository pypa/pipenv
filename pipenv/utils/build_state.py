"""Persisted "last successful build selection" state for ``pipenv build`` /
``pipenv publish``.

The build routine records the artifacts it produced (paths, sizes, SHA-256
digests, normalized name/version) so a later ``pipenv publish`` can re-verify
and upload exactly the bytes that were built, without globbing ``dist/`` or
re-deriving anything from the project.

The state file lives under pipenv's cache directory, namespaced per project::

    <PIPENV_CACHE_DIR>/publish/<sha256(str(project_dir))>.json

``project_dir`` is always the *resolved* project directory (``Path(...).resolve()``),
so the key is stable regardless of the caller's cwd.  Absolute paths only in the
recorded file entries.

Concurrency note (accepted limitation)
--------------------------------------
There is deliberately no lockfile.  Two concurrent ``pipenv build`` runs in the
same project race on the state file; the last writer wins and the loser's
selection is silently discarded.  This is accepted for now: builds in one
project directory are rare, the file is small, and the write is atomic
(tempfile + ``os.replace``), so a reader never observes a torn payload.  Fixing
the race (e.g. an flock around build+write) is out of scope.

Failure mode: a missing, corrupt, or otherwise unreadable state file is treated
as "no saved selection" — a warning is emitted and ``load_selection`` returns
``None``.  It never raises.
"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
import warnings
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 1
_CHUNK_SIZE = 64 * 1024

__all__ = [
    "BuildSelection",
    "SelectionFile",
    "SCHEMA_VERSION",
    "load_selection",
    "write_selection",
    "invalidate",
    "selection_path",
    "verify_selection",
]


@dataclass(frozen=True, slots=True)
class SelectionFile:
    """One recorded build artifact."""

    path: str
    filename: str
    kind: str
    size: int
    sha256: str


@dataclass(frozen=True, slots=True)
class BuildSelection:
    """The decoded contents of a schema-v1 selection state file."""

    project_directory: str
    built_at: str
    name: str
    version: str
    files: tuple[SelectionFile, ...]


def _default_cache_dir() -> Path:
    from pipenv.environments import Setting

    return Path(Setting().PIPENV_CACHE_DIR)


def _resolve_cache_dir(cache_dir: Path | str | None) -> Path:
    if cache_dir is None:
        return _default_cache_dir()
    return Path(cache_dir)


def _resolve_project_dir(project_dir: Path | str) -> Path:
    # Consistent resolve() semantics everywhere — no abs()/resolve() mix.
    return Path(project_dir).resolve()


def selection_path(project_dir: Path | str, cache_dir: Path | str | None = None) -> Path:
    """Return the state file path for ``project_dir``.

    The key is ``sha256(str(resolved_project_dir))`` so it does not depend on
    the process cwd.
    """
    resolved = _resolve_project_dir(project_dir)
    digest = hashlib.sha256(str(resolved).encode("utf-8")).hexdigest()
    return _resolve_cache_dir(cache_dir) / "publish" / f"{digest}.json"


def _field(obj: Any, name: str) -> Any:
    """Duck-typed field access: attribute first, then mapping lookup."""
    if isinstance(obj, dict):
        if name in obj:
            return obj[name]
        raise KeyError(name)
    try:
        return getattr(obj, name)
    except AttributeError:
        try:
            return obj[name]
        except (KeyError, TypeError) as exc:
            raise KeyError(name) from exc


def _file_entry_from_info(info: Any) -> SelectionFile:
    raw_path = _field(info, "path")
    path = Path(raw_path).resolve()
    size = _field(info, "size")
    if not isinstance(size, int) or isinstance(size, bool) or size < 0:
        raise ValueError(f"invalid size for {path}: {size!r}")
    sha256 = str(_field(info, "sha256"))
    return SelectionFile(
        path=str(path),
        filename=str(_field(info, "filename")),
        kind=str(_field(info, "kind")),
        size=size,
        sha256=sha256,
    )


def write_selection(
    project_dir: Path | str,
    infos: Sequence[Any],
    *,
    cache_dir: Path | str | None = None,
) -> BuildSelection:
    """Record ``infos`` as the last successful build selection for ``project_dir``.

    ``infos`` is a sequence of file-info objects (or mappings) carrying
    ``path``, ``filename``, ``kind``, ``size``, ``sha256`` plus the shared
    ``name`` and ``version`` of the release (taken from the first entry).
    An empty ``infos`` raises :class:`ValueError`.

    The state file is written atomically (tempfile + ``os.replace``) with
    mode ``0o600``; the ``publish/`` directory is created on demand.
    """
    file_infos = list(infos)
    if not file_infos:
        raise ValueError("cannot record an empty build selection")

    name = str(_field(file_infos[0], "name"))
    version = str(_field(file_infos[0], "version"))
    if not name or not version:
        raise ValueError("build selection requires a non-empty name and version")

    files = tuple(_file_entry_from_info(info) for info in file_infos)
    built_at = datetime.now(UTC).isoformat()
    resolved = _resolve_project_dir(project_dir)

    payload = {
        "schema": SCHEMA_VERSION,
        "project_directory": str(resolved),
        "built_at": built_at,
        "name": name,
        "version": version,
        "files": [
            {
                "path": f.path,
                "filename": f.filename,
                "kind": f.kind,
                "size": f.size,
                "sha256": f.sha256,
            }
            for f in files
        ],
    }

    target = selection_path(resolved, cache_dir=cache_dir)
    parent = target.parent
    parent.mkdir(parents=True, exist_ok=True)

    body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    tmp = tempfile.NamedTemporaryFile(
        mode="wb",
        delete=False,
        dir=str(parent),
        prefix=target.name + ".",
        suffix=".tmp",
    )
    try:
        try:
            os.chmod(tmp.name, 0o600)
            tmp.write(body)
            tmp.flush()
            os.fsync(tmp.fileno())
        finally:
            tmp.close()
        os.replace(tmp.name, target)
    except BaseException:
        try:
            os.unlink(tmp.name)
        except OSError:
            # Preserve the original write error if temporary file cleanup fails.
            pass
        raise

    return BuildSelection(
        project_directory=str(resolved),
        built_at=built_at,
        name=name,
        version=version,
        files=files,
    )


def _parse_selection(payload: Any) -> BuildSelection:
    if not isinstance(payload, dict):
        raise ValueError("state file is not a JSON object")
    if payload.get("schema") != SCHEMA_VERSION:
        raise ValueError(f"unsupported schema: {payload.get('schema')!r}")

    project_directory = payload["project_directory"]
    built_at = payload["built_at"]
    name = payload["name"]
    version = payload["version"]
    if not all(isinstance(v, str) and v for v in (project_directory, built_at, name)):
        raise ValueError("missing or invalid top-level string fields")
    if not isinstance(version, str) or not version:
        raise ValueError("missing or invalid version")
    datetime.fromisoformat(built_at)

    files_raw = payload["files"]
    if not isinstance(files_raw, list):
        raise ValueError("'files' is not a list")
    files: list[SelectionFile] = []
    for entry in files_raw:
        if not isinstance(entry, dict):
            raise ValueError("file entry is not an object")
        path = entry["path"]
        filename = entry["filename"]
        kind = entry["kind"]
        size = entry["size"]
        sha256 = entry["sha256"]
        if not all(isinstance(v, str) and v for v in (path, filename, kind, sha256)):
            raise ValueError("file entry has missing or invalid string fields")
        if not Path(path).is_absolute():
            raise ValueError(f"file path is not absolute: {path!r}")
        if not isinstance(size, int) or isinstance(size, bool) or size < 0:
            raise ValueError(f"file entry has invalid size: {size!r}")
        files.append(
            SelectionFile(
                path=path, filename=filename, kind=kind, size=size, sha256=sha256
            )
        )

    return BuildSelection(
        project_directory=project_directory,
        built_at=built_at,
        name=name,
        version=version,
        files=tuple(files),
    )


def load_selection(
    project_dir: Path | str, *, cache_dir: Path | str | None = None
) -> BuildSelection | None:
    """Return the saved selection for ``project_dir``, or ``None``.

    A missing file means "no saved selection" and returns ``None`` silently.
    A corrupt, unreadable, or schema-mismatched file also returns ``None``,
    but emits a warning — it never raises.
    """
    target = selection_path(project_dir, cache_dir=cache_dir)
    try:
        raw = target.read_bytes()
    except FileNotFoundError:
        return None
    except OSError as exc:
        warnings.warn(
            f"Ignoring unreadable build selection at {target}: {exc}", stacklevel=2
        )
        return None

    try:
        payload = json.loads(raw)
        selection = _parse_selection(payload)
        if selection.project_directory != str(_resolve_project_dir(project_dir)):
            raise ValueError("selection belongs to a different project")
        return selection
    except (
        json.JSONDecodeError,
        UnicodeDecodeError,
        KeyError,
        TypeError,
        ValueError,
    ) as exc:
        warnings.warn(
            f"Ignoring corrupt build selection at {target}: {exc}", stacklevel=2
        )
        return None


def invalidate(project_dir: Path | str, *, cache_dir: Path | str | None = None) -> None:
    """Remove the saved selection for ``project_dir`` (missing file is fine)."""
    selection_path(project_dir, cache_dir=cache_dir).unlink(missing_ok=True)


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        while True:
            chunk = handle.read(_CHUNK_SIZE)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def verify_selection(sel: BuildSelection) -> tuple[bool, list[str]]:
    """Re-check existence, size and SHA-256 of every recorded file.

    Returns ``(ok, problems)`` where ``problems`` is a list of human-readable
    descriptions; ``ok`` is ``True`` when the list is empty.
    """
    problems: list[str] = []
    for entry in sel.files:
        path = Path(entry.path)
        if not path.is_file():
            problems.append(f"{entry.filename}: missing file {entry.path}")
            continue
        try:
            actual_size = path.stat().st_size
        except OSError as exc:
            problems.append(f"{entry.filename}: cannot stat {entry.path}: {exc}")
            continue
        if actual_size != entry.size:
            problems.append(
                f"{entry.filename}: size changed (recorded {entry.size}, now {actual_size})"
            )
        try:
            actual_sha = _sha256_file(path)
        except OSError as exc:
            problems.append(f"{entry.filename}: cannot read {entry.path}: {exc}")
            continue
        if actual_sha != entry.sha256:
            problems.append(
                f"{entry.filename}: sha256 mismatch "
                f"(recorded {entry.sha256}, now {actual_sha})"
            )
    return (not problems, problems)
