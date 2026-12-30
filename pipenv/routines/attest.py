"""``pipenv attest`` -- verify PEP 740 attestations for local files.

Verifies that a wheel or sdist, fetched from (or uploaded to) a PEP 503
simple index, is covered by attestations published for that exact file.
For each file the command:

1. Parses the filename (wheel or sdist) to derive the distribution name
   and version (via :mod:`pipenv.utils.wheel_filename`);
2. Queries ``{repository}/{name}/`` with
   ``Accept: application/vnd.pypi.simple.v1+json``;
3. Finds the ``files`` entry whose ``filename`` matches, and collects the
   attestations published for it. PyPI serves these indirectly: each file
   carries a ``provenance`` URL whose document holds
   ``attestation_bundles[].attestations[]``. Indexes that embed attestations
   directly on the file entry (``attestations[]``, each with ``bundle`` and
   ``predicateType``) are also supported.
4. Verifies each attestation with sigstore against the *content* of the
   local file: the in-toto statement's subject must name the file and its
   ``sha256`` digest must match the bytes on disk, and the DSSE signature
   must verify against the expected signing identity.

Publisher identity: pass ``--publisher`` for an exact-match override of
the expected signing identity URI (a GitHub Actions workflow URI such as
``https://github.com/OWNER/REPO/.github/workflows/release.yml@refs/heads/main``
or a GitLab.com CI workflow URI such as
``https://gitlab.com/GROUP/PROJECT//.gitlab-ci.yml@refs/tags/v1.0``).
When ``--publisher`` is omitted, Pipenv reads the expected
``[[packages.attestation-identities]]`` from ``pylock.toml`` (selected via
``--lockfile`` or discovered from the project) and verifies GitHub and
GitLab.com certificates by OIDC issuer, repository and workflow. Other
publisher kinds are reported as unverified (unsupported) without claiming
verification. Sigstore's keyless verification needs no credentials; no
tokens are read or stored.

Exit codes (see the supply-chain exit-code table):

* ``0`` -- every file is verified (or, in reporting mode, every file is
  reported and no hard failure occurred).
* ``1`` -- with enforcement enabled, at least one file is ``absent`` or
  ``unverified`` (also when no verified SLSA provenance attestation exists
  for a file).
* ``2`` -- usage error, network/identity error (index or sigstore
  unreachable, malformed responses, unreadable file, missing or invalid
  ``--publisher``/``--repository``).

Diagnostics go to stderr; the per-file report goes to stdout. This command
is read-only: nothing is downloaded to disk, nothing is modified, and no
credentials are used beyond the public sigstore transparency log and the
index's public endpoints.
"""

import hashlib
import json
import os
import sys
import urllib.error
import urllib.request
from dataclasses import dataclass
from importlib.util import find_spec
from pathlib import Path
from urllib.parse import unquote, urlparse

from pipenv.exceptions import PipenvUsageError
from pipenv.patched.pip._vendor.packaging.version import InvalidVersion, Version
from pipenv.utils import err
from pipenv.utils.pylock import PylockError, PylockFile
from pipenv.utils.wheel_filename import (
    canonical_dist_name,
    parse_sdist_filename,
    parse_wheel_filename,
)

GITHUB_OIDC_ISSUER = "https://token.actions.githubusercontent.com"
GITLAB_OIDC_ISSUER = "https://gitlab.com"
_FORBIDDEN_GITHUB_TRIGGERS = frozenset({"pull_request_target", "issue_comment"})
DEFAULT_REPOSITORY = "https://pypi.org/simple"
INDEX_ACCEPT = "application/vnd.pypi.simple.v1+json"
PROVENANCE_ACCEPT = "application/json"
REQUEST_TIMEOUT = 10
MAX_ATTEMPTS = 2  # one retry

SLSA_PROVENANCE_PREDICATES = frozenset(
    {
        "https://slsa.dev/provenance/v0.2",
        "https://slsa.dev/provenance/v1",
    }
)
_PUBLISH_PREDICATE = "https://docs.pypi.org/attestations/publish/v1"


class AttestError(Exception):
    """Fatal error during attestation verification; maps to exit code 2."""


def _redact_url(url):
    """Strip userinfo, query and fragment so tokens never reach output."""
    from urllib.parse import urlsplit, urlunsplit

    try:
        parts = urlsplit(str(url))
        host = parts.hostname or ""
        if parts.port:
            host = f"{host}:{parts.port}"
        return urlunsplit((parts.scheme, host, parts.path, "", ""))
    except ValueError:
        return "<unparseable-url>"


def _fetch_bytes(url, accept, max_attempts=MAX_ATTEMPTS):
    last_error = None
    for _attempt in range(max_attempts):
        request = urllib.request.Request(url)
        request.add_header("Accept", accept)
        try:
            with urllib.request.urlopen(request, timeout=REQUEST_TIMEOUT) as response:
                return response.read()
        except urllib.error.HTTPError as error:
            if error.code == 404:
                raise _NotFound(url) from error
            if error.code in (429, 500, 502, 503, 504):
                last_error = error
                continue
            raise AttestError(
                f"GET {_redact_url(url)} failed: HTTP {error.code}"
            ) from error
        except (urllib.error.URLError, TimeoutError, OSError) as error:
            last_error = error
            continue
    raise AttestError(f"GET {_redact_url(url)} failed: {last_error}")


def _fetch_json(url, accept=PROVENANCE_ACCEPT, *, allow_404=False):
    try:
        raw = _fetch_bytes(url, accept)
    except _NotFound:
        if allow_404:
            return None
        raise AttestError(f"GET {_redact_url(url)} failed: HTTP 404") from None
    try:
        return json.loads(raw)
    except ValueError as error:
        raise AttestError(
            f"GET {_redact_url(url)} returned invalid JSON: {error}"
        ) from error


class _NotFound(Exception):
    pass


def _file_sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _parse_artifact(filename):
    info = parse_wheel_filename(filename)
    if info is not None:
        return canonical_dist_name(info.name), str(info.version), "wheel"
    sdist = parse_sdist_filename(filename)
    if sdist is not None:
        name, version = sdist
        return canonical_dist_name(name), str(version), "sdist"
    return None


def _simple_index_url(repository, project):
    return f"{repository.rstrip('/')}/{project}/"


def _index_for(repository, cache, project):
    """Return the parsed simple-index document for *project*, or None if 404."""
    key = (repository, project)
    if key not in cache:
        url = _simple_index_url(repository, project)
        cache[key] = _fetch_json(url, INDEX_ACCEPT, allow_404=True)
    return cache[key]


def _attestations_from_provenance(url, cache):
    if url not in cache:
        document = _fetch_json(url, PROVENANCE_ACCEPT)
        bundles = []
        if isinstance(document, dict):
            bundles = document.get("attestation_bundles") or []
        attestations = []
        for bundle in bundles:
            if not isinstance(bundle, dict):
                continue
            attestations.extend(
                attestation
                for attestation in bundle.get("attestations") or []
                if isinstance(attestation, dict)
            )
        cache[url] = attestations
    return cache[url]


def _collect_attestations(file_entry, provenance_cache):
    """Extract attestations for a ``files[]`` entry.

    Supports the inline ``attestations`` shape (each item carrying a
    ``bundle`` object and ``predicateType``) as well as the PEP 740
    provenance-document shape (``provenance`` URL -> provenance object).
    """
    inline = file_entry.get("attestations")
    if isinstance(inline, list):
        return [item for item in inline if isinstance(item, dict)]
    provenance = file_entry.get("provenance")
    if isinstance(provenance, str) and provenance:
        return _attestations_from_provenance(provenance, provenance_cache)
    return []


def _build_bundle(attestation):
    """Build a sigstore ``Bundle`` from an attestation mapping."""
    from sigstore.models import Bundle

    inline_bundle = attestation.get("bundle")
    if isinstance(inline_bundle, dict):
        return Bundle.from_json(json.dumps(inline_bundle))

    envelope = attestation.get("envelope")
    material = attestation.get("verification_material")
    if not isinstance(envelope, dict) or not isinstance(material, dict):
        raise ValueError(
            "attestation has neither a 'bundle' nor 'envelope'/'verification_material'"
        )
    statement = envelope.get("statement")
    signature = envelope.get("signature")
    certificate = material.get("certificate")
    entries = material.get("transparency_entries")
    if not isinstance(statement, str) or not isinstance(signature, str):
        raise ValueError("attestation envelope is missing 'statement' or 'signature'")
    if not isinstance(certificate, str):
        raise ValueError("attestation is missing verification_material.certificate")
    if not isinstance(entries, list) or not entries:
        raise ValueError(
            "attestation is missing verification_material.transparency_entries"
        )
    bundle_json = {
        "mediaType": "application/vnd.dev.sigstore.bundle.v0.3+json",
        "verificationMaterial": {
            "certificate": {"rawBytes": certificate},
            "tlogEntries": entries,
        },
        "dsseEnvelope": {
            "payload": statement,
            "payloadType": "application/vnd.in-toto+json",
            "signatures": [{"keyId": "", "sig": signature}],
        },
    }
    return Bundle.from_json(json.dumps(bundle_json))


def _predicate_label(predicate):
    if predicate in SLSA_PROVENANCE_PREDICATES:
        return "slsa-provenance"
    if predicate == _PUBLISH_PREDICATE:
        return "pypi-publish"
    return predicate or "unknown"


def _issuer_for_publisher_uri(publisher):
    """Select the OIDC issuer for an explicit ``--publisher`` URI."""
    parsed = urlparse(publisher)
    if parsed.scheme == "https" and (parsed.hostname or "").lower() == "gitlab.com":
        return GITLAB_OIDC_ISSUER
    return GITHUB_OIDC_ISSUER


def _decode_der_utf8_string(raw):
    """Decode a DER-encoded ASN.1 UTF8String extension payload."""
    if not isinstance(raw, (bytes, bytearray)) or len(raw) < 2 or raw[0] != 0x0C:
        raise ValueError("certificate extension is not a DER UTF8String")
    first_len = raw[1]
    if first_len < 0x80:
        length = first_len
        offset = 2
    else:
        num_octets = first_len & 0x7F
        if num_octets == 0 or len(raw) < 2 + num_octets:
            raise ValueError("invalid DER length in certificate extension")
        length = int.from_bytes(raw[2 : 2 + num_octets], "big")
        offset = 2 + num_octets
    if offset + length != len(raw):
        raise ValueError("truncated or trailing data in DER UTF8String")
    return bytes(raw[offset : offset + length]).decode("utf-8")


def _read_cert_ext_utf8(cert, oid):
    """Read and DER-decode a Fulcio v2 UTF8String extension, or return None."""
    from cryptography.x509 import ExtensionNotFound
    from sigstore.errors import VerificationError

    try:
        ext = cert.extensions.get_extension_for_oid(oid).value
    except ExtensionNotFound:
        return None
    try:
        return _decode_der_utf8_string(ext.value)
    except ValueError as error:
        raise VerificationError(
            f"Certificate extension {oid.dotted_string} is malformed: {error}"
        ) from error


class _GitHubLockedPolicy:
    """Verify a Fulcio certificate against a locked PEP 740 GitHub identity."""

    def __init__(self, repository, workflow):
        from sigstore.verify import policy

        self._repository = repository
        self._workflow = workflow
        self._subpolicy = policy.AllOf(
            [
                policy.OIDCIssuerV2(GITHUB_OIDC_ISSUER),
                policy.OIDCSourceRepositoryURI(f"https://github.com/{repository}"),
            ]
        )

    def verify(self, cert):
        from sigstore.errors import VerificationError
        from sigstore.verify import policy

        self._subpolicy.verify(cert)

        trigger = _read_cert_ext_utf8(cert, policy.OIDCBuildTrigger.oid)
        if trigger in _FORBIDDEN_GITHUB_TRIGGERS:
            raise VerificationError(f"Forbidden GitHub workflow trigger: {trigger}")

        build_config_uri = _read_cert_ext_utf8(cert, policy.OIDCBuildConfigURI.oid)
        if build_config_uri is None:
            raise VerificationError(
                "Certificate does not contain OIDCBuildConfigURI extension"
            )

        suffixes = [
            val
            for val in (
                _read_cert_ext_utf8(cert, policy.OIDCSourceRepositoryDigest.oid),
                _read_cert_ext_utf8(cert, policy.OIDCSourceRepositoryRef.oid),
            )
            if val
        ]
        if not suffixes:
            raise VerificationError(
                "Certificate must contain either Source Repository Digest or "
                "Source Repository Ref"
            )

        prefix = (
            f"https://github.com/{self._repository}/.github/workflows/{self._workflow}@"
        )
        if any(build_config_uri == f"{prefix}{suffix}" for suffix in suffixes):
            return

        raise VerificationError(
            f"Certificate's Build Config URI ({build_config_uri}) does not match "
            f"expected GitHub publisher ({self._workflow} @ {self._repository})"
        )


class _GitLabLockedPolicy:
    """Verify a Fulcio certificate against a locked PEP 740 GitLab.com identity."""

    def __init__(self, repository, workflow_filepath):
        from sigstore.verify import policy

        self._repository = repository
        self._workflow_filepath = workflow_filepath
        self._subpolicy = policy.AllOf(
            [
                policy.OIDCIssuerV2(GITLAB_OIDC_ISSUER),
                policy.OIDCSourceRepositoryURI(f"https://gitlab.com/{repository}"),
            ]
        )

    def verify(self, cert):
        from sigstore.errors import VerificationError
        from sigstore.verify import policy

        self._subpolicy.verify(cert)

        build_config_uri = _read_cert_ext_utf8(cert, policy.OIDCBuildConfigURI.oid)
        if build_config_uri is None:
            raise VerificationError(
                "Certificate does not contain OIDCBuildConfigURI extension"
            )

        suffixes = [
            val
            for val in (
                _read_cert_ext_utf8(cert, policy.OIDCSourceRepositoryDigest.oid),
                _read_cert_ext_utf8(cert, policy.OIDCSourceRepositoryRef.oid),
            )
            if val
        ]
        if not suffixes:
            raise VerificationError(
                "Certificate must contain either Source Repository Digest or "
                "Source Repository Ref"
            )

        prefix = f"https://gitlab.com/{self._repository}//{self._workflow_filepath}@"
        if any(build_config_uri == f"{prefix}{suffix}" for suffix in suffixes):
            return

        raise VerificationError(
            f"Certificate's Build Config URI ({build_config_uri}) does not match "
            f"expected GitLab publisher ({self._workflow_filepath} @ {self._repository})"
        )


def _valid_identity_segment(value, *, min_parts=1, max_parts=None):
    if not isinstance(value, str) or not value:
        return False
    if any(ch in value for ch in "@?# \t\r\n\\"):
        return False
    if value.startswith("/") or value.endswith("/"):
        return False
    parts = value.split("/")
    if any(not part or part in (".", "..") for part in parts):
        return False
    if len(parts) < min_parts:
        return False
    return max_parts is None or len(parts) <= max_parts


def _versions_equal(left, right):
    if left == right:
        return True
    try:
        return Version(left) == Version(right)
    except InvalidVersion:
        return False


def _artifact_entry_filename(entry):
    if not isinstance(entry, dict):
        return None
    name = entry.get("name")
    if isinstance(name, str) and name:
        return name
    path = entry.get("path")
    if isinstance(path, str) and path:
        return os.path.basename(path.replace("\\", "/")) or None
    url = entry.get("url")
    if isinstance(url, str) and url:
        try:
            url_path = urlparse(url).path
        except ValueError as error:
            raise AttestError("invalid artifact URL in pylock.toml") from error
        return unquote(os.path.basename(url_path)) or None
    return None


def _package_artifact_match_score(pkg, *, filename, kind, sha256):
    """Score how closely *pkg*'s recorded artifacts match a local file.

    Returns:
        3: matching filename and matching SHA-256 digest
        2: matching SHA-256 digest (filename absent or different)
        1: matching filename with no recorded SHA-256 digest
        0: no artifact of *kind* matched or conflicted
       -1: recorded SHA-256 conflicts with *sha256* (excluded)
        None: only other wheels are recorded (excluded)
    """
    entries = []
    if kind == "wheel":
        wheels = pkg.get("wheels")
        if isinstance(wheels, list):
            entries = [w for w in wheels if isinstance(w, dict)]
    elif kind == "sdist":
        sdist = pkg.get("sdist")
        if isinstance(sdist, dict):
            entries = [sdist]

    best = 0
    has_conflict = False
    all_have_sha = bool(entries)
    for entry in entries:
        entry_name = _artifact_entry_filename(entry)
        name_match = entry_name == filename
        hashes = entry.get("hashes")
        raw_sha = hashes.get("sha256") if isinstance(hashes, dict) else None
        recorded_sha = raw_sha.lower() if isinstance(raw_sha, str) and raw_sha else None
        if recorded_sha is None:
            all_have_sha = False
            if name_match:
                best = max(best, 1)
            continue
        if recorded_sha != sha256:
            if name_match or kind == "sdist" or entry_name is None:
                has_conflict = True
            continue
        if name_match:
            best = max(best, 3)
        else:
            best = max(best, 2)

    if has_conflict:
        return -1
    if all_have_sha and best == 0:
        # Different wheel tags can legitimately have different digests.
        return None
    return best


def _match_locked_package(pylock, *, name, version, filename, kind, sha256):
    """Find the locked package entry for a local artifact in *pylock*."""
    packages = pylock.data.get("packages") if isinstance(pylock.data, dict) else None
    if not isinstance(packages, list):
        return None, f"package {name}=={version} not found in pylock.toml"

    scored = []
    had_conflict = False
    unmatched_wheel = False
    for pkg in packages:
        if not isinstance(pkg, dict):
            continue
        pkg_name = pkg.get("name")
        if not isinstance(pkg_name, str) or canonical_dist_name(pkg_name) != name:
            continue
        pkg_version = pkg.get("version")
        score = _package_artifact_match_score(
            pkg, filename=filename, kind=kind, sha256=sha256
        )
        if isinstance(pkg_version, str):
            if not _versions_equal(pkg_version, version):
                continue
        if score is None:
            unmatched_wheel = True
            continue
        if score < 0:
            had_conflict = True
            continue
        if score == 0 and not isinstance(pkg_version, str):
            continue
        scored.append((score, pkg))

    if not scored:
        if had_conflict:
            return (
                None,
                (
                    f"recorded SHA-256 in pylock.toml conflicts with local file "
                    f"for {name}=={version}"
                ),
            )
        if unmatched_wheel:
            return None, f"wheel {filename} not found in pylock.toml"
        return None, f"package {name}=={version} not found in pylock.toml"

    top_score = max(score for score, _ in scored)
    best = [pkg for score, pkg in scored if score == top_score]
    if len(best) == 1:
        return best[0], None

    first_ids = best[0].get("attestation-identities")
    if all(pkg.get("attestation-identities") == first_ids for pkg in best[1:]):
        return best[0], None
    return (
        None,
        (
            f"multiple locked entries for {name}=={version} have different "
            "attestation-identities; pass --publisher explicitly"
        ),
    )


def _resolve_locked_policy(pylock, *, name, version, filename, kind, sha256):
    """Build a sigstore verification policy from ``pylock.toml`` for one file."""
    from sigstore.verify import policy

    pkg, error = _match_locked_package(
        pylock, name=name, version=version, filename=filename, kind=kind, sha256=sha256
    )
    if error is not None:
        return None, error

    raw_identities = pkg.get("attestation-identities")
    if raw_identities is None or raw_identities == []:
        return (
            None,
            f"no attestation-identities recorded in pylock.toml for {name}=={version}",
        )
    if not isinstance(raw_identities, list):
        return (
            None,
            f"invalid attestation-identities in pylock.toml for {name}=={version}",
        )

    policies = []
    unsupported_kinds = []
    invalid_reasons = []

    for entry in raw_identities:
        if not isinstance(entry, dict):
            invalid_reasons.append("malformed attestation-identity entry")
            continue
        pub_kind = entry.get("kind")
        if not isinstance(pub_kind, str) or not pub_kind:
            invalid_reasons.append("attestation-identity missing 'kind'")
            continue
        if pub_kind == "GitHub":
            repo = entry.get("repository")
            workflow = entry.get("workflow")
            if not _valid_identity_segment(
                repo, min_parts=2, max_parts=2
            ) or not _valid_identity_segment(workflow, min_parts=1, max_parts=1):
                invalid_reasons.append(
                    "invalid GitHub attestation-identity (requires 'repository' and 'workflow')"
                )
                continue
            policies.append(_GitHubLockedPolicy(repo, workflow))
        elif pub_kind == "GitLab":
            repo = entry.get("repository")
            workflow_filepath = entry.get("workflow_filepath")
            if not _valid_identity_segment(
                repo, min_parts=2
            ) or not _valid_identity_segment(workflow_filepath, min_parts=1):
                invalid_reasons.append(
                    "invalid GitLab attestation-identity (requires 'repository' and 'workflow_filepath')"
                )
                continue
            policies.append(_GitLabLockedPolicy(repo, workflow_filepath))
        elif pub_kind not in unsupported_kinds:
            unsupported_kinds.append(pub_kind)

    if policies:
        if len(policies) == 1:
            return policies[0], None
        return policy.AnyOf(policies), None

    if unsupported_kinds:
        return None, f"unsupported publisher kind: {', '.join(unsupported_kinds)}"
    return None, "; ".join(invalid_reasons) or "no usable attestation-identities"


def _discover_unambiguous_pylock(directory):
    """Return an unambiguous pylock file in *directory*, or ``None``.

    Raises ``AttestError`` when multiple ``pylock.*.toml`` files exist and no
    default ``pylock.toml`` disambiguates them.
    """
    base = Path(directory)
    default = base / "pylock.toml"
    if default.is_file():
        return default
    named = sorted(p for p in base.glob("pylock.*.toml") if p.is_file())
    if len(named) > 1:
        names = ", ".join(p.name for p in named)
        raise AttestError(
            f"multiple named pylock files found ({names}); "
            "pass --lockfile PATH or set pylock_name"
        )
    if len(named) == 1:
        return named[0]
    return None


def _load_pylock_for_attest(*, lockfile, project):
    """Load ``pylock.toml`` from ``--lockfile`` or the active project."""
    target = lockfile
    if target is None and project is not None:
        try:
            configured = Path(project.lockfile.pylock_output_path)
        except PipenvUsageError as error:
            raise AttestError(
                f"{error} Pass --lockfile PATH or set pylock_name."
            ) from error
        except Exception:
            configured = None
        else:
            pylock_name = None
            try:
                pylock_name = project.settings.get("pylock_name")
            except Exception:
                pylock_name = None
            if pylock_name:
                if not configured.is_file():
                    raise AttestError(
                        f"configured pylock file not found: {configured}; "
                        "pass --lockfile PATH or check pylock_name"
                    )
                target = str(configured)
            elif configured.is_file():
                target = str(configured)
            else:
                found = _discover_unambiguous_pylock(configured.parent)
                if found is None and configured.parent.resolve() != Path.cwd().resolve():
                    found = _discover_unambiguous_pylock(Path.cwd())
                if found is not None:
                    target = str(found)
        if target is None and configured is None:
            found = _discover_unambiguous_pylock(os.getcwd())
            if found is not None:
                target = str(found)
    if target is None:
        return None
    try:
        pylock = PylockFile.from_path(target)
        pylock.raise_for_malformed_fields()
        return pylock
    except (FileNotFoundError, PylockError, OSError) as error:
        raise AttestError(f"could not load pylock.toml ({target}): {error}") from error


@dataclass
class _AttestationResult:
    predicate: str | None
    ok: bool
    reason: str | None = None


def _verify_attestation(
    attestation, *, filename, sha256, verifier, publisher=None, verification_policy=None
):
    from sigstore.verify.policy import Identity

    try:
        bundle = _build_bundle(attestation)
    except Exception as error:
        return _AttestationResult(
            predicate=None, ok=False, reason=f"invalid bundle: {error}"
        )

    if verification_policy is None:
        verification_policy = Identity(
            identity=publisher, issuer=_issuer_for_publisher_uri(publisher)
        )
    try:
        _payload_type, payload = verifier.verify_dsse(bundle, verification_policy)
    except Exception as error:
        return _AttestationResult(predicate=None, ok=False, reason=str(error))

    try:
        statement = json.loads(payload)
    except (TypeError, ValueError):
        return _AttestationResult(
            predicate=None, ok=False, reason="attestation payload is not valid JSON"
        )

    predicate = statement.get("predicateType") if isinstance(statement, dict) else None
    subjects = statement.get("subject") if isinstance(statement, dict) else None
    if not isinstance(subjects, list):
        return _AttestationResult(
            predicate=predicate, ok=False, reason="statement has no subject"
        )
    for subject in subjects:
        if not isinstance(subject, dict):
            continue
        digest = subject.get("digest")
        if subject.get("name") == filename and isinstance(digest, dict):
            if digest.get("sha256") == sha256:
                return _AttestationResult(predicate=predicate, ok=True)
    return _AttestationResult(
        predicate=predicate,
        ok=False,
        reason="statement subject does not match the file (name or sha256)",
    )


def _get_verifier():
    from sigstore.verify import Verifier

    try:
        return Verifier.production()
    except Exception as error:
        raise AttestError(f"could not initialize sigstore verifier: {error}") from error


@dataclass
class _FileResult:
    path: str
    status: str  # "verified" | "absent" | "unverified"
    detail: str


def _check_file(
    path,
    *,
    repository,
    publisher,
    pylock,
    strict,
    index_cache,
    provenance_cache,
    verifier_box,
):
    filename = os.path.basename(path)
    parsed = _parse_artifact(filename)
    if parsed is None:
        return _FileResult(path, "unverified", "unparseable filename")
    name, version, kind = parsed

    file_sha256 = None
    verification_policy = None
    if not publisher:
        file_sha256 = _file_sha256(path)
        verification_policy, lock_error = _resolve_locked_policy(
            pylock,
            name=name,
            version=version,
            filename=filename,
            kind=kind,
            sha256=file_sha256,
        )
        if lock_error is not None:
            return _FileResult(path, "unverified", lock_error)

    document = _index_for(repository, index_cache, name)
    if document is None:
        return _FileResult(path, "absent", f"project not on {repository}")
    files = document.get("files") if isinstance(document, dict) else None
    files = files if isinstance(files, list) else []
    entry = next(
        (f for f in files if isinstance(f, dict) and f.get("filename") == filename),
        None,
    )
    if entry is None:
        return _FileResult(path, "absent", f"file not on {repository}")

    attestations = _collect_attestations(entry, provenance_cache)
    if not attestations:
        return _FileResult(path, "absent", "no attestations published")

    if file_sha256 is None:
        file_sha256 = _file_sha256(path)
    if verifier_box["verifier"] is None:
        verifier_box["verifier"] = _get_verifier()
    verifier = verifier_box["verifier"]

    results = [
        _verify_attestation(
            attestation,
            filename=filename,
            sha256=file_sha256,
            verifier=verifier,
            publisher=publisher,
            verification_policy=verification_policy,
        )
        for attestation in attestations
    ]
    ok = [r for r in results if r.ok]
    if ok:
        labels = []
        for result in ok:
            label = _predicate_label(result.predicate)
            if label not in labels:
                labels.append(label)
        if strict and not any(r.predicate in SLSA_PROVENANCE_PREDICATES for r in ok):
            return _FileResult(
                path,
                "unverified",
                "no verified SLSA provenance attestation "
                f"(verified: {', '.join(labels)})",
            )
        return _FileResult(path, "verified", ", ".join(labels))
    reason = next((r.reason for r in results if r.reason), "verification failed")
    return _FileResult(path, "unverified", reason)


def do_attest(
    paths,
    *,
    publisher=None,
    repository=DEFAULT_REPOSITORY,
    strict=False,
    require_attestation=False,
    json_output=False,
    lockfile=None,
    project=None,
):
    if not paths:
        err.print("pipenv attest: at least one PATH is required.", markup=False)
        sys.exit(2)
    pylock = None
    if not publisher:
        try:
            pylock = _load_pylock_for_attest(lockfile=lockfile, project=project)
        except AttestError as error:
            err.print(f"pipenv attest: {error}", markup=False, soft_wrap=True)
            sys.exit(2)
        if pylock is None:
            err.print(
                "pipenv attest: --publisher URI is required when no pylock.toml "
                "is available. Pass --publisher (a GitHub Actions or GitLab.com "
                "workflow URI) or run with a pylock.toml (--lockfile PATH).",
                markup=False,
            )
            sys.exit(2)
    parsed = urlparse(repository)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        err.print(
            f"pipenv attest: --repository must be an http(s) URL, got {repository!r}",
            markup=False,
        )
        sys.exit(2)
    repository = repository.rstrip("/")
    for path in paths:
        if not os.path.isfile(path):
            err.print(
                f"pipenv attest: {path}: no such file (or not a regular file)",
                markup=False,
            )
            sys.exit(2)

    if find_spec("sigstore") is None:
        err.print(
            "pipenv attest requires Sigstore. Install 'pipenv[attest]' in the environment running Pipenv.",
            markup=False,
            soft_wrap=True,
        )
        sys.exit(2)

    index_cache = {}
    provenance_cache = {}
    verifier_box = {"verifier": None}

    try:
        results = [
            _check_file(
                path,
                repository=repository,
                publisher=publisher,
                pylock=pylock,
                strict=strict,
                index_cache=index_cache,
                provenance_cache=provenance_cache,
                verifier_box=verifier_box,
            )
            for path in paths
        ]
    except AttestError as error:
        err.print(f"pipenv attest: {error}", markup=False)
        sys.exit(2)

    counts = {"verified": 0, "absent": 0, "unverified": 0}
    for result in results:
        counts[result.status] += 1
    if json_output:
        files = [
            {"path": str(r.path), "status": r.status, "detail": r.detail} for r in results
        ]
        print(json.dumps({"schema_version": 1, "files": files, "counts": counts}))
    else:
        for result in results:
            print(f"{result.status} {result.path} ({result.detail})")
    err.print(
        "pipenv attest: {verified} verified, {absent} absent, {unverified} unverified".format(
            **counts
        ),
        markup=False,
    )

    failed = [r for r in results if r.status != "verified"]
    if failed and (strict or require_attestation):
        sys.exit(1)
    sys.exit(0)
