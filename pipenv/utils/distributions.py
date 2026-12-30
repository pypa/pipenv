"""Distribution metadata inspection and selection validation.

Shared helpers for ``pipenv build`` and ``pipenv publish``: read metadata
out of built wheels and sdists, cross-check it against the filename, and
validate a user-supplied selection of artifacts before they are uploaded.

Everything here uses the standard library plus the vendored ``packaging``
(:mod:`pipenv.patched.pip._vendor.packaging`). Nothing in this module
imports ``build`` or ``twine``.

Archives are read member-by-member only; we never call ``extractall`` and
never write the archives' contents to disk.
"""

import hashlib
import stat
import tarfile
import unicodedata
import zipfile
import zlib
from collections.abc import Iterable
from dataclasses import dataclass
from email.parser import BytesParser
from email.policy import default as email_policy
from pathlib import Path, PurePosixPath

from pipenv.patched.pip._vendor.packaging.utils import (
    InvalidSdistFilename,
    InvalidWheelFilename,
    canonicalize_name,
    parse_sdist_filename,
    parse_wheel_filename,
)
from pipenv.patched.pip._vendor.packaging.version import InvalidVersion, Version

__all__ = [
    "DistributionError",
    "DistributionInfo",
    "inspect_distribution",
    "validate_selection",
    "sha256_file",
]

_CHUNK_SIZE = 64 * 1024


class DistributionError(Exception):
    """A distribution artifact is missing, corrupt, or inconsistent.

    Raised for every hard failure: missing files, unparseable archives,
    missing or invalid metadata, invalid filenames, and filename/metadata
    mismatches. Callers are expected to render this as a user-facing error,
    never as a traceback.
    """


@dataclass
class DistributionInfo:
    """Inspected metadata for a single distribution artifact."""

    path: Path
    filename: str
    kind: str  # "wheel" | "sdist"
    name: str  # name as it appears in the metadata
    normalized_name: str  # canonicalize_name(name)
    version: str  # normalized via packaging.version.Version
    size: int
    sha256: str


def sha256_file(path) -> str:
    """Return the SHA-256 hex digest of *path*, reading it in chunks."""
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(_CHUNK_SIZE), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _kind_for(filename: str) -> str:
    lowered = filename.lower()
    if lowered.endswith(".tgz"):
        raise DistributionError(
            f"Unsupported distribution format {filename!r}: '.tgz' is not "
            "supported; use '.tar.gz' instead"
        )
    if lowered.endswith(".whl"):
        return "wheel"
    if lowered.endswith((".tar.gz", ".zip")):
        return "sdist"
    raise DistributionError(
        f"Unsupported distribution format {filename!r}: "
        "expected a '.whl', '.tar.gz', or '.zip' file"
    )


def _read_wheel_metadata(path: Path) -> tuple[bytes, str]:
    try:
        with zipfile.ZipFile(path) as archive:
            # ZIP directories can be implicit. Normalize member paths and
            # case-fold the .dist-info suffix so traversal segments
            # (sub/../other.dist-info), case variants (other.DIST-INFO), and
            # slashless directory entries cannot hide a second directory.
            directories = set()
            matches = []
            for info in archive.infolist():
                parts = _normalized_member_parts(info.filename)
                if not parts:
                    continue
                top = parts[0]
                if not _folded_component(top).endswith(".dist-info"):
                    continue
                if len(parts) == 1 and not _zip_is_dir(info):
                    continue
                directories.add(top)
                if (
                    len(parts) == 2
                    and top.endswith(".dist-info")
                    and parts[1] == "METADATA"
                ):
                    matches.append((top, info.filename))
            if not matches:
                raise DistributionError(
                    f"{path.name}: no '<dist-info>/METADATA' entry found in wheel"
                )
            if len(directories) > 1:
                raise DistributionError(
                    f"{path.name}: multiple .dist-info directories found: "
                    + ", ".join(sorted(directories))
                )
            if len(matches) > 1:
                raise DistributionError(
                    f"{path.name}: multiple dist-info METADATA entries found: "
                    + ", ".join(sorted(name for _, name in matches))
                )
            match_dir, match_name = matches[0]
            canonical_name = f"{match_dir}/METADATA"
            if match_name != canonical_name:
                raise DistributionError(
                    f"{path.name}: no literal '{canonical_name}' entry found in wheel"
                    f" (found {match_name!r})"
                )
            _check_wheel_members(path, archive)
            return archive.read(canonical_name), match_dir
    except (
        zipfile.BadZipFile,
        RuntimeError,  # encrypted members
        NotImplementedError,  # unsupported compression methods
        EOFError,
        OSError,
        zlib.error,
    ) as exc:
        raise DistributionError(
            f"{path.name}: not a readable wheel (zip) archive: {exc}"
        ) from exc


# Zip stores the unix mode in the high 16 bits of external_attr; the
# file-type portion of that mode identifies what the member is on disk.
_ZIP_UNSET_TYPE = 0  # no unix type recorded (DOS-created archives)
_ZIP_SPECIAL_TYPES = {
    stat.S_IFIFO: "fifo",
    stat.S_IFCHR: "character device",
    stat.S_IFBLK: "block device",
    stat.S_IFSOCK: "socket",
}
_ZIP_ALLOWED_TYPES = {_ZIP_UNSET_TYPE, stat.S_IFDIR, stat.S_IFREG, stat.S_IFLNK}


def _zip_file_type(info: zipfile.ZipInfo) -> int:
    return stat.S_IFMT(info.external_attr >> 16)


def _zip_is_dir(info: zipfile.ZipInfo) -> bool:
    # Metadata discovery keeps the permissive spelling rule: a
    # slash-spelled .dist-info entry counts as a directory there even
    # when its recorded unix type is a regular file, so a second
    # .dist-info cannot hide behind a mismatched type.
    return info.is_dir() or _zip_file_type(info) == stat.S_IFDIR


def _zip_tracked_as_dir(info: zipfile.ZipInfo) -> bool:
    """Stricter directory rule for member conflict tracking only.

    A trailing slash spells a directory only when no unix type is
    recorded (the DOS-created convention). Whether a slash-spelled
    member whose recorded type is a regular file or symlink extracts
    as that file/link or as a directory depends on the extractor
    (zipfile.extractall() treats the slash as a directory; extractors
    honouring the unix type bits create the file/link, leaving a
    child member nowhere to land). Conflict tracking follows the
    recorded type, matching the tar path's rule for slash-spelled
    file members.
    """
    file_type = _zip_file_type(info)
    if file_type == stat.S_IFDIR:
        return True
    return file_type == _ZIP_UNSET_TYPE and info.is_dir()


def _zip_special_member(info: zipfile.ZipInfo) -> str | None:
    """Label a zip member that is not a file, directory, or symlink.

    A distribution artifact has no legitimate fifo, device, or socket
    member; an extractor that honours the unix type bits would create
    one on disk, so inspection must not pass it. Members with no unix
    type recorded (DOS-created archives) are plain files.
    """
    file_type = _zip_file_type(info)
    if file_type in _ZIP_ALLOWED_TYPES:
        return None
    return _ZIP_SPECIAL_TYPES.get(file_type, "special file")


def _tar_special_member(member: tarfile.TarInfo) -> str | None:
    """Label a tar member that is not a file, directory, or link."""
    if member.isreg() or member.isdir() or member.issym() or member.islnk():
        return None
    return {
        tarfile.FIFOTYPE: "fifo",
        tarfile.CHRTYPE: "character device",
        tarfile.BLKTYPE: "block device",
    }.get(member.type, "special file")


def _privileged_mode_label(mode: int) -> str | None:
    """Label setuid/setgid permission bits in a unix mode, if present.

    No distribution member legitimately needs to run with its owner's
    or group's privileges, and an extractor that honours the mode bits
    would create exactly that on disk, so inspection must not pass it.
    """
    labels = []
    if mode & stat.S_ISUID:
        labels.append("setuid")
    if mode & stat.S_ISGID:
        labels.append("setgid")
    return " and ".join(labels) or None


def _zip_privileged_member(info: zipfile.ZipInfo) -> str | None:
    # Symlink permission bits are ignored on disk; everything else with
    # a recorded unix mode is judged by it.
    if _zip_file_type(info) == stat.S_IFLNK:
        return None
    return _privileged_mode_label(info.external_attr >> 16)


def _tar_privileged_member(member: tarfile.TarInfo) -> str | None:
    if not (member.isreg() or member.isdir() or member.islnk()):
        return None
    return _privileged_mode_label(member.mode)


# Windows reserves these device names in every directory, with or
# without an extension (``con.py`` is as uncreatable as ``CON``), and
# Win32 strips trailing dots and spaces from path components, so a
# member spelled either way cannot land on disk as named -- and a
# trailing-dot spelling collides with the stripped name. Win32 also
# forbids ``<>:"|?*`` and control characters in file names outright;
# a colon in a later component additionally spells an alternate data
# stream (``file.txt:stream``) rather than the named file. (The
# separators ``/`` and ``\\`` never reach this check: ``/`` splits
# components and backslash members are rejected during normalization.)
_WINDOWS_RESERVED_NAMES = {
    "con",
    "prn",
    "aux",
    "nul",
    "conin$",
    "conout$",
    *(f"com{digit}" for digit in range(1, 10)),
    *(f"lpt{digit}" for digit in range(1, 10)),
    # Windows also reserves the superscript spellings of COM1-3/LPT1-3
    # (ntpath.isreserved), e.g. COM¹ and LPT².
    *(f"com{superscript}" for superscript in "¹²³"),
    *(f"lpt{superscript}" for superscript in "¹²³"),
}


_WINDOWS_FORBIDDEN_CHARS = frozenset('<>:"|?*')


def _uncreatable_component(part: str) -> str | None:
    """Label a path component no common filesystem can create as spelled.

    Besides the Windows rules above, every common filesystem caps one
    component at 255 bytes (ext4, APFS) or 255 UTF-16 code units
    (NTFS), so a component over 255 UTF-8 bytes cannot land as named
    on the byte-counting filesystems however it is spelled -- a
    200-character name of two-byte characters is already over.
    """
    size = len(part.encode("utf-8", "surrogateescape"))
    if size > 255:
        return f"is {size} bytes, over the 255-byte path component limit"
    for char in part:
        if char in _WINDOWS_FORBIDDEN_CHARS or ord(char) < 32:
            return f"contains {char!r}, which Windows forbids in file names"
    if part != part.rstrip(". "):
        return "ends in a dot or space Windows strips"
    stem = part.split(".", 1)[0].rstrip(". ").casefold()
    if stem in _WINDOWS_RESERVED_NAMES:
        return "is a reserved Windows device name"
    return None


def _display_component(part: str) -> str:
    """Truncate a component for an error message (it may be huge)."""
    return part if len(part) <= 64 else part[:61] + "..."


def _check_link_target_components(
    path: Path, kind: str, name: str, target: str, resolved: tuple[str, ...]
) -> None:
    """Reject a link whose target names an uncreatable component.

    Member names are held to that rule in ``_MemberPathTracker``; a link
    target is not a member name, so without this check a symlink to
    ``CON``, ``file.txt:stream`` (an alternate data stream), or an
    over-255-byte component passes inspection even though the member
    it spells could never land on disk as named.
    Judged on the resolved path, so ``sub/../CON`` is caught too.
    """
    for part in resolved:
        uncreatable = _uncreatable_component(part)
        if uncreatable is not None:
            raise DistributionError(
                f"{path.name}: {kind} link {name!r} points at {target!r}, "
                f"which has a path component {_display_component(part)!r} "
                f"that {uncreatable}"
            )


def _folded_component(part: str) -> str:
    """Key a path component the way common filesystems compare it.

    Case-insensitive filesystems fold case, and normalization-
    insensitive ones (APFS) also equate NFC and NFD spellings of the
    same name, so both spellings land on one path.
    """
    return unicodedata.normalize("NFC", part.casefold())


def _check_link_cycles(
    path: Path,
    kind: str,
    links: list[tuple[str, tuple[str, ...], tuple[str, ...]]],
) -> None:
    """Reject links that resolve in a cycle, including a link to itself.

    Each target is already judged inside the archive root on its own,
    but ``a -> b`` with ``b -> a`` (or ``a -> a``) still passes those
    checks one link at a time. Extracted, the cycle resolves to nothing:
    opening either name fails with ELOOP, and a later member written
    through it cannot land. The cycle can also run through a subpath --
    ``a -> b/c`` with ``b -> a`` expands to ``a/c``, then ``a/c/c`` --
    so resolve each link prefix before continuing with the remaining
    components. Only a link whose target is still being resolved forms
    a cycle. For example, with ``alias -> .``, ``alias/alias/file`` is valid.
    """
    targets = {
        tuple(map(_folded_component, own)): tuple(map(_folded_component, target))
        for _, own, target in links
    }
    resolved: dict[tuple[str, ...], tuple[str, ...]] = {}
    for name, own, _ in links:
        key = tuple(map(_folded_component, own))
        _resolve_link(path, kind, name, key, targets, resolved)


def _resolve_link(
    path: Path,
    kind: str,
    name: str,
    key: tuple[str, ...],
    targets: dict[tuple[str, ...], tuple[str, ...]],
    resolved: dict[tuple[str, ...], tuple[str, ...]],
) -> tuple[str, ...]:
    if key in resolved:
        return resolved[key]
    # Each iterator saves the unconsumed suffix while a link target
    # is resolved from the archive root. Avoid recursion for long chains.
    stack = [(key, iter(targets[key]))]
    active = {key}
    current: tuple[str, ...] = ()
    while stack:
        link, parts = stack[-1]
        part = next(parts, None)
        if part is None:
            resolved[link] = current
            active.remove(link)
            stack.pop()
            continue

        current += (part,)
        if current in active:
            raise DistributionError(
                f"{path.name}: {kind} link {name!r} resolves in a cycle"
            )
        if current in resolved:
            current = resolved[current]
        elif current in targets:
            active.add(current)
            stack.append((current, iter(targets[current])))
            current = ()
    return resolved[key]


def _check_hardlink_targets(
    path: Path,
    members: list[tarfile.TarInfo],
    links: list[tuple[str, tuple[str, ...], tuple[str, ...]]],
) -> None:
    """Resolve hard links using exact names available at extraction time."""
    if not any(member.islnk() for member in members):
        return
    link_targets = {name: target for name, _, target in links}
    targets = {}
    resolved: dict[tuple[str, ...], tuple[str, ...]] = {}
    files = set()
    for member in members:
        own = _normalized_member_parts(member.name) or ()
        if member.isreg():
            files.add(own)
        elif member.issym():
            # A symlink may dangle until a hard link needs to follow it.
            targets[own] = link_targets[member.name]
        elif member.islnk():
            targets[own] = link_targets[member.name]
            target = _resolve_link(path, "sdist", member.name, own, targets, resolved)
            if target not in files:
                raise DistributionError(
                    f"{path.name}: sdist hard link {member.name!r} points at "
                    f"{member.linkname!r}, which is not a regular file member "
                    "available earlier in the archive"
                )


class _MemberPathTracker:
    """Track archive member paths for file/directory conflicts.

    Duplicate detection alone misses members that cannot coexist on
    disk: a file and a directory landing on the same path, a file
    landing where other members already live underneath it, or a
    member landing underneath a file (or link) member. Extractors
    resolve those by write order -- or fail partway -- so the tree
    that installs is not the one inspection read. Explicit directory
    entries may repeat and may name a directory other members already
    imply; everything else must land on a path no member uses as a
    file, a directory, or a parent.
    """

    def __init__(self, path: Path, kind: str) -> None:
        self._archive = path.name
        self._kind = kind
        self._files: dict[tuple[str, ...], str] = {}
        self._dirs: dict[tuple[str, ...], str] = {}

    def register(self, name: str, parts: tuple[str, ...], is_dir: bool) -> None:
        """Compare normalized paths but report both original archive names."""
        if not parts:
            return
        for part in parts:
            uncreatable = _uncreatable_component(part)
            if uncreatable is not None:
                raise DistributionError(
                    f"{self._archive}: {self._kind} member {name!r} "
                    f"has a path component {_display_component(part)!r} "
                    f"that {uncreatable}"
                )
        folded = tuple(_folded_component(part) for part in parts)
        for depth in range(1, len(folded)):
            parent = folded[:depth]
            if parent in self._files:
                raise DistributionError(
                    f"{self._archive}: conflicting {self._kind} member {name!r} "
                    f"lands under file member {self._files[parent]!r}"
                )
            # Remember the first member that implied this directory.
            self._dirs.setdefault(parent, name)

        if not is_dir and folded in self._files:
            raise DistributionError(
                f"{self._archive}: duplicate {self._kind} member {name!r} "
                f"lands on the same path as {self._files[folded]!r}"
            )
        previous = self._files.get(folded) if is_dir else self._dirs.get(folded)
        if previous is not None:
            raise DistributionError(
                f"{self._archive}: conflicting {self._kind} member {name!r} "
                f"has a file/directory conflict with {previous!r}"
            )
        if is_dir:
            self._dirs.setdefault(folded, name)
        else:
            self._files[folded] = name


def _check_wheel_members(path: Path, archive: zipfile.ZipFile) -> None:
    """Reject wheel members landing outside the archive root.

    Wheels have no single top-level directory, so the boundary is the
    archive root itself: a member (or symlink target) that normalizes
    above it -- ``../evil.py``, ``demo/../../evil.py``, an absolute or
    drive-letter path, or a backslash spelling a Windows extractor
    reads as separators -- would be written outside the install root
    by an extractor that does not re-check, so it must not pass
    inspection as the release its METADATA names. Members that stay
    inside after normalization (``demo/sub/../__init__.py``) and
    in-root symlinks are fine.
    """
    tracker = _MemberPathTracker(path, "wheel")
    links = []
    for info in archive.infolist():
        if not info.filename:
            raise DistributionError(f"{path.name}: wheel member has an empty name")
        special = _zip_special_member(info)
        if special is not None:
            raise DistributionError(
                f"{path.name}: wheel member {info.filename!r} is a {special}, "
                "not a regular file"
            )
        privileged = _zip_privileged_member(info)
        if privileged is not None:
            raise DistributionError(
                f"{path.name}: wheel member {info.filename!r} has "
                f"{privileged} permission bits"
            )
        parts = _normalized_member_parts(info.filename)
        if parts is None or (not parts and ".." in PurePosixPath(info.filename).parts):
            raise DistributionError(
                f"{path.name}: wheel member {info.filename!r} is outside the archive root"
            )
        tracker.register(info.filename, parts, _zip_tracked_as_dir(info))
        # Unix symlink members carry the target as content.
        if _zip_file_type(info) == stat.S_IFLNK:
            target = archive.read(info).decode("utf-8", "surrogateescape")
            if not target:
                raise DistributionError(
                    f"{path.name}: wheel link {info.filename!r} has an empty target"
                )
            prefix = parts[:-1] if parts else ()
            joined = "/".join([*prefix, target]) if prefix else target
            resolved = (
                None
                if PurePosixPath(target).is_absolute() or _has_drive_prefix(target)
                else _normalized_member_parts(joined)
            )
            if resolved is None:
                raise DistributionError(
                    f"{path.name}: wheel link {info.filename!r} points "
                    f"outside the archive root: {target!r}"
                )
            _check_link_target_components(path, "wheel", info.filename, target, resolved)
            links.append((info.filename, parts, resolved))
    _check_link_cycles(path, "wheel", links)


def _sdist_member_candidates(names: Iterable[str]):
    for name in names:
        # Normalize away any "./" prefixes produced by some archivers.
        parts = PurePosixPath(name).parts
        parts = tuple(p for p in parts if p not in (".",))
        if not parts or parts[-1] != "PKG-INFO":
            continue
        if len(parts) == 1:
            # PKG-INFO at the archive root (some legacy zip sdists).
            yield name, 1
        elif len(parts) == 2 and parts[0] not in ("", "..", "/"):
            # PKG-INFO inside the single top-level directory.
            yield name, 2


def _has_drive_prefix(name: str) -> bool:
    """True for Windows drive-prefixed paths, absolute or drive-relative.

    ``C:/evil`` and the drive-relative ``C:evil`` / ``C:demo/evil`` all
    start with a component whose second character is a colon; checking
    only an exactly two-character first component misses the latter.
    """
    parts = PurePosixPath(name).parts
    return (
        bool(parts)
        and len(parts[0]) >= 2
        and parts[0][0].isalpha()
        and parts[0][1] == ":"
    )


def _normalized_member_parts(name: str) -> tuple[str, ...] | None:
    """Collapse ``.``/``..`` segments of an archive member name.

    Returns ``None`` when the name is absolute or climbs above the
    archive root, so ``demo-1.0/../other-9.0/x`` is judged by where it
    lands (``other-9.0/x``), not by its first segment. Backslashes are
    rejected outright: ``PurePosixPath`` treats them as ordinary
    characters, but a Windows extractor reads them as separators, so
    ``demo-1.0/..\\other-9.0/x`` would land outside the root while
    looking like a single in-root segment here.
    """
    if "\\" in name:
        return None
    # is_absolute() also covers the exactly double-rooted "//evil"
    # form, whose first part is "//" rather than "/".
    if PurePosixPath(name).is_absolute() or _has_drive_prefix(name):
        return None
    parts: list[str] = []
    for part in PurePosixPath(name).parts:
        if part == ".":
            continue
        if part == "..":
            if not parts:
                return None
            parts.pop()
            continue
        parts.append(part)
    return tuple(parts)


def _check_sdist_members(
    path: Path,
    members: Iterable[tuple[str, bool, str | None, str | None]],
    root: str | None,
) -> None:
    """Reject sdist members outside PKG-INFO's top-level directory.

    The sdist specification requires a single top-level directory for
    ``.tar.gz`` archives, so checking only PKG-INFO's parent is not enough:
    project files under a second root (or under any root when PKG-INFO sits
    at the archive root) must not pass. The directory entry itself and
    leading ``./`` prefixes are allowed. Member names are normalized
    first, so ``root/../other/...`` cannot smuggle a second root past
    the first-segment check.
    """
    tracker = _MemberPathTracker(path, "sdist")
    for name, is_dir, special, privileged in members:
        if not name:
            raise DistributionError(f"{path.name}: sdist member has an empty name")
        if special is not None:
            raise DistributionError(
                f"{path.name}: sdist member {name!r} is a {special}, not a regular file"
            )
        if privileged is not None:
            raise DistributionError(
                f"{path.name}: sdist member {name!r} has {privileged} permission bits"
            )
        parts = _normalized_member_parts(name)
        if parts is not None and not parts and ".." not in PurePosixPath(name).parts:
            continue
        if root is None:
            outside = parts is None or len(parts) > 1
            expected = "the archive root"
        else:
            outside = parts is None or not parts or parts[0] != root
            expected = f"the sdist top-level directory {root!r}"
        if outside:
            raise DistributionError(
                f"{path.name}: sdist member {name!r} is outside {expected}"
            )
        tracker.register(name, parts or (), is_dir)


def _check_sdist_link_target(
    path: Path, name: str, target: str, root: str | None, *, relative_to_member: bool
) -> tuple[str, ...]:
    """Reject a link member whose target lands outside the top-level root.

    A symlink inside the root pointing out of it (plus a later member
    written through the link) escapes the member-name check, so the
    target is normalized the same way: symlink targets resolve against
    the link's directory, hardlink targets against the archive root.
    """
    if not target:
        raise DistributionError(f"{path.name}: sdist link {name!r} has an empty target")
    if PurePosixPath(target).is_absolute() or _has_drive_prefix(target):
        resolved = None
    else:
        base = _normalized_member_parts(name) or ()
        prefix = base[:-1] if relative_to_member else ()
        joined = "/".join([*prefix, target]) if prefix else target
        resolved = _normalized_member_parts(joined)
    if root is None:
        outside = resolved is None or len(resolved) > 1
        expected = "the archive root"
    else:
        outside = resolved is None or not resolved or resolved[0] != root
        expected = f"the sdist top-level directory {root!r}"
    if outside:
        raise DistributionError(
            f"{path.name}: sdist link {name!r} points outside {expected}: {target!r}"
        )
    _check_link_target_components(path, "sdist", name, target, resolved or ())
    return resolved or ()


def _read_sdist_metadata(path: Path) -> tuple[bytes, str | None]:
    lowered = path.name.lower()
    try:
        if lowered.endswith(".tar.gz"):
            with tarfile.open(path, mode="r:gz") as archive:
                members = list(archive)
                tar_candidates = [
                    member
                    for member in members
                    if member.isreg() and list(_sdist_member_candidates([member.name]))
                ]
                if len(tar_candidates) > 1:
                    raise DistributionError(
                        f"{path.name}: multiple PKG-INFO entries found: "
                        + ", ".join(sorted(m.name for m in tar_candidates))
                    )
                for member in tar_candidates:
                    handle = archive.extractfile(member)
                    if handle is None:
                        continue
                    parts = tuple(
                        part for part in PurePosixPath(member.name).parts if part != "."
                    )
                    root = parts[0] if len(parts) == 2 else None
                    # Only a real directory entry counts as a directory:
                    # a file or link member spelled with a trailing slash
                    # (even zero-size) still extracts as that file or
                    # link, so a child member under it cannot land.
                    _check_sdist_members(
                        path,
                        (
                            (
                                m.name,
                                m.isdir(),
                                _tar_special_member(m),
                                _tar_privileged_member(m),
                            )
                            for m in members
                        ),
                        root,
                    )
                    links = []
                    for link in members:
                        if link.issym() or link.islnk():
                            resolved = _check_sdist_link_target(
                                path,
                                link.name,
                                link.linkname,
                                root,
                                relative_to_member=link.issym(),
                            )
                            links.append(
                                (
                                    link.name,
                                    _normalized_member_parts(link.name) or (),
                                    resolved,
                                )
                            )
                    _check_link_cycles(path, "sdist", links)
                    _check_hardlink_targets(path, members, links)
                    return handle.read(), root
                raise DistributionError(
                    f"{path.name}: no 'PKG-INFO' found in a top-level directory of the sdist"
                )
        elif lowered.endswith(".zip"):
            with zipfile.ZipFile(path) as archive:
                zip_candidates = [
                    candidate
                    for candidate, _depth in _sdist_member_candidates(archive.namelist())
                ]
                if len(zip_candidates) > 1:
                    raise DistributionError(
                        f"{path.name}: multiple PKG-INFO entries found: "
                        + ", ".join(sorted(zip_candidates))
                    )
                for candidate in zip_candidates:
                    parts = tuple(
                        part for part in PurePosixPath(candidate).parts if part != "."
                    )
                    root = parts[0] if len(parts) == 2 else None
                    _check_sdist_members(
                        path,
                        (
                            (
                                i.filename,
                                _zip_tracked_as_dir(i),
                                _zip_special_member(i),
                                _zip_privileged_member(i),
                            )
                            for i in archive.infolist()
                        ),
                        root,
                    )
                    links = []
                    for info in archive.infolist():
                        # Unix symlink members carry the target as content.
                        if _zip_file_type(info) == stat.S_IFLNK:
                            target = archive.read(info).decode("utf-8", "surrogateescape")
                            resolved = _check_sdist_link_target(
                                path,
                                info.filename,
                                target,
                                root,
                                relative_to_member=True,
                            )
                            links.append(
                                (
                                    info.filename,
                                    _normalized_member_parts(info.filename) or (),
                                    resolved,
                                )
                            )
                    _check_link_cycles(path, "sdist", links)
                    return archive.read(candidate), root
                raise DistributionError(
                    f"{path.name}: no 'PKG-INFO' found in a top-level directory of the sdist"
                )
        else:
            # Unreachable: kind detection ran first, but stay defensive.
            raise DistributionError(f"{path.name}: unsupported sdist extension")
    except (
        tarfile.TarError,
        zipfile.BadZipFile,
        RuntimeError,  # encrypted members
        NotImplementedError,  # unsupported compression methods
        EOFError,
        OSError,
        zlib.error,
    ) as exc:
        raise DistributionError(
            f"{path.name}: not a readable sdist archive: {exc}"
        ) from exc


def _parse_metadata(path: Path, raw: bytes):
    try:
        message = BytesParser(policy=email_policy).parsebytes(raw)
    except Exception as exc:  # email parser is lenient; guard anyway
        raise DistributionError(f"{path.name}: unparseable metadata: {exc}") from exc
    for field in ("Name", "Version"):
        if len(message.get_all(field, [])) > 1:
            raise DistributionError(
                f"{path.name}: metadata has duplicate {field!r} fields"
            )
    name = (message.get("Name") or "").strip()
    version = (message.get("Version") or "").strip()
    if not name:
        raise DistributionError(f"{path.name}: metadata is missing the 'Name' field")
    if not version:
        raise DistributionError(f"{path.name}: metadata is missing the 'Version' field")
    try:
        normalized_version = str(Version(version))
    except InvalidVersion as exc:
        raise DistributionError(
            f"{path.name}: metadata has an invalid version {version!r}: {exc}"
        ) from exc
    return name, canonicalize_name(name), normalized_version


def _parse_filename(filename: str, kind: str):
    try:
        if kind == "wheel":
            name, version, _build, _tags = parse_wheel_filename(filename)
            return str(name), str(version)
        name, version = parse_sdist_filename(filename)
        return str(name), str(version)
    except (InvalidWheelFilename, InvalidSdistFilename, InvalidVersion) as exc:
        raise DistributionError(f"{filename}: invalid filename: {exc}") from exc


def inspect_distribution(path) -> DistributionInfo:
    """Inspect a wheel or sdist and return its parsed metadata.

    :param path: path to the artifact (``.whl``, ``.tar.gz``, or ``.zip``)
    :raises DistributionError: if the file is missing, unreadable, has
        missing/invalid metadata, or the filename and metadata disagree
    """
    path = Path(path)
    if not path.exists():
        raise DistributionError(f"No such file: {path}")
    if not path.is_file():
        raise DistributionError(f"Not a file: {path}")

    filename = path.name
    kind = _kind_for(filename)

    dist_info = None
    sdist_root = None
    if kind == "wheel":
        raw, dist_info = _read_wheel_metadata(path)
    else:
        raw, sdist_root = _read_sdist_metadata(path)
    name, normalized_name, version = _parse_metadata(path, raw)

    file_name, file_version = _parse_filename(filename, kind)
    if file_name != normalized_name:
        raise DistributionError(
            f"{filename}: filename name {file_name!r} does not match metadata "
            f"name {normalized_name!r}"
        )
    if file_version != version:
        raise DistributionError(
            f"{filename}: filename version {file_version!r} does not match metadata "
            f"version {version!r}"
        )

    if dist_info is not None:
        # PEP 427: the .dist-info directory is "{distribution}-{version}".
        # Installers key the installed distribution off that directory, so a
        # wheel whose directory names a different project or version than
        # its METADATA (and filename) must not pass as the latter.
        stem = dist_info[: -len(".dist-info")]
        dist_name, sep, dist_version = stem.rpartition("-")
        try:
            dist_matches = (
                bool(sep)
                and canonicalize_name(dist_name) == normalized_name
                and Version(dist_version) == Version(version)
            )
        except InvalidVersion:
            dist_matches = False
        if not dist_matches:
            raise DistributionError(
                f"{filename}: dist-info directory {dist_info!r} does not match "
                f"metadata name {normalized_name!r} and version {version!r}"
            )

    if sdist_root is not None:
        # PEP 625: the sdist top-level directory is "{name}-{version}".
        # Build tools unpack into that directory, so an archive whose root
        # names a different project or version than its PKG-INFO (and
        # filename) must not pass as the latter. A root-level PKG-INFO
        # (legacy zip sdists) carries no directory identity to check.
        root_name, sep, root_version = sdist_root.rpartition("-")
        try:
            root_matches = (
                bool(sep)
                and canonicalize_name(root_name) == normalized_name
                and Version(root_version) == Version(version)
            )
        except InvalidVersion:
            root_matches = False
        if not root_matches:
            raise DistributionError(
                f"{filename}: sdist top-level directory {sdist_root!r} does "
                f"not match metadata name {normalized_name!r} and version "
                f"{version!r}"
            )

    return DistributionInfo(
        path=path,
        filename=filename,
        kind=kind,
        name=name,
        normalized_name=normalized_name,
        version=version,
        size=path.stat().st_size,
        sha256=sha256_file(path),
    )


def validate_selection(files: list | None) -> list[DistributionInfo]:
    """Validate a selection of distribution artifacts.

    Enforces:

    * the selection is non-empty;
    * every file exists;
    * no duplicate paths and no duplicate basenames;
    * every artifact is a valid wheel or sdist;
    * all artifacts share one normalized ``(name, version)``.

    Returns the list of :class:`DistributionInfo` in selection order.

    :raises DistributionError: on any violation.
    """
    if not files:
        raise DistributionError("nothing selected: no distribution files were provided")

    paths = [Path(f) for f in files]

    for path in paths:
        if not path.exists():
            raise DistributionError(f"No such file: {path}")
        if not path.is_file():
            raise DistributionError(f"Not a file: {path}")

    seen_paths: dict[Path, Path] = {}
    seen_basenames: dict[str, Path] = {}
    for path in paths:
        resolved = path.resolve()
        if resolved in seen_paths:
            raise DistributionError(
                f"duplicate file selected: {path} (same as {seen_paths[resolved]})"
            )
        seen_paths[resolved] = path
        # Upload targets and case-insensitive filesystems treat
        # case-variant basenames as the same file.
        basename = _folded_component(path.name)
        if basename in seen_basenames:
            raise DistributionError(
                f"duplicate filename selected: {path.name!r} "
                f"({seen_basenames[basename]} and {path})"
            )
        seen_basenames[basename] = path

    infos = [inspect_distribution(path) for path in paths]

    releases = {(info.normalized_name, info.version) for info in infos}
    if len(releases) > 1:
        details = ", ".join(
            f"{info.filename} ({info.normalized_name} {info.version})" for info in infos
        )
        raise DistributionError(
            f"mixed releases selected; all artifacts must belong to one release: {details}"
        )

    return infos
