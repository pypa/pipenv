"""Tests for ``pipenv.routines.attest`` (``pipenv attest``).

All network access is mocked: ``urllib.request.urlopen`` is replaced with a
scripted fake transport, and the sigstore verifier is replaced with a fake
that decides the verification outcome without touching cryptography.
``sigstore.models.Bundle.from_json`` is stubbed as well, so bundles never
need to be cryptographically valid fixtures.

Paths are asserted via ``pathlib``/``os.path`` so the suite is
Windows-safe; no test is skipped for platform reasons.
"""

from __future__ import annotations

import hashlib
import json
import urllib.error
import urllib.request
from pathlib import Path

import pytest
from sigstore.models import Bundle

from pipenv.routines import attest
from pipenv.routines.attest import do_attest

REPOSITORY = "https://index.example.test/simple"
PUBLISHER = (
    "https://github.com/example/repo/.github/workflows/release.yaml@refs/heads/main"
)
SENTINEL = "s3nt1nel-t0ken-9f8e7d6c5b4a"
SLSA_PREDICATE = "https://slsa.dev/provenance/v1"
PUBLISH_PREDICATE = "https://docs.pypi.org/attestations/publish/v1"


# ---------------------------------------------------------------------------
# Fakes
# ---------------------------------------------------------------------------


class FakeResponse:
    def __init__(self, body):
        self.body = body if isinstance(body, bytes) else json.dumps(body).encode("utf-8")

    def read(self):
        return self.body

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


class FakeTransport:
    """Scripted stand-in for ``urllib.request.urlopen``.

    Each URL maps to one of: a body (dict/bytes), an exception instance to
    raise, or a list of those consumed in order (for retry testing).
    Unmapped URLs raise ``URLError`` so a missing route is a loud failure.
    """

    def __init__(self):
        self.routes = {}
        self.requests = []

    def add(self, url, outcome):
        self.routes[url] = outcome

    def __call__(self, request, timeout=None):
        url = request.full_url if hasattr(request, "full_url") else str(request)
        self.requests.append(url)
        if url not in self.routes:
            raise urllib.error.URLError(f"no scripted response for {url}")
        outcome = self.routes[url]
        if isinstance(outcome, list):
            if not outcome:
                raise urllib.error.URLError(f"no scripted response left for {url}")
            outcome = outcome.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return FakeResponse(outcome)


def http_error(url, code):
    return urllib.error.HTTPError(url, code, f"HTTP {code}", {}, None)


class FakeVerifier:
    """Stand-in for ``sigstore.verify.Verifier``.

    ``policy_check`` receives the ``Identity`` policy handed to
    ``verify_dsse``; when it returns False the verification fails the way a
    publisher mismatch would (sigstore raises, attest.py catches it).
    """

    def __init__(self, *, filename, sha256, predicate=SLSA_PREDICATE, policy_check=None):
        self.filename = filename
        self.sha256 = sha256
        self.predicate = predicate
        self.policy_check = policy_check
        self.calls = []

    def verify_dsse(self, bundle, policy):
        self.calls.append((bundle, policy))
        if self.policy_check is not None and not self.policy_check(policy):
            raise Exception(
                "certificate identity mismatch: expected "
                f"{getattr(policy, '_identity', '<unknown>')}"
            )
        payload = json.dumps(
            {
                "predicateType": self.predicate,
                "subject": [
                    {
                        "name": self.filename,
                        "digest": {"sha256": self.sha256},
                    }
                ],
            }
        ).encode("utf-8")
        return "application/vnd.in-toto+json", payload


@pytest.fixture
def transport(monkeypatch):
    fake = FakeTransport()
    monkeypatch.setattr(urllib.request, "urlopen", fake)
    return fake


@pytest.fixture(autouse=True)
def stub_bundle(monkeypatch):
    """Stub ``Bundle.from_json`` so no cryptographic parsing happens."""
    sentinel_bundle = object()
    monkeypatch.setattr(Bundle, "from_json", lambda raw: sentinel_bundle)
    return sentinel_bundle


def index_url(project):
    return f"{REPOSITORY}/{project}/"


def write_wheel(tmp_path, content=b"fake wheel bytes"):
    path = tmp_path / "foo-1.0-py3-none-any.whl"
    path.write_bytes(content)
    return path


def write_sdist(tmp_path, content=b"fake sdist bytes"):
    path = tmp_path / "foo-1.0.tar.gz"
    path.write_bytes(content)
    return path


def sha256_hex(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def index_document(files):
    return {"files": files}


def file_entry(filename, *, attestations=None, provenance=None):
    entry = {"filename": filename}
    if attestations is not None:
        entry["attestations"] = attestations
    if provenance is not None:
        entry["provenance"] = provenance
    return entry


def inline_attestation(predicate=SLSA_PREDICATE, bundle=None):
    return {
        "bundle": bundle if bundle is not None else {"mediaType": "fake"},
        "predicateType": predicate,
    }


def provenance_document(predicate=SLSA_PREDICATE, statement="c3RyYXRl", signature="c2ln"):
    return {
        "attestation_bundles": [
            {
                "attestations": [
                    {
                        "envelope": {"statement": statement, "signature": signature},
                        "verification_material": {
                            "certificate": "Y2VydA==",
                            "transparency_entries": [{"log_id": "log"}],
                        },
                    }
                ]
            }
        ],
        "predicate": predicate,
    }


def run_attest(
    paths, *, publisher=PUBLISHER, repository=REPOSITORY, strict=False, **kwargs
):
    with pytest.raises(SystemExit) as excinfo:
        do_attest(
            paths, publisher=publisher, repository=repository, strict=strict, **kwargs
        )
    return excinfo.value.code


def install_verifier(monkeypatch, verifier):
    monkeypatch.setattr(attest, "_get_verifier", lambda: verifier)
    return verifier


def make_verifier(tmp_path_file, name, predicate=SLSA_PREDICATE, policy_check=None):
    return FakeVerifier(
        filename=name,
        sha256=sha256_hex(tmp_path_file),
        predicate=predicate,
        policy_check=policy_check,
    )


# ---------------------------------------------------------------------------
# Verified paths
# ---------------------------------------------------------------------------


def test_verified_wheel_inline_attestation(tmp_path, capsys, monkeypatch, transport):
    wheel = write_wheel(tmp_path)
    transport.add(
        index_url("foo"),
        index_document(
            [file_entry("foo-1.0-py3-none-any.whl", attestations=[inline_attestation()])]
        ),
    )
    install_verifier(monkeypatch, make_verifier(wheel, "foo-1.0-py3-none-any.whl"))

    code = run_attest([str(wheel)])

    out, err = capsys.readouterr()
    assert code == 0
    assert f"verified {wheel} (slsa-provenance)" in out
    assert "1 verified, 0 absent, 0 unverified" in err


def test_verified_sdist_provenance_attestation(tmp_path, capsys, monkeypatch, transport):
    sdist = write_sdist(tmp_path)
    provenance_url = "https://provenance.example.test/attest/abc123"
    transport.add(
        index_url("foo"),
        index_document([file_entry("foo-1.0.tar.gz", provenance=provenance_url)]),
    )
    transport.add(provenance_url, provenance_document())
    install_verifier(monkeypatch, make_verifier(sdist, "foo-1.0.tar.gz"))

    code = run_attest([str(sdist)])

    out, err = capsys.readouterr()
    assert code == 0
    assert f"verified {sdist} (slsa-provenance)" in out
    assert transport.requests == [index_url("foo"), provenance_url]


def test_verified_pypi_publish_predicate_label(tmp_path, capsys, monkeypatch, transport):
    wheel = write_wheel(tmp_path)
    transport.add(
        index_url("foo"),
        index_document(
            [
                file_entry(
                    "foo-1.0-py3-none-any.whl",
                    attestations=[inline_attestation(PUBLISH_PREDICATE)],
                )
            ]
        ),
    )
    install_verifier(
        monkeypatch,
        make_verifier(wheel, "foo-1.0-py3-none-any.whl", predicate=PUBLISH_PREDICATE),
    )

    code = run_attest([str(wheel)])

    out, _ = capsys.readouterr()
    assert code == 0
    assert f"verified {wheel} (pypi-publish)" in out
    assert run_attest([str(wheel)], require_attestation=True) == 0


def test_strict_rejects_pypi_publish_only(tmp_path, capsys, monkeypatch, transport):
    wheel = write_wheel(tmp_path)
    transport.add(
        index_url("foo"),
        index_document(
            [
                file_entry(
                    "foo-1.0-py3-none-any.whl",
                    attestations=[inline_attestation(PUBLISH_PREDICATE)],
                )
            ]
        ),
    )
    install_verifier(
        monkeypatch,
        make_verifier(wheel, "foo-1.0-py3-none-any.whl", predicate=PUBLISH_PREDICATE),
    )

    code = run_attest([str(wheel)], strict=True)

    out, _ = capsys.readouterr()
    assert code == 1
    assert "unverified" in out
    assert "no verified SLSA provenance attestation" in out


def test_strict_accepts_verified_slsa_provenance(
    tmp_path, capsys, monkeypatch, transport
):
    wheel = write_wheel(tmp_path)
    transport.add(
        index_url("foo"),
        index_document(
            [
                file_entry(
                    "foo-1.0-py3-none-any.whl",
                    attestations=[inline_attestation(SLSA_PREDICATE)],
                )
            ]
        ),
    )
    install_verifier(monkeypatch, make_verifier(wheel, "foo-1.0-py3-none-any.whl"))

    code = run_attest([str(wheel)], strict=True)

    out, _ = capsys.readouterr()
    assert code == 0
    assert f"verified {wheel} (slsa-provenance)" in out


# ---------------------------------------------------------------------------
# Absent cases
# ---------------------------------------------------------------------------


def test_absent_project_not_on_index(tmp_path, capsys, transport):
    wheel = write_wheel(tmp_path)
    transport.add(index_url("foo"), http_error(index_url("foo"), 404))

    code = run_attest([str(wheel)])

    out, err = capsys.readouterr()
    assert code == 0
    assert f"absent {wheel}" in out
    assert "project not on" in out
    assert "0 verified, 1 absent, 0 unverified" in err


def test_absent_project_not_on_index_strict(tmp_path, capsys, transport):
    wheel = write_wheel(tmp_path)
    transport.add(index_url("foo"), http_error(index_url("foo"), 404))

    code = run_attest([str(wheel)], strict=True)

    assert code == 1


def test_absent_file_not_listed_on_index(tmp_path, capsys, transport):
    wheel = write_wheel(tmp_path)
    transport.add(
        index_url("foo"),
        index_document([file_entry("other-1.0-py3-none-any.whl")]),
    )

    code = run_attest([str(wheel)])

    out, _ = capsys.readouterr()
    assert code == 0
    assert f"absent {wheel}" in out
    assert "file not on" in out


def test_absent_file_with_no_attestations(tmp_path, capsys, transport):
    wheel = write_wheel(tmp_path)
    transport.add(
        index_url("foo"),
        index_document([file_entry("foo-1.0-py3-none-any.whl", attestations=[])]),
    )

    code = run_attest([str(wheel)])

    out, _ = capsys.readouterr()
    assert code == 0
    assert f"absent {wheel}" in out
    assert "no attestations published" in out


def test_absent_file_with_no_attestations_strict(tmp_path, capsys, transport):
    wheel = write_wheel(tmp_path)
    transport.add(
        index_url("foo"),
        index_document([file_entry("foo-1.0-py3-none-any.whl", attestations=[])]),
    )

    code = run_attest([str(wheel)], strict=True)

    assert code == 1


def test_absent_file_with_empty_inline_attestations_key(tmp_path, capsys, transport):
    wheel = write_wheel(tmp_path)
    entry = {"filename": "foo-1.0-py3-none-any.whl"}  # no attestations/provenance keys
    transport.add(index_url("foo"), index_document([entry]))

    code = run_attest([str(wheel)])

    out, _ = capsys.readouterr()
    assert code == 0
    assert f"absent {wheel}" in out


# ---------------------------------------------------------------------------
# Unverified cases
# ---------------------------------------------------------------------------


def test_wrong_publisher_identity(tmp_path, capsys, monkeypatch, transport):
    wheel = write_wheel(tmp_path)
    transport.add(
        index_url("foo"),
        index_document(
            [file_entry("foo-1.0-py3-none-any.whl", attestations=[inline_attestation()])]
        ),
    )
    verifier = make_verifier(
        wheel,
        "foo-1.0-py3-none-any.whl",
        policy_check=lambda policy: policy._identity == "https://expected.example.test/",
    )
    install_verifier(monkeypatch, verifier)

    code = run_attest([str(wheel)], publisher="https://not-the-expected.example.test/")

    out, _ = capsys.readouterr()
    assert code == 0  # not strict: verified files reported, exit 0
    assert f"unverified {wheel}" in out
    assert len(verifier.calls) == 1
    policy = verifier.calls[0][1]
    assert policy._identity == "https://not-the-expected.example.test/"


def test_wrong_publisher_identity_strict(tmp_path, capsys, monkeypatch, transport):
    wheel = write_wheel(tmp_path)
    transport.add(
        index_url("foo"),
        index_document(
            [file_entry("foo-1.0-py3-none-any.whl", attestations=[inline_attestation()])]
        ),
    )
    install_verifier(
        monkeypatch,
        make_verifier(
            wheel,
            "foo-1.0-py3-none-any.whl",
            policy_check=lambda policy: False,
        ),
    )

    code = run_attest([str(wheel)], strict=True)

    out, _ = capsys.readouterr()
    assert code == 1
    assert f"unverified {wheel}" in out


def test_statement_subject_mismatch_is_unverified(
    tmp_path, capsys, monkeypatch, transport
):
    wheel = write_wheel(tmp_path)
    transport.add(
        index_url("foo"),
        index_document(
            [file_entry("foo-1.0-py3-none-any.whl", attestations=[inline_attestation()])]
        ),
    )
    wrong_sha = "0" * 64
    verifier = FakeVerifier(filename="foo-1.0-py3-none-any.whl", sha256=wrong_sha)
    install_verifier(monkeypatch, verifier)

    code = run_attest([str(wheel)])

    out, _ = capsys.readouterr()
    assert code == 0
    assert f"unverified {wheel}" in out
    assert "subject" in out


def test_unverifiable_attestation_shape_is_unverified(
    tmp_path, capsys, monkeypatch, transport
):
    wheel = write_wheel(tmp_path)
    install_verifier(monkeypatch, make_verifier(wheel, "foo-1.0-py3-none-any.whl"))
    transport.add(
        index_url("foo"),
        index_document(
            [
                file_entry(
                    "foo-1.0-py3-none-any.whl",
                    attestations=[{"predicateType": SLSA_PREDICATE}],
                )
            ]
        ),
    )

    code = run_attest([str(wheel)])

    out, _ = capsys.readouterr()
    assert code == 0
    assert f"unverified {wheel}" in out
    assert "invalid bundle" in out


# ---------------------------------------------------------------------------
# Network / usage errors (exit 2)
# ---------------------------------------------------------------------------


def test_network_timeout_exits_2(tmp_path, capsys, transport):
    wheel = write_wheel(tmp_path)
    transport.add(index_url("foo"), urllib.error.URLError("timed out"))

    code = run_attest([str(wheel)])

    _, err = capsys.readouterr()
    assert code == 2
    assert "timed out" in err
    assert transport.requests == [index_url("foo"), index_url("foo")]  # MAX_ATTEMPTS


@pytest.mark.parametrize("status", [429, 500, 502, 503, 504])
def test_retryable_http_errors_exhaust_retries(tmp_path, capsys, transport, status):
    wheel = write_wheel(tmp_path)
    url = index_url("foo")
    transport.add(url, [http_error(url, status), http_error(url, status)])

    code = run_attest([str(wheel)])

    _, err = capsys.readouterr()
    assert code == 2
    assert transport.requests == [url, url]


def test_retryable_http_error_recovers(tmp_path, capsys, monkeypatch, transport):
    wheel = write_wheel(tmp_path)
    url = index_url("foo")
    transport.add(
        url,
        [
            http_error(url, 500),
            index_document(
                [
                    file_entry(
                        "foo-1.0-py3-none-any.whl", attestations=[inline_attestation()]
                    )
                ]
            ),
        ],
    )
    install_verifier(monkeypatch, make_verifier(wheel, "foo-1.0-py3-none-any.whl"))

    code = run_attest([str(wheel)])

    assert code == 0
    assert transport.requests == [url, url]


def test_invalid_json_index_response_exits_2(tmp_path, capsys, transport):
    wheel = write_wheel(tmp_path)
    transport.add(index_url("foo"), b"<html>not json</html>")

    code = run_attest([str(wheel)])

    _, err = capsys.readouterr()
    assert code == 2
    assert "invalid JSON" in " ".join(err.split())


def test_missing_publisher_exits_2(tmp_path, capsys):
    wheel = write_wheel(tmp_path)

    code = run_attest([str(wheel)], publisher=None)

    _, err = capsys.readouterr()
    assert code == 2
    assert "--publisher" in err


def test_no_paths_exits_2(capsys):
    code = run_attest([])

    _, err = capsys.readouterr()
    assert code == 2
    assert "at least one PATH is required" in err


def test_nonexistent_file_exits_2(tmp_path, capsys):
    missing = tmp_path / "does-not-exist-1.0-py3-none-any.whl"

    code = run_attest([str(missing)])

    _, err = capsys.readouterr()
    assert code == 2
    assert "no such file" in " ".join(err.split())


def test_non_http_repository_exits_2(tmp_path, capsys):
    wheel = write_wheel(tmp_path)

    code = run_attest([str(wheel)], repository="ftp://index.example.test/simple")

    _, err = capsys.readouterr()
    assert code == 2
    assert "http(s)" in err


# ---------------------------------------------------------------------------
# Filename parsing
# ---------------------------------------------------------------------------


def test_wheel_filename_maps_to_normalized_project(
    tmp_path, capsys, monkeypatch, transport
):
    wheel = tmp_path / "Foo_Bar-1.0-py3-none-any.whl"
    wheel.write_bytes(b"wheel")
    transport.add(index_url("foo-bar"), http_error(index_url("foo-bar"), 404))

    code = run_attest([str(wheel)])

    assert code == 0
    assert transport.requests == [index_url("foo-bar")]


def test_sdist_filename_maps_to_normalized_project(
    tmp_path, capsys, monkeypatch, transport
):
    sdist = tmp_path / "Foo_Bar-1.0.tar.gz"
    sdist.write_bytes(b"sdist")
    transport.add(index_url("foo-bar"), http_error(index_url("foo-bar"), 404))

    code = run_attest([str(sdist)])

    assert code == 0
    assert transport.requests == [index_url("foo-bar")]


def test_unparseable_filename_is_unverified(tmp_path, capsys, transport):
    weird = tmp_path / "foo.bin"
    weird.write_bytes(b"mystery bytes")

    code = run_attest([str(weird)])

    out, _ = capsys.readouterr()
    assert code == 0
    assert f"unverified {weird}" in out
    assert "unparseable filename" in out
    assert transport.requests == []


def test_unparseable_filename_strict_exits_1(tmp_path, capsys):
    weird = tmp_path / "not-a-package.bin"
    weird.write_bytes(b"mystery bytes")

    code = run_attest([str(weird)], strict=True)

    assert code == 1


# ---------------------------------------------------------------------------
# Multiple files, mixed results
# ---------------------------------------------------------------------------


def test_mixed_results_reported_per_file(tmp_path, capsys, monkeypatch, transport):
    wheel = write_wheel(tmp_path)
    sdist = write_sdist(tmp_path)
    transport.add(
        index_url("foo"),
        index_document(
            [file_entry("foo-1.0-py3-none-any.whl", attestations=[inline_attestation()])]
        ),
    )
    install_verifier(monkeypatch, make_verifier(wheel, "foo-1.0-py3-none-any.whl"))

    code = run_attest([str(wheel), str(sdist)])

    out, err = capsys.readouterr()
    assert code == 0
    assert f"verified {wheel}" in out
    assert f"absent {sdist}" in out
    assert "1 verified, 1 absent, 0 unverified" in err


def test_mixed_results_strict_exits_1(tmp_path, capsys, monkeypatch, transport):
    wheel = write_wheel(tmp_path)
    sdist = write_sdist(tmp_path)
    transport.add(
        index_url("foo"),
        index_document(
            [file_entry("foo-1.0-py3-none-any.whl", attestations=[inline_attestation()])]
        ),
    )
    install_verifier(monkeypatch, make_verifier(wheel, "foo-1.0-py3-none-any.whl"))

    code = run_attest([str(wheel), str(sdist)], strict=True)

    assert code == 1


class DualSubjectVerifier:
    """Verifier whose statement names both files, so one shared verifier works."""

    def __init__(self, wheel, sdist):
        self.subjects = [
            {"name": "foo-1.0-py3-none-any.whl", "digest": {"sha256": sha256_hex(wheel)}},
            {"name": "foo-1.0.tar.gz", "digest": {"sha256": sha256_hex(sdist)}},
        ]

    def verify_dsse(self, bundle, policy):
        payload = json.dumps(
            {"predicateType": SLSA_PREDICATE, "subject": self.subjects}
        ).encode("utf-8")
        return "application/vnd.in-toto+json", payload


def test_shared_index_document_is_fetched_once(tmp_path, capsys, monkeypatch, transport):
    wheel = write_wheel(tmp_path)
    sdist = write_sdist(tmp_path)
    transport.add(
        index_url("foo"),
        index_document(
            [
                file_entry(
                    "foo-1.0-py3-none-any.whl", attestations=[inline_attestation()]
                ),
                file_entry("foo-1.0.tar.gz", attestations=[inline_attestation()]),
            ]
        ),
    )
    monkeypatch.setattr(
        attest, "_get_verifier", lambda: DualSubjectVerifier(wheel, sdist)
    )

    code = run_attest([str(wheel), str(sdist)])

    assert code == 0
    assert transport.requests == [index_url("foo")]


# ---------------------------------------------------------------------------
# Sentinel token hygiene: secrets must never reach the output
# ---------------------------------------------------------------------------


def test_sentinel_in_bundle_never_printed(tmp_path, capsys, monkeypatch, transport):
    wheel = write_wheel(tmp_path)
    bundle_with_secret = {"mediaType": "fake", "token": SENTINEL}
    transport.add(
        index_url("foo"),
        index_document(
            [
                file_entry(
                    "foo-1.0-py3-none-any.whl",
                    attestations=[inline_attestation(bundle=bundle_with_secret)],
                )
            ]
        ),
    )
    install_verifier(monkeypatch, make_verifier(wheel, "foo-1.0-py3-none-any.whl"))

    code = run_attest([str(wheel)])

    out, err = capsys.readouterr()
    assert code == 0
    assert SENTINEL not in out
    assert SENTINEL not in err


def test_sentinel_in_provenance_url_never_printed(
    tmp_path, capsys, monkeypatch, transport
):
    sdist = write_sdist(tmp_path)
    provenance_url = f"https://provenance.example.test/attest/abc123?token={SENTINEL}"
    transport.add(
        index_url("foo"),
        index_document([file_entry("foo-1.0.tar.gz", provenance=provenance_url)]),
    )
    transport.add(provenance_url, provenance_document())
    install_verifier(monkeypatch, make_verifier(sdist, "foo-1.0.tar.gz"))

    code = run_attest([str(sdist)])

    out, err = capsys.readouterr()
    assert code == 0
    assert SENTINEL not in out
    assert SENTINEL not in err


def test_sentinel_in_provenance_url_never_printed_on_fetch_error(
    tmp_path, capsys, transport
):
    """A provenance URL carrying a token must not leak into stderr on failure.

    Known limitation of pipenv/routines/attest.py: ``_fetch_bytes`` embeds the
    full URL in ``AttestError`` messages, so a failing fetch of a
    token-bearing provenance URL prints the token. The test documents the
    required behaviour once fixed.
    """
    sdist = write_sdist(tmp_path)
    provenance_url = f"https://provenance.example.test/attest/abc123?token={SENTINEL}"
    transport.add(
        index_url("foo"),
        index_document([file_entry("foo-1.0.tar.gz", provenance=provenance_url)]),
    )
    transport.add(provenance_url, urllib.error.URLError("connection refused"))

    code = run_attest([str(sdist)])

    out, err = capsys.readouterr()
    assert code == 2
    assert SENTINEL not in out
    assert SENTINEL not in err


# ---------------------------------------------------------------------------
# Path handling (pathlib-safe; no platform-specific path separators)
# ---------------------------------------------------------------------------


def test_paths_with_spaces_and_relative_components(tmp_path, capsys, transport):
    nested = tmp_path / "dir with spaces"
    nested.mkdir()
    wheel = nested / "foo-1.0-py3-none-any.whl"
    wheel.write_bytes(b"wheel bytes")
    transport.add(index_url("foo"), http_error(index_url("foo"), 404))

    code = run_attest([str(wheel)])

    out, _ = capsys.readouterr()
    assert code == 0
    assert str(wheel) in out


def test_path_to_directory_is_rejected(tmp_path, capsys, transport):
    directory = tmp_path / "foo-1.0-py3-none-any.whl"
    directory.mkdir()

    code = run_attest([str(directory)])

    _, err = capsys.readouterr()
    assert code == 2
    assert "no such file" in " ".join(err.split())


# ---------------------------------------------------------------------------
# Header handling
# ---------------------------------------------------------------------------


def test_accept_headers_sent_for_index_and_provenance(
    tmp_path, capsys, monkeypatch, transport
):
    sdist = write_sdist(tmp_path)
    provenance_url = "https://provenance.example.test/attest/abc123"
    transport.add(
        index_url("foo"),
        index_document([file_entry("foo-1.0.tar.gz", provenance=provenance_url)]),
    )
    transport.add(provenance_url, provenance_document())
    install_verifier(monkeypatch, make_verifier(sdist, "foo-1.0.tar.gz"))

    headers = {}

    real_transport_call = transport.__call__

    def recording(request, timeout=None):
        headers[request.full_url] = {k.lower(): v for k, v in request.header_items()}
        return real_transport_call(request, timeout=timeout)

    monkeypatch.setattr(urllib.request, "urlopen", recording)

    code = run_attest([str(sdist)])

    assert code == 0
    assert headers[index_url("foo")]["accept"] == "application/vnd.pypi.simple.v1+json"
    assert headers[provenance_url]["accept"] == "application/json"


def test_attest_missing_extra_exits_before_network(
    tmp_path, capsys, monkeypatch, transport
):
    monkeypatch.setattr(attest, "find_spec", lambda name: None)
    assert run_attest([str(write_wheel(tmp_path))]) == 2
    assert "pipenv[attest]" in capsys.readouterr().err
    assert transport.requests == []


def test_attest_json_enforces_publisher(tmp_path, capsys, transport):
    wheel = write_wheel(tmp_path)
    transport.add(index_url("foo"), http_error(index_url("foo"), 404))
    assert run_attest([str(wheel)], require_attestation=True, json_output=True) == 1
    report = json.loads(capsys.readouterr().out)
    assert report["schema_version"] == 1
    assert report["files"][0]["path"] == str(wheel)
    assert report["counts"]["absent"] == 1


# ---------------------------------------------------------------------------
# Locked attestation-identities & GitHub / GitLab verification (GH-7069)
# ---------------------------------------------------------------------------


def _der_utf8(text: str) -> bytes:
    encoded = text.encode("utf-8")
    length = len(encoded)
    if length < 0x80:
        header = bytes([0x0C, length])
    else:
        len_bytes = length.to_bytes((length.bit_length() + 7) // 8, "big")
        header = bytes([0x0C, 0x80 | len(len_bytes)]) + len_bytes
    return header + encoded


def _make_fulcio_cert(
    *,
    san_uri: str,
    issuer: str,
    source_repo_uri: str | None = None,
    build_config_uri: str | None = None,
    source_repo_ref: str | None = None,
    source_repo_digest: str | None = None,
    build_trigger: str | None = None,
):
    """Build a real X.509 certificate carrying Fulcio OIDC extensions."""
    import datetime

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID
    from sigstore.verify import policy

    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "sigstore-test")])
    now = datetime.datetime.now(datetime.UTC)
    builder = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=5))
        .not_valid_after(now + datetime.timedelta(minutes=5))
        .add_extension(
            x509.SubjectAlternativeName([x509.UniformResourceIdentifier(san_uri)]),
            critical=False,
        )
        .add_extension(
            x509.UnrecognizedExtension(policy.OIDCIssuer.oid, issuer.encode("utf-8")),
            critical=False,
        )
        .add_extension(
            x509.UnrecognizedExtension(policy.OIDCIssuerV2.oid, _der_utf8(issuer)),
            critical=False,
        )
    )
    if source_repo_uri is not None:
        builder = builder.add_extension(
            x509.UnrecognizedExtension(
                policy.OIDCSourceRepositoryURI.oid, _der_utf8(source_repo_uri)
            ),
            critical=False,
        )
    if build_config_uri is not None:
        builder = builder.add_extension(
            x509.UnrecognizedExtension(
                policy.OIDCBuildConfigURI.oid, _der_utf8(build_config_uri)
            ),
            critical=False,
        )
    if source_repo_ref is not None:
        builder = builder.add_extension(
            x509.UnrecognizedExtension(
                policy.OIDCSourceRepositoryRef.oid, _der_utf8(source_repo_ref)
            ),
            critical=False,
        )
    if source_repo_digest is not None:
        builder = builder.add_extension(
            x509.UnrecognizedExtension(
                policy.OIDCSourceRepositoryDigest.oid, _der_utf8(source_repo_digest)
            ),
            critical=False,
        )
    if build_trigger is not None:
        builder = builder.add_extension(
            x509.UnrecognizedExtension(
                policy.OIDCBuildTrigger.oid, _der_utf8(build_trigger)
            ),
            critical=False,
        )
    return builder.sign(key, hashes.SHA256())


class CertVerifier:
    """Verifier that runs the real sigstore ``policy.verify(cert)`` check."""

    def __init__(self, *, cert, filename, sha256, predicate=SLSA_PREDICATE):
        self.cert = cert
        self.filename = filename
        self.sha256 = sha256
        self.predicate = predicate
        self.policies = []

    def verify_dsse(self, bundle, policy):
        self.policies.append(policy)
        policy.verify(self.cert)
        payload = json.dumps(
            {
                "predicateType": self.predicate,
                "subject": [
                    {
                        "name": self.filename,
                        "digest": {"sha256": self.sha256},
                    }
                ],
            }
        ).encode("utf-8")
        return "application/vnd.in-toto+json", payload


def _write_pylock(tmp_path, content: str, filename: str = "pylock.toml") -> Path:
    path = tmp_path / filename
    path.write_text(content, encoding="utf-8")
    return path


def _setup_single_wheel_index(transport, wheel_name="foo-1.0-py3-none-any.whl"):
    transport.add(
        index_url("foo"),
        index_document([file_entry(wheel_name, attestations=[inline_attestation()])]),
    )


def test_locked_github_identity_verified_by_ref_and_digest(
    tmp_path, capsys, monkeypatch, transport
):
    wheel = write_wheel(tmp_path)
    pylock = _write_pylock(
        tmp_path,
        """
lock-version = "1.0"
created-by = "pipenv"

[[packages]]
name = "foo"
version = "1.0"

[[packages.wheels]]
name = "foo-1.0-py3-none-any.whl"

[[packages.attestation-identities]]
kind = "GitHub"
repository = "example/repo"
workflow = "release.yml"
""",
    )
    _setup_single_wheel_index(transport)

    # Matching via Source Repository Ref
    ref_uri = (
        "https://github.com/example/repo/.github/workflows/release.yml@refs/tags/v1.0"
    )
    cert_ref = _make_fulcio_cert(
        san_uri=ref_uri,
        issuer="https://token.actions.githubusercontent.com",
        source_repo_uri="https://github.com/example/repo",
        build_config_uri=ref_uri,
        source_repo_ref="refs/tags/v1.0",
        build_trigger="release",
    )
    install_verifier(
        monkeypatch,
        CertVerifier(cert=cert_ref, filename=wheel.name, sha256=sha256_hex(wheel)),
    )
    code = run_attest(
        [str(wheel)],
        publisher=None,
        lockfile=str(pylock),
        require_attestation=True,
    )
    out, _ = capsys.readouterr()
    assert code == 0
    assert f"verified {wheel} (slsa-provenance)" in out

    # Matching via Source Repository Digest (commit SHA)
    sha = "a" * 40
    sha_uri = f"https://github.com/example/repo/.github/workflows/release.yml@{sha}"
    cert_sha = _make_fulcio_cert(
        san_uri=sha_uri,
        issuer="https://token.actions.githubusercontent.com",
        source_repo_uri="https://github.com/example/repo",
        build_config_uri=sha_uri,
        source_repo_digest=sha,
        build_trigger="workflow_dispatch",
    )
    install_verifier(
        monkeypatch,
        CertVerifier(cert=cert_sha, filename=wheel.name, sha256=sha256_hex(wheel)),
    )
    code = run_attest(
        [str(wheel)],
        publisher=None,
        lockfile=str(pylock),
        require_attestation=True,
    )
    assert code == 0


@pytest.mark.parametrize(
    "cert_kwargs",
    [
        # Wrong issuer
        {
            "issuer": "https://gitlab.com",
            "source_repo_uri": "https://github.com/example/repo",
            "build_config_uri": "https://github.com/example/repo/.github/workflows/release.yml@refs/tags/v1.0",
            "source_repo_ref": "refs/tags/v1.0",
        },
        # Wrong repository
        {
            "issuer": "https://token.actions.githubusercontent.com",
            "source_repo_uri": "https://github.com/evil/repo",
            "build_config_uri": "https://github.com/evil/repo/.github/workflows/release.yml@refs/tags/v1.0",
            "source_repo_ref": "refs/tags/v1.0",
        },
        # Wrong workflow
        {
            "issuer": "https://token.actions.githubusercontent.com",
            "source_repo_uri": "https://github.com/example/repo",
            "build_config_uri": "https://github.com/example/repo/.github/workflows/other.yml@refs/tags/v1.0",
            "source_repo_ref": "refs/tags/v1.0",
        },
        # Forbidden GitHub trigger
        {
            "issuer": "https://token.actions.githubusercontent.com",
            "source_repo_uri": "https://github.com/example/repo",
            "build_config_uri": "https://github.com/example/repo/.github/workflows/release.yml@refs/tags/v1.0",
            "source_repo_ref": "refs/tags/v1.0",
            "build_trigger": "pull_request_target",
        },
    ],
    ids=["wrong-issuer", "wrong-repo", "wrong-workflow", "forbidden-trigger"],
)
def test_locked_github_identity_mismatches_unverified(
    tmp_path, capsys, monkeypatch, transport, cert_kwargs
):
    wheel = write_wheel(tmp_path)
    pylock = _write_pylock(
        tmp_path,
        """
lock-version = "1.0"
created-by = "pipenv"

[[packages]]
name = "foo"
version = "1.0"

[[packages.attestation-identities]]
kind = "GitHub"
repository = "example/repo"
workflow = "release.yml"
""",
    )
    _setup_single_wheel_index(transport)
    cert = _make_fulcio_cert(
        san_uri=cert_kwargs["build_config_uri"],
        **cert_kwargs,
    )
    install_verifier(
        monkeypatch,
        CertVerifier(cert=cert, filename=wheel.name, sha256=sha256_hex(wheel)),
    )

    code = run_attest(
        [str(wheel)],
        publisher=None,
        lockfile=str(pylock),
        require_attestation=True,
    )
    out, _ = capsys.readouterr()
    assert code == 1
    assert f"unverified {wheel}" in out


def test_locked_gitlab_identity_verified_by_ref_and_digest(
    tmp_path, capsys, monkeypatch, transport
):
    wheel = write_wheel(tmp_path)
    pylock = _write_pylock(
        tmp_path,
        """
lock-version = "1.0"
created-by = "pipenv"

[[packages]]
name = "foo"
version = "1.0"

[[packages.attestation-identities]]
kind = "GitLab"
repository = "group/sub/demo"
workflow_filepath = "ci/release.yml"
""",
    )
    _setup_single_wheel_index(transport)

    ref_uri = "https://gitlab.com/group/sub/demo//ci/release.yml@refs/tags/v1.0"
    cert_ref = _make_fulcio_cert(
        san_uri=ref_uri,
        issuer="https://gitlab.com",
        source_repo_uri="https://gitlab.com/group/sub/demo",
        build_config_uri=ref_uri,
        source_repo_ref="refs/tags/v1.0",
    )
    install_verifier(
        monkeypatch,
        CertVerifier(cert=cert_ref, filename=wheel.name, sha256=sha256_hex(wheel)),
    )
    code = run_attest(
        [str(wheel)],
        publisher=None,
        lockfile=str(pylock),
        require_attestation=True,
    )
    out, _ = capsys.readouterr()
    assert code == 0
    assert f"verified {wheel} (slsa-provenance)" in out

    sha = "b" * 40
    sha_uri = f"https://gitlab.com/group/sub/demo//ci/release.yml@{sha}"
    cert_sha = _make_fulcio_cert(
        san_uri=sha_uri,
        issuer="https://gitlab.com",
        source_repo_uri="https://gitlab.com/group/sub/demo",
        build_config_uri=sha_uri,
        source_repo_digest=sha,
    )
    install_verifier(
        monkeypatch,
        CertVerifier(cert=cert_sha, filename=wheel.name, sha256=sha256_hex(wheel)),
    )
    assert (
        run_attest(
            [str(wheel)],
            publisher=None,
            lockfile=str(pylock),
            require_attestation=True,
        )
        == 0
    )


@pytest.mark.parametrize(
    "cert_kwargs",
    [
        # Wrong issuer
        {
            "issuer": "https://token.actions.githubusercontent.com",
            "source_repo_uri": "https://gitlab.com/group/demo",
            "build_config_uri": "https://gitlab.com/group/demo//.gitlab-ci.yml@refs/tags/v1.0",
            "source_repo_ref": "refs/tags/v1.0",
        },
        # Wrong repository
        {
            "issuer": "https://gitlab.com",
            "source_repo_uri": "https://gitlab.com/other/demo",
            "build_config_uri": "https://gitlab.com/other/demo//.gitlab-ci.yml@refs/tags/v1.0",
            "source_repo_ref": "refs/tags/v1.0",
        },
        # Wrong workflow_filepath
        {
            "issuer": "https://gitlab.com",
            "source_repo_uri": "https://gitlab.com/group/demo",
            "build_config_uri": "https://gitlab.com/group/demo//ci/other.yml@refs/tags/v1.0",
            "source_repo_ref": "refs/tags/v1.0",
        },
    ],
    ids=["wrong-issuer", "wrong-repo", "wrong-workflow"],
)
def test_locked_gitlab_identity_mismatches_unverified(
    tmp_path, capsys, monkeypatch, transport, cert_kwargs
):
    wheel = write_wheel(tmp_path)
    pylock = _write_pylock(
        tmp_path,
        """
lock-version = "1.0"
created-by = "pipenv"

[[packages]]
name = "foo"
version = "1.0"

[[packages.attestation-identities]]
kind = "GitLab"
repository = "group/demo"
workflow_filepath = ".gitlab-ci.yml"
""",
    )
    _setup_single_wheel_index(transport)
    cert = _make_fulcio_cert(
        san_uri=cert_kwargs["build_config_uri"],
        **cert_kwargs,
    )
    install_verifier(
        monkeypatch,
        CertVerifier(cert=cert, filename=wheel.name, sha256=sha256_hex(wheel)),
    )

    code = run_attest(
        [str(wheel)],
        publisher=None,
        lockfile=str(pylock),
        require_attestation=True,
    )
    out, _ = capsys.readouterr()
    assert code == 1
    assert f"unverified {wheel}" in out


def test_explicit_gitlab_publisher_uri_exact_match_and_issuer(
    tmp_path, capsys, monkeypatch, transport
):
    wheel = write_wheel(tmp_path)
    _setup_single_wheel_index(transport)
    gitlab_uri = "https://gitlab.com/group/demo//.gitlab-ci.yml@refs/tags/v1.0"

    # Matching GitLab URI + GitLab issuer succeeds
    cert_ok = _make_fulcio_cert(san_uri=gitlab_uri, issuer="https://gitlab.com")
    install_verifier(
        monkeypatch,
        CertVerifier(cert=cert_ok, filename=wheel.name, sha256=sha256_hex(wheel)),
    )
    code = run_attest([str(wheel)], publisher=gitlab_uri, require_attestation=True)
    out, _ = capsys.readouterr()
    assert code == 0
    assert f"verified {wheel} (slsa-provenance)" in out

    # Wrong issuer (GitHub) fails even if SAN matches
    cert_wrong_issuer = _make_fulcio_cert(
        san_uri=gitlab_uri, issuer="https://token.actions.githubusercontent.com"
    )
    install_verifier(
        monkeypatch,
        CertVerifier(
            cert=cert_wrong_issuer,
            filename=wheel.name,
            sha256=sha256_hex(wheel),
        ),
    )
    assert run_attest([str(wheel)], publisher=gitlab_uri, require_attestation=True) == 1

    # Different ref fails exact match
    cert_wrong_ref = _make_fulcio_cert(
        san_uri="https://gitlab.com/group/demo//.gitlab-ci.yml@refs/heads/main",
        issuer="https://gitlab.com",
    )
    install_verifier(
        monkeypatch,
        CertVerifier(cert=cert_wrong_ref, filename=wheel.name, sha256=sha256_hex(wheel)),
    )
    assert run_attest([str(wheel)], publisher=gitlab_uri, require_attestation=True) == 1


def test_explicit_publisher_overrides_locked_identity(
    tmp_path, capsys, monkeypatch, transport
):
    wheel = write_wheel(tmp_path)
    pylock = _write_pylock(
        tmp_path,
        """
lock-version = "1.0"
created-by = "pipenv"

[[packages]]
name = "foo"
version = "1.0"

[[packages.attestation-identities]]
kind = "GitHub"
repository = "locked-org/repo"
workflow = "release.yml"
""",
    )
    _setup_single_wheel_index(transport)

    # Case 1: cert matches explicit --publisher, NOT the locked identity -> verified
    explicit_uri = (
        "https://github.com/override-org/repo/.github/workflows/deploy.yml@refs/tags/v1.0"
    )
    cert_override = _make_fulcio_cert(
        san_uri=explicit_uri,
        issuer="https://token.actions.githubusercontent.com",
    )
    install_verifier(
        monkeypatch,
        CertVerifier(cert=cert_override, filename=wheel.name, sha256=sha256_hex(wheel)),
    )
    assert (
        run_attest(
            [str(wheel)],
            publisher=explicit_uri,
            lockfile=str(pylock),
            require_attestation=True,
        )
        == 0
    )

    # Case 2: cert matches locked identity, NOT explicit --publisher -> unverified
    locked_uri = (
        "https://github.com/locked-org/repo/.github/workflows/release.yml@refs/tags/v1.0"
    )
    cert_locked = _make_fulcio_cert(
        san_uri=locked_uri,
        issuer="https://token.actions.githubusercontent.com",
        source_repo_uri="https://github.com/locked-org/repo",
        build_config_uri=locked_uri,
        source_repo_ref="refs/tags/v1.0",
    )
    install_verifier(
        monkeypatch,
        CertVerifier(cert=cert_locked, filename=wheel.name, sha256=sha256_hex(wheel)),
    )
    code = run_attest(
        [str(wheel)],
        publisher=explicit_uri,
        lockfile=str(pylock),
        require_attestation=True,
    )
    out, _ = capsys.readouterr()
    assert code == 1
    assert f"unverified {wheel}" in out


def test_unsupported_locked_publisher_kind_reported_not_verified(
    tmp_path, capsys, transport
):
    wheel = write_wheel(tmp_path)
    pylock = _write_pylock(
        tmp_path,
        """
lock-version = "1.0"
created-by = "pipenv"

[[packages]]
name = "foo"
version = "1.0"

[[packages.attestation-identities]]
kind = "Google"
email = "release-bot@example.com"
""",
    )
    _setup_single_wheel_index(transport)

    code = run_attest(
        [str(wheel)],
        publisher=None,
        lockfile=str(pylock),
        require_attestation=True,
    )
    out, _ = capsys.readouterr()
    assert code == 1
    assert f"unverified {wheel}" in out
    assert "Google" in out
    assert "unsupported" in out.lower()


def test_locked_package_without_identities_or_missing_is_unverified(
    tmp_path, capsys, transport
):
    wheel = write_wheel(tmp_path)
    pylock = _write_pylock(
        tmp_path,
        """
lock-version = "1.0"
created-by = "pipenv"

[[packages]]
name = "foo"
version = "1.0"
""",
    )
    _setup_single_wheel_index(transport)

    code = run_attest(
        [str(wheel)],
        publisher=None,
        lockfile=str(pylock),
        require_attestation=True,
    )
    out, _ = capsys.readouterr()
    assert code == 1
    assert f"unverified {wheel}" in out
    assert "attestation-identities" in out

    # Package missing from lockfile
    other = tmp_path / "bar-2.0-py3-none-any.whl"
    other.write_bytes(b"bar bytes")
    code2 = run_attest(
        [str(other)],
        publisher=None,
        lockfile=str(pylock),
        require_attestation=True,
    )
    out2, _ = capsys.readouterr()
    assert code2 == 1
    assert f"unverified {other}" in out2
    assert "not found" in out2


def test_locked_identity_discovers_project_pylock_and_selects_matching_entry(
    tmp_path, capsys, monkeypatch, transport
):
    from pipenv.project import Project

    wheel = write_wheel(tmp_path)
    (tmp_path / "Pipfile").write_text('[packages]\nfoo = "*"\n', encoding="utf-8")
    _write_pylock(
        tmp_path,
        f"""
lock-version = "1.0"
created-by = "pipenv"

[[packages]]
name = "foo"
version = "2.0"

[[packages.attestation-identities]]
kind = "GitHub"
repository = "other/repo"
workflow = "wrong.yml"

[[packages]]
name = "foo"
version = "1.0"

[[packages.wheels]]
name = "foo-1.0-py3-none-any.whl"
hashes = {{ sha256 = "{sha256_hex(wheel)}" }}

[[packages.attestation-identities]]
kind = "GitHub"
repository = "example/repo"
workflow = "release.yml"
""",
    )
    _setup_single_wheel_index(transport)

    ref_uri = (
        "https://github.com/example/repo/.github/workflows/release.yml@refs/tags/v1.0"
    )
    cert = _make_fulcio_cert(
        san_uri=ref_uri,
        issuer="https://token.actions.githubusercontent.com",
        source_repo_uri="https://github.com/example/repo",
        build_config_uri=ref_uri,
        source_repo_ref="refs/tags/v1.0",
    )
    install_verifier(
        monkeypatch,
        CertVerifier(cert=cert, filename=wheel.name, sha256=sha256_hex(wheel)),
    )

    monkeypatch.chdir(tmp_path)
    project = Project()
    code = run_attest(
        [str(wheel)],
        publisher=None,
        project=project,
        require_attestation=True,
    )
    out, _ = capsys.readouterr()
    assert code == 0
    assert f"verified {wheel} (slsa-provenance)" in out


def test_invalid_lockfile_exits_2(tmp_path, capsys):
    wheel = write_wheel(tmp_path)
    missing_lock = tmp_path / "missing-pylock.toml"

    code = run_attest([str(wheel)], publisher=None, lockfile=str(missing_lock))
    _, err = capsys.readouterr()
    assert code == 2
    assert "pylock" in err.lower() or "lock" in err.lower()


def test_multiple_locked_identities_any_supported_match_verifies(
    tmp_path, capsys, monkeypatch, transport
):
    wheel = write_wheel(tmp_path)
    pylock = _write_pylock(
        tmp_path,
        """
lock-version = "1.0"
created-by = "pipenv"

[[packages]]
name = "foo"
version = "1.0"

[[packages.attestation-identities]]
kind = "Google"
email = "release-bot@example.com"

[[packages.attestation-identities]]
kind = "GitHub"
repository = "example/repo"
workflow = "release.yml"

[[packages.attestation-identities]]
kind = "GitLab"
repository = "group/demo"
workflow_filepath = ".gitlab-ci.yml"
""",
    )
    _setup_single_wheel_index(transport)

    gitlab_uri = "https://gitlab.com/group/demo//.gitlab-ci.yml@refs/tags/v1.0"
    cert = _make_fulcio_cert(
        san_uri=gitlab_uri,
        issuer="https://gitlab.com",
        source_repo_uri="https://gitlab.com/group/demo",
        build_config_uri=gitlab_uri,
        source_repo_ref="refs/tags/v1.0",
    )
    install_verifier(
        monkeypatch,
        CertVerifier(cert=cert, filename=wheel.name, sha256=sha256_hex(wheel)),
    )

    code = run_attest(
        [str(wheel)],
        publisher=None,
        lockfile=str(pylock),
        require_attestation=True,
    )
    out, _ = capsys.readouterr()
    assert code == 0
    assert f"verified {wheel} (slsa-provenance)" in out


def test_locked_identity_rejects_cert_missing_ref_and_digest(
    tmp_path, capsys, monkeypatch, transport
):
    wheel = write_wheel(tmp_path)
    pylock = _write_pylock(
        tmp_path,
        """
lock-version = "1.0"
created-by = "pipenv"

[[packages]]
name = "foo"
version = "1.0"

[[packages.attestation-identities]]
kind = "GitHub"
repository = "example/repo"
workflow = "release.yml"
""",
    )
    _setup_single_wheel_index(transport)
    uri = "https://github.com/example/repo/.github/workflows/release.yml@refs/tags/v1.0"
    cert = _make_fulcio_cert(
        san_uri=uri,
        issuer="https://token.actions.githubusercontent.com",
        source_repo_uri="https://github.com/example/repo",
        build_config_uri=uri,
    )
    install_verifier(
        monkeypatch,
        CertVerifier(cert=cert, filename=wheel.name, sha256=sha256_hex(wheel)),
    )

    code = run_attest(
        [str(wheel)],
        publisher=None,
        lockfile=str(pylock),
        require_attestation=True,
    )
    out, _ = capsys.readouterr()
    assert code == 1
    assert f"unverified {wheel}" in out


def test_cli_attest_lockfile_option_wires_through_cmd_attest(
    tmp_path, capsys, monkeypatch, transport
):
    from pipenv.cli.command import cmd_attest
    from pipenv.cli.options import build_parser, build_state

    (tmp_path / "Pipfile").write_text("[packages]\n")
    sub = tmp_path / "sub"
    sub.mkdir()
    monkeypatch.chdir(sub)
    wheel = write_wheel(sub)
    pylock = _write_pylock(
        sub,
        """
lock-version = "1.0"
created-by = "pipenv"

[[packages]]
name = "foo"
version = "1.0"

[[packages.attestation-identities]]
kind = "GitLab"
repository = "group/demo"
workflow_filepath = ".gitlab-ci.yml"
""",
        filename="selected.toml",
    )
    (tmp_path / pylock.name).write_text(
        pylock.read_text().replace("group/demo", "group/other")
    )
    _setup_single_wheel_index(transport)

    gitlab_uri = "https://gitlab.com/group/demo//.gitlab-ci.yml@refs/tags/v1.0"
    cert = _make_fulcio_cert(
        san_uri=gitlab_uri,
        issuer="https://gitlab.com",
        source_repo_uri="https://gitlab.com/group/demo",
        build_config_uri=gitlab_uri,
        source_repo_ref="refs/tags/v1.0",
    )
    install_verifier(
        monkeypatch,
        CertVerifier(cert=cert, filename=wheel.name, sha256=sha256_hex(wheel)),
    )

    parser = build_parser()
    args = parser.parse_args(
        [
            "attest",
            wheel.name,
            "--lockfile",
            pylock.name,
            "--repository",
            REPOSITORY,
            "--require-attestation",
        ]
    )
    with pytest.raises(SystemExit) as excinfo:
        cmd_attest(args, build_state(args))
    assert excinfo.value.code == 0
    out, _ = capsys.readouterr()
    assert f"verified {wheel.name} (slsa-provenance)" in out


def test_competing_locked_publishers_excludes_conflicting_sha_and_decodes_url(
    tmp_path, capsys, monkeypatch, transport
):
    wheel = write_wheel(tmp_path)
    real_sha = sha256_hex(wheel)
    wrong_sha = "0" * 64
    pylock = _write_pylock(
        tmp_path,
        f"""
lock-version = "1.0"
created-by = "pipenv"

[[packages]]
name = "foo"
version = "1.0"

[[packages.wheels]]
name = "foo-1.0-py3-none-any.whl"
hashes = {{ sha256 = "{wrong_sha}" }}

[[packages.attestation-identities]]
kind = "GitHub"
repository = "wrong-org/repo"
workflow = "wrong.yml"

[[packages]]
name = "foo"
version = "1.0"

[[packages.wheels]]
url = "https://files.example.test/packages/%66oo-1.0-py3-none-any.whl"
hashes = {{ sha256 = "{real_sha}" }}

[[packages.attestation-identities]]
kind = "GitHub"
repository = "right-org/repo"
workflow = "release.yml"
""",
    )
    _setup_single_wheel_index(transport)

    right_uri = (
        "https://github.com/right-org/repo/.github/workflows/release.yml@refs/tags/v1.0"
    )
    cert_right = _make_fulcio_cert(
        san_uri=right_uri,
        issuer="https://token.actions.githubusercontent.com",
        source_repo_uri="https://github.com/right-org/repo",
        build_config_uri=right_uri,
        source_repo_ref="refs/tags/v1.0",
    )
    install_verifier(
        monkeypatch,
        CertVerifier(cert=cert_right, filename=wheel.name, sha256=real_sha),
    )
    code = run_attest(
        [str(wheel)],
        publisher=None,
        lockfile=str(pylock),
        require_attestation=True,
    )
    out, _ = capsys.readouterr()
    assert code == 0
    assert f"verified {wheel} (slsa-provenance)" in out

    # A certificate for the conflicting first publisher must NOT verify.
    wrong_uri = (
        "https://github.com/wrong-org/repo/.github/workflows/wrong.yml@refs/tags/v1.0"
    )
    cert_wrong = _make_fulcio_cert(
        san_uri=wrong_uri,
        issuer="https://token.actions.githubusercontent.com",
        source_repo_uri="https://github.com/wrong-org/repo",
        build_config_uri=wrong_uri,
        source_repo_ref="refs/tags/v1.0",
    )
    install_verifier(
        monkeypatch,
        CertVerifier(cert=cert_wrong, filename=wheel.name, sha256=real_sha),
    )
    code2 = run_attest(
        [str(wheel)],
        publisher=None,
        lockfile=str(pylock),
        require_attestation=True,
    )
    out2, _ = capsys.readouterr()
    assert code2 == 1
    assert f"unverified {wheel}" in out2


def test_competing_locked_publishers_digest_match_beats_filename_without_digest(
    tmp_path, capsys, monkeypatch, transport
):
    wheel = write_wheel(tmp_path)
    real_sha = sha256_hex(wheel)
    pylock = _write_pylock(
        tmp_path,
        f"""
lock-version = "1.0"
created-by = "pipenv"

[[packages]]
name = "foo"
version = "1.0"

[[packages.wheels]]
name = "foo-1.0-py3-none-any.whl"

[[packages.attestation-identities]]
kind = "GitHub"
repository = "filename-only/repo"
workflow = "release.yml"

[[packages]]
name = "foo"
version = "1.0"

[[packages.wheels]]
hashes = {{ sha256 = "{real_sha}" }}

[[packages.attestation-identities]]
kind = "GitHub"
repository = "digest-match/repo"
workflow = "release.yml"
""",
    )
    _setup_single_wheel_index(transport)

    uri = "https://github.com/digest-match/repo/.github/workflows/release.yml@refs/tags/v1.0"
    cert = _make_fulcio_cert(
        san_uri=uri,
        issuer="https://token.actions.githubusercontent.com",
        source_repo_uri="https://github.com/digest-match/repo",
        build_config_uri=uri,
        source_repo_ref="refs/tags/v1.0",
    )
    install_verifier(
        monkeypatch,
        CertVerifier(cert=cert, filename=wheel.name, sha256=real_sha),
    )
    code = run_attest(
        [str(wheel)],
        publisher=None,
        lockfile=str(pylock),
        require_attestation=True,
    )
    out, _ = capsys.readouterr()
    assert code == 0
    assert f"verified {wheel} (slsa-provenance)" in out


@pytest.mark.parametrize(
    "artifact_kind,lock_section",
    [
        (
            "wheel",
            """
[[packages.wheels]]
name = "foo-1.0-py3-none-any.whl"
hashes = { sha256 = "0000000000000000000000000000000000000000000000000000000000000000" }
""",
        ),
        (
            "sdist",
            """
[packages.sdist]
hashes = { sha256 = "0000000000000000000000000000000000000000000000000000000000000000" }
""",
        ),
    ],
    ids=["wheel-conflicting-sha", "sdist-conflicting-sha"],
)
def test_lone_conflicting_locked_entry_is_unverified(
    tmp_path, capsys, monkeypatch, transport, artifact_kind, lock_section
):
    artifact = (
        write_wheel(tmp_path) if artifact_kind == "wheel" else write_sdist(tmp_path)
    )
    pylock = _write_pylock(
        tmp_path,
        f"""
lock-version = "1.0"
created-by = "pipenv"

[[packages]]
name = "foo"
version = "1.0"
{lock_section}
[[packages.attestation-identities]]
kind = "GitHub"
repository = "example/repo"
workflow = "release.yml"
""",
    )
    _setup_single_wheel_index(transport, wheel_name=artifact.name)

    uri = "https://github.com/example/repo/.github/workflows/release.yml@refs/tags/v1.0"
    cert = _make_fulcio_cert(
        san_uri=uri,
        issuer="https://token.actions.githubusercontent.com",
        source_repo_uri="https://github.com/example/repo",
        build_config_uri=uri,
        source_repo_ref="refs/tags/v1.0",
    )
    install_verifier(
        monkeypatch,
        CertVerifier(cert=cert, filename=artifact.name, sha256=sha256_hex(artifact)),
    )

    code = run_attest(
        [str(artifact)],
        publisher=None,
        lockfile=str(pylock),
        require_attestation=True,
    )
    out, _ = capsys.readouterr()
    assert code == 1
    assert f"unverified {artifact}" in out
    assert "recorded SHA-256 in pylock.toml conflicts" in out


def test_ambiguous_named_pylocks_exits_2_and_explicit_selection_works(
    tmp_path, capsys, monkeypatch, transport
):
    from pipenv.project import Project

    wheel = write_wheel(tmp_path)
    real_sha = sha256_hex(wheel)
    (tmp_path / "Pipfile").write_text('[packages]\nfoo = "*"\n', encoding="utf-8")
    dev_lock = _write_pylock(
        tmp_path,
        f"""
lock-version = "1.0"
created-by = "pipenv"

[[packages]]
name = "foo"
version = "1.0"

[[packages.wheels]]
name = "foo-1.0-py3-none-any.whl"
hashes = {{ sha256 = "{real_sha}" }}

[[packages.attestation-identities]]
kind = "GitHub"
repository = "dev-org/repo"
workflow = "dev.yml"
""",
        filename="pylock.dev.toml",
    )
    prod_lock = _write_pylock(
        tmp_path,
        f"""
lock-version = "1.0"
created-by = "pipenv"

[[packages]]
name = "foo"
version = "1.0"

[[packages.wheels]]
name = "foo-1.0-py3-none-any.whl"
hashes = {{ sha256 = "{real_sha}" }}

[[packages.attestation-identities]]
kind = "GitHub"
repository = "prod-org/repo"
workflow = "release.yml"
""",
        filename="pylock.prod.toml",
    )
    assert dev_lock.is_file() and prod_lock.is_file()
    _setup_single_wheel_index(transport)

    prod_uri = (
        "https://github.com/prod-org/repo/.github/workflows/release.yml@refs/tags/v1.0"
    )
    cert_prod = _make_fulcio_cert(
        san_uri=prod_uri,
        issuer="https://token.actions.githubusercontent.com",
        source_repo_uri="https://github.com/prod-org/repo",
        build_config_uri=prod_uri,
        source_repo_ref="refs/tags/v1.0",
    )
    install_verifier(
        monkeypatch,
        CertVerifier(cert=cert_prod, filename=wheel.name, sha256=real_sha),
    )

    monkeypatch.chdir(tmp_path)
    # 1. Ambiguous discovery with no --lockfile and no pylock_name -> exit 2
    code = run_attest(
        [str(wheel)],
        publisher=None,
        project=Project(),
        require_attestation=True,
    )
    _, err = capsys.readouterr()
    assert code == 2
    assert "--lockfile" in err
    assert "pylock_name" in err

    # 2. Explicit --lockfile resolves ambiguity -> verified
    code_explicit = run_attest(
        [str(wheel)],
        publisher=None,
        lockfile=str(prod_lock),
        project=Project(),
        require_attestation=True,
    )
    out_explicit, _ = capsys.readouterr()
    assert code_explicit == 0
    assert f"verified {wheel} (slsa-provenance)" in out_explicit

    # 3. Configured [pipenv] pylock_name = "prod" resolves ambiguity -> verified
    (tmp_path / "Pipfile").write_text(
        '[pipenv]\npylock_name = "prod"\n\n[packages]\nfoo = "*"\n',
        encoding="utf-8",
    )
    code_named = run_attest(
        [str(wheel)],
        publisher=None,
        project=Project(),
        require_attestation=True,
    )
    out_named, _ = capsys.readouterr()
    assert code_named == 0
    assert f"verified {wheel} (slsa-provenance)" in out_named

    # 4. Configured pylock_name pointing to a missing file must NOT fall back
    (tmp_path / "Pipfile").write_text(
        '[pipenv]\npylock_name = "staging"\n\n[packages]\nfoo = "*"\n',
        encoding="utf-8",
    )
    code_missing = run_attest(
        [str(wheel)],
        publisher=None,
        project=Project(),
        require_attestation=True,
    )
    _, err_missing = capsys.readouterr()
    assert code_missing == 2
    assert "pylock.staging.toml" in err_missing

    # 5. Ambiguity is still rejected when Pipfile.lock also exists alongside
    #    multiple named pylock.*.toml files.
    (tmp_path / "Pipfile").write_text('[packages]\nfoo = "*"\n', encoding="utf-8")
    (tmp_path / "Pipfile.lock").write_text("{}", encoding="utf-8")
    code_with_pipfile_lock = run_attest(
        [str(wheel)],
        publisher=None,
        project=Project(),
        require_attestation=True,
    )
    _, err_with_pipfile_lock = capsys.readouterr()
    assert code_with_pipfile_lock == 2
    assert "--lockfile" in err_with_pipfile_lock
    assert "pylock_name" in err_with_pipfile_lock


def test_two_local_path_wheels_match_exact_and_reject_same_file_mismatch(
    tmp_path, capsys, monkeypatch, transport
):
    wheel = write_wheel(tmp_path)
    real_sha = sha256_hex(wheel)
    other_sha = "1" * 64
    wrong_sha = "2" * 64

    pylock_ok = _write_pylock(
        tmp_path,
        f"""
lock-version = "1.0"
created-by = "pipenv"

[[packages]]
name = "foo"
version = "1.0"

[[packages.wheels]]
path = './dist/foo-1.0-py3-none-any.whl'
hashes = {{ sha256 = "{real_sha}" }}

[[packages.wheels]]
path = '.\\dist\\foo-1.0-cp312-cp312-win_amd64.whl'
hashes = {{ sha256 = "{other_sha}" }}

[[packages.attestation-identities]]
kind = "GitHub"
repository = "example/repo"
workflow = "release.yml"
""",
        filename="pylock.ok.toml",
    )
    pylock_bad = _write_pylock(
        tmp_path,
        f"""
lock-version = "1.0"
created-by = "pipenv"

[[packages]]
name = "foo"
version = "1.0"

[[packages.wheels]]
path = "./dist/foo-1.0-py3-none-any.whl"
hashes = {{ sha256 = "{wrong_sha}" }}

[[packages.wheels]]
path = "./dist/foo-1.0-cp312-cp312-win_amd64.whl"
hashes = {{ sha256 = "{other_sha}" }}

[[packages.attestation-identities]]
kind = "GitHub"
repository = "example/repo"
workflow = "release.yml"
""",
        filename="pylock.bad.toml",
    )
    _setup_single_wheel_index(transport)

    uri = "https://github.com/example/repo/.github/workflows/release.yml@refs/tags/v1.0"
    cert = _make_fulcio_cert(
        san_uri=uri,
        issuer="https://token.actions.githubusercontent.com",
        source_repo_uri="https://github.com/example/repo",
        build_config_uri=uri,
        source_repo_ref="refs/tags/v1.0",
    )
    install_verifier(
        monkeypatch,
        CertVerifier(cert=cert, filename=wheel.name, sha256=real_sha),
    )

    code_ok = run_attest(
        [str(wheel)],
        publisher=None,
        lockfile=str(pylock_ok),
        require_attestation=True,
    )
    out_ok, _ = capsys.readouterr()
    assert code_ok == 0
    assert f"verified {wheel} (slsa-provenance)" in out_ok

    code_bad = run_attest(
        [str(wheel)],
        publisher=None,
        lockfile=str(pylock_bad),
        require_attestation=True,
    )
    out_bad, _ = capsys.readouterr()
    assert code_bad == 1
    assert f"unverified {wheel}" in out_bad


@pytest.mark.parametrize(
    "content, message",
    [
        ('packages = "wrong"', "packages must be an array of tables"),
        (
            (
                '[[packages]]\nname = "foo"\nversion = "1.0"\n'
                '[[packages.wheels]]\nurl = "https://[bad/foo.whl"'
            ),
            "invalid artifact URL",
        ),
    ],
)
def test_attest_malformed_lock_data_exits_2(tmp_path, capsys, content, message):
    wheel = write_wheel(tmp_path)
    lock = _write_pylock(tmp_path, f'lock-version = "1.0"\n{content}\n')
    code = run_attest([str(wheel)], publisher=None, lockfile=str(lock), json_output=True)
    out, err = capsys.readouterr()
    assert code == 2
    assert not out
    assert message in err
    assert "Traceback" not in err


@pytest.mark.parametrize("enforce", [False, True])
def test_attest_other_platform_wheel_is_not_a_digest_conflict(tmp_path, capsys, enforce):
    wheel = write_wheel(tmp_path)
    lock = _write_pylock(
        tmp_path,
        """
lock-version = "1.0"
created-by = "pipenv"
[[packages]]
name = "foo"
version = "1.0"
[[packages.wheels]]
url = "https://example.org/foo-1.0-cp312-cp312-win_amd64.whl"
hashes = { sha256 = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa" }
""",
    )
    code = run_attest(
        [str(wheel)],
        publisher=None,
        lockfile=str(lock),
        json_output=True,
        require_attestation=enforce,
    )
    out, _ = capsys.readouterr()
    assert code == (1 if enforce else 0)
    result = json.loads(out)["files"][0]
    assert result["status"] == "unverified"
    assert f"{wheel.name} not found in pylock.toml" in result["detail"]
    assert "conflict" not in result["detail"]
