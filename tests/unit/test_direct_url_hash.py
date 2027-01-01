"""Declared URL checksums must be checked before archive metadata is read."""

import hashlib
from types import SimpleNamespace

import pytest

from pipenv.resolver import direct_refs

ALGORITHMS = ["sha256", "sha384", "sha512"]


@pytest.mark.parametrize("algorithm", ALGORITHMS)
@pytest.mark.parametrize("scheme", ["https", "file"])
def test_direct_url_rejects_wrong_hash_before_metadata(
    tmp_path, monkeypatch, scheme, algorithm
):
    archive = tmp_path / "sample-1.0.tar.gz"
    archive.write_bytes(b"untrusted archive")
    url = (
        archive.as_uri() if scheme == "file" else "https://example.test/sample-1.0.tar.gz"
    )
    url += f"#{algorithm}=" + "0" * len(hashlib.new(algorithm).hexdigest())
    ref = direct_refs.parse_direct_reference(url)
    monkeypatch.setattr(
        direct_refs,
        "_archive_metadata",
        lambda *_: pytest.fail("archive metadata was read before the hash check"),
    )
    session = SimpleNamespace(
        request=lambda *_: SimpleNamespace(status=200, data=archive.read_bytes())
    )
    with pytest.raises(direct_refs.DirectRefError, match="checksum mismatch"):
        direct_refs.prepare_direct_reference(ref, session=session)


@pytest.mark.parametrize("algorithm", ALGORITHMS)
def test_direct_url_accepts_matching_hash(algorithm):
    data = b"archive content"
    digest = hashlib.new(algorithm, data).hexdigest()
    url = f"https://example.test/sample-1.0.tar.gz#{algorithm}={digest}"
    ref = direct_refs.parse_direct_reference(url)
    declared = direct_refs._declared_hashes(ref.url)
    assert declared == {algorithm: digest}
    direct_refs._check_hashes(data, declared)


def test_direct_url_checks_every_declared_hash():
    data = b"archive content"
    declared = {"sha256": hashlib.sha256(data).hexdigest(), "sha512": "0" * 128}
    with pytest.raises(direct_refs.DirectRefError, match="sha512 checksum mismatch"):
        direct_refs._check_hashes(data, declared)


@pytest.mark.parametrize(
    "fragment",
    [
        "sha256=invalid",
        "sha256=" + "0" * 64 + "&sha256=" + "1" * 64,
        "sha512=" + "0" * 64,
    ],
)
def test_direct_url_rejects_invalid_hash(fragment):
    with pytest.raises(direct_refs.DirectRefError, match="invalid"):
        direct_refs._declared_hashes("https://example.test/sample.tar.gz#" + fragment)


@pytest.mark.parametrize("fragment", ["{}", "egg=sample&{}"])
@pytest.mark.parametrize("algorithm", ALGORITHMS)
@pytest.mark.parametrize("scheme", ["https", "file"])
def test_manifest_entry_retains_declared_hash(scheme, algorithm, fragment):
    from types import SimpleNamespace

    from pipenv.utils.dependencies import determine_path_specifier

    declared = f"{algorithm}={'a' * 64}"
    base = f"{scheme}://example.test/sample.tar.gz"
    link = SimpleNamespace(
        scheme=scheme,
        url=f"{base}#{fragment.format(declared)}",
        url_without_fragment=base,
        subdirectory_fragment=None,
    )
    package = SimpleNamespace(link=link)
    assert determine_path_specifier(package).endswith(declared)
