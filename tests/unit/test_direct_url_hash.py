"""Declared URL checksums must be checked before archive metadata is read."""

import hashlib
from types import SimpleNamespace

import pytest

from pipenv.resolver import direct_refs


@pytest.mark.parametrize("scheme", ["https", "file"])
def test_direct_url_rejects_wrong_hash_before_metadata(tmp_path, monkeypatch, scheme):
    archive = tmp_path / "sample-1.0.tar.gz"
    archive.write_bytes(b"untrusted archive")
    url = (
        archive.as_uri() if scheme == "file" else "https://example.test/sample-1.0.tar.gz"
    )
    url += "#sha256=" + "0" * 64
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


def test_direct_url_accepts_matching_hash():
    data = b"archive content"
    digest = hashlib.sha256(data).hexdigest()
    url = "https://example.test/sample-1.0.tar.gz#sha256=" + digest
    ref = direct_refs.parse_direct_reference(url)
    assert direct_refs._expected_sha256(ref.url) == digest


@pytest.mark.parametrize(
    "fragment", ["sha256=invalid", "sha256=" + "0" * 64 + "&sha256=" + "1" * 64]
)
def test_direct_url_rejects_invalid_hash(fragment):
    with pytest.raises(direct_refs.DirectRefError, match="invalid"):
        direct_refs._expected_sha256("https://example.test/sample.tar.gz#" + fragment)


@pytest.mark.parametrize("scheme", ["https", "file"])
def test_manifest_entry_retains_declared_hash(scheme):
    from types import SimpleNamespace

    from pipenv.utils.dependencies import determine_path_specifier

    digest = "a" * 64
    url = f"{scheme}://example.test/sample.tar.gz#sha256={digest}"
    link = SimpleNamespace(
        scheme=scheme,
        url=url,
        url_without_fragment=url.split("#", 1)[0],
        subdirectory_fragment=None,
    )
    package = SimpleNamespace(link=link)
    assert determine_path_specifier(package).endswith(f"#sha256={digest}")
