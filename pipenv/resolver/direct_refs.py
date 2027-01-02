"""Direct reference (VCS / URL / local path) support for the pure-Python
resolver backend (Initiative G Phase 3b, T_S5).

A *direct reference* is a ``Requirement`` whose source is a URL or a
filesystem path instead of an index (PEP 508 ``name @ url``, or the
legacy ``-e <url|path>`` / bare archive lines).  The simple-API indexes the
pure-Python resolver talks to cannot serve them: there is no manifest to
query, so the artefact has to be cloned/downloaded and its metadata built
before the resolver knows which dependencies to pull in.

This module implements the preparation step.  The pure-python backend
calls :func:`prepare_direct_reference` for every direct reference,
then hands the prepared artefact to the provider, which synthesises a
candidate and threads the requirement(s) into resolution.  Locked-file
entries are emitted by the backend from the :class:`PreparedDirectRef`
payload.

Scope and constraints
----==============================
* VCS references are cloned with ``git`` (``hg``/``svn``/``bzr`` are
  recognised by the parser but rejected at prepare time).
* URL downloads reuse the same duck-typed session shape as the wheel
  metadata fetcher (``session.request(...)``); local files and local
  paths are read directly from disk.
* Metadata for source trees is built with the PEP 517 hook driver in
  :mod:`pipenv.resolver.pure_python_sdist`, so ``pyproject.toml`` projects
  and legacy ``setup.py``/``setup.cfg`` projects both work.
* Like the rest of ``pipenv/resolver`` this module must not import
  patched-pip internals.
"""

from __future__ import annotations

import hashlib
import os
import re
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit, urlunsplit

from pipenv.patched.pip._vendor.packaging.markers import InvalidMarker, Marker
from pipenv.patched.pip._vendor.packaging.requirements import (
    InvalidRequirement,
)
from pipenv.patched.pip._vendor.packaging.requirements import (
    Requirement as PackagingRequirement,
)
from pipenv.patched.pip._vendor.packaging.tags import parse_tag
from pipenv.patched.pip._vendor.packaging.utils import canonicalize_name
from pipenv.resolver.auth import extract_url_credentials
from pipenv.resolver.candidate import Candidate, Hash
from pipenv.resolver.pure_python_metadata import CoreMetadata, _parse_metadata_text
from pipenv.resolver.pure_python_sdist import (
    SdistBuildError,
    _extract_sdist,
    _resolve_build_backend,
    _run_prepare_metadata,
)

__all__ = [
    "DirectReference",
    "DirectRefError",
    "PreparedDirectRef",
    "name_mismatch_message",
    "parse_direct_reference",
    "prepare_direct_reference",
]

# The checksums to check in a URL fragment, and the length of their hex digests.
# Not md5 or sha1: pip installs a locked file that matches any of its checksums.
_HASH_LENGTHS = {"sha256": 64, "sha384": 96, "sha512": 128}


class DirectRefError(Exception):
    """A direct reference could not be parsed or prepared."""


def name_mismatch_message(key: str, location: str, name: str | None) -> str:
    """Explain that the Pipfile entry ``key`` names a different package."""
    location, _ = extract_url_credentials(location)
    if name is None:
        return (
            f"The Pipfile entry {key!r} points to {location}, but that package has a "
            f"different name. Rename the entry to match the package."
        )
    return (
        f"The Pipfile entry {key!r} points to {location}, but that package is named "
        f"{name!r}. Rename the entry to {name!r}, or if Pipenv chose the name, run: "
        f'pipenv install "{name} @ file:///absolute/path"'
    )


@dataclass(frozen=True)
class DirectReference:
    """Parsed form of a direct reference.

    ``url`` holds the locator with any ``git+``-style prefix removed and
    without the ``@ref`` tail for VCS URLs (that is what you pass to the
    VCS client).  For local paths it is the path as written.

    ``ref`` is the user-specified VCS ref (``None`` when absent);
    :func:`prepare_direct_reference` falls back to the resolved commit
    for the lockfile when it is missing.
    """

    raw: str
    url: str
    vcs: str | None  # "git" | "hg" | "svn" | "bzr" | None
    ref: str | None
    subdirectory: str | None
    editable: bool
    name: str | None  # canonical name when the spec gave one (PEP 508 / egg)
    extras: tuple[str, ...]
    marker: Marker | None
    is_path: bool  # local filesystem path (not a URL)


@dataclass(frozen=True)
class PreparedDirectRef:
    """A direct reference that has been fetched/built and is ready for
    resolution.  The backend passes these to the provider, and the
    lockfile translator reads the ``lock_*`` fields."""

    candidate: Candidate
    metadata: CoreMetadata
    name: str
    extras: frozenset[str]
    marker: Marker | None
    editable: bool
    vcs: str | None
    url: str | None  # the lock's "git" / "file" value
    path: str | None  # the lock's "path" value (local path deps)
    ref: str | None  # lock's "ref" (user ref, else resolved sha)
    subdirectory: str | None
    hashes: tuple[str, ...]  # "algo:hex" strings; empty for VCS/local paths


# ----------------------------------------------------------------------
# Parsing
# ----------------------------------------------------------------------

_VCS_PREFIXES = {
    "git+": "git",
    "hg+": "hg",
    "svn+": "svn",
    "bzr+": "bzr",
}
_URL_SCHEME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*://")
_EXTRAS_TAIL_RE = re.compile(r"^(?P<loc>.*?)\[(?P<extras>[^\[\]]*)\]\s*$")


def _split_fragment(url: str) -> tuple[str, str]:
    """Split the URL fragment (``#...``) from the locator."""
    if "#" in url:
        base, frag = url.split("#", 1)
        return base, frag
    return url, ""


def _split_path_fragment(path: str) -> tuple[str, str]:
    """Split a fragment such as ``#egg=name`` from a local path.

    Any other ``#`` is a part of the path, as in ``./demo #1/demo.whl``.
    """
    base, _, frag = path.rpartition("#")
    if base and all(re.match(r"\s*[A-Za-z]\w*=", part) for part in frag.split("&")):
        return base, frag
    return path, ""


def _parse_fragment(frag: str) -> tuple[str | None, tuple[str, ...], str | None]:
    """Parse ``egg=name[extras]&subdirectory=dir`` fragments.

    Returns ``(egg_name, extras, subdirectory)`` where ``extras`` is only
    populated from an ``egg`` fragment of the form ``egg=name[a,b]``.
    """
    egg: str | None = None
    extras: tuple[str, ...] = ()
    subdirectory: str | None = None
    if not frag:
        return None, (), None
    for part in frag.split("&"):
        key, sep, value = part.partition("=")
        if not sep:
            continue
        key = key.strip().lower()
        value = value.strip()
        if key == "egg":
            m = re.match(r"^([^\[\]]+)(?:\[([^\[\]]*)\])?$", value)
            if not m:
                raise DirectRefError(f"could not parse egg fragment {value!r}")
            egg = canonicalize_name(m.group(1))
            if m.group(2):
                extras = tuple(
                    sorted(e.strip() for e in m.group(2).split(",") if e.strip())
                )
        elif key == "subdirectory":
            subdirectory = unquote(value)
    return egg, extras, subdirectory


def _normalize_marker_separator(s: str) -> str:
    """Ensure the ``;`` that starts a marker is spaced: ``a;b`` → ``a ; b``.

    pipenv always emits spaced separators, but be forgiving — packaging's
    PEP 508 grammar rejects ``name @ url; marker`` without the spaces.
    Semicolons inside quotes/brackets are left alone.
    """
    depth = 0
    quote = None
    out = []
    for ch in s:
        if quote is not None:
            out.append(ch)
            if ch == quote:
                quote = None
            continue
        if ch in "'\"":
            quote = ch
            out.append(ch)
            continue
        if ch == "[":
            depth += 1
            out.append(ch)
            continue
        if ch == "]":
            depth = max(0, depth - 1)
            out.append(ch)
            continue
        if ch == ";" and depth == 0:
            if out and not out[-1].isspace():
                out.append(" ")
            out.append(";")
            out.append(" ")
            continue
        out.append(ch)
    return "".join(out)


def _split_marker(line: str) -> tuple[str, Marker | None]:
    """Split ``line`` into ``(requirement, marker)`` at the top-level ``;``.

    Used only on the fallback (non-PEP-508) path; the PEP 508 path lets
    ``packaging`` split markers itself.  Semicolons inside quotes or
    brackets do not act as the split point.
    """
    depth = 0
    quote = None
    for i, ch in enumerate(line):
        if quote is not None:
            if ch == quote:
                quote = None
            continue
        if ch in "'\"":
            quote = ch
            continue
        if ch == "[":
            depth += 1
        elif ch == "]":
            depth = max(0, depth - 1)
        elif ch == ";" and depth == 0:
            body = line[:i].rstrip()
            marker_text = line[i + 1 :].strip()
            if not marker_text:
                return body, None
            try:
                return body, Marker(marker_text)
            except InvalidMarker:
                raise DirectRefError(
                    f"could not parse marker {marker_text!r} in direct reference {line!r}"
                ) from None
    return line, None


def _split_vcs_ref(url: str) -> tuple[str, str | None]:
    """Split the ``@ref`` suffix out of the *path* of a VCS URL.

    The netloc (credentials) is left alone — a ``@`` there is userinfo,
    not a revision.  The ref is taken verbatim from after the last
    ``@`` in the path, so refs containing ``/`` (``refs/heads/x``) work.
    """
    try:
        parsed = urlsplit(url)
    except ValueError as exc:
        raise DirectRefError(f"could not parse VCS URL {url!r}: {exc}") from exc
    path = parsed.path
    if "@" not in path:
        return url, None
    head, _, ref = path.rpartition("@")
    ref = unquote(ref)
    if not ref:
        raise DirectRefError(f"empty revision in VCS URL {url!r}")
    return urlunsplit((parsed.scheme, parsed.netloc, head, parsed.query, "")), ref


def _looks_like_path(locator: str) -> bool:
    if locator.startswith(("/", "./", "../", ".", "~")):
        return True
    if os.sep == "\\" and len(locator) > 2 and locator[1] == ":" and locator[0].isalpha():
        return True
    return False


def _vcs_parts(url: str) -> tuple[str, str | None, str | None]:
    """Split fragment then ref from a VCS URL.

    Returns ``(clone_url, ref, subdirectory)`` — the ref is ``None``
    when the URL carries no ``@ref`` and the subdirectory is ``None``
    when no ``subdirectory`` fragment is present.
    """
    url, frag = _split_fragment(url)
    _, _, subdirectory = _parse_fragment(frag)
    url, ref = _split_vcs_ref(url)
    return url, ref, subdirectory


def parse_direct_reference(line: str) -> DirectReference | None:
    """Parse a spec line into a :class:`DirectReference`.

    Returns ``None`` when the line is not a direct reference (a regular
    registry requirement).  Raises :class:`DirectRefError` for malformed
    direct references.
    """
    original = line.strip()
    if not original:
        return None

    # Strip trailing pip options (`` -i <url>``, `` --hash=...``, ...) —
    # the same rule the registry-requirement parser applies — so the
    # marker section is left intact.
    for match in re.finditer(r"""'[^']*'|"[^"]*"|\s+(?:-i\b|--)""", original):
        if match[0][0].isspace():
            original = original[: match.start()]
            break

    # Expand ``${VAR}`` references the same way pip does (uppercase names
    # only, unmatched vars left verbatim) so VCS URLs written in the
    # Pipfile resolve to real hosts.
    original = re.sub(
        r"\$\{([A-Z0-9_]+)\}",
        lambda m: os.environ.get(m.group(1), m.group(0)),
        original,
    )

    s = original
    editable = False
    lowered = s.lower()
    for flag in ("--editable", "-e"):
        if lowered == flag or lowered.startswith(flag + " "):
            editable = True
            s = s[len(flag) :].lstrip()
            break

    s = _normalize_marker_separator(s)

    # ---------------- PEP 508 form: ``name[extras] @ url`` ----------------
    try:
        req = PackagingRequirement(s)
    except InvalidRequirement:
        req = None
    if req is not None:
        if not req.url:
            # An ordinary registry requirement (no ``@ url``).
            return None
        return direct_reference_from_requirement(req, editable=editable)

    # ---------------- Fallback: bare URL / path / editable ----------------
    body, marker = _split_marker(s)
    is_url = _URL_SCHEME_RE.match(body) or body.lower().startswith(tuple(_VCS_PREFIXES))
    base, frag = _split_fragment(body) if is_url else _split_path_fragment(body)
    egg, egg_extras, subdirectory = _parse_fragment(frag)

    # Extras in the classic "loc[extra]" position (e.g. ``./demo[dev]``).
    extras = egg_extras
    m = _EXTRAS_TAIL_RE.match(base.strip())
    if m:
        extras = tuple(
            sorted(e.strip() for e in m.group("extras").split(",") if e.strip())
        )
        base = m.group("loc").strip()
    loc = base.strip()
    if not loc:
        return None

    vcs = None
    lowered = loc.lower()
    for prefix, name_ in _VCS_PREFIXES.items():
        if lowered.startswith(prefix):
            vcs = name_
            url, ref, frag_sub = _vcs_parts(loc[len(prefix) :])
            subdirectory = subdirectory or frag_sub
            return DirectReference(
                raw=original,
                url=url,
                vcs=vcs,
                ref=ref,
                subdirectory=subdirectory,
                editable=editable,
                name=egg,
                extras=extras,
                marker=marker,
                is_path=False,
            )

    if _URL_SCHEME_RE.match(loc):
        # Retain what the lock needs to install the same project, but not the egg name.
        kept = [
            part
            for part in frag.split("&")
            if is_hash_fragment(part) or part.partition("=")[0].lower() == "subdirectory"
        ]
        if kept:
            loc += "#" + "&".join(kept)
        return DirectReference(
            raw=original,
            url=loc,
            vcs=None,
            ref=None,
            subdirectory=subdirectory,
            editable=editable,
            name=egg,
            extras=extras,
            marker=marker,
            is_path=False,
        )

    if _looks_like_path(loc):
        return DirectReference(
            raw=original,
            url=loc,
            vcs=None,
            ref=None,
            subdirectory=subdirectory,
            editable=editable,
            name=egg,
            extras=extras,
            marker=marker,
            is_path=True,
        )

    return None


# ----------------------------------------------------------------------
# Preparation
# ----------------------------------------------------------------------


def _run_git(
    args: list[str], *, cwd: str | None = None, env: dict[str, str] | None = None
) -> str:
    try:
        proc = subprocess.run(
            args,
            cwd=cwd,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError as exc:
        raise DirectRefError(f"could not run {args[0]!r}: {exc}") from exc
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()
        raise DirectRefError(
            f"{args[0]} {' '.join(args[1:])} failed (exit {proc.returncode}): {detail}"
        )
    return proc.stdout


def _vcs_env() -> dict[str, str]:
    env = dict(os.environ)
    # Never block on a credential prompt: CI and test runs have no
    # terminal, and hanging forever is worse than failing loudly.
    env.setdefault("GIT_TERMINAL_PROMPT", "0")
    env["GIT_ASK_YESNO"] = "false"
    return env


def _clone_git(url: str, ref: str | None, dest_parent: Path) -> tuple[Path, str]:
    repo = dest_parent / "repo"
    env = _vcs_env()
    _run_git(["git", "clone", "--quiet", "--", url, str(repo)], env=env)
    if ref is not None:
        _run_git(["git", "-C", str(repo), "checkout", "--quiet", ref], env=env)
    sha = _run_git(["git", "-C", str(repo), "rev-parse", "HEAD"], env=env).strip()
    return repo, sha


def _build_tree_metadata(source_root: Path, *, quiet: bool = False) -> CoreMetadata:
    backend, backend_path = _resolve_build_backend(source_root)
    with tempfile.TemporaryDirectory(prefix="pipenv-direct-meta-") as meta_dir:
        try:
            return _run_prepare_metadata(
                source_root, backend, backend_path, Path(meta_dir), quiet=quiet
            )
        except SdistBuildError:
            raise


def _wheel_metadata(wheel_bytes: bytes) -> CoreMetadata:
    import io
    import zipfile

    try:
        with zipfile.ZipFile(io.BytesIO(wheel_bytes)) as zf:
            for name in zf.namelist():
                if name.endswith((".dist-info/METADATA", ".dist-info/metadata")):
                    return _parse_metadata_text(zf.read(name).decode("utf-8"))
    except (zipfile.BadZipFile, KeyError, UnicodeDecodeError) as exc:
        raise DirectRefError(f"could not read metadata from wheel: {exc}") from exc
    raise DirectRefError("wheel does not contain a .dist-info/METADATA file")


def _archive_metadata(
    path: Path, subdirectory: str | None, *, quiet: bool = False
) -> CoreMetadata:
    with tempfile.TemporaryDirectory(prefix="pipenv-direct-src-") as src_dir:
        source_root = _extract_sdist(path, Path(src_dir))
        if subdirectory:
            archive_root = source_root.resolve()
            source_root = source_root / subdirectory
            if not source_root.resolve().is_relative_to(archive_root):
                raise DirectRefError(
                    f"subdirectory {subdirectory!r} is outside of {path.name!r}"
                )
            if not source_root.is_dir():
                raise DirectRefError(
                    f"subdirectory {subdirectory!r} does not exist in {path.name!r}"
                )
        return _build_tree_metadata(source_root, quiet=quiet)


def build_source_name(source: Path, url: str, subdirectory: str | None) -> str:
    """Get an install target's name from its source tree or a verified archive."""
    if source.is_dir():
        return _build_tree_metadata(source, quiet=True).name
    declared = _declared_hashes(url)
    if declared:
        _check_hashes(source.read_bytes(), declared)
    return _archive_metadata(source, subdirectory, quiet=True).name


def _filename_from_url(url: str) -> str:
    path = urlsplit(url).path
    name = path.rsplit("/", 1)[-1].split("?")[0]
    return name or "archive"


def _file_url_to_path(url: str) -> Path | None:
    """Return the local path for a ``file://`` URL, else ``None``."""
    parts = urlsplit(url)
    if parts.scheme != "file":
        return None
    try:
        path = unquote(parts.path)
    except Exception:
        return None
    # Windows: file:///C:/path → /C:/path — strip the leading slash.
    if len(path) > 2 and path[0] == "/" and path[2] == ":":
        path = path[1:]
    return Path(path)


def prepare_direct_reference(
    ref: DirectReference,
    *,
    session: Any = None,
) -> PreparedDirectRef:
    """Fetch/build the artefact behind ``ref`` and return a ready-to-lock
    :class:`PreparedDirectRef`.

    ``session`` is a duck-typed HTTP session (urllib3-``Retry``-wrapped
    ``PoolManager`` in production; tests pass a mock).  Required only for
    non-``file://`` URLs.  Local paths and VCS clones read directly from
    disk.

    All preparation failures are reported as :class:`DirectRefError`
    with the underlying cause chained, so callers have one exception
    type to handle.
    """
    try:
        if ref.vcs is not None:
            if ref.vcs != "git":
                raise DirectRefError(
                    f"direct reference uses unsupported VCS {ref.vcs!r}; "
                    f"only 'git' is supported"
                )
            return _prepare_vcs(ref)
        if ref.is_path:
            return _prepare_local(ref)
        return _prepare_url(ref, session=session)
    except DirectRefError:
        raise
    except Exception as exc:  # noqa: BLE001 - normalise everything
        raise DirectRefError(
            f"could not prepare direct reference {ref.raw!r}: {exc}"
        ) from exc


def _finalize(
    ref: DirectReference,
    *,
    metadata: CoreMetadata,
    url: str | None,
    path: str | None,
    ref_lock: str | None,
    hashes: tuple[str, ...],
    filename: str,
    is_wheel: bool,
    wheel_tags: frozenset | None,
) -> PreparedDirectRef:
    name = canonicalize_name(metadata.name)
    version = metadata.version
    extras = frozenset(canonicalize_name(e) for e in ref.extras)
    candidate = Candidate(
        name=name,
        version=version,
        url=url or path or "",
        filename=filename,
        hashes=frozenset(
            Hash(algo, value) for algo, value in (h.split(":", 1) for h in hashes)
        ),
        requires_python=metadata.requires_python,
        yanked=False,
        yanked_reason=None,
        upload_time=None,
        is_wheel=is_wheel,
        wheel_tags=wheel_tags,
        extras=extras,
    )
    return PreparedDirectRef(
        candidate=candidate,
        metadata=metadata,
        name=name,
        extras=extras,
        marker=ref.marker,
        editable=ref.editable,
        vcs=ref.vcs,
        url=url,
        path=path,
        ref=ref_lock,
        subdirectory=ref.subdirectory,
        hashes=hashes,
    )


def _prepare_vcs(ref: DirectReference) -> PreparedDirectRef:
    with tempfile.TemporaryDirectory(prefix="pipenv-vcs-") as tmp:
        repo, sha = _clone_git(ref.url, ref.ref, Path(tmp))
        source = repo / ref.subdirectory if ref.subdirectory else repo
        if not source.is_dir():
            raise DirectRefError(
                f"subdirectory {ref.subdirectory!r} does not exist in {ref.url!r}"
            )
        metadata = _build_tree_metadata(source)
    name = canonicalize_name(metadata.name)
    return _finalize(
        ref,
        metadata=metadata,
        url=ref.url,
        path=None,
        ref_lock=sha,
        hashes=(),
        filename=f"{name}-{metadata.version}.tar.gz",
        is_wheel=False,
        wheel_tags=None,
    )


def _prepare_local(ref: DirectReference) -> PreparedDirectRef:
    loc = Path(os.path.expanduser(ref.url)).resolve()
    if not loc.exists():
        raise DirectRefError(f"direct reference path does not exist: {ref.url!r}")
    hashes: tuple[str, ...] = ()
    if loc.is_dir():
        if ref.subdirectory:
            sub = loc / ref.subdirectory
            if not sub.is_dir():
                raise DirectRefError(
                    f"subdirectory {ref.subdirectory!r} does not exist in {ref}"
                )
            source = sub
        else:
            source = loc
        metadata = _build_tree_metadata(source)
        is_wheel = False
        wheel_tags = None
        filename = f"{canonicalize_name(metadata.name)}-{metadata.version}.tar.gz"
    else:
        data = loc.read_bytes()
        hashes = (f"sha256:{hashlib.sha256(data).hexdigest()}",)
        filename = loc.name
        if filename.lower().endswith(".whl"):
            metadata = _wheel_metadata(data)
            is_wheel = True
            wheel_tags = _wheel_tags(filename)
        else:
            metadata = _archive_metadata(loc, ref.subdirectory)
            is_wheel = False
            wheel_tags = None
    return _finalize(
        ref,
        metadata=metadata,
        url=None,
        path=ref.url,
        ref_lock=None,
        hashes=hashes,
        filename=filename,
        is_wheel=is_wheel,
        wheel_tags=wheel_tags,
    )


def is_hash_fragment(part: str) -> bool:
    """Whether a part of a URL fragment declares a checksum, as in ``sha512=...``."""
    return part.partition("=")[0].lower() in _HASH_LENGTHS


def _declared_hashes(url: str) -> dict[str, str]:
    """Return the declared digests, rejecting malformed or ambiguous values."""
    declared: dict[str, str] = {}
    for part in urlsplit(url).fragment.split("&"):
        if not is_hash_fragment(part):
            continue
        name, _, value = part.partition("=")
        name = name.lower()
        if name in declared or not re.fullmatch(
            rf"[0-9a-fA-F]{{{_HASH_LENGTHS[name]}}}", value
        ):
            raise DirectRefError(f"invalid direct reference {name} checksum")
        declared[name] = value.lower()
    return declared


def _check_hashes(data: bytes, declared: dict[str, str]) -> None:
    for name, expected in declared.items():
        if hashlib.new(name, data).hexdigest() != expected:
            raise DirectRefError(f"direct reference {name} checksum mismatch")


def _prepare_url(ref: DirectReference, *, session: Any) -> PreparedDirectRef:
    url = ref.url
    declared = _declared_hashes(url)
    if urlsplit(url).scheme == "file":
        local = _file_url_to_path(url)
        if local is None:
            raise DirectRefError(f"could not parse file URL: {url!r}")
        if declared:
            _check_hashes(local.read_bytes(), declared)
        local_ref = DirectReference(
            raw=ref.raw,
            url=str(local),
            vcs=None,
            ref=None,
            subdirectory=ref.subdirectory,
            editable=ref.editable,
            name=ref.name,
            extras=ref.extras,
            marker=ref.marker,
            is_path=True,
        )
        prepared = _prepare_local(local_ref)
        # Keep the original file:// URL in the lock entry rather than the
        # resolved local path — pip locks what the user asked for.
        wheel = filename_from_url(url)
        return _finalize(
            ref,
            metadata=prepared.metadata,
            url=url,
            path=None,
            ref_lock=None,
            hashes=prepared.hashes,
            filename=wheel,
            is_wheel=wheel.lower().endswith(".whl"),
            wheel_tags=_wheel_tags(wheel) if wheel.lower().endswith(".whl") else None,
        )

    if session is None:
        raise DirectRefError(f"cannot download {url!r}: no HTTP session available")
    response = session.request("GET", url)
    status = getattr(response, "status", None)
    if status is None:
        status = getattr(response, "status_code", None)
    try:
        ok = status is not None and int(status) < 400
    except (TypeError, ValueError):
        ok = False
    if not ok:
        raise DirectRefError(f"could not download {url} (HTTP {status})")
    body = getattr(response, "data", None)
    if body is None:
        body = getattr(response, "content", None)
    if body is None:
        raise DirectRefError(f"empty response downloading {url}")
    if isinstance(body, str):
        body = body.encode("utf-8")
    _check_hashes(body, declared)
    digest = hashlib.sha256(body).hexdigest()
    filename = _filename_from_url(url)
    if filename.lower().endswith(".whl"):
        metadata = _wheel_metadata(body)
        return _finalize(
            ref,
            metadata=metadata,
            url=url,
            path=None,
            ref_lock=None,
            hashes=(f"sha256:{digest}",),
            filename=filename,
            is_wheel=True,
            wheel_tags=_wheel_tags(filename),
        )
    with tempfile.TemporaryDirectory(prefix="pipenv-direct-dl-") as dl_dir:
        archive_path = Path(dl_dir) / filename
        archive_path.write_bytes(body)
        metadata = _archive_metadata(archive_path, ref.subdirectory)
    return _finalize(
        ref,
        metadata=metadata,
        url=url,
        path=None,
        ref_lock=None,
        hashes=(f"sha256:{digest}",),
        filename=filename,
        is_wheel=False,
        wheel_tags=None,
    )


def filename_from_url(url: str) -> str:
    return _filename_from_url(url)


def _wheel_tags(filename: str):
    try:
        parts = filename[:-4].rsplit("-", 3)
        return parse_tag("-".join(parts[-3:])) if len(parts) >= 4 else None
    except Exception:
        return None


def direct_reference_from_requirement(
    req: PackagingRequirement, *, editable: bool = False
) -> DirectReference | None:
    """Build a :class:`DirectReference` from a parsed Requirement that is
    known to carry a ``url`` (e.g. a transitive ``Requires-Dist: x @ git+…``).
    """
    if req.url is None:
        return None
    url = req.url
    vcs = None
    ref = None
    subdirectory = None
    for prefix, name_ in _VCS_PREFIXES.items():
        if url.lower().startswith(prefix):
            vcs = name_
            url = url[len(prefix) :]
            url, ref, subdirectory = _vcs_parts(url)
            break
    else:
        if "#" in url:
            _, frag = _split_fragment(url)
            _, _, subdirectory = _parse_fragment(frag)
    return DirectReference(
        raw=str(req),
        url=url,
        vcs=vcs,
        ref=ref,
        subdirectory=subdirectory,
        editable=editable,
        name=canonicalize_name(req.name),
        extras=tuple(sorted(req.extras)),
        marker=req.marker,
        is_path=False,
    )
