"""Distribution-name validation and import-name derivation.

Pure stdlib + vendored ``packaging`` (``canonicalize_name``). No I/O,
no printing — every function either returns a value or raises one of the
two module errors with a human-readable reason.

Distribution names follow PEP 503: comparison and storage are done on the
canonical (lowercased, runs of ``-``/``_``/``.`` collapsed to a single
``-``) form produced by ``packaging.utils.canonicalize_name``. The
accepted raw alphabet is strictly ``A-Za-z0-9._-``; anything else (spaces,
slashes, non-ASCII such as ``café``) is rejected. Leading/trailing
separators (``.``, ``-``, ``_``) are rejected rather than silently
stripped. The 214-character cap is the PyPI upload limit, treated here as
a sanity bound — it is not a PEP 508 requirement (PEP 508 only bounds the
name regex).

Import names (module names) are a separate namespace and are *not*
canonicalized: PEP 503 does not apply to module names. Derivation
lowercases the distribution name, collapses runs of characters that are
not alphanumeric (Unicode-aware — Unicode letters/digits are kept) into a
single ``_``, and strips leading/trailing ``_``. Stripping means a
distribution like ``_internal`` derives to ``internal``, and ``-foo``
derives to ``foo``; a leading ``_`` in an *explicitly provided* import
name is fine (``validate_import_name("_internal")`` passes) — only
derivation strips. The derived result must satisfy ``str.isidentifier()``
and must not be a Python keyword; otherwise :class:`ImportNameError` is
raised and the caller is expected to require an explicit ``--import-name``.
Unicode example: ``café`` derives to ``café`` (valid identifier). ASCII
input yields ASCII output.
"""

import keyword
import re

from pipenv.patched.pip._vendor.packaging.utils import canonicalize_name

MAX_DISTRIBUTION_NAME_LENGTH = 214
_ALLOWED_CHARS = re.compile(r"^[A-Za-z0-9._-]+$")
_SEPARATORS = ".-_"


class DistributionNameError(Exception):
    """Raised when a distribution name fails validation."""


class ImportNameError(Exception):
    """Raised when an import name fails validation or cannot be derived."""


def validate_distribution_name(name):
    """Validate and canonicalize a distribution name.

    Returns the PEP 503 normalized (``canonicalize_name``) form of *name*.

    :raises DistributionNameError: if the name is empty, longer than 214
        characters, has a leading/trailing ``.``/``-``/``_``, or contains
        characters outside ``A-Za-z0-9._-``.
    """
    if not isinstance(name, str) or not name:
        raise DistributionNameError("distribution name must not be empty")
    if len(name) > MAX_DISTRIBUTION_NAME_LENGTH:
        raise DistributionNameError(
            f"distribution name is {len(name)} characters; the limit is "
            f"{MAX_DISTRIBUTION_NAME_LENGTH} (PyPI upload cap)"
        )
    if name[0] in _SEPARATORS or name[-1] in _SEPARATORS:
        raise DistributionNameError(
            f"distribution name {name!r} has a leading or trailing separator "
            "(one of '.', '-', '_'); remove it or pass an explicit name"
        )
    if not _ALLOWED_CHARS.match(name):
        bad = sorted(
            {
                ch
                for ch in name
                if not (ch.isascii() and (ch.isalnum() or ch in _SEPARATORS))
            }
        )
        raise DistributionNameError(
            f"distribution name {name!r} contains invalid character(s) "
            f"{''.join(bad)!r}; only A-Za-z0-9, '.', '-', '_' are allowed"
        )
    return canonicalize_name(name)


def derive_import_name(name):
    """Derive a import (module) name from a distribution name.

    Lowercases *name*, collapses runs of non-alphanumeric characters into
    a single ``_`` (Unicode-aware: Unicode letters and digits are kept),
    and strips leading/trailing ``_``. The result must satisfy
    ``str.isidentifier()`` and must not be a Python keyword.

    Note: leading/trailing underscores produced by the collapse are
    stripped, so ``_internal`` derives to ``internal`` and ``-foo``
    derives to ``foo``. Pass the result through :func:`validate_import_name`
    if you need a guaranteed round-trip.

    :raises ImportNameError: if the derivation is empty, is not a valid
        identifier, or is a Python keyword (e.g. ``7zip``, ``class``).
    """
    lowered = name.lower()
    chars = [ch if ch.isalnum() else "_" for ch in lowered]
    collapsed = re.sub(r"_+", "_", "".join(chars)).strip("_")
    if not collapsed:
        raise ImportNameError(
            f"cannot derive an import name from {name!r}: nothing remains "
            "after collapsing separators"
        )
    if not collapsed.isidentifier():
        raise ImportNameError(
            f"cannot derive an import name from {name!r}: {collapsed!r} is not "
            "a valid Python identifier (module names may not start with a digit); "
            "an explicit --import-name is required"
        )
    if keyword.iskeyword(collapsed):
        raise ImportNameError(
            f"cannot derive an import name from {name!r}: {collapsed!r} is a "
            "Python keyword; an explicit --import-name is required"
        )
    return collapsed


def validate_import_name(name):
    """Validate an explicitly provided import (module) name.

    Returns *name* unchanged. The name must satisfy ``str.isidentifier()``
    and must not be a Python keyword. Builtin names (``list``, ``type``,
    ...) are intentionally allowed — PEP 8 ambiguity is out of scope.

    :raises ImportNameError: if *name* is not a valid identifier or is a
        Python keyword.
    """
    if not isinstance(name, str) or not name.isidentifier():
        raise ImportNameError(f"import name {name!r} is not a valid Python identifier")
    if keyword.iskeyword(name):
        raise ImportNameError(f"import name {name!r} is a Python keyword")
    return name


def format_name_mapping(dist, import_name):
    """Render the ``dist -> import_name`` mapping for display."""
    return f"{dist} → {import_name}"
