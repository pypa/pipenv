"""Supply-chain policy engine (T7).

Policy decisions for locked dependencies, applied to a selected
:class:`~pipenv.utils.supply_chain.InventoryEntry` list by the inventory
consumers (``sbom``, ``verify --artifacts``, ``audit --locked``).

Configuration lives in the existing config files — there is no separate
loader:

* ``[tool.pipenv.supply-chain]`` in ``pyproject.toml`` (TOML, read
  alongside the project), and
* ``[pipenv.supply-chain]`` in the ``Pipfile`` (read through the same
  ``project.pipfile.parsed`` table used by the ``Settings`` subsystem).

When both are present, the Pipfile wins (pipenv's own config file takes
precedence over ``pyproject.toml``). CLI flags passed to
:func:`load_policy` beat both. Anything set on the command line with
``None`` means "not given" and falls back to the config file.

Keys (validated; unknown keys are an error listing the valid keys):

``allow-source``
    Array of allowlist entries of the form ``scheme://host[/path-prefix]``.
    Matching is case-insensitive for scheme and host. Host matching is an
    exact match or a dot-boundary subdomain match (``pypi.org`` matches
    ``files.pypi.org`` but not ``notpypi.org``). The path is matched as a
    segment-boundary prefix, so ``https://pypi.org/simple`` matches
    ``https://pypi.org/simple`` and ``https://pypi.org/simple/six`` but not
    ``https://pypi.org/simplex``. A ``git+`` prefix (``git+https://...``)
    is treated as the underlying scheme and scp-style refs
    (``git@host:path``) as ``ssh://host/path``. An explicit port in the
    allowlist entry must match the source port; otherwise any port is
    accepted. An empty list (the default) allows all sources.

``require-immutable-refs``
    Boolean. VCS entries whose ref is not a full 40- or 64-hex commit id
    are violations (``mutable-ref``). Does not apply to non-VCS entries.

``require-hashes``
    Boolean. Every entry must have at least one *usable* recorded digest
    (sha256/sha384/sha512, hex-encoded) on every wheel/sdist it records;
    for entries that record no artifacts (e.g. Pipfile.lock packages) the
    entry-level digest set must contain at least one usable digest.

CLI flags are wired up by the CLI layer (T4); this module only exposes the
``load_policy``/``check_policy`` API.

Errors raised while loading configuration (unknown keys, wrong types,
unparseable files) are raised as :class:`~pipenv.utils.supply_chain.SupplyChainError`
with a human-readable ``reason``; callers map that to exit code 2 (usage /
configuration error). ``PolicyError`` does not exist as a separate class —
``SupplyChainError`` is reused deliberately so the CLI has a single
error family to catch.
"""

from __future__ import annotations

import re
import tomllib
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import unquote, urlsplit

from pipenv.utils.supply_chain import (
    InventoryEntry,
    SupplyChainError,
    usable_digests,
)
from pipenv.utils.toml import tomlkit_value_to_python

__all__ = [
    "Policy",
    "PolicyViolation",
    "load_policy",
    "check_policy",
    "VALID_POLICY_KEYS",
]

VALID_POLICY_KEYS = ("allow-source", "require-immutable-refs", "require-hashes")

# scp-like git refs, e.g. git@github.com:owner/repo.git (no scheme).
_SCP_STYLE_RE = re.compile(r"^(?P<user>[^@/\s]+)@(?P<host>[^:/\s]+):(?P<path>\S.*)$")


@dataclass(frozen=True)
class Policy:
    """Resolved supply-chain policy. All checks default to off."""

    allow_sources: list[str] = field(default_factory=list)
    require_immutable_refs: bool = False
    require_hashes: bool = False


@dataclass(frozen=True)
class PolicyViolation:
    """One policy violation tied to an entry.

    ``kind`` is one of ``source-not-allowed``, ``mutable-ref`` or
    ``missing-digest``.
    """

    name: str
    kind: str
    detail: str

    def __str__(self) -> str:
        return f"{self.name}: {self.kind}: {self.detail}"


# ---------------------------------------------------------------------------
# allowlist matching
# ---------------------------------------------------------------------------


def _normalize_source(ref: str):
    """Normalize a source reference to urlsplit output, or None.

    Handles ``git+<url>`` prefixes and scp-style ``git@host:path`` refs.
    Returns a tuple of ``(scheme, host, port, path_segments)`` or ``None``
    when the reference does not look like a network source.
    """
    ref = (ref or "").strip()
    if not ref:
        return None
    if ref.lower().startswith("git+"):
        ref = ref[len("git+") :]
    scp = _SCP_STYLE_RE.match(ref)
    if scp is not None:
        ref = f"ssh://{scp.group('host')}/{scp.group('path')}"
    try:
        parts = urlsplit(ref)
        scheme = parts.scheme.lower()
        host = (parts.hostname or "").lower().rstrip(".")
        port = parts.port
    except ValueError:
        return None
    if not scheme or not host:
        return None
    if ":" not in host:
        try:
            host = host.encode("idna").decode("ascii")
        except UnicodeError:
            return None
    # Resolve dot segments after percent-decoding so that a source such
    # as ``/simple/%2e%2e/evil`` cannot satisfy a ``/simple`` prefix while
    # naming ``/evil``.  Encoded separators are decoded for the same
    # reason; both sides of the comparison go through this normalization.
    segments: list[str] = []
    for raw_segment in parts.path.split("/"):
        decoded = unquote(raw_segment).replace("\\", "/")
        for segment in decoded.split("/"):
            if segment in ("", "."):
                continue
            if segment == "..":
                if segments:
                    segments.pop()
            else:
                segments.append(segment)
    return scheme, host, port, tuple(segments)


def _parse_allow_entry(value: str):
    parsed = _normalize_source(value)
    if parsed is None:
        return None
    scheme, host, port, segments = parsed
    return (scheme, host, port, segments)


def _source_matches(allowed, source) -> bool:
    a_scheme, a_host, a_port, a_segments = allowed
    s_scheme, s_host, s_port, s_segments = source
    if a_scheme != s_scheme:
        return False
    if s_host != a_host and not s_host.endswith("." + a_host):
        return False
    if a_port is not None and s_port != a_port:
        return False
    if len(s_segments) < len(a_segments):
        return False
    return all(
        s_seg == a_seg for s_seg, a_seg in zip(s_segments, a_segments, strict=False)
    )


def _validate_allow_entry(value, source_desc: str) -> str:
    parsed = _parse_allow_entry(value)
    if parsed is None:
        raise SupplyChainError(
            f"{source_desc}: allow-source entry {value!r} must be of the form "
            "'scheme://host[/path-prefix]' (e.g. 'https://pypi.org/simple')"
        )
    return value.strip()


def _source_allowed(entry: InventoryEntry, allow_sources: Sequence[str]) -> bool:
    kind = entry.source_kind
    if kind in ("path", "editable"):
        # Local filesystem sources carry no network provenance to allowlist.
        return True
    parsed = _normalize_source(entry.source_ref)
    if parsed is None:
        # A network-ish entry whose source we cannot parse cannot be
        # allowlisted; fail closed.
        return False
    for allowed_entry in allow_sources:
        allowed = _parse_allow_entry(allowed_entry)
        if allowed is not None and _source_matches(allowed, parsed):
            return True
    return False


# ---------------------------------------------------------------------------
# digest checks
# ---------------------------------------------------------------------------


def _digest_violations(entry: InventoryEntry):
    artifacts = list(entry.wheels)
    if entry.sdist is not None:
        artifacts.append(entry.sdist)
    if artifacts:
        for artifact in artifacts:
            if not usable_digests(artifact.hashes):
                label = artifact.filename or "<unnamed artifact>"
                yield PolicyViolation(
                    entry.name,
                    "missing-digest",
                    f"{label}: no usable recorded digest "
                    "(need sha256, sha384 or sha512, hex-encoded)",
                )
        return
    if not usable_digests(entry.hashes):
        yield PolicyViolation(
            entry.name,
            "missing-digest",
            "no usable recorded digest (need sha256, sha384 or sha512, hex-encoded)",
        )


# ---------------------------------------------------------------------------
# policy checks
# ---------------------------------------------------------------------------


def check_policy(
    entries: Iterable[InventoryEntry] | None, policy: Policy | None
) -> list[PolicyViolation]:
    """Check ``entries`` against ``policy``; returns all violations found.

    Never fails fast: every violation in every selected entry is collected.
    With a default (all-off) policy this returns ``[]`` without doing any
    work, so policy enforcement is zero-cost when disabled.
    """
    if policy is None:
        policy = Policy()
    violations: list[PolicyViolation] = []
    if not entries:
        return violations
    if (
        not policy.allow_sources
        and not policy.require_immutable_refs
        and not policy.require_hashes
    ):
        return violations
    for entry in entries:
        if policy.allow_sources and not _source_allowed(entry, policy.allow_sources):
            violations.append(
                PolicyViolation(
                    entry.name,
                    "source-not-allowed",
                    f"source {entry.source_ref or '<missing>'!r} is not in the "
                    "configured allow-source list",
                )
            )
        if (
            policy.require_immutable_refs
            and entry.source_kind == "vcs"
            and "mutable-ref" in (entry.unverifiable or ())
        ):
            violations.append(
                PolicyViolation(
                    entry.name,
                    "mutable-ref",
                    "vcs ref is not a full 40- or 64-character hex commit id; "
                    "branch/tag/short refs are mutable",
                )
            )
        if policy.require_hashes:
            violations.extend(_digest_violations(entry))
    return violations


# ---------------------------------------------------------------------------
# config loading
# ---------------------------------------------------------------------------


def _valid_keys_message() -> str:
    return ", ".join(VALID_POLICY_KEYS)


def _unknown_keys_error(unknown: list[str], source_desc: str) -> SupplyChainError:
    keys = ", ".join(sorted(unknown))
    return SupplyChainError(
        f"{source_desc}: unknown key(s): {keys}; valid keys are: {_valid_keys_message()}"
    )


def _table_from(value, source_desc: str):
    """Coerce a TOML table (tomlkit or plain dict) to a plain dict."""
    if value is None:
        return None
    if isinstance(value, dict):
        return value
    converted = tomlkit_value_to_python(value)
    if isinstance(converted, dict):
        return converted
    raise SupplyChainError(f"{source_desc}: expected a table")


def _validate_section(table: dict, source_desc: str) -> dict:
    unknown = [key for key in table if key not in VALID_POLICY_KEYS]
    if unknown:
        raise _unknown_keys_error(unknown, source_desc)

    out: dict = {}
    allow = table.get("allow-source")
    if allow is not None:
        if not isinstance(allow, list) or any(
            not isinstance(item, str) or not item.strip() for item in allow
        ):
            raise SupplyChainError(
                f"{source_desc}: allow-source must be an array of non-empty "
                'strings (e.g. ["https://pypi.org/simple"])'
            )
        out["allow-source"] = [
            _validate_allow_entry(item.strip(), source_desc) for item in allow
        ]

    for key in ("require-immutable-refs", "require-hashes"):
        value = table.get(key)
        if value is not None:
            if not isinstance(value, bool):
                raise SupplyChainError(
                    f"{source_desc}: {key} must be a boolean, got {value!r}"
                )
            out[key] = value
    return out


def _read_pyproject_section(project) -> dict:
    project_dir = Path(project.pipfile.project_directory)
    pyproject = project_dir / "pyproject.toml"
    if not pyproject.is_file():
        return {}
    source_desc = f"{pyproject} [tool.pipenv.supply-chain]"
    try:
        with open(pyproject, "rb") as handle:
            doc = tomllib.load(handle)
    except tomllib.TOMLDecodeError as error:
        raise SupplyChainError(f"Could not parse {pyproject}: {error}") from error
    except OSError as error:
        raise SupplyChainError(f"Could not read {pyproject}: {error}") from error
    tool = doc.get("tool", {})
    if not isinstance(tool, dict):
        raise SupplyChainError(f"{pyproject}: [tool] must be a table")
    pipenv_table = tool.get("pipenv")
    if pipenv_table is None:
        return {}
    if not isinstance(pipenv_table, dict):
        raise SupplyChainError(f"{pyproject}: [tool.pipenv] must be a table")
    section = pipenv_table.get("supply-chain")
    if section is None:
        return {}
    if not isinstance(section, dict):
        raise SupplyChainError(f"{pyproject}: [tool.pipenv.supply-chain] must be a table")
    return _validate_section(section, source_desc)


def _read_pipfile_section(project) -> dict:
    try:
        parsed = project.pipfile.parsed
    except Exception as error:
        raise SupplyChainError(f"Could not parse the Pipfile: {error}") from error
    root = _table_from(parsed, "Pipfile")
    if root is None:
        return {}
    pipenv_table = _table_from(root.get("pipenv"), "Pipfile [pipenv]")
    if pipenv_table is None:
        return {}
    section = _table_from(
        pipenv_table.get("supply-chain"),
        "Pipfile [pipenv.supply-chain]",
    )
    if section is None:
        return {}
    return _validate_section(section, "Pipfile [pipenv.supply-chain]")


def load_policy(
    project_or_none=None,
    allow_source_cli=None,
    require_immutable_refs_cli=None,
    require_hashes_cli=None,
) -> Policy:
    """Resolve the effective :class:`Policy`.

    Precedence (highest first): CLI arguments, ``[pipenv.supply-chain]`` in
    the Pipfile, ``[tool.pipenv.supply-chain]`` in ``pyproject.toml``. A
    ``None`` CLI argument means "not given" and falls back to the config
    files; an explicit empty list for ``allow_source_cli`` overrides the
    config with an empty allowlist.

    With ``project_or_none=None`` no config files are read; the policy is
    built from the CLI arguments and defaults only.

    Raises :class:`SupplyChainError` (exit-2 family) on unknown keys,
    wrong types, or unparseable config files.
    """
    config = {}
    if project_or_none is not None:
        config = _read_pyproject_section(project_or_none)
        pipfile_config = _read_pipfile_section(project_or_none)
        # The Pipfile (pipenv's own config file) wins over pyproject.toml.
        config = {**config, **pipfile_config}

    allow = allow_source_cli
    if allow is not None:
        if isinstance(allow, str):
            allow = [allow]
        allow = [
            _validate_allow_entry(str(item).strip(), "allow-source (CLI)")
            for item in allow
        ]
    else:
        allow = config.get("allow-source")

    immutable = (
        bool(require_immutable_refs_cli)
        if require_immutable_refs_cli is not None
        else bool(config.get("require-immutable-refs", False))
    )
    hashes = (
        bool(require_hashes_cli)
        if require_hashes_cli is not None
        else bool(config.get("require-hashes", False))
    )
    return Policy(
        allow_sources=list(allow) if allow is not None else [],
        require_immutable_refs=immutable,
        require_hashes=hashes,
    )
