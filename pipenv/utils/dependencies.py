from __future__ import annotations

import ast
import configparser
import os
import re
import tarfile
import tempfile
import tomllib
import zipfile
from collections.abc import Mapping, Sequence
from contextlib import contextmanager
from functools import cache
from pathlib import Path, PurePosixPath
from tempfile import NamedTemporaryFile, TemporaryDirectory
from typing import (
    TYPE_CHECKING,
    Any,
    overload,
)
from urllib.parse import unquote, urljoin, urlparse, urlsplit, urlunparse, urlunsplit

from pipenv.exceptions import PipenvUsageError, RequirementsIndexError

# Lazy: ``pipenv.patched.pip._internal.commands.install.InstallCommand``
# pulls in ~79 ms of pip-internal command/network/cli machinery on
# every ``pipenv`` startup.  Only used in :func:`get_pip_command`.
# Other ``_internal.*`` symbols below (``Link``, ``Downloader``,
# ``PipSession``, ``parse_requirements``, the request constructors,
# ``InstallRequirement``, ``hide_url``, ``VcsSupport``) are all
# function-scope-only and lazy-imported inside their callers so
# ``import pipenv.utils.dependencies`` does not force the heavy
# pip-internal chain.
from pipenv.patched.pip._vendor.packaging.markers import (
    InvalidMarker,
    Marker,
    Op,
    Value,
    Variable,
)
from pipenv.patched.pip._vendor.packaging.requirements import Requirement
from pipenv.patched.pip._vendor.packaging.utils import canonicalize_name
from pipenv.patched.pip._vendor.packaging.version import InvalidVersion, Version, parse

if TYPE_CHECKING:
    from pipenv.patched.pip._internal.commands.install import InstallCommand
    from pipenv.patched.pip._internal.models.link import Link
    from pipenv.patched.pip._internal.req.req_install import InstallRequirement
from pipenv.utils import err
from pipenv.utils.fileutils import (
    create_tracked_tempdir,
)
from pipenv.utils.requirements import redact_auth_from_url

# ``pipenv.utils.unpack`` drags in
# ``pipenv.patched.pip._internal.operations.prepare`` →
# ``pipenv.patched.pip._internal.network.download`` (~26 ms cum) on
# every import.  It's only needed when ``determine_package_name``
# falls into its remote-link branch, so the import is deferred to
# that branch.
from .constants import (
    INSTALLABLE_EXTENSIONS,
    RELEVANT_PROJECT_FILES,
    REMOTE_SCHEMES,
    VCS_LIST,
    VCS_SCHEMES,
)
from .indexes import is_trusted_host, parse_indexes, prepare_pip_source_args
from .internet import get_host_and_port, is_pypi_url, is_valid_url
from .markers import PipenvMarkers

# Same pattern as ``COMPARE_OP`` in ``distlib.util``.  Importing it from
# there would load ``ssl``, ``http.client`` and ``xmlrpc`` on every
# ``pipenv`` startup.
COMPARE_OP = re.compile(r"^(<=?|>=?|={2,3}|[~!]=)\s*")


def get_version(pipfile_entry):
    if str(pipfile_entry) == "{}" or is_star(pipfile_entry):
        return ""

    if hasattr(pipfile_entry, "keys") and "version" in pipfile_entry:
        if is_star(pipfile_entry.get("version")):
            return ""
        version = pipfile_entry.get("version")
        if version is None:
            version = ""
        return version.strip().lstrip("(").rstrip(")")

    if isinstance(pipfile_entry, str):
        return pipfile_entry.strip().lstrip("(").rstrip(")")
    return ""


def python_version(path_to_python):
    """Return the interpreter's full marker version, including prerelease tags."""
    from pipenv.utils.supply_chain import SupplyChainError, probe_environment
    from pipenv.vendor.pythonfinder.utils.path_utils import is_store_placeholder

    if not path_to_python or is_store_placeholder(path_to_python):
        return None
    try:
        return probe_environment(path_to_python)["python_full_version"]
    except SupplyChainError:
        return None


def clean_pkg_version(version):
    """Uses pip to prepare a package version string, from our internal version."""
    return pep440_version(str(version).replace("==", ""))


def parse_categories(value):
    """Split a category list on commas and whitespace."""
    return re.findall(r"[^,\s]+", value or "")


def get_lockfile_section_using_pipfile_category(category):
    if category == "dev-packages":
        return "develop"
    elif category == "packages":
        return "default"
    return category


def get_pipfile_category_using_lockfile_section(category):
    if category == "develop":
        return "dev-packages"
    elif category == "default":
        return "packages"
    return category


_PIP_PYTHON_PATH_UNSET = object()


class HackedPythonVersion:
    """Scoped override of the interpreter pip resolves against.

    Sets ``PIP_PYTHON_PATH`` for the duration of the ``with`` block so the
    patched pip resolver targets the given interpreter, then restores the
    prior state of the variable on exit: unset if it was unset on entry,
    the previous value otherwise. If ``python_path`` is falsy, both
    ``__enter__`` and ``__exit__`` are no-ops (an existing
    ``PIP_PYTHON_PATH`` is left untouched).
    """

    def __init__(self, python_path):
        self.python_path = python_path
        self._previous = _PIP_PYTHON_PATH_UNSET
        self._active = False

    def __enter__(self):
        if not self.python_path:
            return
        self._previous = os.environ.get("PIP_PYTHON_PATH", _PIP_PYTHON_PATH_UNSET)
        os.environ["PIP_PYTHON_PATH"] = str(self.python_path)
        self._active = True

    def __exit__(self, exc_type, exc_value, traceback):
        if not self._active:
            return False
        if self._previous is _PIP_PYTHON_PATH_UNSET:
            os.environ.pop("PIP_PYTHON_PATH", None)
        else:
            os.environ["PIP_PYTHON_PATH"] = self._previous
        self._active = False
        return False


def get_canonical_names(packages):
    """Canonicalize a list of packages and return a set of canonical names"""
    from pipenv.patched.pip._vendor.packaging.utils import canonicalize_name

    if not isinstance(packages, Sequence):
        if not isinstance(packages, str):
            return packages
        packages = [packages]
    return {canonicalize_name(pkg) for pkg in packages if pkg}


def pep440_version(version):
    """Normalize version to PEP 440 standards"""
    return str(parse(version))


def pep423_name(name):
    """Normalize package name to PEP 423 style standard.

    Lowercases ``name`` and rewrites ``_`` to ``-`` for plain
    distribution names. If ``name`` contains a URL scheme separator
    (``://``) or a VCS scheme prefix (``git+``, ``svn+``, ``hg+``,
    ``bzr+``) the underscore rewrite is skipped so URL/VCS specifiers
    are not mangled (e.g. ``git+ssh://host/path/some_repo``).

    Note: prior to the W4 cleanup this function had an inverted
    predicate (``any(token not in name ...)``) that made the early
    return the common case and the underscore-preserving branch
    unreachable. The predicate has been corrected; for bare package
    names (the dominant call pattern) the observable result is
    unchanged.
    """
    name = name.lower()
    # A bare VCS name is also part of plain distribution names such as
    # ``python_gitlab``, so only ``://`` and ``<vcs>+``, which no name can
    # hold, mark a URL or VCS specifier.
    url_tokens = ("://",) + tuple(f"{vcs}+" for vcs in VCS_LIST)
    if not any(token in name for token in url_tokens):
        return name.replace("_", "-")
    return name


def _strip_extra_marker_clauses(marker: Marker) -> Marker | None:
    """Return ``marker`` without comparisons against the ``extra`` variable.

    Extra gates are resolved by the time a dependency is locked or converted
    to an install line, but the remaining platform and Python constraints are
    still meaningful.  Which extras were asked for is not known here, so a gate
    counts as true: an ``or`` that holds one no longer limits the install, as
    one package too many is better than a missing one.  Removing textually would
    also remove values such as ``"5.15-extra"``, so filter the parsed marker
    tree instead.
    """
    from pipenv.patched.pip._vendor.packaging.markers import _format_marker

    def is_extra_clause(node):
        if not isinstance(node, tuple) or len(node) != 3:
            return False
        lhs, _op, rhs = node
        return any(isinstance(n, Variable) and n.value == "extra" for n in (lhs, rhs))

    def walk(markers):
        # Each "or" alternative is a list of nodes joined by "and".
        alternatives = [[]]
        for node in markers:
            if node == "or":
                alternatives.append([])
                continue
            if isinstance(node, list):
                node = walk(node)
            if node and node != "and" and not is_extra_clause(node):
                alternatives[-1].append(node)

        # An alternative that only asked for an extra is met, and so is the "or".
        if not all(alternatives):
            return []
        cleaned = []
        for alternative in alternatives:
            for node in alternative:
                cleaned += [node, "and"]
            cleaned[-1] = "or"
        return cleaned[:-1]

    stripped = walk(list(marker._markers))
    if not stripped:
        return None
    try:
        return Marker(_format_marker(stripped))
    except Exception:
        return None


def translate_markers(pipfile_entry: Mapping[str, Any]) -> dict[str, Any]:
    from pipenv.patched.pip._vendor.packaging.markers import default_environment

    allowed_marker_keys = ["markers"] + list(default_environment().keys())
    provided_keys = list(pipfile_entry.keys()) if hasattr(pipfile_entry, "keys") else []
    pipfile_markers = set(provided_keys) & set(allowed_marker_keys)
    new_pipfile = dict(pipfile_entry).copy()
    marker_set = set()
    if "markers" in new_pipfile:
        marker_str = new_pipfile.pop("markers")
        if marker_str:
            stripped_marker = _strip_extra_marker_clauses(Marker(marker_str))
            if stripped_marker is not None:
                marker_set.add(str(stripped_marker))
    for m in pipfile_markers:
        entry = f"{pipfile_entry[m]}"
        if m != "markers":
            marker_set.add(str(Marker(f"{m} {entry}")))
            new_pipfile.pop(m)
    if marker_set:
        # "and" binds tighter than "or", so group alternatives before joining.
        markers_str = " and ".join(
            f"({s})" if " or " in s else s for s in sorted(dict.fromkeys(marker_set))
        )
        new_pipfile["markers"] = str(Marker(markers_str)).replace('"', "'")
    return new_pipfile


# Single-valued platform identity markers: equality clauses on the same
# field with disjoint values can never hold at the same time, exactly like
# ``sys_platform``. ``extra`` is deliberately absent (several extras can be
# active at once) and the Python version fields keep their specifier logic
# in ``pipenv.routines.requirements``.
_EQUALITY_MARKER_FIELDS = frozenset(
    {
        "sys_platform",
        "os_name",
        "platform_system",
        "platform_machine",
        "implementation_name",
        "platform_python_implementation",
    }
)


def _equality_marker_constraints(entry):
    """Collect platform equality constraints from an AND-only marker.

    Returns a ``{field: (allowed, excluded)}`` mapping of value sets, or
    ``None`` when the marker cannot be reasoned about safely (an ``or``
    branch anywhere or an unparseable marker). In an AND-only marker every
    clause must hold, so an equality clause stays decisive regardless of
    the other clauses: a clause this collector cannot fold into value sets
    (``in``, ``===``, relational, ``.*`` prefix) is skipped, never allowed
    to discard the decisive clauses beside it.
    """
    # Check the original marker for ``or`` before translate_markers strips
    # ``extra`` clauses: stripping ``platform_machine == 'arm64' or
    # extra != 'fast'`` would leave a bare equality that also holds on
    # x86_64, and the OR branch must stay unanalyzable instead.
    original = entry.get("markers")
    if original:
        try:
            tree = Marker(original)._markers
        except (InvalidMarker, TypeError):
            return None
        stack = [tree]
        while stack:
            for node in stack.pop():
                if node == "or":
                    return None
                if isinstance(node, list):
                    stack.append(node)
    try:
        markers = translate_markers(entry).get("markers", "")
    except (InvalidMarker, TypeError):
        return None
    if not markers:
        return None
    try:
        parsed = Marker(markers)
    except InvalidMarker:
        return None

    constraints = {}

    def walk(nodes):
        for node in nodes:
            if node == "or":
                return False
            if node == "and":
                continue
            if isinstance(node, list):
                if not walk(node):
                    return False
                continue
            lhs, op, rhs = node
            field = None
            value = None
            for variable, other in ((lhs, rhs), (rhs, lhs)):
                if (
                    isinstance(variable, Variable)
                    and variable.value in _EQUALITY_MARKER_FIELDS
                ):
                    field = variable.value
                    value = other.value if isinstance(other, Value) else None
                    break
            if field is None or value is None or not isinstance(op, Op):
                continue
            if op.value == "==" and not value.endswith(".*"):
                constraints.setdefault(field, (set(), set()))[0].add(value)
            elif op.value == "!=" and not value.endswith(".*"):
                constraints.setdefault(field, (set(), set()))[1].add(value)
            # Any other operator on a tracked field is skipped: in an
            # AND-only marker it can only narrow where the entry applies,
            # so the equality clauses beside it remain decisive.
        return True

    # Marker._markers is a private attribute of the vendored packaging;
    # re-check this walk on vendor bumps.
    if not walk(parsed._markers) or not constraints:
        return None
    return constraints


def disjoint_platforms(default, other):
    """Check whether two entries' platform markers cannot both hold."""
    if not isinstance(default, Mapping) or not isinstance(other, Mapping):
        return False

    left = _equality_marker_constraints(default)
    right = _equality_marker_constraints(other)
    if left is None or right is None:
        return False
    for field in left.keys() & right.keys():
        left_allowed, left_excluded = left[field]
        right_allowed, right_excluded = right[field]
        if left_allowed and right_allowed and left_allowed.isdisjoint(right_allowed):
            return True
        if left_allowed and left_allowed <= right_excluded:
            return True
        if right_allowed and right_allowed <= left_excluded:
            return True
    return False


def filter_disjoint_platform_constraints(default_deps, category_deps):
    """Drop default constraints for direct dependencies on disjoint platforms."""
    direct = {canonicalize_name(name): entry for name, entry in category_deps.items()}
    return {
        name: entry
        for name, entry in default_deps.items()
        if not disjoint_platforms(entry, direct.get(canonicalize_name(name)))
    }


def unearth_hashes_for_dep(project, dep):
    hashes = []

    index_url = "https://pypi.org/simple/"
    source = "pypi"
    for source in project.sources.all:
        if source.get("name") == dep.get("index"):
            index_url = source.get("url")
            break

    # 1 Try to get hashes directly form index
    install_req, _, _ = install_req_from_pipfile(dep["name"], dep)
    if not install_req or not install_req.req:
        return []
    if "https://pypi.org/simple/" in index_url:
        hashes = project.sources.get_hashes_from_pypi(install_req, source)
    elif index_url:
        hashes = project.sources.get_hashes_from_remote_index_urls(install_req, source)
    if hashes:
        return hashes

    return []


def extract_vcs_url(vcs_url):
    # Remove leading/trailing whitespace
    vcs_url = vcs_url.strip()

    # Check if it's a file URI
    parsed = urlparse(vcs_url)
    if parsed.scheme == "file":
        # For file URIs, we want to keep the entire URL intact
        return vcs_url

    # Remove the package name and '@' if present at the start
    if "@" in vcs_url and not vcs_url.startswith(tuple(f"{vcs}+" for vcs in VCS_LIST)):
        vcs_url = vcs_url.split("@", 1)[1]

    # Remove the VCS prefix (e.g., 'git+')
    for prefix in VCS_LIST:
        vcs_prefix = f"{prefix}+"
        if vcs_url.startswith(vcs_prefix):
            vcs_url = vcs_url[len(vcs_prefix) :]
            break

    # Parse the URL
    parsed = urlparse(vcs_url)

    # Reconstruct the URL, preserving authentication details
    clean_url = urlunparse(
        (
            parsed.scheme,
            parsed.netloc,
            parsed.path,
            "",  # params
            "",  # query
            "",  # fragment
        )
    )

    return clean_url


@overload
def add_ssh_scheme_to_git_uri(uri: str) -> str:
    pass


@overload
def add_ssh_scheme_to_git_uri(uri: bytes) -> bytes:
    pass


@overload
def add_ssh_scheme_to_git_uri(uri: None) -> None:
    pass


def add_ssh_scheme_to_git_uri(uri: str | bytes | None) -> str | bytes | None:
    """Clean VCS URIs from pip format, preserving ``None`` unchanged."""
    if uri is None:
        return None
    if isinstance(uri, str):
        # Add scheme for parsing purposes, this is also what pip does
        if uri.startswith("git+") and "://" not in uri:
            uri = uri.replace("git+", "git+ssh://", 1)
            parsed = urlparse(uri)
            if ":" in parsed.netloc:
                netloc, _, path_start = parsed.netloc.rpartition(":")
                # An absolute shorthand path (``git@host:/srv/repo.git``)
                # leaves path_start empty and the path already absolute;
                # prefixing another "/" would double it.
                if not path_start:
                    path = parsed.path
                elif "@" not in netloc and not path_start.startswith("~"):
                    # User-less ``host:org/repo.git`` is relative to the
                    # ssh user's home directory, unlike ``host:/org/...``;
                    # ``/~/`` is how an ssh URL spells that, so the two do
                    # not collapse into the same absolute path.  The
                    # ``git@host:org/repo.git`` form keeps ``/org/...``:
                    # hosted services read that as a repository identifier.
                    path = f"/~/{path_start}{parsed.path}"
                else:
                    path = f"/{path_start}{parsed.path}"
                uri = urlunparse(parsed._replace(netloc=netloc, path=path or "/"))
    return uri


# ``[user@]host:path``, the shorthand git accepts for ssh.  It has no scheme.
# The user is optional in git's scp-like syntax (and in pip's own SCP_REGEX),
# so ``host:path`` counts too; a one-letter host without a user is left alone
# so a Windows drive path such as ``C:/srv/repo.git`` is not read as ssh.
_GIT_SSH_SHORTHAND = re.compile(r"(?:[^@/\s]+@[^@:/\s]+|[^@:/\s]{2,}):")


def _expand_git_ssh_shorthand(vcs_url: str) -> str:
    """Write ``git@host:org/repo.git`` as ``ssh://git@host/org/repo.git``.

    pip reads neither ``name @ git+git@host:path`` nor the editable form, and
    ``urlparse`` takes the whole shorthand for a path, so its "@" looks like the
    start of a ref.  The user-less ``host:org/repo.git`` form is expanded the
    same way.  Any other URL, and a ``git+`` prefix, is kept.
    """
    # Strip the optional ``git+`` once, before matching: leaving it in the
    # pattern lets the regex backtrack over it and read ``git+C:`` as a host
    # named ``git+C``, bypassing the one-letter drive guard.  A ``file:`` URI
    # is a local path however many slashes follow it, not an ssh host.
    bare = vcs_url.removeprefix("git+")
    if (
        "://" in vcs_url
        or bare.lower().startswith("file:")
        or not _GIT_SSH_SHORTHAND.match(bare)
    ):
        return vcs_url
    expanded = add_ssh_scheme_to_git_uri(f"git+{bare}")
    return expanded if vcs_url.startswith("git+") else expanded.removeprefix("git+")


def is_vcs(
    pipfile_entry: Mapping[str, Any] | str | None,
) -> bool:
    """Determine if dictionary entry from Pipfile is for a vcs dependency."""
    if isinstance(pipfile_entry, Mapping):
        return any(key for key in pipfile_entry if key in VCS_LIST)

    elif isinstance(pipfile_entry, str):
        if not is_valid_url(pipfile_entry) and pipfile_entry.startswith("git+"):
            pipfile_entry = add_ssh_scheme_to_git_uri(pipfile_entry)

        parsed_entry = urlsplit(pipfile_entry)
        return parsed_entry.scheme in VCS_SCHEMES
    return False


def _file_url_to_relative_path(file_url, base_dir):
    """Convert an absolute ``file://`` URL to a path relative to *base_dir*.

    pip resolves transitive local-file/path sub-dependencies to absolute
    ``file://`` URLs.  The lockfile should store a relative path (matching
    what top-level Pipfile entries carry) so it stays portable across
    machines.  See https://github.com/pypa/pipenv/issues/6119.

    Returns *file_url* unchanged when it is not a ``file://`` URL (e.g. an
    already-relative path, an HTTP URL, or a VCS URL), or when it has a
    ``#subdirectory=``, which pip only accepts on a URL.
    """
    if not isinstance(file_url, str) or not file_url.startswith("file://"):
        return file_url
    from urllib.request import url2pathname

    try:
        parsed = urlparse(file_url)
        if "subdirectory=" in parsed.fragment:
            return file_url
        local_path = url2pathname(parsed.path)
        rel = os.path.relpath(local_path, base_dir)
        # Normalise to forward slashes for cross-platform lockfile portability.
        rel = rel.replace(os.sep, "/") if os.sep != "/" else rel
        # A path inside the project gets a "./" prefix, as top-level entries
        # do (ensure_path_is_relative); pip reads a bare "pkg" as a package
        # name to fetch from the index, not a local directory.
        if rel != "." and not rel.startswith(".."):
            rel = "./" + rel
        return rel
    except (ValueError, TypeError):
        # os.path.relpath raises ValueError on Windows when source and target
        # are on different drives.  Fall back to the original URL.
        return file_url


def _merge_markers(existing, extra):
    """AND-merge two marker strings, preserving pip's historical shape.

    ``existing`` may be ``None``/empty (only ``extra`` survives).  If
    ``extra`` is already contained in ``existing`` the merged string is
    returned unchanged (keeps the pure-python and pip resolver paths
    byte-identical when both merge the same Pipfile marker twice).
    ``or``-clusters are parenthesised so the AND binding is preserved.
    """
    if not existing or not existing.strip():
        return extra
    # The resolver and Pipfile can quote the same marker differently.
    if extra in existing or Marker(extra) == Marker(existing):
        return existing
    if " or " in existing:
        existing = f"({existing})"
    if " or " in extra:
        return f"{existing} and ({extra})"
    return f"{existing} and {extra}"


def clean_resolved_dep(  # noqa: PLR0912
    project, dep, is_top_level=False, current_entry=None
):
    from pipenv.patched.pip._vendor.packaging.requirements import (
        Requirement as PipRequirement,
    )

    name = dep["name"]
    lockfile = {}

    # Top-level Pipfile entries carrying the ``os_name`` shorthand get
    # their marker AND-merged into whatever markers the resolver produced
    # (or none, when the resolver didn't emit any).
    if is_top_level:
        os_name = dep.pop("os_name", None)
        if os_name:
            dep["markers"] = _merge_markers(dep.get("markers"), f"os_name {os_name}")

    # Evaluate Markers
    if "markers" in dep and dep.get("markers", "").strip():
        if not is_top_level:
            translated = translate_markers(dep).get("markers", "").strip()
            if translated:
                try:
                    lockfile["markers"] = translated
                except TypeError:
                    pass  # Invalid optional markers are omitted from the lock entry.
        else:
            try:
                pipfile_entry = translate_markers(dep)
                if pipfile_entry.get("markers"):
                    lockfile["markers"] = pipfile_entry.get("markers")
            except TypeError:
                pass  # Invalid optional markers are omitted from the lock entry.

    version = dep.get("version", None)
    # A skipped platform requirement can still carry its original specifier.
    if version and not COMPARE_OP.match(version):
        version = f"=={version}"
    if version == "==*":
        if current_entry:
            version = current_entry.get("version")
            dep["version"] = version
        else:
            version = None

    # Normalise absolute file:// URLs produced by pip's resolver for transitive
    # local-file/path sub-dependencies to a project-relative path.  Top-level
    # Pipfile entries are already overridden with their relative path by
    # get_locked_dep(); only sub-dependencies reach here with a raw
    # "file:///..." URL.  (GH-6119)
    pipfile = getattr(project, "pipfile", None)
    project_dir = getattr(pipfile, "project_directory", None) if pipfile else None
    if project_dir and isinstance(dep.get("file"), str):
        dep["file"] = _file_url_to_relative_path(dep["file"], project_dir)

    is_vcs_or_file = False
    for vcs_type in VCS_LIST:
        if vcs_type in dep:
            vcs_url = dep[vcs_type]
            if "[" in vcs_url and "]" in vcs_url:
                extras_section = vcs_url.split("[").pop().replace("]", "")
                lockfile["extras"] = sorted(
                    [extra.strip() for extra in extras_section.split(",")]
                )

            lockfile[vcs_type] = vcs_url
            lockfile["ref"] = dep.get("ref")
            if "subdirectory" in dep:
                lockfile["subdirectory"] = dep["subdirectory"]
            is_vcs_or_file = True

    if "editable" in dep:
        lockfile["editable"] = dep["editable"]

    preferred_file_keys = ["path", "file"]
    dependency_file_key = next(iter(k for k in preferred_file_keys if k in dep), None)
    if dependency_file_key:
        lockfile[dependency_file_key] = dep[dependency_file_key]
        is_vcs_or_file = True
        # editable is already written above; no need to repeat here

    if version and not is_vcs_or_file:
        if isinstance(version, PipRequirement):
            if version.specifier:
                lockfile["version"] = str(version.specifier)
            if version.extras:
                lockfile["extras"] = sorted(version.extras)
        elif version:
            lockfile["version"] = version

    if dep.get("hashes"):
        lockfile["hashes"] = dep["hashes"]
    elif is_top_level:
        potential_hashes = unearth_hashes_for_dep(project, dep)
        if potential_hashes:
            lockfile["hashes"] = potential_hashes

    if dep.get("index"):
        lockfile["index"] = dep["index"]

    if dep.get("extras"):
        lockfile["extras"] = sorted(dep["extras"])

    # Preserve the no_binary flag so pipenv can re-apply --no-binary on future installs
    if dep.get("no_binary"):
        lockfile["no_binary"] = True

    # Preserve per-package pip arguments (for example, ``--config-settings``
    # needed by editable build backends) so installs from the lockfile remain
    # reproducible.
    if dep.get("pip_args"):
        lockfile["pip_args"] = list(dep["pip_args"])

    # In case we lock a uri or a file when the user supplied a path
    # remove the uri or file keys from the entry and keep the path
    if dep and isinstance(dep, dict):
        for k in preferred_file_keys:
            if k in dep.keys():
                lockfile[k] = dep[k]
                break

    if "markers" in dep:
        markers = dep["markers"]
        if markers:
            markers = Marker(markers)
            if not markers.evaluate() and current_entry:
                current_entry.update(lockfile)
                return {name: current_entry}

    return {name: lockfile}


def as_pipfile(dep: InstallRequirement) -> dict[str, Any]:
    """Create a pipfile entry for the given InstallRequirement."""
    pipfile_dict = {}
    name = dep.name
    version = dep.req.specifier

    # Construct the pipfile entry
    pipfile_dict[name] = {
        "version": str(version),
        "editable": dep.editable,
        "extras": list(dep.extras),
    }

    if dep.link:
        # If it's a VCS link
        if dep.link.is_vcs:
            vcs = dep.link.scheme.split("+")[0]
            pipfile_dict[name][vcs] = dep.link.url_without_fragment
        # If it's a URL link
        elif dep.link.scheme.startswith("http"):
            pipfile_dict[name]["file"] = dep.link.url_without_fragment
        # If it's a local file
        elif dep.link.is_file:
            pipfile_dict[name]["path"] = dep.link.file_path

    # Convert any markers to their string representation
    if dep.markers:
        pipfile_dict[name]["markers"] = str(dep.markers)

    # If a hash is available, add it to the pipfile entry
    if dep.hash_options:
        pipfile_dict[name]["hashes"] = dep.hash_options

    return pipfile_dict


def is_star(val):
    return isinstance(val, str) and val == "*"


def is_pinned(val):
    if isinstance(val, Mapping):
        val = val.get("version")
    return isinstance(val, str) and val.startswith("==")


def is_pinned_requirement(ireq):
    """
    Returns whether an InstallRequirement is a "pinned" requirement.
    """
    if ireq.editable:
        return False

    if ireq.req is None or len(ireq.specifier) != 1:
        return False

    spec = next(iter(ireq.specifier))
    return spec.operator in {"==", "==="} and not spec.version.endswith(".*")


def is_editable_path(path):
    """
    Determine if a path is editable by checking if it's a directory.

    :param path: A path as string or Path object
    :return: True if the path is a directory, False otherwise
    """
    return Path(path).is_dir()


def dependency_as_pip_install_line(
    dep_name: str,
    dep: str | Mapping,
    include_hashes: bool,
    include_markers: bool,
    include_index: bool,
    indexes: list,
    constraint: bool = False,
):
    if isinstance(dep, str):
        if is_star(dep):
            return dep_name
        elif not COMPARE_OP.match(dep):
            return f"{dep_name}=={dep}"
        return f"{dep_name}{dep}"
    # Translate shorthand marker keys (e.g. sys_platform, platform_machine, os_name)
    # into the canonical "markers" key so that the pip line includes them and the
    # resolver / installer can evaluate them.  See #5884.
    dep = translate_markers(dep)
    line = []
    is_constraint = False
    vcs = next(iter([vcs for vcs in VCS_LIST if vcs in dep]), None)
    if not vcs:
        for k in ["file", "path"]:
            if k in dep:
                extras = ""
                if "extras" in dep:
                    extras = f"[{','.join(dep['extras'])}]"
                location = dep["file"] if "file" in dep else dep["path"]
                # Prepend -e for editable local-path deps.  We intentionally
                # avoid an is_editable_path() filesystem check here because:
                #  1. The directory may not exist in the current environment
                #     (e.g. CI machines that only run `pipenv sync`).
                #  2. The `editable` flag in the dep dict is the authoritative
                #     source of truth, set at `pipenv install` time.
                # Remote HTTP/HTTPS URLs are never editable.
                if dep.get("editable") and not location.startswith(
                    ("http:", "https:", "ftp:")
                ):
                    line.append("-e")
                if location.startswith(("http:", "https:", "file:")):
                    # A file:// URL is a URL like http(s), not a bare
                    # local path - it needs the "name[extras] @ url"
                    # form too. Appending "[extras]" directly onto the
                    # URL (the bare-path branch below) breaks pip's
                    # filename/extension detection for the downloaded
                    # file, since the string pip sees no longer ends in
                    # e.g. ".whl".
                    req_str = f"{dep_name}{extras} @ {location}"
                else:
                    req_str = f"{location}{extras}"
                # Add markers for file/path dependencies
                if include_markers and dep.get("markers"):
                    req_str = f"{req_str}; {dep['markers']}"
                line.append(req_str)
                break
        else:
            # Normal/Named Requirements
            is_constraint = True
            line.append(dep_name)
            if "extras" in dep:
                line[-1] += f"[{','.join(dep['extras'])}]"
            if "version" in dep:
                version = dep["version"]
                if version and not is_star(version):
                    if not COMPARE_OP.match(version):
                        version = f"=={version}"
                    line[-1] += version
            if include_markers and dep.get("markers"):
                line[-1] = f"{line[-1]}; {dep['markers']}"

            if include_hashes and dep.get("hashes"):
                line.extend([f" --hash={hash}" for hash in dep["hashes"]])

            if include_index:
                if dep.get("index"):
                    indexes = [s for s in indexes if s.get("name") == dep["index"]]
                else:
                    indexes = [indexes[0]] if indexes else []
            index_list = prepare_pip_source_args(indexes)
            line.extend(index_list)
    elif vcs and vcs in dep:  # VCS Requirements
        extras = ""
        if "extras" in dep:
            extras = f"[{','.join(dep['extras'])}]"
        vcs_url = _vcs_url_with_ref(vcs, dep[vcs], dep.get("ref", ""))
        include_vcs = "" if f"{vcs}+" in vcs_url else f"{vcs}+"
        # legacy format is the only format supported for editable installs https://github.com/pypa/pip/issues/9106
        if dep.get("editable") and ("file://" in vcs_url or is_editable_path(dep[vcs])):
            editable_url = _vcs_url_with_egg(f"{include_vcs}{vcs_url}", dep_name)
            git_req = f"-e {editable_url}"
            if "subdirectory" in dep:
                git_req += f"&subdirectory={dep['subdirectory']}"
            git_req += extras
            # Note: Legacy -e format doesn't support inline markers
            # Markers are handled separately in the resolution process
        else:
            if "#egg=" in vcs_url:
                vcs_url = vcs_url.split("#egg=")[0]
            git_req = f"{dep_name}{extras} @ {include_vcs}{vcs_url}"
            git_req = _vcs_url_with_subdirectory(git_req, dep.get("subdirectory", ""))
            # Add markers for VCS dependencies (PEP 508 format supports this)
            if include_markers and dep.get("markers"):
                git_req = f"{git_req} ; {dep['markers']}"

        line.append(git_req)

    if constraint and not is_constraint:
        pip_line = ""
    else:
        pip_line = " ".join(line)
    return pip_line


def convert_deps_to_pip(
    deps,
    indexes=None,
    include_hashes=True,
    include_markers=True,
    include_index=False,
):
    """ "Converts a Pipfile-formatted dependency to a pip-formatted one."""
    dependencies = {}
    if indexes is None:
        indexes = []
    for dep_name, dep in deps.items():
        req = dependency_as_pip_install_line(
            dep_name, dep, include_hashes, include_markers, include_index, indexes
        )
        dependencies[dep_name] = req
    return dependencies


def parse_metadata_file(content: str):
    """
    Parse a METADATA file to get the package name.

    Parameters:
    content (str): Contents of the METADATA file.

    Returns:
    str: Name of the package or None if not found.
    """

    for line in content.splitlines():
        if not line:
            # The first empty line ends the header block; a "Name:" line in
            # the long description below it is not the project name. A
            # whitespace-only line is a folded-header continuation, not the
            # separator, so it must not end the block.
            break
        # Header field names are case-insensitive, and the space after the
        # colon is optional in hand-written metadata; "name:pypa" must be
        # parsed rather than missed or raising IndexError.
        field, sep, value = line.partition(":")
        if sep and field.lower() == "name":
            name = value.strip()
            if name:
                return name

    return None


def parse_pkginfo_file(content: str):
    """
    Parse a PKG-INFO file to get the package name.

    Parameters:
    content (str): Contents of the PKG-INFO file.

    Returns:
    str: Name of the package or None if not found.
    """
    # Same header rules as parse_metadata_file.
    return parse_metadata_file(content)


def _setup_string(node):
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def _update_setup_dict(values, mapping):
    """Keep only string values still known after a dictionary update."""
    if not isinstance(mapping, ast.Dict):
        values.clear()
        return
    for key, value in zip(mapping.keys, mapping.values, strict=True):
        name = _setup_string(key)
        if name is None:  # An unpack or computed key can replace any earlier value.
            values.clear()
        else:
            values[name] = _setup_string(value)


_SETUP_NODE_TYPES = (ast.Assign, ast.AnnAssign, ast.Delete, ast.AugAssign, ast.Call)
_SETUP_SCOPE_TYPES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)


def _setup_scope_nodes(root):
    """Assignment/call nodes that run in root's own scope, in source order.

    Nodes inside a nested function, class or lambda body bind and run in
    that lexical scope, not in root's: a helper that is never called must
    not overwrite root's table, and its setup() call is not root's call.
    """
    nodes = []
    stack = [(root, False)]
    while stack:
        current, nested = stack.pop()
        if not nested and current is not root and isinstance(current, _SETUP_NODE_TYPES):
            nodes.append(current)
        child_nested = nested or (
            current is not root and isinstance(current, _SETUP_SCOPE_TYPES)
        )
        stack.extend((child, child_nested) for child in ast.iter_child_nodes(current))
    # ast.walk is breadth-first; a later assignment must not precede an
    # earlier update() or setup() call just because it is less nested.
    return sorted(nodes, key=lambda n: (n.lineno, n.col_offset))


def _setup_target_names(target):
    return [
        ((sub.lineno, sub.col_offset), sub.id)
        for sub in ast.walk(target)
        if isinstance(sub, ast.Name) and isinstance(sub.ctx, (ast.Store, ast.Del))
    ]


def _setup_binding_events(root):
    """(position, name, node) for names bound in root's own scope.

    A FunctionDef node marks a statically identifiable local helper; any
    other binding (assignment, import, class, ...) shadows whatever came
    before it, so a later call of that name is not a call of the helper.
    """
    events = []
    stack = [(root, False)]
    while stack:
        current, nested = stack.pop()
        if not nested and current is not root and hasattr(current, "lineno"):
            pos = (current.lineno, current.col_offset)
            if isinstance(current, (ast.FunctionDef, ast.ClassDef)):
                events.append((pos, current.name, current))
            elif isinstance(current, (ast.Import, ast.ImportFrom)):
                events.extend(
                    (pos, alias.asname or alias.name.split(".")[0], current)
                    for alias in current.names
                )
            elif isinstance(current, _SETUP_NODE_TYPES[:-1]):
                # A bare annotation binds nothing.
                if not (isinstance(current, ast.AnnAssign) and current.value is None):
                    targets = (
                        [current.target]
                        if isinstance(current, (ast.AugAssign, ast.AnnAssign))
                        else current.targets
                    )
                    for target in targets:
                        events.extend(
                            (tpos, name, current)
                            for tpos, name in _setup_target_names(target)
                        )
            elif isinstance(current, (ast.For, ast.AsyncFor)):
                events.extend(
                    (tpos, name, current)
                    for tpos, name in _setup_target_names(current.target)
                )
            elif isinstance(current, (ast.With, ast.AsyncWith)):
                for item in current.items:
                    if item.optional_vars is not None:
                        events.extend(
                            (tpos, name, current)
                            for tpos, name in _setup_target_names(item.optional_vars)
                        )
            elif isinstance(current, ast.ExceptHandler) and current.name:
                events.append((pos, current.name, current))
            elif isinstance(current, ast.NamedExpr) and isinstance(
                current.target, ast.Name
            ):
                target = current.target
                events.append(((target.lineno, target.col_offset), target.id, current))
        child_nested = nested or (
            current is not root and isinstance(current, _SETUP_SCOPE_TYPES)
        )
        stack.extend((child, child_nested) for child in ast.iter_child_nodes(current))
    return events


def _setup_resolve_value(node, variables, dict_variables):
    literal = _setup_string(node)
    if literal is not None:
        return literal
    if isinstance(node, ast.Name):
        return variables.get(node.id)
    if (
        isinstance(node, ast.Subscript)
        and isinstance(node.value, ast.Name)
        and isinstance(node.slice, ast.Constant)
        and isinstance(node.slice.value, str)
    ):
        # Handle name=about["__title__"] style definitions: resolve the key
        # against a statically known dict. The usual exec()-filled about
        # dict is not statically known, so the name stays undetermined
        # (None) rather than the literal key "__title__".
        return dict_variables.get(node.value.id, {}).get(node.slice.value)
    return None


def _setup_apply_assignment(node, variables, dict_variables):
    if isinstance(node, ast.AnnAssign) and node.value is None:
        # A bare annotation (``NAME: str``) assigns nothing, so any earlier
        # value stands.
        return
    value = node.value if isinstance(node, (ast.Assign, ast.AnnAssign)) else None
    targets = (
        [node.target]
        if isinstance(node, (ast.AugAssign, ast.AnnAssign))
        else node.targets
    )
    for target in targets:
        if isinstance(target, ast.Name):
            variables.pop(target.id, None)
            dict_variables.pop(target.id, None)
            if isinstance(value, ast.Dict):
                _update_setup_dict(dict_variables.setdefault(target.id, {}), value)
            elif (literal := _setup_string(value)) is not None:
                variables[target.id] = literal
        elif isinstance(target, ast.Subscript) and isinstance(target.value, ast.Name):
            values = dict_variables.setdefault(target.value.id, {})
            key = _setup_string(target.slice)
            if key is None:
                values.clear()
            else:
                values[key] = _setup_string(value)


def _setup_apply_dict_call(node, dict_variables):
    if not (
        isinstance(node.func, ast.Attribute)
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id in dict_variables
    ):
        return
    values = dict_variables[node.func.value.id]
    if node.func.attr == "update":
        for arg in node.args:
            _update_setup_dict(values, arg)
        for kw in node.keywords:
            if kw.arg is None:
                _update_setup_dict(values, kw.value)
            else:
                values[kw.arg] = _setup_string(kw.value)
    elif node.func.attr == "pop" and node.args:
        key = _setup_string(node.args[0])
        if key is None:
            values.clear()
        else:
            values.pop(key, None)
    elif node.func.attr in ("clear", "popitem"):
        values.clear()


def _setup_call_name(node, variables, dict_variables):
    if not (
        getattr(node.func, "id", "") == "setup"
        or isinstance(node.func, ast.Attribute)
        and node.func.attr == "setup"
    ):
        return None
    for keyword in node.keywords:
        if keyword.arg == "name":
            return _setup_resolve_value(keyword.value, variables, dict_variables)
    return None


def _setup_lookup_helper(name, module_events, local_events, call_pos, available_before):
    # A binding in the calling scope shadows module bindings; module helpers
    # only need to be defined before the module-level call that
    # (transitively) reaches them, not before the textual inner call.
    local = [e for e in local_events if e[1] == name and e[0] < call_pos]
    candidates = local or [
        e for e in module_events if e[1] == name and e[0] < available_before
    ]
    if not candidates:
        return None
    node = max(candidates, key=lambda e: e[0])[2]
    return node if isinstance(node, ast.FunctionDef) else None


def _setup_module_bindings(module_nodes, module_events, before_pos):
    """Module string/dict bindings as of a source position.

    Default arguments are evaluated when the function is defined, so a
    later module reassignment must not change what a default captured.
    """
    variables = {}
    dict_variables = {}
    timeline = [
        ((node.lineno, node.col_offset), node)
        for node in module_nodes
        if (node.lineno, node.col_offset) < before_pos
    ]
    timeline.extend(
        (pos, (name, node))
        for pos, name, node in module_events
        if pos < before_pos
        and isinstance(node, (ast.FunctionDef, ast.ClassDef, ast.Import, ast.ImportFrom))
    )
    for _, item in sorted(timeline, key=lambda entry: entry[0]):
        if isinstance(item, tuple):
            # A def/class/import rebinds the name to a non-string value.
            variables.pop(item[0], None)
            dict_variables.pop(item[0], None)
        elif isinstance(item, _SETUP_NODE_TYPES[:-1]):
            _setup_apply_assignment(item, variables, dict_variables)
        else:
            _setup_apply_dict_call(item, dict_variables)
    return variables, dict_variables


def _setup_scan_helper(
    func_def,
    call,
    variables,
    dict_variables,
    module_variables,
    module_dict_variables,
    module_events,
    module_nodes,
    available_before,
    chain,
    captured_defaults=None,
):
    if id(func_def) in chain or len(chain) >= 10:
        return None
    chain = chain | {id(func_def)}
    # Names assigned anywhere in the body are local throughout it, so a read
    # before the assignment does not fall back to the module value.
    local_events = _setup_binding_events(func_def)
    global_names = set()
    stack = [(func_def, False)]
    while stack:
        current, nested = stack.pop()
        if not nested and isinstance(current, ast.Global):
            global_names.update(current.names)
        child_nested = nested or (
            current is not func_def and isinstance(current, _SETUP_SCOPE_TYPES)
        )
        stack.extend((child, child_nested) for child in ast.iter_child_nodes(current))
    local_names = {name for _, name, _ in local_events} - global_names
    # A module-level helper's free names resolve in the module namespace,
    # not in its caller's locals; only a nested helper closes over the
    # calling scope. Explicit arguments are still evaluated by the caller.
    is_module_helper = any(node is func_def for _, _, node in module_events)
    lexical_vars = module_variables if is_module_helper else variables
    lexical_dicts = module_dict_variables if is_module_helper else dict_variables
    helper_vars = {k: v for k, v in lexical_vars.items() if k not in local_names}
    helper_dicts = {k: dict(v) for k, v in lexical_dicts.items() if k not in local_names}
    # Bind parameters from the call site, falling back to defaults (which
    # are evaluated in the defining scope, when the function is defined).
    params = list(func_def.args.posonlyargs) + list(func_def.args.args)
    defaults = [None] * (len(params) - len(func_def.args.defaults)) + list(
        func_def.args.defaults
    )
    param_names = {param.arg for param in params} | {
        arg.arg for arg in func_def.args.kwonlyargs
    }
    # bound maps a parameter to (expression, resolve-in-caller-scope), or to
    # None when an unpacked argument could supply an unknown value.
    bound = {}
    starred = False
    for param, arg in zip(params, call.args, strict=False):
        if isinstance(arg, ast.Starred):
            starred = True
            break
        bound[param.arg] = (arg, True)
    if starred:
        # A starred argument can fill every parameter it reaches, so none
        # of them may fall back to a default.
        for param in params:
            bound.setdefault(param.arg, None)
    for kw in call.keywords:
        if kw.arg is not None:
            bound[kw.arg] = (kw.value, True)
        elif isinstance(kw.value, ast.Dict) and all(
            _setup_string(key) is not None for key in kw.value.keys
        ):
            for key, value in zip(kw.value.keys, kw.value.values, strict=True):
                bound[_setup_string(key)] = (value, True)
        else:
            # An unknown mapping can override any parameter bound so far
            # (or raise on a duplicate), so none of those values is known;
            # explicit keywords after it still win.
            for name in param_names:
                bound[name] = None
    for param, default in zip(params, defaults, strict=True):
        if param.arg not in bound and default is not None:
            bound[param.arg] = (default, False)
    for arg, default in zip(
        func_def.args.kwonlyargs, func_def.args.kw_defaults, strict=True
    ):
        if arg.arg not in bound and default is not None:
            bound[arg.arg] = (default, False)
    if is_module_helper and any(
        entry is not None and not entry[1] for entry in bound.values()
    ):
        default_vars, default_dicts = _setup_module_bindings(
            module_nodes,
            module_events,
            (func_def.lineno, func_def.col_offset),
        )
    else:
        default_vars, default_dicts = variables, dict_variables
    for name, entry in bound.items():
        if name not in param_names:
            continue
        if entry is None:
            value = None
        elif not entry[1] and captured_defaults is not None:
            value = captured_defaults[entry[0]]
        else:
            expr, from_caller = entry
            value = _setup_resolve_value(
                expr,
                variables if from_caller else default_vars,
                dict_variables if from_caller else default_dicts,
            )
        if value is not None:
            helper_vars[name] = value
        else:
            helper_vars.pop(name, None)
            helper_dicts.pop(name, None)
    # Nested defaults capture values at the def statement. Explicit arguments
    # and free variables still use the bindings at the call site.
    nested_defaults = {}
    nodes = _setup_scope_nodes(func_def)
    nodes.extend(n for _, _, n in local_events if isinstance(n, ast.FunctionDef))
    for node in sorted(nodes, key=lambda n: (n.lineno, n.col_offset)):
        if isinstance(node, ast.FunctionDef):
            nested_defaults[node] = {
                expr: _setup_resolve_value(expr, helper_vars, helper_dicts)
                for expr in (*node.args.defaults, *node.args.kw_defaults)
                if expr is not None
            }
            continue
        if isinstance(node, _SETUP_NODE_TYPES[:-1]):
            _setup_apply_assignment(node, helper_vars, helper_dicts)
            continue
        _setup_apply_dict_call(node, helper_dicts)
        if (name := _setup_call_name(node, helper_vars, helper_dicts)) is not None:
            return name
        if isinstance(node.func, ast.Name):
            inner = _setup_lookup_helper(
                node.func.id,
                module_events,
                local_events,
                (node.lineno, node.col_offset),
                available_before,
            )
            if inner is not None:
                name = _setup_scan_helper(
                    inner,
                    node,
                    helper_vars,
                    helper_dicts,
                    module_variables,
                    module_dict_variables,
                    module_events,
                    module_nodes,
                    available_before,
                    chain,
                    nested_defaults.get(inner),
                )
                if name is not None:
                    return name
    return None


def parse_setup_file(content):
    try:
        tree = ast.parse(content)
    except (ValueError, SyntaxError):
        return None  # We will not exec unsafe code to determine the name pre-resolver

    module_events = _setup_binding_events(tree)
    module_nodes = _setup_scope_nodes(tree)
    variables = {}
    dict_variables = {}
    helper_calls = []
    for node in module_nodes:
        if isinstance(node, _SETUP_NODE_TYPES[:-1]):
            _setup_apply_assignment(node, variables, dict_variables)
            continue
        _setup_apply_dict_call(node, dict_variables)
        # A module-level setup() takes precedence over any helper, so it is
        # resolved in this pass and helpers are only a fallback below.
        if (name := _setup_call_name(node, variables, dict_variables)) is not None:
            return name
        if isinstance(node.func, ast.Name):
            call_pos = (node.lineno, node.col_offset)
            helper = _setup_lookup_helper(
                node.func.id, module_events, module_events, call_pos, call_pos
            )
            if helper is not None:
                # Snapshot the bindings as of the call: later module
                # assignments do not change what the helper saw.
                helper_calls.append(
                    (
                        helper,
                        node,
                        dict(variables),
                        {k: dict(v) for k, v in dict_variables.items()},
                    )
                )
    for helper, call, call_vars, call_dicts in helper_calls:
        name = _setup_scan_helper(
            helper,
            call,
            call_vars,
            call_dicts,
            call_vars,
            call_dicts,
            module_events,
            module_nodes,
            (call.lineno, call.col_offset),
            frozenset(),
        )
        if name is not None:
            return name
    return None


def parse_cfg_file(content):
    config = configparser.ConfigParser()
    try:
        config.read_string(content)
    except configparser.Error:
        # Malformed config files (missing section headers, duplicate options,
        # bad indentation, ...) mean the name cannot be determined here;
        # callers treat None as best-effort "not found".
        return None
    try:
        return config["metadata"]["name"]
    except (configparser.Error, KeyError):
        # Missing section/option, or interpolation blowing up on a literal
        # "%" in the value: the name cannot be determined here.
        return None


def parse_toml_file(content):
    try:
        toml_dict = tomllib.loads(content)
    except tomllib.TOMLDecodeError:
        # Malformed pyproject.toml - the name cannot be determined here.
        return None
    project = toml_dict.get("project")
    if isinstance(project, dict):
        name = project.get("name")
        if isinstance(name, str):
            return name

    tool = toml_dict.get("tool")
    poetry = tool.get("poetry") if isinstance(tool, dict) else None
    if isinstance(poetry, dict):
        name = poetry.get("name")
        if isinstance(name, str):
            return name

    return None


def _project_metadata_files(names, subdirectory=None):
    """Return the archive members that can name the project to install.

    Only files in the project root and metadata in an ``.egg-info`` or
    ``.dist-info`` directory there, or in ``src``, count. Nested projects
    (examples, tests) have names of their own. As for pip, the root is the
    top-level folder when the archive holds just one, plus *subdirectory*.
    """
    paths = [(name, PurePosixPath(name).parts) for name in names]
    top_levels = {parts[0] for _, parts in paths if parts}
    root = tuple(top_levels) if len(top_levels) == 1 else ()
    root += PurePosixPath(subdirectory or "").parts
    result = []
    for name, parts in paths:
        if len(parts) <= len(root) or parts[: len(root)] != root:
            continue
        *parents, filename = parts[len(root) :]
        if (not parents and filename in RELEVANT_PROJECT_FILES) or (
            parents
            and parents[:-1] in ([], ["src"])
            and parents[-1].endswith((".egg-info", ".dist-info"))
            and filename in ("METADATA", "PKG-INFO")
        ):
            result.append((len(parents), name))
    # The root's own files first; metadata committed below it can be outdated.
    return [name for _, name in sorted(result, key=lambda item: item[0])]


def find_package_name_from_tarball(tarball_filepath, subdirectory=None):
    if tarball_filepath.startswith("file://") and os.name != "nt":
        tarball_filepath = tarball_filepath[7:]
    with tarfile.open(tarball_filepath, "r") as tar_ref:
        for filename in _project_metadata_files(tar_ref.getnames(), subdirectory):
            with tar_ref.extractfile(filename) as file:
                possible_name = find_package_name_from_filename(filename, file)
                if possible_name:
                    return possible_name
    return None


def find_package_name_from_zipfile(zip_filepath, subdirectory=None):
    if zip_filepath.startswith("file://") and os.name != "nt":
        zip_filepath = zip_filepath[7:]
    with zipfile.ZipFile(zip_filepath, "r") as zip_ref:
        for filename in _project_metadata_files(zip_ref.namelist(), subdirectory):
            with zip_ref.open(filename) as file:
                possible_name = find_package_name_from_filename(file.name, file)
                if possible_name:
                    return possible_name
    return None


def find_package_name_from_directory(directory):
    parsed_url = urlparse(directory)
    # On Windows, urlparse interprets 'C:\path' as scheme='c', path='\path'
    # We need to detect this case and use the original directory string
    if parsed_url.scheme and len(parsed_url.scheme) == 1 and os.name == "nt":
        # Single-letter scheme on Windows is likely a drive letter (C:, D:, etc.)
        directory_path = Path(directory)
    elif parsed_url.scheme:
        directory_path = Path(parsed_url.path)
    else:
        directory_path = Path(directory)

    # Handle egg fragment for direct dependencies
    if "#egg=" in str(directory_path):
        expected_name = str(directory_path).split("#egg=")[1]
        return expected_name

    # Windows path normalization for file:// URLs
    directory_str = str(directory_path)
    if os.name == "nt":
        if directory_str.startswith("\\") and (
            ":\\" in directory_str or ":/" in directory_str
        ):
            directory_path = Path(directory_str[1:])
        if directory_str.startswith("\\\\"):
            directory_path = Path(directory_str[1:])

    # Metadata files that can be found in .egg-info or .dist-info directories
    # Note: setup.py, setup.cfg, and pyproject.toml are only checked in the root
    # directory (via RELEVANT_PROJECT_FILES). We only recurse into .egg-info and
    # .dist-info directories for METADATA/PKG-INFO files.
    metadata_files = ("METADATA", "PKG-INFO")

    try:
        # Sort contents - files first, then directories
        directory_contents = sorted(
            directory_path.iterdir(), key=lambda x: (x.is_dir(), x.name)
        )

        for path in directory_contents:
            if path.is_file():
                if path.name.endswith(RELEVANT_PROJECT_FILES):
                    with path.open("rb") as file:
                        possible_name = find_package_name_from_filename(path.name, file)
                        if possible_name:
                            return possible_name
            elif path.is_dir():
                # Only recurse into .egg-info or .dist-info directories for metadata
                # Do NOT recurse into other directories (e.g., tests/, src/) to avoid
                # picking up setup() calls from test files or other non-project files
                if path.name.endswith((".egg-info", ".dist-info")):
                    for metadata_path in path.iterdir():
                        if (
                            metadata_path.is_file()
                            and metadata_path.name in metadata_files
                        ):
                            with metadata_path.open("rb") as file:
                                possible_name = find_package_name_from_filename(
                                    metadata_path.name, file
                                )
                                if possible_name:
                                    return possible_name
    except (FileNotFoundError, PermissionError):
        # Handle cases where the directory doesn't exist or isn't accessible
        pass

    return None


def ensure_path_is_relative(file_path):
    """Return *file_path* as a path relative to the current working directory.

    Local paths that are the same directory as, or a subdirectory of, the
    current working directory are prefixed with ``./`` so that pip and pipenv
    always treat them as local filesystem paths rather than package names.
    Paths that traverse upward (``../sibling``) are returned as-is because
    they already carry the necessary ``..`` prefix.
    """
    abs_path = Path(file_path).resolve()
    # Resolve the working directory as well so that both sides use the same
    # drive spelling.  On Windows, ``Path.cwd()`` reports the drive letter as
    # the shell typed it (``c:`` after ``cd /d c:\proj`` in cmd.exe) and a
    # ``subst`` or mapped drive by its letter, while ``resolve()`` returns the
    # canonical drive; comparing the two unresolved would wrongly treat the
    # project's own directory as a foreign drive.
    current_dir = Path.cwd().resolve()

    # On Windows, different drives cannot share a relative path.
    if abs_path.drive != current_dir.drive:
        return str(abs_path)

    try:
        # Normalise to forward slashes for cross-platform pip compatibility.
        rel = abs_path.relative_to(current_dir).as_posix()
        # "." means the current directory itself — leave it unchanged.
        # Paths starting with ".." are already unambiguous.
        # Everything else (same-dir or subdirectory) gets a "./" prefix so
        # pip treats it as a filesystem path, not a bare package name.
        if rel != "." and not rel.startswith(".."):
            rel = "./" + rel
        return rel
    except ValueError:
        # Path is not a subdirectory of current_dir — compute manually.
        common_parts = 0
        for part_a, part_b in zip(abs_path.parts, current_dir.parts, strict=False):
            if part_a == part_b:
                common_parts += 1
            else:
                break

        up_levels = [".."] * (len(current_dir.parts) - common_parts)
        rel_parts = up_levels + list(abs_path.parts[common_parts:])
        relative_path = Path(*rel_parts)
        # Use POSIX separators to stay consistent with the try branch above.
        return relative_path.as_posix()


def determine_path_specifier(package: InstallRequirement):
    if package.link:
        if package.link.scheme in ["http", "https"]:
            url = package.link.url_without_fragment
            subdirectory = package.link.subdirectory_fragment
            return f"{url}#subdirectory={subdirectory}" if subdirectory else url
        if package.link.scheme == "file":
            return ensure_path_is_relative(package.link.file_path)
    return None


def determine_vcs_specifier(package: InstallRequirement):
    if package.link and package.link.scheme in VCS_SCHEMES:
        vcs_specifier = package.link.url_without_fragment
        return vcs_specifier
    return None


def get_vcs_backend(vcs_type):
    from pipenv.patched.pip._internal.vcs.versioncontrol import VcsSupport

    backend = VcsSupport().get_backend(vcs_type)
    return backend


def generate_temp_dir_path():
    # Create a temporary directory using mkdtemp
    temp_dir = tempfile.mkdtemp()
    # Remove the created directory
    os.rmdir(temp_dir)
    return temp_dir


def get_pip_command() -> InstallCommand:
    """Get pip's InstallCommand for configuration management and defaults."""
    # Use pip's parser for pip.conf management and defaults.
    # General options (find_links, index_url, extra_index_url, trusted_host,
    # and pre) are deferred to pip.
    from pipenv.patched.pip._internal.commands.install import InstallCommand

    pip_command = InstallCommand(
        name="InstallCommand", summary="pipenv pip Install command."
    )
    return pip_command


def determine_vcs_revision_hash(
    package: InstallRequirement, vcs_type: str, revision: str | None
):
    from pipenv.patched.pip._internal.utils.misc import hide_url

    try:  # Windows python 3.7 will sometimes raise PermissionError cleaning up
        checkout_directory = generate_temp_dir_path()
        repo_backend = get_vcs_backend(vcs_type)
        repo_backend.obtain(checkout_directory, hide_url(package.link.url), verbosity=1)
        return repo_backend.get_revision(checkout_directory)
    except Exception as e:
        err.print(
            f"Error {e} obtaining {vcs_type} revision hash for {package}; falling back to {revision}.",
            markup=False,
            emoji=False,
        )
        return revision


@cache
def determine_package_name(package: InstallRequirement):
    req_name = None
    if package.name:
        req_name = package.name
    elif "#egg=" in str(package):
        req_name = str(package).split("#egg=")[1]
        req_name = req_name.split("[")[0]
    elif " @ " in str(package):
        req_name = str(package).split("@ ")[0]
        req_name = req_name.split("[")[0]
    elif package.link and package.link.scheme in REMOTE_SCHEMES:
        from pipenv.patched.pip._internal.network.download import Downloader
        from pipenv.utils.unpack import unpack_url

        try:  # Windows python 3.7 will sometimes raise PermissionError cleaning up
            with TemporaryDirectory() as td:
                cmd = get_pip_command()
                options, _ = cmd.parser.parse_args([])
                session = cmd._build_session(options)
                session.resume_retries = 5
                local_file = unpack_url(
                    link=package.link,
                    location=td,
                    download=Downloader(session, "off"),
                    verbosity=1,
                )
                if local_file.path.endswith(".whl") or local_file.path.endswith(".zip"):
                    req_name = find_package_name_from_zipfile(
                        local_file.path, package.link.subdirectory_fragment
                    )
                elif local_file.path.endswith(".tar.gz") or local_file.path.endswith(
                    ".tar.bz2"
                ):
                    req_name = find_package_name_from_tarball(
                        local_file.path, package.link.subdirectory_fragment
                    )
                else:
                    req_name = find_package_name_from_directory(local_file.path)
        except PermissionError:
            pass  # Name discovery is best-effort for unreadable local paths.
    elif package.link and package.link.scheme in [
        "bzr+file",
        "git+file",
        "hg+file",
        "svn+file",
    ]:
        parsed_url = urlparse(package.link.url)
        repository_path = parsed_url.path
        repository_path = repository_path.rsplit("@", 1)[
            0
        ]  # extract the actual directory path
        repository_path = repository_path.split("#egg=")[0]
        req_name = find_package_name_from_directory(repository_path)
    elif package.link and package.link.scheme == "file":
        if package.link.file_path.endswith(".whl") or package.link.file_path.endswith(
            ".zip"
        ):
            req_name = find_package_name_from_zipfile(
                package.link.file_path, package.link.subdirectory_fragment
            )
        elif package.link.file_path.endswith(
            ".tar.gz"
        ) or package.link.file_path.endswith(".tar.bz2"):
            req_name = find_package_name_from_tarball(
                package.link.file_path, package.link.subdirectory_fragment
            )
        else:
            req_name = find_package_name_from_directory(package.link.file_path)
    if req_name:
        return req_name
    else:
        raise ValueError(f"Could not determine package name from {package}")


def find_package_name_from_filename(filename, file):
    # Extract basename to handle both full paths (from archives) and basenames (from directories)
    basename = Path(filename).name
    possible_name = None

    if basename == "METADATA":
        content = file.read().decode(errors="replace")
        possible_name = parse_metadata_file(content)

    elif basename == "PKG-INFO":
        content = file.read().decode(errors="replace")
        possible_name = parse_pkginfo_file(content)

    elif basename == "setup.py":
        # Pass bytes so that ast.parse honors a BOM or an encoding declaration.
        possible_name = parse_setup_file(file.read())

    elif basename == "setup.cfg":
        content = file.read().decode(errors="replace")
        possible_name = parse_cfg_file(content)

    elif basename == "pyproject.toml":
        content = file.read().decode(errors="replace")
        possible_name = parse_toml_file(content)

    # Tolerant decoding keeps a valid ASCII name readable when other fields
    # carry non-UTF-8 bytes, but a replacement character inside the name
    # itself means the name was corrupted; report it as undetermined rather
    # than letting it become the dependency key.
    if possible_name and "\ufffd" not in possible_name:
        return possible_name
    return None


def create_link(link: str) -> Link:
    from pipenv.patched.pip._internal.models.link import Link

    if not isinstance(link, str):
        raise TypeError("must provide a string to instantiate a new link")

    return Link(link)


def get_link_from_line(line):
    """Parse link information from given requirement line. Return a
    6-tuple:

    - `vcs_type` indicates the VCS to use (e.g. "git"), or None.
    - `prefer` is either "file", "path" or "uri", indicating how the
        information should be used in later stages.
    - `relpath` is the relative path to use when recording the dependency,
        instead of the absolute path/URI used to perform installation.
        This can be None (to prefer the absolute path or URI).
    - `path` is the absolute file path to the package. This will always use
        forward slashes. Can be None if the line is a remote URI.
    - `uri` is the absolute URI to the package. Can be None if the line is
        not a URI.
    - `link` is an instance of :class:`pipenv.patched.pip._internal.index.Link`,
        representing a URI parse result based on the value of `uri`.
    This function is provided to deal with edge cases concerning URIs
    without a valid netloc. Those URIs are problematic to a straight
    ``urlsplit` call because they cannot be reliably reconstructed with
    ``urlunsplit`` due to a bug in the standard library:
    >>> from urllib.parse import urlsplit, urlunsplit
    >>> urlunsplit(urlsplit('git+file:///this/breaks'))
    'git+file:/this/breaks'
    >>> urlunsplit(urlsplit('file:///this/works'))
    'file:///this/works'
    See `https://bugs.python.org/issue23505#msg277350`.
    """

    # Git allows `git@github.com...` lines that are not really URIs.
    # Add "ssh://" so we can parse correctly, and restore afterward.
    fixed_line = add_ssh_scheme_to_git_uri(line)  # type: str

    # We can assume a lot of things if this is a local filesystem path.
    if "://" not in fixed_line:
        p = Path(fixed_line).absolute()  # type: Path
        p.as_posix()  # type: Optional[str]
        uri = p.as_uri()  # type: str
        link = create_link(uri)  # type: Link
        return link

    # This is an URI. We'll need to perform some elaborated parsing.
    parsed_url = urlsplit(fixed_line)  # type: SplitResult

    # Split the VCS part out if needed.
    original_scheme = parsed_url.scheme  # type: str
    if "+" in original_scheme:
        _, _, scheme = original_scheme.partition("+")
        parsed_url = parsed_url._replace(scheme=scheme)  # type: ignore
    else:
        pass

    # Re-attach VCS prefix to build a Link.
    link = create_link(
        urlunsplit(parsed_url._replace(scheme=original_scheme))  # type: ignore
    )

    return link


def has_name_with_extras(requirement):
    pattern = r"^([a-zA-Z0-9_-]+(\[[a-zA-Z0-9_-]+\])?) @ .*"
    match = re.match(pattern, requirement)
    return match is not None


def expand_env_variables(line: str) -> str:
    """Expand the env vars in a line following pip's standard.
    https://pip.pypa.io/en/stable/reference/pip_install/#id10.

    Matches environment variable-style values in '${MY_VARIABLE_1}' with
    the variable name consisting of only uppercase letters, digits or
    the '_'
    """

    def replace_with_env(match):
        value = os.getenv(match.group(1))
        return value if value else match.group()

    return re.sub(r"\$\{([A-Z0-9_]+)\}", replace_with_env, line)


def expansive_install_req_from_line(
    pip_line: str,
    comes_from: str | InstallRequirement | None = None,
    *,
    use_pep517: bool | None = None,
    isolated: bool = False,
    global_options: list[str] | None = None,
    hash_options: dict[str, list[str]] | None = None,
    constraint: bool = False,
    line_source: str | None = None,
    user_supplied: bool = False,
    config_settings: dict[str, str | list[str]] | None = None,
    expand_env: bool = False,
) -> tuple[InstallRequirement, str | None]:
    """Create an InstallRequirement from a pip-style requirement line.
    InstallRequirement is a pip internal construct that represents an installable requirement,
    and is used as an intermediary between the pip command and the resolver.
    :param pip_line: A pip-style requirement line.
    :param comes_from: The path to the requirements file the line was found in.
    :param use_pep517: Whether to use PEP 517/518 when installing the
        requirement.
    :param isolated: Whether to isolate the requirements when installing them. (likely unused)
    :param global_options: Extra global options to be used when installing the install req (likely unused)
    :param hash_options: Extra hash options to be used when installing the install req (likely unused)
    :param constraint: Whether the requirement is a constraint.
    :param line_source: The source of the line (e.g. "requirements.txt").
    :param user_supplied: Whether the requirement was directly provided by the user.
    :param config_settings: Configuration settings to be used when installing the install req (likely unused)
    :param expand_env: Whether to expand environment variables in the line. (definitely used)
    :return: A tuple of the InstallRequirement and the name of the package (if determined).
    """
    from pipenv.patched.pip._internal.req.constructors import (
        install_req_from_editable,
        parse_req_from_line,
    )
    from pipenv.patched.pip._internal.req.req_install import InstallRequirement

    name = None
    name_extras = set()
    # Only strip outer quotes if the entire line is quoted, not internal quotes
    pip_line = pip_line.lstrip(" ")
    if pip_line.startswith("'") and pip_line.endswith("'") and pip_line.count("'") == 2:
        pip_line = pip_line[1:-1]

    # Handle paths with escaped spaces
    if os.path.exists(os.path.expanduser(pip_line.replace("\\ ", " "))):
        pip_line = pip_line.replace("\\ ", " ")

    for new_req_symbol in ("@ ", " @ "):  # Check for new style pip lines
        if new_req_symbol in pip_line:
            pip_line_parts = pip_line.split(new_req_symbol, 1)
            # "-e name[extra] @ url": only "name" identifies the package.
            name, _, extras = pip_line_parts[0].removeprefix("-e ").partition("[")
            name = name.strip()
            extras = extras.strip().removesuffix("]")
            name_extras = {e.strip() for e in extras.split(",")} - {""}
            pip_line = pip_line_parts[1].strip()
    if pip_line.startswith("-e "):  # Editable requirements
        target, marker = split_target_and_marker(pip_line[3:])
        install_req = install_req_from_editable(target, line_source)
        if marker:
            install_req.markers = Marker(marker)
        return install_req, name

    if expand_env:
        pip_line = expand_env_variables(pip_line)

    vcs_part = pip_line
    vcs_markers = None
    for vcs in VCS_LIST:
        if vcs_part.startswith(f"{vcs}+"):
            # Extract markers from VCS line if present (e.g., "git+https://...@ref; sys_platform == 'win32'")
            if "; " in vcs_part:
                vcs_url, markers_str = vcs_part.split("; ", 1)
                vcs_markers = Marker(markers_str.strip())
                vcs_part = vcs_url.rstrip()
            link = get_link_from_line(vcs_part)
            install_req = InstallRequirement(
                None,
                comes_from,
                link=link,
                markers=vcs_markers,
                isolated=isolated,
                hash_options=hash_options,
                constraint=constraint,
                extras=name_extras,
                user_supplied=user_supplied,
            )
            return install_req, name
    if pip_line.startswith("file:"):
        # pip expects a space after the semicolon for URL markers.
        target, marker = split_target_and_marker(pip_line)
        if marker:
            pip_line = f"{target} ; {marker}"
    if urlparse(pip_line).scheme in ("http", "https", "file") or any(
        pip_line.endswith(s) for s in INSTALLABLE_EXTENSIONS
    ):
        parts = parse_req_from_line(pip_line, line_source)
    else:
        # It's a requirement
        if "--index" in pip_line:
            pip_line = pip_line.split("--index")[0]
        if " -i " in pip_line:
            pip_line = pip_line.split(" -i ")[0]
        parts = parse_req_from_line(pip_line, line_source)

    install_req = InstallRequirement(
        parts.requirement,
        comes_from,
        link=parts.link,
        markers=parts.markers,
        isolated=isolated,
        hash_options=hash_options,
        config_settings=config_settings,
        constraint=constraint,
        extras=parts.extras or name_extras,
        user_supplied=user_supplied,
    )
    return install_req, name


def normalize_editable_path_for_pip(path_str):
    """Normalize an editable package path for pip."""
    # Windows paths need to be converted to POSIX paths otherwise path
    # separators (back slashes) are interpreted as escape characters.
    return path_str.replace(os.path.sep, "/")


def split_target_and_marker(target):
    # The path and the marker's quoted values can both contain semicolons.
    for separator in re.finditer(";", target):
        marker = target[separator.end() :].strip()
        try:
            Marker(marker)
        except InvalidMarker:
            continue
        return target[: separator.start()].rstrip(), marker
    return target, ""


def quote_editable_line_for_requirements_file(line):
    """Quote the target of an ``-e <path>`` line for a pip requirements file.

    pip tokenizes the option part of a requirements-file line with
    ``shlex.split()``, so ``-e ./my pkg`` is read as ``-e ./my`` plus a stray
    ``pkg`` and pip rejects it as "not a valid editable requirement".  Quote
    targets containing whitespace, quotes, or backslashes so shlex preserves
    them as a single, literal argument.
    Keep any environment marker separate and preserve semicolons in the target.
    Already quoted targets are returned unchanged.
    """
    for prefix in ("-e ", "--editable "):
        if line.startswith(prefix):
            break
    else:
        return line
    target = line[len(prefix) :].strip()
    if target.startswith(("'", '"')):
        return line

    target, marker = split_target_and_marker(target)
    if re.search(r"""[\s'"\\]""", target):
        escaped = target.replace("\\", "\\\\").replace('"', '\\"')
        target = f'"{escaped}"'
    elif not marker:
        return line

    marker_suffix = f" ; {marker}" if marker else ""
    return f"{prefix}{target}{marker_suffix}"


def file_path_from_pipfile(path_str, pipfile_entry, name=None):
    """Creates an installable file path from a pipfile entry.
    Handles local and remote paths, files and directories;
    supports extras and editable specification.
    Outputs a pip installable line.
    """
    is_url = path_str.startswith(("http:", "https:", "ftp:", "file:"))
    if is_url:
        req_str = path_str
    else:
        req_str = ensure_path_is_relative(path_str)

    if pipfile_entry.get("extras"):
        extras_str = f"[{','.join(pipfile_entry['extras'])}]"
        if is_url and name:
            # A URL (file:// included) needs the "name[extras] @ url"
            # PEP 508 direct-reference form pip expects. Appending
            # "[extras]" straight onto the URL breaks pip's
            # filename/extension-based archive detection, since the
            # string it sees no longer ends in e.g. ".whl".
            req_str = f"{name}{extras_str} @ {req_str}"
        else:
            req_str = f"{req_str}{extras_str}"
    if pipfile_entry.get("editable", False):
        req_str = f"-e {normalize_editable_path_for_pip(req_str)}"

    return req_str


def normalize_vcs_url(vcs_url):
    """Return vcs_url and possible vcs_ref from a given vcs_url."""
    # We have to handle the fact that some vcs urls have a ref in them
    # and some have a netloc with a username and password in them, and some have both
    vcs_ref = ""
    if "@" in vcs_url:
        parsed_url = urlparse(vcs_url)
        if "@" in parsed_url.path:
            url_parts = vcs_url.rsplit("@", 1)
            vcs_url = url_parts[0]
            vcs_ref = url_parts[1]
    return vcs_url, vcs_ref


def _vcs_url_with_ref(vcs, vcs_url, ref=""):
    """Put ``ref`` at the end of the URL path, before any query or fragment.

    A ref already in the path is replaced by ``ref``, or kept when ``ref`` is
    empty. An "@" in the netloc (credentials, ssh user) is not a ref.
    """
    if vcs == "git":
        vcs_url = _expand_git_ssh_shorthand(vcs_url)
    if not ref:
        return vcs_url

    # Parse the transport alone so git+file:/// retains all three slashes.
    prefix = f"{vcs}+" if vcs_url.startswith(f"{vcs}+") else ""
    parsed_url = urlparse(vcs_url.removeprefix(prefix))
    repository_path = parsed_url.path.rsplit("@", 1)[0]
    path = f"{repository_path}@{ref}"
    return prefix + parsed_url._replace(path=path).geturl()


def _vcs_url_with_subdirectory(vcs_url, subdirectory=""):
    """Append a ``subdirectory`` fragment to ``vcs_url``.

    pip reads ``subdirectory`` from the URL fragment, where several values are
    joined with "&" (``#egg=name&subdirectory=src``).  A URL that already has a
    fragment, the ``#egg=`` form for instance, therefore needs "&" and not a
    second "#": pip reads everything up to the next "&" as the egg fragment, so
    a second "#" ends up inside it and the line is rejected with
    ``InvalidEggFragment``.
    """
    if not subdirectory:
        return vcs_url
    separator = "&" if "#" in vcs_url else "#"
    return f"{vcs_url}{separator}subdirectory={subdirectory}"


def _vcs_url_with_egg(vcs_url, package_name):
    """Append an egg field to the URL fragment unless it already has one."""
    _, hash_mark, fragment = vcs_url.partition("#")
    if "#egg=" in vcs_url or "&egg=" in fragment:
        return vcs_url
    separator = "&" if hash_mark else "#"
    return f"{vcs_url}{separator}egg={package_name}"


class VCSURLProcessor:
    """Handles processing and environment variable expansion in VCS URLs."""

    ENV_VAR_PATTERN = re.compile(r"\${([^}]+)}|\$([a-zA-Z_][a-zA-Z0-9_]*)")

    @classmethod
    def expand_env_vars(cls, value: str) -> str:
        """
        Expands environment variables in a string, with detailed error handling.
        Supports both ${VAR} and $VAR syntax.
        """

        def _replace_var(match):
            var_name = match.group(1) or match.group(2)
            if var_name not in os.environ:
                raise PipenvUsageError(
                    f"Environment variable '${var_name}' not found. "
                    "Please ensure all required environment variables are set."
                )
            return os.environ[var_name]

        try:
            return cls.ENV_VAR_PATTERN.sub(_replace_var, value)
        except Exception as e:
            raise PipenvUsageError(
                f"Error expanding environment variables: {str(e)}"
            ) from e

    @classmethod
    def process_vcs_url(cls, url: str) -> str:
        """
        Processes a VCS URL, expanding environment variables in individual components.
        Handles URLs of the form: vcs+protocol://username:password@hostname/path
        """
        parsed = urlparse(url)

        # Process each component separately
        netloc_parts = parsed.netloc.split("@")
        if len(netloc_parts) > 1:
            # Handle auth information
            auth, host = netloc_parts
            if ":" in auth:
                username, password = auth.split(":")
                username = cls.expand_env_vars(username)
                password = cls.expand_env_vars(password)
                auth = f"{username}:{password}"
            else:
                auth = cls.expand_env_vars(auth)
            netloc = f"{auth}@{host}"
        else:
            netloc = cls.expand_env_vars(parsed.netloc)

        # Reconstruct URL with processed components
        processed_parts = list(parsed)
        processed_parts[1] = netloc  # Update netloc
        processed_parts[2] = cls.expand_env_vars(parsed.path)  # Update path

        return urlunparse(tuple(processed_parts))


def _validate_pipfile_entry(name: str, pipfile_dict: dict[str, Any]) -> None:
    """Warn or raise when a Pipfile entry contains unrecognised keys.

    This catches common mistakes such as writing ``commit = "hash"`` instead
    of ``ref = "hash"`` for VCS dependencies.
    """
    from pipenv.utils.pipfile_models import KNOWN_PACKAGE_KEYS

    unknown = set(pipfile_dict.keys()) - KNOWN_PACKAGE_KEYS
    if unknown:
        raise PipenvUsageError(
            f"Unrecognized option(s) in Pipfile for package '{name}': "
            f"{', '.join(sorted(unknown))}. "
            "Valid options include: version, extras, editable, markers, "
            "ref, git, svn, hg, bzr, path, file, index, subdirectory, pip_args, "
            "hashes, no_binary, skip_resolver, and PEP 508 marker keys."
        )


def install_req_from_pipfile(
    name: str, pipfile: str | dict[str, Any]
) -> tuple[Any, Any, str]:
    """
    Creates an InstallRequirement from a name and a pipfile entry.
    Enhanced to handle environment variables within VCS URLs.
    """
    _pipfile: dict[str, Any] = {}
    vcs = None

    if hasattr(pipfile, "keys"):
        _pipfile = dict(pipfile).copy()
        # Validate that all keys are recognised before processing.
        _validate_pipfile_entry(name, _pipfile)
    else:
        vcs = next(iter([vcs for vcs in VCS_LIST if pipfile.startswith(f"{vcs}+")]), None)
        if vcs is not None:
            _pipfile[vcs] = pipfile
        else:  # normal named requirement
            _pipfile["version"] = pipfile

    extras = _pipfile.get("extras", [])
    extras_str = f"[{','.join(extras)}]" if extras else ""

    if not vcs:
        vcs = next(iter([vcs for vcs in VCS_LIST if vcs in _pipfile]), None)

    if vcs:
        try:
            vcs_url = _pipfile[vcs]
            subdirectory = _pipfile.get("subdirectory", "")
            ref = _pipfile.get("ref", "")

            # Construct requirement string.  Only append the "@<ref>" suffix
            # when a ref actually exists — an unconditional "@" leaves a
            # trailing empty-revision URL (the common refless git Pipfile
            # entry) that pip's VCS parser rejects with
            # "The URL ... has an empty revision (after @) which is not
            # supported", breaking e.g. `pipenv install --skip-lock` for
            # VCS dependencies.  Extras belong on the name in the PEP 508
            # "name[extras] @ url" form — appending them to the URL would
            # make pip read the revision as "<ref>[extras]", which git
            # cannot check out because brackets are invalid in refnames.
            req_str = _vcs_url_with_ref(vcs, vcs_url, ref)
            if not req_str.startswith(f"{vcs}+"):
                req_str = f"{vcs}+{req_str}"
            req_str = _vcs_url_with_subdirectory(req_str, subdirectory)

            if _pipfile.get("editable", False):
                req_str = f"-e {name}{extras_str} @ {req_str}"
            else:
                req_str = f"{name}{extras_str} @ {req_str}"
        except PipenvUsageError as e:
            raise PipenvUsageError(
                f"Error processing VCS URL for requirement '{name}': {str(e)}"
            ) from e
    else:
        # Handle non-VCS requirements (unchanged)
        req_str = handle_non_vcs_requirement(name, _pipfile, extras_str)

    # Create InstallRequirement
    install_req, _ = expansive_install_req_from_line(
        req_str,
        comes_from=None,
        use_pep517=False,
        isolated=False,
        hash_options={"hashes": _pipfile.get("hashes", [])},
        constraint=False,
        expand_env=True,
    )

    markers = PipenvMarkers.from_pipfile(name, _pipfile)
    return install_req, markers, req_str


def handle_non_vcs_requirement(
    name: str, _pipfile: dict[str, Any], extras_str: str
) -> str:
    """Helper function to handle non-VCS requirements."""
    if "path" in _pipfile:
        return file_path_from_pipfile(_pipfile["path"], _pipfile, name=name)
    elif "file" in _pipfile:
        return file_path_from_pipfile(_pipfile["file"], _pipfile, name=name)
    else:
        version = get_version(_pipfile)
        if is_star(version) or version == "==*":
            version = ""
        elif version and not any(
            version.startswith(op) for op in ("==", ">=", "<=", "~=", "!=", ">", "<")
        ):
            # A bare version like "2.23.0" has no operator; normalise to "==2.23.0"
            # so that pip/the resolver treats it as a pinned constraint rather
            # than silently ignoring it.
            version = f"=={version}"

        req_str = f"{name}{extras_str}{version}"
        markers = PipenvMarkers.from_pipfile(name, _pipfile)
        if markers:
            req_str = f"{req_str};{markers}"
        return req_str


def from_pipfile(name, pipfile):
    install_req, markers, req_str = install_req_from_pipfile(name, pipfile)
    if markers:
        markers = str(markers)
        install_req.markers = Marker(markers)

    # Construct the requirement string for your Requirement class
    extras_str = ""
    if install_req.req and install_req.req.extras:
        extras_str = f"[{','.join(install_req.req.extras)}]"
    specifier = install_req.req.specifier if install_req.req else ""
    req_str = f"{install_req.name}{extras_str}{specifier}"
    if install_req.markers:
        req_str += f"; {install_req.markers}"

    # Create the Requirement instance
    cls_inst = Requirement(req_str)

    return cls_inst


def get_constraints_from_deps(deps):
    """Get constraints from dictionary-formatted dependency"""
    constraints = set()
    for dep_name, dep_version in deps.items():
        c = None
        # Constraints cannot contain extras
        dep_name = dep_name.split("[", 1)[0]
        canonical = canonicalize_name(dep_name)
        # Creating a constraint as a canonical name plus a version specifier
        if isinstance(dep_version, str):
            if dep_version and not is_star(dep_version):
                if COMPARE_OP.match(dep_version) is None:
                    dep_version = f"=={dep_version}"
                c = f"{canonical}{dep_version}"
            else:
                c = canonical
        elif not any(k in dep_version for k in ["path", "file", "uri"]):
            if dep_version.get("skip_resolver") is True:
                continue
            version = dep_version.get("version", None)
            if version and not is_star(version):
                if COMPARE_OP.match(version) is None:
                    version = f"=={version}"
                c = f"{canonical}{version}"
            else:
                c = canonical
        if c:
            constraints.add(c)
    return constraints


def get_constraints_from_resolved_deps(resolved_deps):
    """Get pinned constraints from resolved lockfile data (including transitive deps).

    Unlike get_constraints_from_deps which uses Pipfile specs (only direct deps),
    this extracts exact version pins from already-resolved lockfile entries,
    which includes transitive dependencies.

    :param dict resolved_deps: A lockfile section dict, e.g. lockfile["default"]
    :return: A set of constraint strings like {"sqlalchemy==1.4.5", "greenlet==1.0.0"}
    :rtype: set
    """
    constraints = set()
    for dep_name, dep_info in resolved_deps.items():
        if not isinstance(dep_info, dict):
            continue
        # Skip path/file/VCS deps - they can't be expressed as simple constraints
        if any(k in dep_info for k in ("path", "file", "git", "hg", "svn", "bzr")):
            continue
        version = dep_info.get("version")
        # A package skipped by its markers is locked as "*": there is no pin
        # to carry over, and "name*" is not a valid requirement.
        if version and not is_star(version):
            canonical = canonicalize_name(dep_name)
            constraints.add(f"{canonical}{version}")
    return constraints


def _is_url_lock_entry(pin):
    return any(key in pin for key in (*VCS_LIST, "path", "file"))


def _has_exact_version(pin):
    """Whether a lock entry has a version that can constrain other categories.

    Not one for a URL or path, or for an entry that its marker excludes. That is
    locked with its own specifier, which can be ``*`` or a range.
    """
    version = pin.get("version")
    if _is_url_lock_entry(pin) or not str(version).startswith("=="):
        return False
    try:
        Version(version.removeprefix("=="))
    except InvalidVersion:
        return False
    return True


def get_default_pins(lockfile, pipfile_packages):
    """Get the "default" pins for resolving another category without "default".

    The Pipfile specifier is used for a ``[packages]`` entry without an exact
    version in the lock, such as one that was added after the last lock.
    """
    pins = {
        canonicalize_name(name): pin
        for name, pin in lockfile.get("default", {}).items()
        if isinstance(pin, Mapping)
        and (_has_exact_version(pin) or _is_url_lock_entry(pin))
    }
    for name, entry in pipfile_packages.items():
        canonical = canonicalize_name(name)
        if not isinstance(entry, (str, Mapping)):
            continue
        if canonical in pins and _has_exact_version(pins[canonical]):
            continue
        for constraint in get_constraints_from_deps({name: entry}):
            specifier = constraint.removeprefix(canonical)
            if specifier:
                fields = entry if isinstance(entry, Mapping) else {}
                pins[canonical] = {**fields, "version": specifier}
    return pins


def prepare_constraint_file(
    constraints,
    directory=None,
    sources=None,
    pip_args=None,
):
    if not directory:
        directory = create_tracked_tempdir(suffix="-requirements", prefix="pipenv-")

    constraints = set(constraints)
    constraints_file = NamedTemporaryFile(
        mode="w",
        prefix="pipenv-",
        suffix="-constraints.txt",
        dir=directory,
        delete=False,
    )

    if sources and pip_args:
        skip_args = ("build-isolation", "use-pep517")
        args_to_add = []
        args_iter = iter(pip_args)
        for arg in args_iter:
            if arg == "--cache-dir":
                next(args_iter, None)
                continue
            if arg.startswith("--cache-dir=") or any(
                bad_arg in arg for bad_arg in skip_args
            ):
                continue
            args_to_add.append(arg)
        requirementstxt_sources = " ".join(args_to_add) if args_to_add else ""
        requirementstxt_sources = requirementstxt_sources.replace(" --", "\n--")
        constraints_file.write(f"{requirementstxt_sources}\n")

    if constraints:
        constraints_file.write(
            "\n".join(quote_editable_line_for_requirements_file(c) for c in constraints)
        )
    constraints_file.close()
    return constraints_file.name


def is_required_version(version, specified_version):
    """Check to see if there's a hard requirement for version
    number provided in the Pipfile.
    """
    # Certain packages may be defined with multiple values.
    if isinstance(specified_version, dict):
        specified_version = specified_version.get("version", "")
    if specified_version.startswith("=="):
        return version.strip() == specified_version.split("==")[1].strip()

    return True


def is_editable(pipfile_entry):
    """Check whether a Pipfile or lockfile package entry is editable.

    Accepts either a mapping (``{"editable": True, ...}``) or a string
    (``"-e ./pkg"``).  Any other input is treated as non-editable.
    """
    if isinstance(pipfile_entry, Mapping):
        return pipfile_entry.get("editable", False) is True
    if isinstance(pipfile_entry, str):
        return pipfile_entry.startswith("-e ")
    return False


@contextmanager
def locked_repository(requirement):
    if not requirement.is_vcs:
        return
    src_dir = create_tracked_tempdir(prefix="pipenv-", suffix="-src")
    with requirement.req.locked_vcs_repo(src_dir=src_dir) as repo:
        yield repo


BAD_PACKAGES = (
    "distribute",
    "pip",
    "pkg-resources",
    "setuptools",
    "wheel",
)


def _merge_into(target, source):
    """Recursively merge ``source`` into ``target`` in place, last-write-wins.

    Mapping-valued keys on both sides are merged recursively; everything
    else (including lists / tomlkit ``Array`` values) is overwritten by
    the value from ``source``. Tomlkit container types
    (``Table``/``InlineTable``) subclass ``dict`` and so are merged like
    any other mapping; the container type already present on ``target``
    is preserved, which is what callers downstream of
    ``tomlkit_value_to_python`` expect.
    """
    for key, value in source.items():
        existing = target.get(key)
        if isinstance(existing, Mapping) and isinstance(value, Mapping):
            _merge_into(existing, value)
        else:
            target[key] = value
    return target


def _new_container_like(mapping):
    """Return a fresh empty mapping that matches ``mapping``'s top-level
    container shape where it's safe to do so.

    Plain dicts (and ``dict`` subclasses that accept a no-arg constructor)
    are recreated as the same class. Tomlkit ``Table``/``InlineTable``
    instances cannot be constructed with no args, so they fall back to
    a plain ``dict`` -- the previous boltons-based implementation also
    handed back a plain dict at the top level for these inputs in the
    real call sites (``dict(packages_table)`` is always taken first).
    """
    cls = mapping.__class__
    if cls is dict:
        return {}
    try:
        return cls()
    except TypeError:
        return {}


def merge_items(target_list, sourced=False):
    """Recursively merge a list of Pipfile-category dicts, last-write-wins.

    Only the ``sourced=False`` path has callers in pipenv; the
    ``sourced=True`` branch is preserved for API parity but is not
    exercised by any in-tree call site.

    For an empty ``target_list``, returns ``None`` to match the
    historical behaviour of the boltons-backed implementation.
    """
    if not target_list:
        return None if not sourced else (None, {})

    iterator = iter(target_list)
    if sourced:
        source_map = {}
        first_name, first = next(iterator)
        merged = _new_container_like(first)
        _merge_into(merged, first)
        for key in merged:
            source_map[(key,)] = first_name
        for t_name, target in iterator:
            _merge_into(merged, target)
            for key in target:
                source_map[(key,)] = t_name
        return merged, source_map

    first = next(iterator)
    merged = _new_container_like(first)
    _merge_into(merged, first)
    for target in iterator:
        _merge_into(merged, target)
    return merged


_NESTED_REQUIREMENTS_RE = re.compile(r"^(-[rc]|--(requirement|constraint)(?=[\s=]))")


def _iter_requirements_lines(path, session, including=(), *, constraint=False):
    """Yield ``(path, line number, line)`` for a requirements file, following the
    files it includes with ``-r`` and ``-c`` in the order pip reads them.

    Continued lines are joined and keep the number of their first line. Variables are
    not expanded: an index URL keeps its ``${VAR}`` references for the Pipfile.
    """
    from pipenv.patched.pip._internal.req.req_file import (
        SCHEME_RE,
        OptionParsingError,
        get_file_content,
        get_line_parser,
        join_lines,
        preprocess,
    )

    _, contents = get_file_content(path, session, constraint=constraint)
    for lineno, line in join_lines(enumerate(contents.splitlines(), start=1)):
        line = line.strip()
        # Validate index options on the include line before opening the next file.
        yield path, lineno, line
        if not _NESTED_REQUIREMENTS_RE.match(line):
            continue
        for _, expanded in preprocess(line):
            try:
                _, options = get_line_parser(None)(expanded)
            except OptionParsingError:
                continue  # pip reports it when it parses the packages.
            nested = (options.requirements or options.constraints)[0]
            if SCHEME_RE.search(path):
                nested = urljoin(path, nested)
            elif not SCHEME_RE.search(nested):
                nested = os.path.abspath(os.path.join(os.path.dirname(path), nested))
            # pip reports the recursion too.
            if nested not in including:
                yield from _iter_requirements_lines(
                    nested,
                    session,
                    (*including, nested),
                    constraint=not options.requirements,
                )


def import_requirements(
    project, r=None, dev=False, categories=None, replace_default_source=False
):
    # Parse requirements.txt file with Pip's parser.
    # Pip requires a `PipSession` which is a subclass of requests.Session.
    # Since we're not making any network calls, it's initialized to nothing.
    from pipenv.patched.pip._internal.network.session import PipSession
    from pipenv.patched.pip._internal.req import parse_requirements
    from pipenv.patched.pip._internal.req.constructors import (
        install_req_from_parsed_requirement,
    )

    if r and not Path(r).is_file():
        raise OSError(f"Requirements file not found: {r}")
    # Default path, if none is provided.
    if r is None:
        r = project.pipfile.requirements_location
    if categories is None:
        categories = []

    # Collect indexes and trusted hosts first
    indexes = []
    primary_index = None
    trusted_hosts = []
    for path, lineno, line in _iter_requirements_lines(str(r), PipSession()):
        try:
            index, extra_index, trusted_host, _ = parse_indexes(line, strict=True)
        except ValueError as exc:
            raise RequirementsIndexError(f"{path}:{lineno}: {exc}") from exc
        if index:
            indexes = [index]
            primary_index = index
        if extra_index:
            indexes.append(extra_index)
        if trusted_host:
            trusted_hosts.append(get_host_and_port(trusted_host))

    # Add indexes to the Pipfile before packages, so each imported
    # package can be tagged with the primary index's resulting source
    # name below - pipenv's resolver only honors a non-default index
    # for packages explicitly keyed to it (SearchScope.index_restricted
    # in pip's models.search_scope), the same way `pipenv install
    # --index <url>` already tags the package it adds. Without this, a
    # `-i <url>` line in requirements.txt would add the index to the
    # Pipfile but never actually use it to resolve any package.
    # Dedupe while preserving requirements-file order - the primary
    # index must stay first. Alphabetically sorting (as this used to do)
    # could reorder an --extra-index-url ahead of the primary -i URL;
    # that extra source would then get added first, so by the time the
    # primary index is processed below, `len(existing_sources) == 1` no
    # longer holds and the untouched default pypi.org source never gets
    # replaced.
    seen_indexes = set()
    indexes = [i for i in indexes if not (i in seen_indexes or seen_indexes.add(i))]
    trusted_hosts = sorted(set(trusted_hosts))
    primary_index_name = None
    for index in indexes:
        if index == primary_index:
            # pip's own "-i <url>" REPLACES the default index rather
            # than adding a secondary one. Mirror that when nothing but
            # the untouched default pypi.org source exists yet (true
            # right after project.create_pipfile() converts a bare
            # requirements.txt with no prior Pipfile) - otherwise the
            # default stays index_urls[0] and (per pip's
            # SearchScope.index_restricted) keeps being used to resolve
            # every transitive dependency of the packages we're about to
            # tag with this index, even though those packages themselves
            # correctly resolve against it.
            #
            # Only do this when the caller tells us (via
            # replace_default_source) that it just created this Pipfile
            # from scratch moments ago. Without that signal, the sole
            # pypi.org source could just as easily be an existing
            # project's own intentional configuration - e.g. `pipenv
            # install -r requirements.txt` into an already-existing
            # Pipfile - and silently deleting it would be a surprising,
            # destructive side effect of an unrelated import.
            if replace_default_source:
                existing_sources = project.pipfile.parsed.get("source")
                if (
                    existing_sources
                    and len(existing_sources) == 1
                    and is_pypi_url(existing_sources[0].get("url", ""))
                ):
                    del existing_sources[0]
        index_name = add_index_to_pipfile_with_trust_check(project, index, trusted_hosts)
        if index == primary_index:
            primary_index_name = index_name

    # Collect all packages for batch processing
    packages_to_add = []
    req_path = str(r) if isinstance(r, Path) else r

    for f in parse_requirements(req_path, session=PipSession()):
        package = install_req_from_parsed_requirement(f)
        if package.name not in BAD_PACKAGES:
            if primary_index_name:
                package.index = primary_index_name
            if package.link is not None:
                if package.editable:
                    # str(link) would use pip's redaction, which also hides "git@".
                    target = redact_auth_from_url(package.link.url)
                    if (
                        package.link.is_vcs
                        and package.link.egg_fragment is None
                        and package.name
                    ):
                        # Pipfile entry generation reparses the line in CLI form.
                        name = package.name
                        if package.extras:
                            name += f"[{','.join(sorted(package.extras))}]"
                        target = f"{name} @ {target}"
                    package_string = f"-e {target}"
                else:
                    package_string = unquote(
                        redact_auth_from_url(package.original_link.url)
                    )
            else:
                package_string = str(package.req)
                if package.markers:
                    package_string += f" ; {package.markers}"

            packages_to_add.append((package, package_string))

    # Batch add all packages to Pipfile
    if packages_to_add:
        project.pipfile.add_packages_batch(
            packages_to_add, dev=dev, categories=categories
        )

    # Recase pipfile once at the end
    project.pipfile.recase()


def add_index_to_pipfile_with_trust_check(project, index, trusted_hosts=None):
    # Only persist explicit trust from the requirements being imported.
    # Environment settings belong to the current install or resolver invocation.
    return project.sources.add_index_to_pipfile(
        index, verify_ssl=not is_trusted_host(index, trusted_hosts)
    )


def _location_with_extras(name, location, extras):
    """Return a pip line for a file/path dependency, keeping its extras."""
    if not extras:
        return location
    extras_str = f"[{','.join(extras)}]"
    if location.startswith(("http:", "https:", "ftp:", "file:")):
        # URLs need the PEP 508 "name[extras] @ url" form.
        return f"{name}{extras_str} @ {location}"
    return f"{location}{extras_str}"


def requirement_from_lockfile(
    package_name, package_info, include_hashes=True, include_markers=True
):
    # Handle string requirements
    if isinstance(package_info, str):
        if package_info and not is_star(package_info):
            return f"{package_name}=={package_info}"
        else:
            return package_name

    # os_markers and markers are two expressions of one PEP 508 marker: joining
    # them with another ';' would not parse.
    marker_parts = [
        package_info[key]
        for key in ("os_markers", "markers")
        if include_markers and package_info.get(key)
    ]
    if len(marker_parts) > 1:
        marker_parts = [f"({part})" for part in marker_parts]
    markers = f"; {' and '.join(marker_parts)}" if marker_parts else ""

    # Handling vcs repositories
    for vcs in VCS_LIST:
        if vcs in package_info:
            vcs_url = package_info[vcs]
            vcs_url = _vcs_url_with_ref(vcs, vcs_url, package_info.get("ref", ""))
            extras = (
                "[{}]".format(",".join(package_info.get("extras", [])))
                if "extras" in package_info
                else ""
            )
            subdirectory = package_info.get("subdirectory", "")
            include_vcs = "" if f"{vcs}+" in vcs_url else f"{vcs}+"
            if package_info.get("editable"):
                # Extras must not be in the #egg= fragment (pip validates it as
                # a PEP 508 project name). Append extras after the egg fragment.
                url = _vcs_url_with_egg(f"{include_vcs}{vcs_url}", package_name)
                pip_line = f"-e {url}"
                pip_line += f"&subdirectory={subdirectory}" if subdirectory else ""
                pip_line += extras
            else:
                url = _vcs_url_with_subdirectory(f"{include_vcs}{vcs_url}", subdirectory)
                pip_line = f"{package_name}{extras} @ {url}"
                # pip ignores markers on an editable line, so only the direct
                # reference form carries them. PEP 508 wants a space before ';'
                # after a URL.
                if markers:
                    pip_line += f" {markers}"
            return pip_line
    # Handling file-sourced packages
    for k in ["file", "path"]:
        line = []
        if k in package_info:
            path = package_info[k]
            # The editable flag is the authoritative source of truth, as in
            # dependency_as_pip_install_line: an editable local path must keep
            # -e even when the directory does not exist on this machine (CI or
            # cross-machine lockfile consumption). Only remote URLs are never
            # editable.
            if package_info.get("editable") and not path.startswith(
                ("http:", "https:", "ftp:")
            ):
                line.append("-e")
            line.append(
                _location_with_extras(
                    package_name, package_info[k], package_info.get("extras")
                )
            )
            if markers:
                line.append(markers)
            # The lock records a hash for archive files (local or remote) so
            # that ``install --deploy`` can verify them like index packages.
            # pip can't hash a directory or an editable install, and the lock
            # has no hashes for those.
            if include_hashes and package_info.get("hashes") and line[0] != "-e":
                line.extend(f"--hash={h}" for h in package_info["hashes"])
            pip_line = " ".join(line)
            return pip_line

    # Handling packages from standard pypi like indexes
    version = package_info.get("version", "")
    # Skip wildcard versions - they mean "any version" and should not be included
    if is_star(version):
        version = ""
    hashes = (
        f" --hash={' --hash='.join(package_info['hashes'])}"
        if include_hashes and "hashes" in package_info
        else ""
    )
    extras = (
        "[{}]".format(",".join(package_info.get("extras", [])))
        if "extras" in package_info
        else ""
    )
    pip_line = f"{package_name}{extras}{version}{markers}{hashes}"
    return pip_line


def requirements_from_lockfile(deps, include_hashes=True, include_markers=True):
    pip_packages = []

    for package_name, package_info in deps.items():
        pip_package = requirement_from_lockfile(
            package_name, package_info, include_hashes, include_markers
        )

        # Append to the list
        pip_packages.append(pip_package)

    # pip_packages contains the pip-installable lines
    return pip_packages


def requirement_from_pipfile(package_name, package_spec, include_markers=True):
    """Convert a Pipfile package entry to a pip requirements line.

    Uses the version specifiers from the Pipfile (like "*", ">=1.0") rather than
    locked versions. This is useful for generating requirements for libraries
    that need more flexible version constraints.

    Args:
        package_name: The package name
        package_spec: The package specification from Pipfile (str or dict)
        include_markers: Whether to include environment markers

    Returns:
        A pip-installable requirement line
    """
    # Handle simple string specifications like "*", ">=1.0", "==1.0"
    if isinstance(package_spec, str):
        if is_star(package_spec):
            return package_name
        elif package_spec.startswith(("==", ">=", "<=", ">", "<", "~=", "!=")):
            return f"{package_name}{package_spec}"
        else:
            # Assume it's a version without operator, default to ==
            return f"{package_name}=={package_spec}"

    # Handle dict specifications
    if not isinstance(package_spec, dict):
        return package_name

    # Process markers
    markers = ""
    if include_markers:
        # Handle "markers" and the shorthand keys (sys_platform, platform_machine, ...)
        from pipenv.patched.pip._vendor.packaging.markers import default_environment

        marker_parts = [
            f"{key} {package_spec[key]}"
            for key in default_environment()
            if package_spec.get(key)
        ]
        explicit = package_spec.get("markers")
        if explicit:
            if marker_parts and re.search(r"\bor\b", explicit):
                explicit = f"({explicit})"
            marker_parts.insert(0, explicit)

        if marker_parts:
            markers = "; " + " and ".join(marker_parts)

    # Handle VCS dependencies
    for vcs_type in ["git", "hg", "svn", "bzr"]:
        if vcs_type in package_spec:
            vcs_url = package_spec[vcs_type]
            ref = package_spec.get("ref", "")
            subdirectory = package_spec.get("subdirectory", "")
            extras = (
                "[{}]".format(",".join(package_spec.get("extras", [])))
                if "extras" in package_spec
                else ""
            )

            # Build the VCS URL
            vcs_url = _vcs_url_with_ref(vcs_type, vcs_url, ref)
            prefix = f"{vcs_type}+"
            export_url = vcs_url if vcs_url.startswith(prefix) else prefix + vcs_url

            if package_spec.get("editable"):
                # Extras must not be in the #egg= fragment (pip validates it as
                # a PEP 508 project name). Append extras after the egg fragment.
                url = _vcs_url_with_egg(export_url, package_name)
                line = f"-e {url}"
                if subdirectory:
                    line += f"&subdirectory={subdirectory}"
                line += extras
            else:
                url = _vcs_url_with_subdirectory(export_url, subdirectory)
                line = f"{package_name}{extras} @ {url}"
                # pip ignores markers on an editable line, so only the direct
                # reference form carries them (as requirement_from_lockfile does).
                if markers:
                    line += f" {markers}"
            return line

    # Handle file/path dependencies
    for key in ["file", "path"]:
        if key in package_spec:
            path = package_spec[key]
            parts = []
            if package_spec.get("editable") and not path.startswith(
                ("http:", "https:", "ftp:")
            ):
                parts.append("-e")
            parts.append(
                _location_with_extras(package_name, path, package_spec.get("extras"))
            )

            if markers:
                parts.append(markers.strip())
            return " ".join(parts)

    # Handle standard version specifications
    version = package_spec.get("version", "")
    extras = (
        "[{}]".format(",".join(package_spec.get("extras", [])))
        if "extras" in package_spec
        else ""
    )

    # Process version
    if is_star(version):
        version_str = ""
    elif version.startswith(("==", ">=", "<=", ">", "<", "~=", "!=")):
        version_str = version
    elif version:
        version_str = f"=={version}"
    else:
        version_str = ""

    return f"{package_name}{extras}{version_str}{markers}"


def requirements_from_pipfile(deps, include_markers=True):
    """Convert Pipfile dependencies to pip requirements lines.

    Uses the version specifiers from the Pipfile rather than locked versions.

    Args:
        deps: Dictionary of package names to specifications from Pipfile
        include_markers: Whether to include environment markers

    Returns:
        List of pip-installable requirement lines
    """
    pip_packages = []

    for package_name, package_spec in deps.items():
        pip_package = requirement_from_pipfile(
            package_name, package_spec, include_markers
        )
        if pip_package:
            pip_packages.append(pip_package)

    return pip_packages
