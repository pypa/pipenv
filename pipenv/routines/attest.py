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

Publisher identity: ``--publisher`` is the expected signing identity URI
(e.g. a GitHub Actions workflow URI such as
``https://github.com/OWNER/REPO/.github/workflows/release.yml@refs/heads/main``).
The OIDC issuer is fixed to the GitHub Actions token issuer
(``https://token.actions.githubusercontent.com``), which is what PyPI's
Trusted Publishing uses for GitHub-backed publishers. Sigstore's
keyless verification needs no credentials; no tokens are read or stored.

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
from urllib.parse import urlparse

from pipenv.utils import err
from pipenv.utils.wheel_filename import (
    canonical_dist_name,
    parse_sdist_filename,
    parse_wheel_filename,
)

GITHUB_OIDC_ISSUER = "https://token.actions.githubusercontent.com"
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


@dataclass
class _AttestationResult:
    predicate: str | None
    ok: bool
    reason: str | None = None


def _verify_attestation(attestation, *, filename, sha256, verifier, publisher):
    from sigstore.verify.policy import Identity

    try:
        bundle = _build_bundle(attestation)
    except Exception as error:
        return _AttestationResult(
            predicate=None, ok=False, reason=f"invalid bundle: {error}"
        )

    policy = Identity(identity=publisher, issuer=GITHUB_OIDC_ISSUER)
    try:
        _payload_type, payload = verifier.verify_dsse(bundle, policy)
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
    path, *, repository, publisher, strict, index_cache, provenance_cache, verifier_box
):
    filename = os.path.basename(path)
    parsed = _parse_artifact(filename)
    if parsed is None:
        return _FileResult(path, "unverified", "unparseable filename")
    name, _version, _kind = parsed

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
    publisher,
    repository=DEFAULT_REPOSITORY,
    strict=False,
    require_attestation=False,
    json_output=False,
):
    if not paths:
        err.print("pipenv attest: at least one PATH is required.", markup=False)
        sys.exit(2)
    if not publisher:
        err.print(
            "pipenv attest: --publisher URI is required (no default). "
            "Pass the expected signing identity, e.g. the GitHub Actions "
            "workflow URI that published the package.",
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
