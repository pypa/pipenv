"""PEP 792 diagnostics from the simple API through the pure-python resolver."""

import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from pipenv.resolver.backends.pure_python import PurePythonBackend
from pipenv.resolver.fetcher import ParallelFetcher
from pipenv.resolver.manifest_cache import ParsedManifestCache
from pipenv.resolver.pep691 import PEP691Client
from pipenv.resolver.pure_python_metadata import MetadataCache
from pipenv.resolver.schema import (
    SCHEMA_VERSION,
    PackageSpecs,
    ResolverOptions,
    ResolverRequest,
    ResolverResponse,
    Source,
)

INDEX = "https://example.org/simple"


def page(status, *, html=False, key="status", reason="Moved & retired", project="sample"):
    if html:
        data = ""
        if status:
            data = (
                '<meta name="pypi:project-status-reason" content="Moved &amp; retired">'
                f'<meta name="pypi:project-status" content="{status}">'
            )
        content_type = "text/html"
    else:
        payload = {"name": project, "files": []}
        if status:
            payload["project-status"] = {key: status, "reason": reason}
        if status != "quarantined":
            name = "sample-1.0-py3-none-any.whl"
            payload["files"].append(
                {
                    "filename": name,
                    "url": name,
                    "hashes": {"sha256": "ab" * 32},
                    "core-metadata": True,
                }
            )
        data = json.dumps(payload)
        content_type = "application/vnd.pypi.simple.v1+json"
    return SimpleNamespace(
        status=200,
        data=data.encode(),
        headers={"Content-Type": content_type, "ETag": '"v1"'},
    )


@pytest.mark.parametrize("html", [False, True])
@pytest.mark.parametrize(
    "status", [None, "unknown", "active", "archived", "deprecated", "quarantined"]
)
def test_project_status(html, status):
    session = Mock()
    session.request.return_value = page(status, html=html)
    result = PEP691Client(session).fetch(INDEX, "sample")
    assert result.status == "fresh"
    if status in (None, "unknown"):
        assert result.project_status is None
    else:
        assert result.project_status.status == status
        assert result.project_status.reason == "Moved & retired"


def test_revalidation_keeps_status(tmp_path):
    session = Mock()
    session.request.side_effect = [
        page("archived", key="state"),
        SimpleNamespace(status=304, headers={}),
    ]
    client = PEP691Client(session)
    targets = [(INDEX, "sample")]
    ParallelFetcher(client, ParsedManifestCache(tmp_path), default_ttl=0).populate(
        targets
    )
    ParallelFetcher(client, ParsedManifestCache(tmp_path)).populate(targets)
    assert session.request.call_args.kwargs["headers"]["If-None-Match"] == '"v1"'
    cached = ParsedManifestCache(tmp_path).get(INDEX, "sample")
    assert cached.project_status.status == "archived"


def resolve(root, status, *, pin="1.0", use_extra=False, dependency=False, **kwargs):
    session = Mock()
    sources = [Source(name="test", url=INDEX, verify_ssl=True)]
    spec = f"sample=={pin}"
    if use_extra:
        sources.append(
            Source(name="extra", url="https://extra.org/simple", verify_ssl=True)
        )
        spec += f" -i {sources[-1].url}"
    requires = b"Requires-Dist: child\n" if dependency else b""
    metadata = SimpleNamespace(
        status=200,
        headers={},
        data=b"Metadata-Version: 2.1\nName: sample\nVersion: 1.0\n" + requires + b"\n",
    )

    def request(method, url, **kw):
        if url.endswith(".metadata"):
            return metadata
        if url.endswith("/child/"):
            return page("quarantined", project="child")
        return page(status if url.startswith(INDEX) else "active", **kwargs)

    session.request.side_effect = request
    cache = ParsedManifestCache(root)
    backend = PurePythonBackend(
        cache=cache,
        metadata_cache=MetadataCache(root / "metadata"),
        session=session,
        fetcher=ParallelFetcher(PEP691Client(session), cache),
    )
    request_data = ResolverRequest(
        schema_version=SCHEMA_VERSION,
        category="default",
        packages=PackageSpecs(specs={"sample": spec}),
        options=ResolverOptions(),
        sources=tuple(sources),
    )
    return ResolverResponse.from_json_dict(backend.resolve(request_data).to_json_dict())


@pytest.mark.parametrize("status", ["archived", "deprecated"])
def test_status_only_changes_diagnostics(tmp_path, status):
    original = resolve(tmp_path / "plain", None)
    result = resolve(tmp_path / "status", status)
    assert original.result.kind == "success"
    assert not original.diagnostics.project_statuses
    assert result.result == original.result
    assert result.diagnostics.project_statuses == {"sample": status}


def test_quarantine_only_explains_missing_candidates(tmp_path):
    failed = resolve(tmp_path / "conflict", "quarantined", use_extra=True, pin="2.0")
    assert failed.result.kind == "resolution_error"
    assert "quarantined" not in failed.result.pip_message
    success = resolve(tmp_path / "ok", "quarantined", use_extra=True)
    assert success.result.kind == "success"
    assert success.result.locked[0].index == "extra"
    assert not success.diagnostics.project_statuses


def test_quarantined_dependency(tmp_path):
    result = resolve(tmp_path, "active", dependency=True)
    assert result.result.kind == "resolution_error"
    assert "child is quarantined" in result.result.pip_message
    assert "Moved & retired" in result.result.pip_message


def test_quarantined_empty_page(tmp_path):
    result = resolve(tmp_path, "quarantined")
    assert result.result.kind == "resolution_error"
    assert "sample is quarantined" in result.result.pip_message
    assert "Moved & retired" in result.result.pip_message


def test_quarantine_reason_is_safe_to_print_and_cache(tmp_path):
    reason = (
        "See https://example.org/advice?token=secret\nhttps://user:password@index.test/ \x1b[31m"
        + "x" * 500
    )
    result = resolve(tmp_path, "quarantined", reason=reason)
    cached = ParsedManifestCache(tmp_path).get(INDEX, "sample")
    assert len(cached.project_status.reason) <= 300
    assert "https://example.org/advice" in result.result.pip_message
    for text in (cached.project_status.reason, result.result.pip_message):
        assert "password" not in text
        assert "secret" not in text
        assert "\x1b" not in text
