"""End-to-end local PEP 691 index tests for cool-down-period across backends (gh-7064)."""

from __future__ import annotations

import hashlib
import http.server
import json
import shutil
import threading
import zipfile
from datetime import UTC, datetime
from pathlib import Path

import pytest

from pipenv.resolver.backends.pure_python import PurePythonBackend
from pipenv.resolver.backends.uv import UvBackend
from pipenv.resolver.candidate import Candidate, Hash
from pipenv.resolver.manifest_cache import ParsedManifestCache
from pipenv.resolver.pure_python_metadata import MetadataCache
from pipenv.resolver.pure_python_provider import PurePythonProvider
from pipenv.resolver.schema import (
    SCHEMA_VERSION,
    PackageSpecs,
    ResolutionError,
    ResolverOptions,
    ResolverRequest,
    ResolverSuccess,
    Source,
)

_CUTOFF = "2026-01-01T00:00:00+00:00"
_CUTOFF_DT = datetime(2026, 1, 1, tzinfo=UTC)
_OLD_DT = datetime(2025, 6, 1, tzinfo=UTC)
_NEW_DT = datetime(2026, 12, 20, tzinfo=UTC)


def _build_wheel(
    path: Path, name: str, version: str, requires: tuple[str, ...] = ()
) -> str:
    dist = f"{name.replace('-', '_')}-{version}"
    with zipfile.ZipFile(path, "w") as zf:
        metadata = f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n"
        for req in requires:
            metadata += f"Requires-Dist: {req}\n"
        zf.writestr(f"{dist}.dist-info/METADATA", metadata)
        zf.writestr(
            f"{dist}.dist-info/WHEEL",
            "Wheel-Version: 1.0\nGenerator: test\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
        )
        zf.writestr(f"{dist}.dist-info/RECORD", "")
        zf.writestr(f"{name.replace('-', '_')}/__init__.py", "")
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _file_entry(name: str, version: str, sha256: str, upload_time: str | None) -> dict:
    filename = f"{name.replace('-', '_')}-{version}-py3-none-any.whl"
    entry: dict = {
        "filename": filename,
        "url": f"/files/{filename}",
        "hashes": {"sha256": sha256},
    }
    if upload_time is not None:
        entry["upload-time"] = upload_time
    return entry


@pytest.fixture
def local_simple_index(tmp_path: Path):
    """Serve a local PEP 691 index with old, recent, transitive, and undated wheels."""
    files_dir = tmp_path / "files"
    files_dir.mkdir()

    def wheel(name: str, version: str, requires: tuple[str, ...] = ()) -> str:
        filename = f"{name.replace('-', '_')}-{version}-py3-none-any.whl"
        return _build_wheel(files_dir / filename, name, version, requires)

    h_top_old = wheel("top-pkg", "1.0.0", ("trans-pkg>=1.0",))
    h_top_new = wheel("top-pkg", "2.0.0", ("trans-pkg>=1.0",))
    h_trans_old = wheel("trans-pkg", "1.0.0")
    h_trans_new = wheel("trans-pkg", "2.0.0")
    h_undated = wheel("undated-pkg", "1.0.0")
    h_only_new = wheel("too-new-pkg", "1.0.0")

    payloads = {
        "/simple/top-pkg/": {
            "meta": {"api-version": "1.1"},
            "name": "top-pkg",
            "files": [
                _file_entry("top-pkg", "1.0.0", h_top_old, "2025-06-01T00:00:00Z"),
                _file_entry("top-pkg", "2.0.0", h_top_new, "2026-12-20T00:00:00Z"),
            ],
        },
        "/simple/trans-pkg/": {
            "meta": {"api-version": "1.1"},
            "name": "trans-pkg",
            "files": [
                _file_entry("trans-pkg", "1.0.0", h_trans_old, "2025-06-01T00:00:00Z"),
                _file_entry("trans-pkg", "2.0.0", h_trans_new, "2026-12-20T00:00:00Z"),
            ],
        },
        "/simple/undated-pkg/": {
            "meta": {"api-version": "1.1"},
            "name": "undated-pkg",
            "files": [
                _file_entry("undated-pkg", "1.0.0", h_undated, None),
            ],
        },
        "/simple/too-new-pkg/": {
            "meta": {"api-version": "1.1"},
            "name": "too-new-pkg",
            "files": [
                _file_entry("too-new-pkg", "1.0.0", h_only_new, "2026-12-20T00:00:00Z"),
            ],
        },
    }

    class Handler(http.server.SimpleHTTPRequestHandler):
        def do_GET(self):
            if self.path in payloads:
                body = json.dumps(payloads[self.path]).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/vnd.pypi.simple.v1+json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            super().do_GET()

        def translate_path(self, path: str) -> str:
            return str(tmp_path / path.lstrip("/"))

        def log_message(self, format: str, *args: object) -> None:
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{port}/simple/"
    finally:
        server.shutdown()
        server.server_close()


def _request(backend: str, index_url: str, pkg: str) -> ResolverRequest:
    return ResolverRequest(
        schema_version=SCHEMA_VERSION,
        category="packages",
        packages=PackageSpecs(specs={pkg: pkg}),
        options=ResolverOptions(backend=backend, uploaded_prior_to=_CUTOFF),
        sources=(Source(name="local", url=index_url),),
    )


def _fresh_pure_python_backend(tmp_path: Path) -> PurePythonBackend:
    cache_dir = tmp_path / "pp-cache"
    return PurePythonBackend(
        cache=ParsedManifestCache(cache_dir),
        metadata_cache=MetadataCache(cache_dir / "metadata"),
    )


class TestPurePythonCoolDownUnit:
    def test_filters_at_or_after_cutoff_and_keeps_missing_and_old(self):
        from pipenv.patched.pip._vendor.packaging.specifiers import SpecifierSet
        from pipenv.resolver.pure_python_requirement import Requirement

        def make_cand(ver: str, upload_time: datetime | None) -> Candidate:
            fn = f"demo-{ver}-py3-none-any.whl"
            return Candidate(
                name="demo",
                version=ver,
                url=f"https://example.org/{fn}",
                filename=fn,
                hashes=frozenset({Hash("sha256", "0" * 64)}),
                requires_python=None,
                yanked=False,
                yanked_reason=None,
                upload_time=upload_time,
                is_wheel=True,
                wheel_tags=None,
            )

        cands = (
            make_cand("1.0.0", _OLD_DT),
            make_cand("1.5.0", None),
            make_cand("2.0.0", _CUTOFF_DT),
            make_cand("3.0.0", _NEW_DT),
            make_cand("4.0.0", datetime(2026, 12, 20)),  # naive -> UTC
        )

        class _Manifest:
            candidates = cands

        class _Cache:
            def get(self, index_url: str, name: str):
                return _Manifest()

        provider = PurePythonProvider(
            cache=_Cache(),
            fetcher=None,
            metadata_fetcher=None,
            target_env={"python_version": "3.12"},
            uploaded_prior_to=_CUTOFF_DT,
        )
        req = Requirement(
            name="demo",
            specifier=SpecifierSet(""),
            extras=frozenset(),
            marker=None,
            source="pipfile",
            parent=None,
        )
        matched = provider.find_matches(
            ("demo", frozenset()), {("demo", frozenset()): [req]}, {}
        )
        assert [c.version for c in matched] == ["1.5.0", "1.0.0"]
        assert provider._cool_down_skipped == set()

    def test_records_cool_down_skipped_only_when_no_candidate_survives(self):
        from pipenv.patched.pip._vendor.packaging.specifiers import SpecifierSet
        from pipenv.resolver.pure_python_requirement import Requirement

        fn = "demo-2.0.0-py3-none-any.whl"
        only_new = Candidate(
            name="demo",
            version="2.0.0",
            url=f"https://example.org/{fn}",
            filename=fn,
            hashes=frozenset({Hash("sha256", "0" * 64)}),
            requires_python=None,
            yanked=False,
            yanked_reason=None,
            upload_time=_NEW_DT,
            is_wheel=True,
            wheel_tags=None,
        )

        class _Manifest:
            candidates = (only_new,)

        class _Cache:
            def get(self, index_url: str, name: str):
                return _Manifest()

        provider = PurePythonProvider(
            cache=_Cache(),
            fetcher=None,
            metadata_fetcher=None,
            target_env={"python_version": "3.12"},
            uploaded_prior_to=_CUTOFF_DT,
        )
        req = Requirement(
            name="demo",
            specifier=SpecifierSet(""),
            extras=frozenset(),
            marker=None,
            source="pipfile",
            parent=None,
        )
        matched = provider.find_matches(
            ("demo", frozenset()), {("demo", frozenset()): [req]}, {}
        )
        assert matched == []
        assert provider._cool_down_skipped == {"demo"}

    def test_pre_cutoff_sdist_not_suppressed_by_post_cutoff_wheel(self):
        from pipenv.patched.pip._vendor.packaging.specifiers import SpecifierSet
        from pipenv.resolver.pure_python_requirement import Requirement

        sdist = Candidate(
            name="demo",
            version="2.0.0",
            url="https://example.org/demo-2.0.0.tar.gz",
            filename="demo-2.0.0.tar.gz",
            hashes=frozenset({Hash("sha256", "0" * 64)}),
            requires_python=None,
            yanked=False,
            yanked_reason=None,
            upload_time=_OLD_DT,
            is_wheel=False,
            wheel_tags=None,
        )
        wheel = Candidate(
            name="demo",
            version="2.0.0",
            url="https://example.org/demo-2.0.0-py3-none-any.whl",
            filename="demo-2.0.0-py3-none-any.whl",
            hashes=frozenset({Hash("sha256", "1" * 64)}),
            requires_python=None,
            yanked=False,
            yanked_reason=None,
            upload_time=_NEW_DT,
            is_wheel=True,
            wheel_tags=None,
        )

        class _Manifest:
            candidates = (sdist, wheel)

        class _Cache:
            def get(self, index_url: str, name: str):
                return _Manifest()

        provider = PurePythonProvider(
            cache=_Cache(),
            fetcher=None,
            metadata_fetcher=None,
            target_env={"python_version": "3.12"},
            uploaded_prior_to=_CUTOFF_DT,
        )
        req = Requirement(
            name="demo",
            specifier=SpecifierSet(""),
            extras=frozenset(),
            marker=None,
            source="pipfile",
            parent=None,
        )
        matched = provider.find_matches(
            ("demo", frozenset()), {("demo", frozenset()): [req]}, {}
        )
        assert matched == [sdist]
        assert provider._cool_down_skipped == set()


class TestPurePythonCoolDownLocalIndex:
    def test_locks_old_top_level_and_transitive(
        self, local_simple_index: str, tmp_path: Path
    ):
        backend = _fresh_pure_python_backend(tmp_path)
        resp = backend.resolve(_request("pure-python", local_simple_index, "top-pkg"))
        assert isinstance(resp.result, ResolverSuccess), resp.result
        locked = {entry.name: entry.version for entry in resp.result.locked}
        assert locked == {"top-pkg": "==1.0.0", "trans-pkg": "==1.0.0"}

    def test_keeps_undated_file_eligible(self, local_simple_index: str, tmp_path: Path):
        backend = _fresh_pure_python_backend(tmp_path)
        resp = backend.resolve(_request("pure-python", local_simple_index, "undated-pkg"))
        assert isinstance(resp.result, ResolverSuccess), resp.result
        locked = {entry.name: entry.version for entry in resp.result.locked}
        assert locked == {"undated-pkg": "==1.0.0"}

    def test_all_too_recent_mentions_cool_down_period(
        self, local_simple_index: str, tmp_path: Path
    ):
        backend = _fresh_pure_python_backend(tmp_path)
        resp = backend.resolve(_request("pure-python", local_simple_index, "too-new-pkg"))
        assert isinstance(resp.result, ResolutionError), resp.result
        assert "cool-down-period" in resp.result.pip_message
        assert "too-new-pkg" in resp.result.pip_message

    def test_invalid_uploaded_prior_to_returns_resolution_error_before_bootstrap(self):
        req = ResolverRequest(
            schema_version=SCHEMA_VERSION,
            category="packages",
            packages=PackageSpecs(specs={"demo": "demo"}),
            options=ResolverOptions(backend="pure-python", uploaded_prior_to="bad"),
            sources=(Source(name="local", url="https://example.org/simple/"),),
        )
        backend = PurePythonBackend()
        resp = backend.resolve(req)
        assert isinstance(resp.result, ResolutionError)
        assert "cool-down-period" in resp.result.pip_message
        assert backend._cache is None

    def test_format_resolution_impossible_does_not_blame_unrelated_packages(self):
        from types import SimpleNamespace

        exc = SimpleNamespace(
            causes=[
                SimpleNamespace(
                    parent=None,
                    requirement=SimpleNamespace(name="target", specifier=">=1"),
                )
            ]
        )
        msg = PurePythonBackend._format_resolution_impossible(
            exc,
            cool_down_skipped={"unrelated"},
            uploaded_prior_to=_CUTOFF_DT,
        )
        assert "cool-down-period" not in msg
        assert "unrelated" not in msg


@pytest.mark.skipif(shutil.which("uv") is None, reason="uv binary not on PATH")
class TestUvCoolDownLocalIndex:
    def test_locks_old_top_level_and_transitive(self, local_simple_index: str):
        resp = UvBackend().resolve(_request("uv", local_simple_index, "top-pkg"))
        assert isinstance(resp.result, ResolverSuccess), resp.result
        locked = {entry.name: entry.version for entry in resp.result.locked}
        assert locked == {"top-pkg": "==1.0.0", "trans-pkg": "==1.0.0"}

    def test_undated_file_warns_and_mentions_cool_down(self, local_simple_index: str):
        resp = UvBackend().resolve(_request("uv", local_simple_index, "undated-pkg"))
        assert isinstance(resp.result, ResolutionError), resp.result
        assert "cool-down-period" in resp.result.pip_message
        assert "upload-time metadata" in resp.result.pip_message
        assert any("upload-time metadata" in w for w in resp.diagnostics.warnings)

    def test_all_too_recent_mentions_cool_down_period(self, local_simple_index: str):
        resp = UvBackend().resolve(_request("uv", local_simple_index, "too-new-pkg"))
        assert isinstance(resp.result, ResolutionError), resp.result
        assert "cool-down-period" in resp.result.pip_message


class TestUvCoolDownEnvAndValidation:
    @pytest.mark.parametrize("var", ["UV_EXCLUDE_NEWER", "UV_EXCLUDE_NEWER_PACKAGE"])
    def test_scrubs_ambient_exclude_newer_env_vars(self, monkeypatch, var: str):
        from pipenv.resolver.backends.uv import _uv_environment

        monkeypatch.setenv(var, "2020-01-01T00:00:00Z")
        assert var not in _uv_environment("https://pypi.org/simple")

    @pytest.mark.parametrize("bad_value", [0, False, []])
    def test_falsy_non_string_uploaded_prior_to_returns_resolution_error(
        self, monkeypatch, bad_value
    ):
        from pipenv.resolver.backends import uv as uv_backend

        monkeypatch.setattr(uv_backend.shutil, "which", lambda _name: "/bin/uv")
        req = ResolverRequest(
            schema_version=SCHEMA_VERSION,
            category="packages",
            packages=PackageSpecs(specs={"demo": "demo"}),
            options=ResolverOptions(backend="uv", uploaded_prior_to=bad_value),
            sources=(Source(name="local", url="https://example.org/simple/"),),
        )
        resp = UvBackend().resolve(req)
        assert isinstance(resp.result, ResolutionError)
        assert "cool-down-period" in resp.result.pip_message


class TestPipBackendCoolDownErrors:
    def test_invalid_uploaded_prior_to_raises_resolution_failure(self):
        from pipenv.exceptions import ResolutionFailure
        from pipenv.utils.resolver import Resolver

        resolver = Resolver.__new__(Resolver)
        resolver.project = type("P", (), {"settings": {}})()
        resolver.uploaded_prior_to = "not-a-date"
        with pytest.raises(ResolutionFailure, match="cool-down-period"):
            resolver._effective_uploaded_prior_to()

    def test_resolve_mentions_cool_down_period_on_installation_error(self, monkeypatch):
        from contextlib import nullcontext
        from unittest import mock

        from pipenv.exceptions import ResolutionFailure
        from pipenv.patched.pip._internal.exceptions import InstallationError
        from pipenv.utils.resolver import Resolver

        resolver = Resolver.__new__(Resolver)
        resolver.project = type("P", (), {"settings": {}})()
        resolver.uploaded_prior_to = _CUTOFF

        fake_pip_resolver = mock.MagicMock()
        fake_pip_resolver.resolve.side_effect = InstallationError("No matching dist")
        monkeypatch.setattr(Resolver, "constraints", property(lambda self: set()))
        monkeypatch.setattr(
            resolver, "get_resolver", lambda: nullcontext(fake_pip_resolver)
        )

        with pytest.raises(ResolutionFailure, match="cool-down-period"):
            resolver.resolve()
