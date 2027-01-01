"""Inventory selection for locked dependencies.

This module is the single source of truth for deciding which locked
dependencies apply to an environment.  It backs ``audit --locked`` (via
:func:`pipenv.routines.audit_lock.locked_requirements`), ``verify
--artifacts`` and the SBOM emitter.

Two lock formats are supported:

* ``pylock.toml`` (PEP 751) via :class:`pipenv.utils.pylock.PylockFile`
* ``Pipfile.lock`` via the same selection logic ``audit`` has always used

Selection failures raise :class:`SupplyChainError`; the CLI maps it to exit
code 2 (see the exit-code table in the supply-chain plan).  Entries whose
marker cannot be evaluated are *not* silently dropped or silently trusted:
they are included with the ``marker-unevaluatable`` reason in
:attr:`InventoryEntry.unverifiable`.
"""

import json
import re
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import unquote, urlsplit, urlunsplit

from pipenv import pep508checker
from pipenv.patched.pip._vendor.packaging.markers import (
    InvalidMarker,
    Marker,
    UndefinedComparison,
    UndefinedEnvironmentName,
    default_environment,
)
from pipenv.patched.pip._vendor.packaging.specifiers import (
    InvalidSpecifier,
    SpecifierSet,
)
from pipenv.patched.pip._vendor.packaging.utils import canonicalize_name
from pipenv.patched.pip._vendor.packaging.version import Version
from pipenv.utils import err
from pipenv.utils.constants import VCS_LIST
from pipenv.utils.dependencies import (
    get_lockfile_section_using_pipfile_category,
    parse_categories,
    requirement_from_lockfile,
)
from pipenv.utils.pylock import PylockError, PylockFile, is_editable_vcs_package

__all__ = [
    "ArtifactRef",
    "Inventory",
    "InventoryEntry",
    "SupplyChainError",
    "SUPPORTED_DIGEST_ALGORITHMS",
    "probe_environment",
    "requirement_lines",
    "select_from_lockfile",
    "select_inventory",
    "usable_digests",
]

# Marker evaluation failure family.  Anything here means the marker cannot be
# evaluated against the target environment; the entry is flagged unverifiable
# instead of being silently included or dropped.
_MARKER_FAILURES = (
    InvalidMarker,
    UndefinedComparison,
    UndefinedEnvironmentName,
    KeyError,
    ValueError,
)

# Algorithms pip can use for hash checking.  Anything else is kept in the
# inventory (digests are never dropped) but flagged as unusable.
_DIGEST_LENGTHS = {"sha256": 64, "sha384": 96, "sha512": 128}
SUPPORTED_DIGEST_ALGORITHMS = frozenset(_DIGEST_LENGTHS)

_JSON_OPEN_BRACE = b"{"
_HEX_RE = re.compile(r"^[0-9a-fA-F]+$")
_PIPFILE_HASH_RE = re.compile(r"[a-zA-Z0-9_-]+:[a-fA-F0-9]+")
_FULL_HEX_RE = re.compile(r"(?:[0-9a-fA-F]{40}|[0-9a-fA-F]{64})")


class SupplyChainError(Exception):
    """A selection/inventory failure.

    CLI layers map this to exit code 2 (usage / incomplete evaluation).
    The ``reason`` attribute carries the human-readable cause.
    """

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


@dataclass
class ArtifactRef:
    """A single recorded artifact (wheel or sdist).

    ``hashes`` records every algorithm present in the lock; unsupported
    algorithms are kept and flagged on the owning entry instead of dropped.
    """

    filename: str | None
    url: str | None
    hashes: dict[str, str]


@dataclass
class InventoryEntry:
    """One selected locked dependency."""

    name: str
    version: str
    source_kind: str  # "index" | "vcs" | "url" | "editable" | "path"
    source_ref: str
    hashes: dict[str, list[str]]  # algorithm -> every recorded digest
    wheels: list[ArtifactRef]
    sdist: ArtifactRef | None
    markers: str | None
    categories: list[str]
    unverifiable: list[str] = field(default_factory=list)


@dataclass
class Inventory:
    entries: list[InventoryEntry]
    target: dict[str, object]
    selected_groups: list[str] = field(default_factory=list)
    skipped_groups: list[str] = field(default_factory=list)

    @property
    def has_gaps(self) -> bool:
        return any(entry.unverifiable for entry in self.entries)

    def gap_report(self) -> list[str]:
        """One human-readable line per entry with unverifiable reasons."""
        lines = []
        for entry in self.entries:
            if entry.unverifiable:
                name = f"{entry.name}=={entry.version}" if entry.version else entry.name
                lines.append(f"{name}: {', '.join(entry.unverifiable)}")
        return lines


def probe_environment(python=None) -> dict[str, str]:
    """Marker variables for the running interpreter via the pep508checker probe."""
    try:
        probe = subprocess.run(
            [python or sys.executable, "-I", "-S", pep508checker.__file__],
            timeout=15,
            capture_output=True,
            check=True,
        )
        environment = json.loads(probe.stdout)
    except Exception as error:
        raise SupplyChainError(
            f"Could not probe the Python environment: {error}"
        ) from error
    if not isinstance(environment, dict):
        raise SupplyChainError("Environment probe did not return an object")
    return environment


def _resolve_environment(environment):
    return dict(environment) if environment is not None else probe_environment()


def _requested_categories(categories) -> list[str]:
    if categories is None:
        return []
    if isinstance(categories, str):
        return parse_categories(categories)
    return [str(category) for category in categories]


def _sanitize_url(url) -> str:
    """Strip userinfo and query/fragment so credentials never reach output."""
    if not isinstance(url, str):
        return ""
    url = url.strip()
    if not url:
        return ""
    if "://" not in url:
        # scp-style (git@host:path) or a plain path: drop query/fragment only.
        for separator in ("?", "#"):
            url = url.split(separator, 1)[0]
        return url
    try:
        parts = urlsplit(url)
        host = parts.hostname or ""
        port = parts.port
    except ValueError:
        return ""
    if ":" in host:  # IPv6 literal — needs brackets to stay a valid URL
        host = f"[{host}]"
    netloc = f"{host}:{port}" if host and port is not None else host
    return urlunsplit((parts.scheme, netloc, parts.path, "", ""))


def _digest_note(algo: str) -> str:
    if algo in SUPPORTED_DIGEST_ALGORITHMS:
        return f"invalid-digest-{algo}"
    return f"unsupported-digest-{algo}"


def _dedupe(items):
    seen = set()
    result = []
    for item in items:
        if item not in seen:
            seen.add(item)
            result.append(item)
    return result


def _classify_digest(algorithm, digest):
    """Return ``(algo, digest, usable)`` for one recorded digest."""
    algo = str(algorithm).strip().lower() if algorithm is not None else "unknown"
    if not algo:
        algo = "unknown"
    value = digest.strip() if isinstance(digest, str) else ""
    hex_ok = bool(_HEX_RE.fullmatch(value)) if value else False
    usable = hex_ok and len(value) == _DIGEST_LENGTHS.get(algo)
    return algo, value, usable


def usable_digests(hashes) -> dict[str, list[str]]:
    """Filter artifact or package hashes to complete, supported hex digests."""
    result: dict[str, list[str]] = {}
    for algorithm, values in (hashes or {}).items():
        for item in values if isinstance(values, list) else [values]:
            algo, value, usable = _classify_digest(algorithm, item)
            if usable:
                result.setdefault(algo, []).append(value.lower())
    return result


def _entry_digests(pairs):
    """Fold (algorithm, digest) pairs into ``{algo: [digests]}`` plus notes."""
    digests: dict[str, list[str]] = {}
    notes: list[str] = []
    for algorithm, digest in pairs:
        algo, value, usable = _classify_digest(algorithm, digest)
        if value:
            digest_list = digests.setdefault(algo, [])
            if value not in digest_list:
                digest_list.append(value)
        if not usable:
            note = _digest_note(algo)
            if note not in notes:
                notes.append(note)
    return digests, notes


def _is_editable(package):
    if not isinstance(package, dict):
        return False
    directory = package.get("directory")
    return (
        bool(isinstance(directory, dict) and directory.get("editable") is True)
        or bool(package.get("editable"))
        or is_editable_vcs_package(package)
    )


def _version_key(version):
    try:
        return (0, Version(version))
    except Exception:
        return (1, str(version))


def _marker_status(marker, marker_env):
    """True/False when evaluable, None when the marker cannot be evaluated."""
    if not isinstance(marker, str) or not marker.strip():
        return True
    try:
        return bool(Marker(marker).evaluate(environment=marker_env, context="lock_file"))
    except _MARKER_FAILURES:
        return None


def _marker_group_names(marker):
    if not isinstance(marker, str) or not marker.strip():
        return set()
    from pipenv.patched.pip._vendor.packaging.markers import Value, Variable

    def names(nodes):
        found = set()
        for node in nodes:
            if isinstance(node, list):
                found.update(names(node))
            elif isinstance(node, tuple) and any(
                isinstance(term, Variable) and term.value == "dependency_groups"
                for term in node
            ):
                found.update(
                    str(term.value).lower() for term in node if isinstance(term, Value)
                )
        return found

    try:
        parsed = Marker(marker)
    except _MARKER_FAILURES:
        return set()
    return names(parsed._markers)


def _known_groups(pylock):
    groups = {str(group).lower() for group in pylock.dependency_groups}
    groups |= {str(group).lower() for group in pylock.default_groups}
    for package in pylock.packages:
        if isinstance(package, dict):
            groups.update(_marker_group_names(package.get("marker")))
    return groups


def _resolve_groups(pylock, categories):
    """Return (selected, sorted selected, sorted skipped) for a pylock."""
    requested = _requested_categories(categories)
    all_groups = _known_groups(pylock)
    if not requested:
        return set(all_groups), sorted(all_groups), []
    selected: set = set()
    for category in requested:
        groups = pylock.groups_for_categories([category])
        if not groups and category != "default":
            raise SupplyChainError(
                f"Select at least one lock category: no groups match {category!r}"
            )
        selected |= {str(group).lower() for group in groups}
    return selected, sorted(selected), sorted(all_groups - selected)


def _marker_environment(environment, extras, groups):
    env = dict(environment) if environment else {}
    env["extras"] = frozenset(extras or ())
    env["dependency_groups"] = frozenset(groups)
    return env


def _check_specifier(spec, version, what):
    try:
        parsed = SpecifierSet(spec)
        ok = parsed.contains(version, prereleases=True)
    except InvalidSpecifier:
        raise SupplyChainError(f"Invalid requires-python in {what}: {spec!r}") from None
    if not ok:
        raise SupplyChainError(
            f"Python {version} does not satisfy the requires-python {spec!r} of {what}"
        )


def _manual_environment_check(pylock, environment, selected):
    """Requires-python checks used when a marker cannot be evaluated.

    Mirrors the checks in ``PylockFile.check_environment`` that do not depend
    on marker evaluation.  Marker-dependent selection is handled by the
    selection pass, which flags affected entries as unverifiable.
    """
    target = {**default_environment(), **(environment or {})}
    python_version = target.get("python_full_version")

    spec = pylock.requires_python
    if spec is not None:
        if not isinstance(spec, str):
            raise SupplyChainError("requires-python must be a string")
        _check_specifier(spec, python_version, "the lock file")

    environments = pylock.environments
    if environments:
        if not isinstance(environments, list):
            raise SupplyChainError("environments must be an array of strings")
        matched = False
        for index, marker in enumerate(environments):
            if not isinstance(marker, str):
                raise SupplyChainError(f"environments[{index}] must be a string")
            try:
                matched = matched or bool(Marker(marker).evaluate(environment=target))
            except _MARKER_FAILURES:
                raise SupplyChainError(
                    f"Invalid marker in environments: {marker!r}"
                ) from None
        if not matched:
            raise SupplyChainError(
                "The environment does not match any of the lock file's "
                f"environments: {environments}"
            )

    for package in selected:
        spec = package.get("requires-python")
        if not spec:
            continue
        if not isinstance(spec, str):
            raise SupplyChainError(
                f"Package {package.get('name')!r}: requires-python must be a string"
            )
        _check_specifier(spec, python_version, f"package {package.get('name')!r}")


def _load_pylock(path) -> PylockFile:
    try:
        return PylockFile.from_path(path)
    except PylockError as error:
        raise SupplyChainError(str(error)) from error
    except FileNotFoundError as error:
        raise SupplyChainError(str(error)) from error


def _artifact(ref, kind, notes):
    """Build an ArtifactRef; returns None when the record is not a table."""
    if not isinstance(ref, dict):
        notes.append("unparseable-artifact")
        return None
    filename = ref.get("name")
    filename = filename if isinstance(filename, str) and filename else None
    url = ref.get("url")
    path = ref.get("path")
    sanitized = _sanitize_url(url) if isinstance(url, str) and url else None
    if sanitized is None and isinstance(path, str) and path:
        sanitized = path
    if filename is None and sanitized:
        if url:
            filename = unquote(urlsplit(sanitized).path.rsplit("/", 1)[-1]) or None
        else:
            filename = sanitized.replace("\\", "/").rsplit("/", 1)[-1] or None
    hashes: dict[str, str] = {}
    raw_hashes = ref.get("hashes")
    if raw_hashes is not None:
        if isinstance(raw_hashes, dict):
            for algo_raw, digest_raw in raw_hashes.items():
                algo, value, usable = _classify_digest(algo_raw, digest_raw)
                if usable:
                    # Hex digests are case-insensitive (``usable_digests``
                    # already lower-cases them); normalize before comparing
                    # so ``sha256``/``SHA256`` spellings of the same bytes
                    # are not reported as conflicting evidence.
                    value = value.lower()
                if value:
                    existing = hashes.get(algo)
                    if existing is None:
                        hashes[algo] = value
                    elif existing != value:
                        # ``sha256`` and ``SHA256`` are the same algorithm:
                        # a usable digest must not be dropped just because
                        # an unusable spelling of it came first, and two
                        # different usable digests are conflicting evidence.
                        _, _, existing_usable = _classify_digest(algo, existing)
                        if usable and not existing_usable:
                            hashes[algo] = value
                        elif usable and existing_usable:
                            note = _digest_note(algo)
                            if note not in notes:
                                notes.append(note)
                if not usable:
                    note = _digest_note(algo)
                    if note not in notes:
                        notes.append(note)
        else:
            notes.append(_digest_note("unknown"))
    if filename:
        if kind == "wheel":
            from pipenv.utils.wheel_filename import parse_wheel_filename

            parsed = parse_wheel_filename(filename)
        else:
            from pipenv.utils.wheel_filename import parse_sdist_filename

            parsed = parse_sdist_filename(filename)
        if parsed is None and "unparseable-filename" not in notes:
            notes.append("unparseable-filename")
    return ArtifactRef(filename=filename, url=sanitized, hashes=hashes)


def _pylock_entries(pylock, selected, statuses, categories):
    requested = _requested_categories(categories)
    entries: list[InventoryEntry] = []
    for package, status in zip(selected, statuses, strict=True):
        if not isinstance(package, dict):
            raise SupplyChainError(f"Package entry must be a table: {package!r}")
        name = package.get("name")
        if not isinstance(name, str) or not name.strip():
            raise SupplyChainError(f"Package entry is missing a name: {package!r}")
        name = canonicalize_name(name)
        version = package.get("version")
        version = str(version) if version is not None else ""

        notes: list[str] = []
        digest_pairs: list[tuple[str, str]] = []

        vcs = package.get("vcs")
        directory = package.get("directory")
        archive = package.get("archive")

        if vcs is not None:
            source_kind = "vcs"
            vcs_url = vcs.get("url") if isinstance(vcs, dict) else None
            vcs_path = vcs.get("path") if isinstance(vcs, dict) else None
            source_ref = _sanitize_url(vcs_url) if vcs_url else str(vcs_path or "")
            commit = vcs.get("commit-id") if isinstance(vcs, dict) else None
            if not isinstance(commit, str) or not _FULL_HEX_RE.fullmatch(commit.strip()):
                notes.append("mutable-ref")
            if is_editable_vcs_package(package):
                notes.append("editable")
        elif directory is not None:
            editable = (
                bool(directory.get("editable")) if isinstance(directory, dict) else False
            )
            source_kind = "editable" if editable else "path"
            path = directory.get("path") if isinstance(directory, dict) else None
            source_ref = str(path) if path is not None else ""
            if editable:
                notes.append("editable")
            else:
                notes.append("no-digest")
        elif archive is not None:
            archive_url = archive.get("url") if isinstance(archive, dict) else None
            archive_path = archive.get("path") if isinstance(archive, dict) else None
            source_kind = "url" if archive_url else "path"
            source_ref = (
                _sanitize_url(archive_url) if archive_url else str(archive_path or "")
            )
        else:
            source_kind = "index"
            source_ref = _sanitize_url(package.get("index") or "")

        wheels: list[ArtifactRef] = []
        raw_wheels = package.get("wheels")
        artifact_notes: list[str] = []
        if raw_wheels is not None:
            if not isinstance(raw_wheels, list):
                artifact_notes.append("unparseable-artifact")
            else:
                for raw in raw_wheels:
                    wheel = _artifact(raw, "wheel", artifact_notes)
                    if wheel is not None:
                        wheels.append(wheel)
                        if not wheel.hashes:
                            artifact_notes.append("no-digest")
                        for algo, digest in wheel.hashes.items():
                            digest_pairs.append((algo, digest))

        sdist = None
        raw_sdist = package.get("sdist")
        if raw_sdist is not None:
            sdist = _artifact(raw_sdist, "sdist", artifact_notes)
            if sdist is not None:
                if not sdist.hashes:
                    artifact_notes.append("no-digest")
                for algo, digest in sdist.hashes.items():
                    digest_pairs.append((algo, digest))

        if isinstance(archive, dict):
            raw_hashes = archive.get("hashes")
            if isinstance(raw_hashes, dict) and raw_hashes:
                digest_pairs.extend((str(k), str(v)) for k, v in raw_hashes.items())
            elif not raw_hashes:
                artifact_notes.append("no-digest")
            else:
                artifact_notes.append(_digest_note("unknown"))

        tool = package.get("tool")
        pipenv_tool = tool.get("pipenv") if isinstance(tool, dict) else None
        recorded = pipenv_tool.get("hashes") if isinstance(pipenv_tool, dict) else None
        if isinstance(recorded, list):
            for raw in recorded:
                if isinstance(raw, str):
                    algo, sep, digest = raw.partition(":")
                    digest_pairs.append(
                        (algo if sep else "unknown", digest if sep else raw)
                    )

        digests, digest_notes = _entry_digests(digest_pairs)
        notes.extend(digest_notes)
        for note in artifact_notes:
            if note not in notes:
                notes.append(note)

        if source_kind not in ("vcs",) and not digests and "no-digest" not in notes:
            notes.append("no-digest")
        if status is None and "marker-unevaluatable" not in notes:
            notes.append("marker-unevaluatable")

        markers = package.get("marker")
        markers = markers if isinstance(markers, str) and markers else None

        entries.append(
            InventoryEntry(
                name=name,
                version=version,
                source_kind=source_kind,
                source_ref=source_ref,
                hashes=digests,
                wheels=wheels,
                sdist=sdist,
                markers=markers,
                categories=list(requested),
                unverifiable=_dedupe(notes),
            )
        )
    return entries


def _sort_entries(entries):
    entries.sort(key=lambda entry: (entry.name, _version_key(entry.version)))
    return entries


# ---------------------------------------------------------------------------
# pylock.toml selection
# ---------------------------------------------------------------------------


def _select_pylock(pylock, environment, categories, extras, skip_editable):
    extras_set = frozenset(extras) if extras else frozenset()
    groups, selected_groups, skipped_groups = _resolve_groups(pylock, categories)

    packages = [p for p in pylock.packages if isinstance(p, dict)]
    marker_env = _marker_environment(environment, extras_set, groups)
    statuses = [_marker_status(package.get("marker"), marker_env) for package in packages]

    has_unevaluatable = any(status is None for status in statuses)

    environ_error = None
    try:
        pylock.check_environment(
            extras=extras_set or None,
            dependency_groups=groups,
            environment=environment,
        )
    except _MARKER_FAILURES:
        environ_error = "unevaluatable"
    except PylockError as error:
        raise SupplyChainError(str(error)) from error

    if has_unevaluatable:
        # Markers that cannot be evaluated are included and flagged; the
        # interpreter cannot prove they do not apply to this environment.
        selected = [p for p, s in zip(packages, statuses, strict=True) if s is not False]
    else:
        selected = list(
            pylock.get_packages_for_environment(
                extras=extras_set or None,
                dependency_groups=groups,
                environment=environment,
            )
        )

    # Marker evaluation may fail inside check_environment even though our own
    # scan survived it only when a *different* marker was fine; when it did
    # fail, fall back to marker-independent checks.
    if environ_error is not None:
        _manual_environment_check(pylock, environment, selected)

    counts: dict[str, int] = {}
    for package in selected:
        name = package.get("name")
        if isinstance(name, str):
            # ``foo_bar`` and ``foo-bar`` are the same project; counting
            # only the lower-cased spelling would let both through.
            canonical = canonicalize_name(name)
            counts[canonical] = counts.get(canonical, 0) + 1
    for name, count in counts.items():
        if count > 1:
            raise SupplyChainError(
                f"Package {name!r} has multiple entries that match the selected "
                "groups and environment; they must narrow down to a single entry"
            )

    if skip_editable:
        # Editable entries are dropped before unverifiable accounting.
        selected = [p for p in selected if not _is_editable(p)]

    statuses_by_id = {id(p): s for p, s in zip(packages, statuses, strict=True)}
    entry_statuses = [statuses_by_id[id(p)] for p in selected]

    entries = _pylock_entries(pylock, selected, entry_statuses, categories)
    _sort_entries(entries)
    return entries, selected_groups, skipped_groups


# ---------------------------------------------------------------------------
# Pipfile.lock selection (shared with audit --locked)
# ---------------------------------------------------------------------------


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
    ordered = list(dict.fromkeys(selected or available))
    for key in ordered:
        if key not in available or not isinstance(lock[key], dict):
            raise ValueError(f"Unknown or invalid lock category: {key}")
        yield key, lock[key]


def _merged_pipfile_pins(
    lock,
    categories,
    environment,
    skip_editable,
    require_hashes,
    strict_versions=True,
    *,
    extra_sections=None,
):
    """Merge matching pins across sections, preserving inventory source identity.

    Hash validation and version equality rules are identical to the
    historical audit selection so behavior is preserved byte-for-byte.
    With ``strict_versions=False`` (inventory path) entries without an
    exact ``==`` pin are kept instead of rejected.
    """
    sections = list(_sections(lock, categories))
    if extra_sections:
        sections.extend(extra_sections.items())
    pins = {}
    for section_name, section in sections:
        for name, entry in section.items():
            if isinstance(entry, str):
                entry = {"version": "==" + entry.removeprefix("==")}
            if not isinstance(entry, dict):
                raise ValueError(f"Invalid locked entry for {name}: expected an object.")
            if skip_editable and entry.get("editable"):
                continue
            marker_status = True
            for key in ("markers", "os_markers"):
                marker = entry.get(key)
                if not marker:
                    continue
                try:
                    if not Marker(marker).evaluate(environment):
                        marker_status = False
                        break
                except _MARKER_FAILURES:
                    marker_status = None
            if marker_status is False:
                continue
            version = entry.get("version", "")
            if (
                not isinstance(version, str)
                or not version.startswith("==")
                or "*" in version
            ):
                if strict_versions:
                    raise ValueError(
                        f"Cannot audit {name} without an exact locked version. "
                        "Select other categories or audit the installed environment."
                    )
                pin = None
                version_str = version if isinstance(version, str) else ""
            else:
                version_str = version[2:]
                pin = Version(version_str)
            normalized = canonicalize_name(name, validate=True)
            key = normalized
            if not strict_versions:
                # Audit historically merges by name. Inventory must keep distinct
                # sources, revisions, versions and marker conditions separate.
                identity = {k: v for k, v in entry.items() if k != "hashes"}
                key = (normalized, json.dumps(identity, sort_keys=True))
            existing = pins.get(key)
            if existing is not None and pin is not None:
                if existing["version"] is not None and existing["version"] != pin:
                    message = (
                        f"Conflicting locked versions of {name}. "
                        "Audit each category separately with --categories."
                    )
                    if extra_sections:
                        message += " That option leaves out extras."
                    raise ValueError(message)
            merged = pins.setdefault(
                key,
                {
                    "version": pin,
                    "version_str": version_str,
                    "hashes": set(),
                    "sections": [],
                    "name": normalized,
                    "raw": entry,
                    "marker_unevaluatable": False,
                },
            )
            if merged["version"] is None and pin is not None:
                merged["version"] = pin
                merged["version_str"] = version_str
            if section_name not in merged["sections"]:
                merged["sections"].append(section_name)
            if marker_status is None:
                merged["marker_unevaluatable"] = True
            values = entry.get("hashes", [])
            if not isinstance(values, list) or any(
                not isinstance(value, str) or not _PIPFILE_HASH_RE.fullmatch(value)
                for value in values
            ):
                raise ValueError(f"Invalid locked hashes for {name}.")
            if require_hashes and not values:
                raise ValueError(f"Missing locked hashes for {name}.")
            merged["hashes"].update(values)
    return pins


def requirement_lines(
    lock,
    categories,
    environment,
    skip_editable,
    require_hashes,
    no_deps=False,
    *,
    extra_sections=None,
):
    """The audit requirement lines plus the hashed flag."""
    include_hashes = require_hashes or not no_deps
    pins = _merged_pipfile_pins(
        lock,
        categories,
        environment,
        skip_editable,
        require_hashes,
        extra_sections=extra_sections,
    )
    hashed = include_hashes and all(pin["hashes"] for pin in pins.values())
    if include_hashes and not hashed and any(pin["hashes"] for pin in pins.values()):
        err.print("Some pins have no hashes. Auditing exact versions only.")
    lines = []
    for name, pin in pins.items():
        entry = {"version": f"=={pin['version']}"}
        if hashed:
            entry["hashes"] = sorted(pin["hashes"])
        lines.append(requirement_from_lockfile(name, entry))
    return lines, hashed


def _parse_pipfile_hashes(raw_hashes):
    pairs = []
    for raw in raw_hashes:
        algo, sep, digest = raw.partition(":")
        if sep:
            pairs.append((algo.strip().lower() or "unknown", digest))
        else:
            pairs.append(("unknown", raw))
    return _entry_digests(pairs)


def _pipfile_source(lock, raw):
    for vcs in VCS_LIST:
        if raw.get(vcs):
            return "vcs", _sanitize_url(str(raw[vcs]))
    path = raw.get("path") or raw.get("file")
    if path:
        if isinstance(path, str) and "://" in path:
            return "url", _sanitize_url(path)
        return ("editable" if raw.get("editable") else "path"), str(path)
    if raw.get("editable"):
        return "editable", ""
    meta = lock.get("_meta")
    meta = meta if isinstance(meta, dict) else {}
    sources = meta.get("sources")
    sources = sources if isinstance(sources, list) else []
    index_name = raw.get("index")
    if index_name:
        for source in sources:
            if isinstance(source, dict) and source.get("name") == index_name:
                return "index", _sanitize_url(source.get("url") or "")
        return "index", _sanitize_url(str(index_name))
    if sources and isinstance(sources[0], dict):
        return "index", _sanitize_url(sources[0].get("url") or "")
    return "index", ""


def _vcs_ref_ok(ref) -> bool:
    return bool(isinstance(ref, str) and _FULL_HEX_RE.fullmatch(ref.strip()))


def _pipfile_inventory(lock, pins, categories_requested, environment):
    entries = []
    for pin in pins.values():
        name = pin["name"]
        raw = pin["raw"]
        notes: list[str] = []

        source_kind, source_ref = _pipfile_source(lock, raw)

        if raw.get("editable"):
            notes.append("editable")
        if source_kind == "vcs":
            ref = raw.get("ref")
            if not _vcs_ref_ok(ref):
                notes.append("mutable-ref")

        digests, hash_notes = _parse_pipfile_hashes(sorted(pin["hashes"]))
        notes.extend(hash_notes)
        if not pin["hashes"] and source_kind != "vcs" and "no-digest" not in notes:
            notes.append("no-digest")
        if pin["marker_unevaluatable"]:
            notes.append("marker-unevaluatable")

        markers = raw.get("markers") or raw.get("os_markers")
        markers = markers if isinstance(markers, str) and markers else None

        entries.append(
            InventoryEntry(
                name=name,
                version=(
                    str(pin["version"])
                    if pin["version"] is not None
                    else pin["version_str"]
                ),
                source_kind=source_kind,
                source_ref=source_ref,
                hashes=digests,
                wheels=[],
                sdist=None,
                markers=markers,
                categories=list(pin["sections"]),
                unverifiable=_dedupe(notes),
            )
        )
    _sort_entries(entries)
    return entries


def _pipfile_lock_inventory(
    lock, categories, environment, skip_editable, require_hashes=False
):
    pins = _merged_pipfile_pins(
        lock,
        categories,
        environment,
        skip_editable,
        require_hashes,
        strict_versions=False,
    )
    entries = _pipfile_inventory(
        lock, pins, _requested_categories(categories), environment
    )
    available = [key for key in lock if key != "_meta"]
    contributing = list(
        dict.fromkeys(s for pin in pins.values() for s in pin["sections"])
    )
    skipped = sorted(set(available) - set(contributing))
    return (
        entries,
        sorted(contributing),
        skipped,
    )


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def select_from_lockfile(
    lock, categories, environment, skip_editable, require_hashes=False
):
    """Build an :class:`Inventory` from a parsed Pipfile.lock mapping.

    This is the selection logic shared with ``audit --locked``; it raises
    ``ValueError`` for selection failures so existing callers behave the same.
    """
    environment = _resolve_environment(environment)
    entries, selected, skipped = _pipfile_lock_inventory(
        lock, categories, environment, skip_editable, require_hashes
    )
    return Inventory(
        entries=entries,
        target=environment,
        selected_groups=selected,
        skipped_groups=skipped,
    )


def select_inventory(
    lock_path=None,
    project=None,
    categories=None,
    extras=None,
    environment=None,
    skip_editable=False,
):
    """Select the locked dependencies applicable to an environment.

    ``lock_path`` bypasses project discovery entirely and works outside a
    project.  Without it, ``project`` (a pipenv Project) is required and its
    primary lock file is used, or with ``extras`` the pylock if the project
    installs from one.  A ``Pipfile.lock`` has no extras, so asking for them is
    an error, as is requesting an extra not declared in ``pylock.toml``.
    ``environment`` defaults to the running interpreter probed via the
    pep508checker subprocess probe.

    Raises :class:`SupplyChainError` (exit-2 family) on any failure.
    """
    environment = _resolve_environment(environment)

    if lock_path is not None:
        if str(lock_path) == "-":
            raise SupplyChainError("Reading the lock from stdin ('-') is not supported")
        path = Path(lock_path)
        if not path.exists():
            raise SupplyChainError(f"Lock file not found: {path}")
        if path.is_dir():
            raise SupplyChainError(f"Lock path is a directory: {path}")
        if not path.is_file():
            raise SupplyChainError(f"Lock path is not a regular file: {path}")
        fmt = _detect_format(path)
    else:
        if project is None:
            raise SupplyChainError(
                "select_inventory() needs either lock_path or a project"
            )
        path, fmt = _project_lock_path(project, extras)

    if fmt == "pylock":
        return _select_pylock_inventory(
            path, categories, extras, environment, skip_editable
        )
    if extras:
        raise SupplyChainError(
            f"Cannot select extras ({', '.join(extras)}) from {path}: "
            "extras require a pylock.toml."
        )
    lock = _load_pipfile_lock(path)
    try:
        return _select_pipfile_inventory(lock, categories, environment, skip_editable)
    except ValueError as error:
        raise SupplyChainError(str(error)) from error


def _detect_format(path) -> str:
    suffix = path.suffix.lower()
    if suffix == ".toml":
        return "pylock"
    if suffix in (".json", ""):
        return "pipfile"
    try:
        with open(path, "rb") as handle:
            head = handle.read(4096)
    except OSError as error:
        raise SupplyChainError(f"Could not read lock file {path}: {error}") from error
    stripped = head.lstrip()
    return "pipfile" if stripped[:1] == _JSON_OPEN_BRACE else "pylock"


def _project_lock_path(project, extras=None):
    lockfile = getattr(project, "lockfile", None)
    if lockfile is None:
        raise SupplyChainError("The project does not expose a lock file")
    try:
        use_pylock = getattr(lockfile, "pylock_is_primary", False) or (
            bool(extras) and getattr(lockfile, "uses_pylock", False)
        )
        pylock_path = getattr(lockfile, "pylock_location", None) if use_pylock else None
    except Exception as error:
        raise SupplyChainError(
            f"Could not locate the project's lock file: {error}"
        ) from error
    if pylock_path:
        path = Path(pylock_path)
        if not path.is_file():
            raise SupplyChainError(f"Lock file not found: {path}")
        return path, "pylock"
    path = Path(lockfile.location)
    if not path.is_file():
        raise SupplyChainError(f"Lock file not found: {path}")
    return path, _detect_format(path)


def _load_pipfile_lock(path):
    try:
        with open(path, encoding="utf-8-sig") as handle:
            lock = json.load(handle)
    except json.JSONDecodeError as error:
        raise SupplyChainError(f"Invalid Pipfile.lock {path}: {error}") from error
    except OSError as error:
        raise SupplyChainError(f"Could not read lock file {path}: {error}") from error
    if not isinstance(lock, dict):
        raise SupplyChainError(f"Invalid Pipfile.lock {path}: expected an object")
    return lock


def _validate_pylock_extras(pylock, extras, source_name):
    available = pylock.extras
    if not isinstance(available, list) or not all(
        isinstance(extra, str) for extra in available
    ):
        raise SupplyChainError(f"extras in {source_name} must be an array of strings")
    known = {canonicalize_name(extra) for extra in available}
    unknown = _dedupe(extra for extra in extras if canonicalize_name(extra) not in known)
    if not unknown:
        return
    missing = ", ".join(repr(extra) for extra in unknown)
    if available:
        avail = ", ".join(available)
        raise SupplyChainError(
            f"Unknown extra(s): {missing}. Available extras in {source_name}: {avail}."
        )
    raise SupplyChainError(
        f"Unknown extra(s): {missing}. No optional dependencies are defined in "
        f"{source_name}."
    )


def _select_pylock_inventory(path, categories, extras, environment, skip_editable):
    pylock = _load_pylock(path)
    extras = list(extras) if extras else None
    if extras:
        _validate_pylock_extras(pylock, extras, path.name)
    entries, selected_groups, skipped_groups = _select_pylock(
        pylock, environment, categories, extras, skip_editable
    )
    return Inventory(
        entries=entries,
        target=environment,
        selected_groups=selected_groups,
        skipped_groups=skipped_groups,
    )


def _select_pipfile_inventory(lock, categories, environment, skip_editable):
    entries, selected, skipped = _pipfile_lock_inventory(
        lock, categories, environment, skip_editable
    )
    return Inventory(
        entries=entries,
        target=environment,
        selected_groups=selected,
        skipped_groups=skipped,
    )
