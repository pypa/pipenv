"""Parsing of wheel and sdist filenames (PEP 427 / PEP 625).

Thin wrappers around the vendored ``packaging.utils`` helpers.  All
parsing functions return ``None`` on failure instead of raising, so
callers can report unparseable filenames without exceptions.
"""

from typing import NamedTuple

from pipenv.patched.pip._vendor.packaging.utils import canonicalize_name
from pipenv.patched.pip._vendor.packaging.utils import (
    parse_sdist_filename as _parse_sdist_filename,
)
from pipenv.patched.pip._vendor.packaging.utils import (
    parse_wheel_filename as _parse_wheel_filename,
)


class WheelInfo(NamedTuple):
    """Parsed wheel filename.

    ``name`` is the canonical (PEP 503 normalized) distribution name,
    ``version`` the normalized version as a string, ``build`` the build tag
    tuple (empty when absent) and ``tags`` the frozenset of tag triples.
    """

    name: str
    version: str
    build: tuple
    tags: frozenset


def canonical_dist_name(name):
    """Return the canonical (PEP 503) form of a distribution name."""
    if not isinstance(name, str):
        raise TypeError(f"Distribution name must be a string, not {name!r}")
    return canonicalize_name(name)


def parse_wheel_filename(name):
    """Parse a wheel filename into a :class:`WheelInfo`.

    Returns ``None`` when the filename does not follow the wheel
    specification instead of raising.
    """
    if not isinstance(name, str) or not name:
        return None
    try:
        name, version, build, tags = _parse_wheel_filename(name)
    except Exception:
        return None
    return WheelInfo(name=str(name), version=str(version), build=build, tags=tags)


def parse_sdist_filename(name):
    """Parse an sdist filename into a ``(name, version)`` tuple.

    ``name`` is canonical and ``version`` a string.  Returns ``None`` when
    the filename does not follow the sdist specification instead of raising.
    """
    if not isinstance(name, str) or not name:
        return None
    try:
        name, version = _parse_sdist_filename(name)
    except Exception:
        return None
    return (str(name), str(version))
