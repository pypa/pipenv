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
