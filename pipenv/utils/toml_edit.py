"""Atomic TOML editing and staged-rollback engine.

Shared by the authoring commands (``init --package``, ``pipenv version`` and
the dependency-edit routines) that need to modify TOML files without leaving
half-written content behind.

Design notes
------------
* :func:`edit_toml` parses the target with the vendored ``tomlkit`` (which
  preserves comments, blank lines and overall layout, so untouched tables
  round-trip byte-identically), applies a caller-supplied ``mutator`` and
  writes the result atomically via
  :func:`pipenv.utils.locking.atomic_open_for_write`. If the file cannot be
  parsed or the mutator raises, the file on disk is left byte-identical and
  the original exception propagates unchanged. Nothing is written unless the
  whole parse -> mutate -> render pipeline succeeded. The original exception
  is deliberately not wrapped: callers (and tests) can catch the exact error
  type raised by tomlkit or by their own mutator.
* Newline style is detected from the raw bytes (``\\r\\n`` vs ``\\n``) and
  applied to the rendered text, so a CRLF file stays CRLF. The written file
  always ends with exactly one newline.
* :func:`stage` snapshots the raw bytes of every path the operation plans to
  create or overwrite. :meth:`StagedEdit.rollback` restores pre-existing
  files byte-for-byte, unlinks files that did not exist before staging, and
  removes directories that the operation created (detected as directories
  that were missing at snapshot time) when they are empty at rollback time.
  Directories that already existed are never removed. Rollback only ever
  touches the staged targets plus the directories recorded at snapshot
  time.
* :meth:`StagedEdit.rollback` is valid only before :meth:`StagedEdit.commit`.
  ``commit()`` clears the snapshot bookkeeping; calling ``rollback()`` after
  ``commit()`` raises ``RuntimeError`` so a reused object cannot accidentally
  undo committed work. ``rollback()`` itself is idempotent.

Return values
-------------
* ``edit_toml(...)`` in normal mode returns the rendered TOML text.
* ``edit_toml(..., preview=True)`` returns a unified diff (``---``/``+++``
  headers) of the old and new text and writes nothing.
* A mutator that returns a non-``None`` object replaces the document to be
  serialized; returning ``None`` (or mutating in place) keeps the mutated
  document.
"""

import difflib
from contextlib import nullcontext
from pathlib import Path

from pipenv.utils.locking import atomic_open_for_write
from pipenv.vendor import tomlkit


def unified_diff(before, after, fromfile, tofile):
    """Return a unified diff between two texts as a single string."""
    return "".join(
        difflib.unified_diff(
            before.splitlines(keepends=True),
            after.splitlines(keepends=True),
            fromfile=str(fromfile),
            tofile=str(tofile),
        )
    )


def _detect_newline(raw):
    crlf = raw.count(b"\r\n")
    lf = raw.count(b"\n") - crlf
    return "\r\n" if crlf > lf else "\n"


def _normalize_newlines(text):
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _exactly_one_trailing_newline(text):
    return text.rstrip("\n") + "\n"


def edit_toml(path, mutator, *, preview=False, guard=None):
    """Edit a TOML file atomically.

    :param path: Path of the TOML file to edit.
    :param mutator: Callable receiving the parsed tomlkit document. It may
        mutate the document in place or return a replacement document.
    :param preview: When true, do not write; return a unified diff string.
    :param guard: Called with the new bytes of the file. It returns a context
        manager, which wraps the write and can raise to prevent it.
    :returns: Rendered TOML text, or the unified diff when ``preview=True``.

    A leading byte order mark is accepted on input and not written back, as
    for the Pipfile.

    Exceptions from tomlkit (unparseable input) or from ``mutator`` propagate
    unchanged and the file on disk is left byte-identical.
    """
    path = Path(path)
    raw = path.read_bytes()
    newline = _detect_newline(raw)
    old_text = _normalize_newlines(raw.decode("utf-8-sig"))
    doc = tomlkit.parse(old_text)
    result = mutator(doc)
    new_doc = result if result is not None else doc
    new_text = _exactly_one_trailing_newline(tomlkit.dumps(new_doc))
    if preview:
        return unified_diff(old_text, new_text, path, path)
    content = new_text.replace("\n", newline).encode("utf-8")
    with (
        guard(content) if guard else nullcontext(),
        atomic_open_for_write(path, binary=True) as stream,
    ):
        stream.write(content)
    return new_text


class StagedEdit:
    """Snapshot-and-rollback helper for multi-file write operations.

    Eagerly snapshots the raw bytes of every staged target at construction
    time. A target that does not exist is recorded as "did not exist".
    ``created_dirs`` may list directories the operation is known to create;
    when omitted, the missing ancestors of each staged target (at snapshot
    time) are tracked instead — the documented heuristic.
    """

    def __init__(self, operations, created_dirs=None):
        self._targets = []
        self._snapshots = {}
        self._created_dirs = set()
        for operation in operations:
            path = Path(operation)
            try:
                snapshot = path.read_bytes()
            except FileNotFoundError:
                snapshot = None
            self._targets.append(path)
            self._snapshots[path] = snapshot
            if created_dirs is None:
                missing = []
                parent = path.parent
                while not parent.exists():
                    missing.append(parent)
                    parent = parent.parent
                self._created_dirs.update(missing)
        if created_dirs is not None:
            self._created_dirs.update(Path(d) for d in created_dirs)
        self._state = "staged"

    def rollback(self):
        """Undo the staged operation.

        Restores pre-existing files byte-for-byte, deletes files that did
        not exist at snapshot time, and removes directories the operation
        created when they are empty. Valid only before :meth:`commit`.
        Idempotent.
        """
        if self._state == "committed":
            raise RuntimeError("cannot rollback() after commit()")
        if self._state == "rolled-back":
            return
        for path in self._targets:
            snapshot = self._snapshots[path]
            if snapshot is None:
                try:
                    path.unlink()
                except FileNotFoundError:
                    pass
            else:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(snapshot)
        for directory in sorted(
            self._created_dirs, key=lambda p: len(p.parts), reverse=True
        ):
            try:
                directory.rmdir()
            except OSError:
                pass
        self._state = "rolled-back"

    def commit(self):
        """Mark the staged operation as committed.

        Clears the snapshot bookkeeping so the object can no longer roll
        back the committed work.
        """
        if self._state == "rolled-back":
            raise RuntimeError("cannot commit() after rollback()")
        self._state = "committed"
        self._snapshots = {}


def stage(operations):
    """Snapshot ``operations`` (paths to be created or overwritten).

    :param operations: Iterable of paths that will be created or overwritten.
    :returns: A :class:`StagedEdit` with ``rollback()`` and ``commit()``.
    """
    return StagedEdit(list(operations))
