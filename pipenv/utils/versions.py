"""PEP 440 version helpers for pipenv's project authoring tooling.

These helpers parse and normalize versions using the vendored
``packaging`` library, bump plain three-part releases, and detect
dynamic-version providers declared in a ``pyproject.toml``-style document
(plain dict, already parsed by the caller). No backend is executed, no
source files are read, and no environment is consulted.
"""

from pipenv.patched.pip._vendor.packaging.specifiers import InvalidSpecifier, SpecifierSet
from pipenv.patched.pip._vendor.packaging.version import InvalidVersion, Version

__all__ = [
    "NoProjectError",
    "VersionBumpError",
    "VersionError",
    "bump",
    "detect_dynamic",
    "has_dynamic_dependencies",
    "normalize_requires_python",
    "normalize_version",
    "parse_version",
    "read_project_version",
]


class VersionError(ValueError):
    """Raised when a version string cannot be parsed or is missing."""


class VersionBumpError(ValueError):
    """Raised when a version cannot be bumped automatically."""


class NoProjectError(ValueError):
    """Raised when a document has no ``[project]`` table."""


def parse_version(s):
    """Parse ``s`` as a PEP 440 version.

    :param s: the version string to parse.
    :returns: a ``packaging.version.Version`` instance.
    :raises VersionError: if ``s`` is not a valid PEP 440 version.
    """
    try:
        return Version(s)
    except InvalidVersion as exc:
        raise VersionError(f"{s!r} is not a valid PEP 440 version: {exc}") from exc


def normalize_requires_python(spec):
    """Validate a specifier and keep Requires-Python on one metadata line."""
    try:
        SpecifierSet(spec)
    except (InvalidSpecifier, TypeError) as exc:
        raise VersionError(str(exc)) from exc
    return " ".join(spec.splitlines())


def normalize_version(s):
    """Return the canonical (normalized) form of version string ``s``.

    For example, ``2.0.0RC1`` normalizes to ``2.0.0rc1``.

    :raises VersionError: if ``s`` is not a valid PEP 440 version.
    """
    return str(parse_version(s))


def bump(version, kind):
    """Bump a plain three-part release version.

    ``kind`` is one of ``"patch"``, ``"minor"``, ``"major"``. Only plain
    three-part releases (``x.y.z`` with no epoch, pre/post/dev segment, or
    local segment) may be bumped; anything else raises
    :class:`VersionBumpError` and an explicit version is required instead.
    """
    if kind not in ("patch", "minor", "major"):
        raise ValueError(f"kind must be one of 'patch', 'minor', 'major', got {kind!r}")

    parsed = parse_version(version)

    if (
        len(parsed.release) != 3
        or parsed.epoch != 0
        or parsed.pre is not None
        or parsed.post is not None
        or parsed.dev is not None
        or parsed.local is not None
    ):
        raise VersionBumpError(
            f"{version!r} is not a plain three-part release (x.y.z); "
            "an explicit version is required"
        )

    major, minor, patch = parsed.release
    if kind == "patch":
        return f"{major}.{minor}.{patch + 1}"
    if kind == "minor":
        return f"{major}.{minor + 1}.0"
    return f"{major + 1}.0.0"


def _dynamic_values(document):
    project = document.get("project")
    if not isinstance(project, dict):
        return []
    dynamic = project.get("dynamic")
    if not isinstance(dynamic, list):
        return []
    return dynamic


def has_dynamic_dependencies(document):
    """Return True if ``[project].dynamic`` contains ``"dependencies"``."""
    return "dependencies" in _dynamic_values(document)


def _detect_setuptools(tool):
    setuptools = tool.get("setuptools")
    if not isinstance(setuptools, dict):
        return None
    dynamic = setuptools.get("dynamic")
    if not isinstance(dynamic, dict):
        return None
    version = dynamic.get("version")
    if version is None:
        return None
    # String form, e.g. "attr: pkg.__version__" / "file: VERSION", or a dict
    # with an "attr" or "file" key.
    if isinstance(version, str):
        return "setuptools" if version.strip() else None
    if isinstance(version, dict) and ("attr" in version or "file" in version):
        return "setuptools"
    return None


def _detect_hatch(tool):
    hatch = tool.get("hatch")
    if not isinstance(hatch, dict):
        return None
    version = hatch.get("version")
    if version is None:
        return None
    # Bare string (e.g. a path) or a dict with "path" or "source".
    if isinstance(version, str):
        return "hatch" if version.strip() else None
    if isinstance(version, dict) and ("path" in version or "source" in version):
        return "hatch"
    return None


def _detect_poetry(tool):
    poetry = tool.get("poetry")
    if not isinstance(poetry, dict):
        return None
    version = poetry.get("version")
    if isinstance(version, str) and version.strip():
        return "poetry"
    return None


def detect_dynamic(document):
    """Detect whether the project declares a dynamic version.

    :param document: parsed TOML document as a plain dict.
    :returns: ``(is_dynamic, provider_label)`` where ``provider_label`` is
        one of ``"setuptools"``, ``"hatch"``, ``"poetry"``, or ``None`` when
        dynamic versioning is declared but no provider can be detected.
        When ``[project].dynamic`` does not contain ``"version"``, returns
        ``(False, None)``.
    """
    if "version" not in _dynamic_values(document):
        return (False, None)

    tool = document.get("tool")
    if isinstance(tool, dict):
        for detect in (_detect_setuptools, _detect_hatch, _detect_poetry):
            label = detect(tool)
            if label is not None:
                return (True, label)

    return (True, None)


def read_project_version(document):
    """Read the project version from a parsed TOML document.

    :param document: parsed TOML document as a plain dict.
    :returns: ``(version_str, is_dynamic, provider_label)``. When the version
        is dynamic the version string is empty and ``provider_label`` names
        the detected provider (or ``None`` when unknown).
    :raises NoProjectError: if the document has no ``[project]`` table.
    :raises VersionError: if no static version is set and the version is not
        declared dynamic.
    """
    project = document.get("project")
    if not isinstance(project, dict):
        raise NoProjectError("document has no [project] table")

    is_dynamic, provider_label = detect_dynamic(document)
    if is_dynamic:
        return ("", True, provider_label)

    version = project.get("version")
    if version is None:
        raise VersionError(
            "[project] declares no version and does not list 'version' in dynamic"
        )
    return (version, False, None)
