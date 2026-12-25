"""Hashing must consume the same decoded bytes as a normal Requests response."""

import gzip
import hashlib
from io import BytesIO
from unittest.mock import Mock

import pytest

from pipenv.exceptions import ResolutionFailure
from pipenv.patched.pip._internal.models.link import Link
from pipenv.patched.pip._vendor.requests import Response
from pipenv.patched.pip._vendor.requests.exceptions import Timeout
from pipenv.patched.pip._vendor.urllib3 import HTTPResponse
from pipenv.utils.fileutils import open_file
from pipenv.utils.sources import Sources

ARTIFACT = Link("https://example.org/demo.whl")


def _session(raw):
    response = Response()
    response.status_code = 200
    response.raw = raw
    response.close = Mock(wraps=response.close)
    session = Mock()
    session.get.return_value = response
    return session, response


def test_hash_reads_bounded_chunks():
    payload = b"data" * 100_000
    raw = BytesIO(payload)
    raw.read = Mock(wraps=raw.read)
    session, response = _session(raw)
    result = Sources._get_file_hash(session, ARTIFACT)
    assert result == "sha256:" + hashlib.sha256(payload).hexdigest()
    assert session.get.call_args.kwargs["stream"] is True
    assert raw.read.call_count > 1
    assert all(0 < call.args[0] <= 128 * 1024 for call in raw.read.call_args_list)
    assert response._content is False
    response.close.assert_called_once_with()


def test_hash_decodes_http_content_encoding():
    payload = b"artifact" * 100_000
    raw = HTTPResponse(
        body=BytesIO(gzip.compress(payload)),
        preload_content=False,
        decode_content=False,
        headers={"Content-Encoding": "gzip"},
    )
    session, response = _session(raw)
    result = Sources._get_file_hash(session, ARTIFACT)
    assert result == "sha256:" + hashlib.sha256(payload).hexdigest()
    response.close.assert_called_once_with()


def test_truncated_response_never_returns_partial_digest():
    raw = HTTPResponse(
        body=BytesIO(b"short"),
        preload_content=False,
        headers={"Content-Length": "42"},
    )
    session, response = _session(raw)
    with pytest.raises(ResolutionFailure, match="demo.whl"):
        Sources._get_file_hash(session, ARTIFACT)
    response.close.assert_called_once_with()


def test_midstream_timeout_releases_response():
    raw = BytesIO()
    raw.read = Mock(side_effect=[b"first chunk", Timeout("secret")])
    session, response = _session(raw)
    with pytest.raises(ResolutionFailure, match="demo.whl.*Timeout"):
        Sources._get_file_hash(session, ARTIFACT)
    response.close.assert_called_once_with()
    assert raw.closed


def test_open_file_preserves_seekable_buffer():
    payload = b"abc"
    session, response = _session(BytesIO(payload))
    with open_file(ARTIFACT, session) as stream:
        assert stream.read(2) == payload[:2]
        stream.seek(0)
        assert stream.read() == payload
    response.close.assert_called_once_with()
