"""``pipenv version`` — show or set the version declared in pyproject.toml.

Reads and writes only ``[project].version`` in the ``pyproject.toml`` in the
current working directory; it never locates a project elsewhere, never runs a
build backend, and never tags, commits or uploads anything. Writes go through
the atomic T3 edit engine (:func:`pipenv.utils.toml_edit.edit_toml`), so a
failed edit leaves the file byte-identical.
"""

import sys
from pathlib import Path

from pipenv.utils.toml_edit import edit_toml
from pipenv.utils.versions import (
    NoProjectError,
    VersionBumpError,
    VersionError,
    bump,
    normalize_version,
    read_project_version,
)
from pipenv.vendor import tomlkit

_BUMP_KINDS = ("patch", "minor", "major")


def _dynamic_refusal(provider_label):
    label = provider_label or "unknown"
    return (
        f"cannot change the version: it is dynamic "
        f"(provider: {label}); set it in the provider's source instead"
    )


def _read_document(pyproject):
    try:
        raw = pyproject.read_bytes()
    except OSError as exc:
        return None, f"cannot read {pyproject}: {exc}"
    try:
        doc = tomlkit.parse(raw.decode("utf-8-sig"))
    except Exception as exc:
        return None, f"cannot parse {pyproject}: {exc}"
    return doc, None


def do_version(args, state):
    kind = (getattr(args, "kind", "") or "").strip()
    cwd = Path.cwd()
    pyproject = cwd / "pyproject.toml"

    if not pyproject.is_file():
        if (cwd / "Pipfile").is_file():
            print(
                "pipenv version applies to pyproject.toml projects only; "
                "found a Pipfile but no pyproject.toml.",
                file=sys.stderr,
            )
        else:
            print(
                "no pyproject.toml found in the current directory.",
                file=sys.stderr,
            )
        return 1

    doc, error = _read_document(pyproject)
    if error is not None:
        print(error, file=sys.stderr)
        return 1

    try:
        current, is_dynamic, provider_label = read_project_version(doc.unwrap())
    except NoProjectError:
        print(f"{pyproject} has no [project] table.", file=sys.stderr)
        return 1
    except VersionError as exc:
        print(str(exc), file=sys.stderr)
        return 1

    if not kind:
        if is_dynamic:
            label = provider_label or "unknown"
            print(f"version: dynamic (provider: {label})")
        else:
            print(current)
        return 0

    if is_dynamic:
        print(_dynamic_refusal(provider_label), file=sys.stderr)
        return 2

    if kind in _BUMP_KINDS:
        try:
            new_version = bump(current, kind)
        except (VersionBumpError, VersionError) as exc:
            print(str(exc), file=sys.stderr)
            return 2
    else:
        try:
            new_version = normalize_version(kind)
        except VersionError as exc:
            print(
                f"{kind!r} is not a valid version: {exc}. "
                "Use 'patch', 'minor', 'major', or a PEP 440 version.",
                file=sys.stderr,
            )
            return 2

    def _set_version(doc):
        doc["project"]["version"] = new_version

    edit_toml(pyproject, _set_version)
    print(f"{current} -> {new_version}")
    return 0
