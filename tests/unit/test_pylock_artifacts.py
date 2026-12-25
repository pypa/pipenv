import datetime
import json

import pytest

from pipenv.patched.pip._vendor.requests.exceptions import (
    RequestException,
    Timeout,
)
from pipenv.utils.pylock import (
    PylockFile,
    PylockGenerationError,
    _files_for_lockfile_hashes,
    _simple_api_file_metadata,
)

WHEEL_HASH = "a" * 64
SDIST_HASH = "b" * 64


def test_from_lockfile_uses_real_simple_api_files(tmp_path, monkeypatch):
    class Response:
        content = json.dumps(
            {
                "files": [
                    {
                        "filename": "six-1.17.0-py2.py3-none-any.whl",
                        "url": "https://files.pythonhosted.org/six-1.17.0-py2.py3-none-any.whl",
                        "hashes": {"sha256": WHEEL_HASH},
                    },
                    {
                        "filename": "six-1.17.0.tar.gz",
                        "url": "https://files.pythonhosted.org/six-1.17.0.tar.gz",
                        "hashes": {"sha256": SDIST_HASH},
                    },
                ]
            }
        ).encode()
        headers = {"Content-Type": "application/vnd.pypi.simple.v1+json"}
        encoding = "utf-8"
        url = "https://pypi.org/simple/six/"

        def raise_for_status(self):
            pass

    class Session:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def get(self, url, **kwargs):
            assert url == "https://pypi.org/simple/six/"
            return Response()

    monkeypatch.setattr(
        "pipenv.utils.internet.get_requests_session", lambda **kwargs: Session()
    )
    lockfile = tmp_path / "Pipfile.lock"
    lockfile.write_text(
        json.dumps(
            {
                "_meta": {
                    "sources": [{"name": "pypi", "url": "https://pypi.org/simple"}]
                },
                "default": {
                    "six": {
                        "version": "==1.17.0",
                        "hashes": [f"sha256:{WHEEL_HASH}", f"sha256:{SDIST_HASH}"],
                    }
                },
                "develop": {},
            }
        )
    )

    pylock = PylockFile.from_lockfile(lockfile)
    package = pylock.packages[0]
    assert package["wheels"] == [
        {
            "name": "six-1.17.0-py2.py3-none-any.whl",
            "url": "https://files.pythonhosted.org/six-1.17.0-py2.py3-none-any.whl",
            "hashes": {"sha256": WHEEL_HASH},
        }
    ]
    assert package["sdist"]["name"] == "six-1.17.0.tar.gz"
    assert package["sdist"]["hashes"] == {"sha256": SDIST_HASH}
    assert "tool" not in package

    pylock.write()
    converted = PylockFile.from_path(pylock.path).convert_to_pipenv_lockfile()
    assert set(converted["default"]["six"]["hashes"]) == {
        f"sha256:{WHEEL_HASH}",
        f"sha256:{SDIST_HASH}",
    }


def test_from_lockfile_records_simple_api_size_and_upload_time(tmp_path, monkeypatch):
    class Response:
        content = json.dumps(
            {
                "files": [
                    {
                        "filename": "six-1.17.0-py2.py3-none-any.whl",
                        "url": "https://files.pythonhosted.org/six-1.17.0-py2.py3-none-any.whl",
                        "hashes": {"sha256": WHEEL_HASH},
                        "size": 61000,
                        "upload-time": "2022-07-13T14:00:00.123456Z",
                    },
                    {
                        "filename": "six-1.17.0.tar.gz",
                        "url": "https://files.pythonhosted.org/six-1.17.0.tar.gz",
                        "hashes": {"sha256": SDIST_HASH},
                        "size": 45000,
                        "upload-time": "2022-02-03T12:00:00Z",
                    },
                ]
            }
        ).encode()
        headers = {"Content-Type": "application/vnd.pypi.simple.v1+json"}
        encoding = "utf-8"
        url = "https://pypi.org/simple/six/"

        def raise_for_status(self):
            pass

    class Session:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def get(self, url, **kwargs):
            return Response()

    monkeypatch.setattr(
        "pipenv.utils.internet.get_requests_session", lambda **kwargs: Session()
    )
    lockfile = tmp_path / "Pipfile.lock"
    lockfile.write_text(
        json.dumps(
            {
                "_meta": {
                    "sources": [{"name": "pypi", "url": "https://pypi.org/simple"}]
                },
                "default": {
                    "six": {
                        "version": "==1.17.0",
                        "hashes": [f"sha256:{WHEEL_HASH}", f"sha256:{SDIST_HASH}"],
                    }
                },
                "develop": {},
            }
        )
    )

    pylock = PylockFile.from_lockfile(lockfile)
    wheel = pylock.packages[0]["wheels"][0]
    assert wheel["size"] == 61000
    assert wheel["upload-time"] == datetime.datetime(
        2022, 7, 13, 14, 0, 0, 123456, tzinfo=datetime.timezone.utc
    )
    sdist = pylock.packages[0]["sdist"]
    assert sdist["size"] == 45000
    assert sdist["upload-time"] == datetime.datetime(
        2022, 2, 3, 12, 0, 0, tzinfo=datetime.timezone.utc
    )

    pylock.write()
    loaded = PylockFile.from_path(pylock.path)
    written_wheel = loaded.packages[0]["wheels"][0]
    assert isinstance(written_wheel["upload-time"], datetime.datetime)
    assert written_wheel["upload-time"].tzinfo is not None
    assert written_wheel["size"] == 61000
    assert loaded.packages[0]["sdist"]["upload-time"] == datetime.datetime(
        2022, 2, 3, 12, 0, 0, tzinfo=datetime.timezone.utc
    )

    converted = loaded.convert_to_pipenv_lockfile()
    assert set(converted["default"]["six"]["hashes"]) == {
        f"sha256:{WHEEL_HASH}",
        f"sha256:{SDIST_HASH}",
    }


def test_unknown_hash_fails_pylock_generation(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "pipenv.utils.pylock._files_for_lockfile_hashes", lambda *args: []
    )
    lockfile = tmp_path / "Pipfile.lock"
    lockfile.write_text(
        json.dumps(
            {
                "_meta": {
                    "sources": [{"name": "pypi", "url": "https://pypi.org/simple"}]
                },
                "default": {
                    "six": {"version": "==1.17.0", "hashes": [f"sha256:{SDIST_HASH}"]}
                },
                "develop": {},
            }
        )
    )

    with pytest.raises(
        PylockGenerationError,
        match=r"package 'six'.*https://pypi.org/simple/",
    ):
        PylockFile.from_lockfile(lockfile)


def test_html_simple_index_matches_hash_and_strips_url_credentials(monkeypatch):
    class Response:
        content = (
            f'<a href="https://user:secret@files.example/six-1.17.0.tar.gz'
            f'#sha256={SDIST_HASH}">six</a>'
        ).encode()
        headers = {"Content-Type": "text/html"}
        encoding = "utf-8"
        url = "https://index.example/simple/six/"

        def raise_for_status(self):
            pass

    class Session:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def get(self, url, **kwargs):
            assert url == "https://index.example/simple/six/"
            return Response()

    monkeypatch.setattr(
        "pipenv.utils.internet.get_requests_session", lambda **kwargs: Session()
    )
    files = _files_for_lockfile_hashes(
        "six", "https://index.example/simple", [f"sha256:{SDIST_HASH}"]
    )
    assert files == [
        {
            "name": "six-1.17.0.tar.gz",
            "url": "https://files.example/six-1.17.0.tar.gz",
            "hashes": {"sha256": SDIST_HASH},
        }
    ]


def test_simple_api_metadata_ignores_malformed_files():
    class Response:
        headers = {"Content-Type": "application/vnd.pypi.simple.v1+json"}

        def __init__(self, payload):
            self.content = json.dumps(payload).encode()

    for payload in [
        ["not", "an", "object"],
        {"files": 5},
        {"files": [{"filename": ["unhashable"], "size": 1}]},
        {"files": [{"hashes": ["unhashable"], "size": 1}]},
        {"files": [{"hashes": {"sha256": ["unhashable"]}, "size": 1}]},
    ]:
        assert _simple_api_file_metadata(Response(payload)) == {}


def test_simple_api_metadata_ignores_boolean_size():
    class Response:
        content = json.dumps(
            {
                "files": [
                    {
                        "hashes": {"sha256": SDIST_HASH},
                        "size": True,
                    }
                ]
            }
        ).encode()
        headers = {"Content-Type": "application/vnd.pypi.simple.v1+json"}

    assert _simple_api_file_metadata(Response()) == {SDIST_HASH: {}}


def test_simple_api_metadata_keyed_by_normalized_sha256():
    class Response:
        content = json.dumps(
            {
                "files": [
                    {
                        "filename": "six-1.17.0-py2.py3-none-any.whl",
                        "url": "https://files.pythonhosted.org/download/abc123",
                        "hashes": {"sha256": WHEEL_HASH.upper()},
                        "size": 61000,
                    }
                ]
            }
        ).encode()
        headers = {"Content-Type": "application/vnd.pypi.simple.v1+json"}

    metadata = _simple_api_file_metadata(Response())
    assert metadata == {WHEEL_HASH: {"size": 61000}}


def test_files_for_lockfile_hashes_matches_metadata_by_digest(monkeypatch):
    first_hash = "b" * 64
    second_hash = "c" * 64
    filename = "six-1.17.0-py2.py3-none-any.whl"
    page_url = "https://index.example/simple/six/"

    class Response:
        content = json.dumps(
            {
                "files": [
                    {
                        "filename": filename,
                        "url": "https://files.example/first/" + filename,
                        "hashes": {"sha256": first_hash},
                        "size": 123,
                        "upload-time": "2022-01-01T00:00:00Z",
                    },
                    {
                        "filename": filename,
                        "url": "https://files.example/second/" + filename,
                        "hashes": {"sha256": second_hash},
                        "size": 456,
                        "upload-time": "2022-01-02T00:00:00Z",
                    },
                ]
            }
        ).encode()
        headers = {"Content-Type": "application/vnd.pypi.simple.v1+json"}
        encoding = "utf-8"
        url = page_url

        def raise_for_status(self):
            pass

    class Session:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def get(self, request_url, **kwargs):
            assert request_url == page_url
            return Response()

    monkeypatch.setattr(
        "pipenv.utils.internet.get_requests_session", lambda **kwargs: Session()
    )
    files = _files_for_lockfile_hashes(
        "six", "https://index.example/simple", [f"sha256:{first_hash}"]
    )
    assert files == [
        {
            "name": filename,
            "url": "https://files.example/first/" + filename,
            "hashes": {"sha256": first_hash},
            "size": 123,
            "upload-time": datetime.datetime(2022, 1, 1, tzinfo=datetime.timezone.utc),
        }
    ]


@pytest.mark.parametrize(
    "exc",
    [
        pytest.param(RequestException("boom"), id="request-error"),
        pytest.param(Timeout("timed out"), id="timeout"),
    ],
)
def test_index_lookup_uses_retries_timeout_and_names_package(monkeypatch, exc):
    captured = {}

    class Session:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def get(self, url, **kwargs):
            captured["timeout"] = kwargs["timeout"]
            raise exc

    def fake_session(**kwargs):
        captured.update(kwargs)
        return Session()

    monkeypatch.setattr("pipenv.utils.internet.get_requests_session", fake_session)
    monkeypatch.setattr("pipenv.environments.PIPENV_IS_CI", True)
    monkeypatch.setenv("PIPENV_MAX_RETRIES", "3")
    monkeypatch.setenv("PIPENV_REQUESTS_TIMEOUT", "7")

    with pytest.raises(
        PylockGenerationError,
        match=r"package 'six'.*https://index.example/simple",
    ):
        _files_for_lockfile_hashes(
            "six", "https://index.example/simple", [f"sha256:{SDIST_HASH}"]
        )

    assert captured["max_retries"] == 3
    assert captured["timeout"] == 7


def test_lock_exits_nonzero_when_pylock_generation_fails(monkeypatch):
    from unittest import mock

    from pipenv.routines.context import RoutineContext
    from pipenv.routines.lock import do_lock

    project = mock.MagicMock()
    project.settings.get.side_effect = lambda key, default=None: {
        "allow_prereleases": None,
        "use_default_constraints": True,
    }.get(key, default)
    project.pipfile.get_package_categories.return_value = ["default"]
    project.pipfile.exists = True
    project.pipfile.parsed = {"packages": {}}
    project.lockfile.as_dict.return_value = {"default": {}, "_meta": {}}
    project.lockfile.meta.return_value = {}
    project.lockfile.hash.return_value = "deadbeef"
    project.lockfile.write.side_effect = PylockGenerationError("boom")

    monkeypatch.setattr(
        "pipenv.routines.install.install_build_system_packages",
        lambda *args, **kwargs: None,
    )
    monkeypatch.setattr(
        "pipenv.utils.resolver.venv_resolve_deps", lambda *args, **kwargs: None
    )

    with pytest.raises(SystemExit) as excinfo:
        do_lock(project, RoutineContext.from_cli(write=True, quiet=True))

    assert excinfo.value.code == 1


def test_local_simple_index_reads_project_page(tmp_path):
    project = tmp_path / "six"
    project.mkdir()
    filename = "six-1.17.0.tar.gz"
    (project / "index.html").write_text(
        f'<a href="{filename}#sha256={SDIST_HASH}">{filename}</a>'
    )
    files = _files_for_lockfile_hashes("six", tmp_path.as_uri(), [f"sha256:{SDIST_HASH}"])
    assert [file["url"] for file in files] == [(project / filename).as_uri()]


def test_missing_sha256_is_reported_before_index_lookup():
    with pytest.raises(PylockGenerationError, match="No SHA256 hashes recorded"):
        _files_for_lockfile_hashes("six", "https://index.example/simple", ["sha512:abcd"])


@pytest.fixture
def cache_warning():
    # Other CLI tests may reconfigure root logging before these tests run.
    from unittest.mock import patch

    from pipenv.patched.pip._vendor.cachecontrol import controller

    with patch.object(controller.logger, "warning") as warning:
        yield warning


@pytest.mark.parametrize("legacy", [False, True])
def test_pylock_reuses_resolver_simple_page(tmp_path, monkeypatch, cache_warning, legacy):
    """An index varying on Accept must serve both clients from one cache entry."""
    from email.utils import formatdate
    from io import BytesIO

    from pipenv.patched.pip._vendor.requests.adapters import HTTPAdapter
    from pipenv.patched.pip._vendor.urllib3 import HTTPResponse
    from pipenv.resolver import PEP691Client
    from pipenv.utils.internet import get_requests_session

    index = "https://index.example/simple/"
    filename = "six-1.17.0.tar.gz"
    body = json.dumps(
        {
            "meta": {"api-version": "1.0"},
            "name": "six",
            "files": [
                {"filename": filename, "url": filename, "hashes": {"sha256": SDIST_HASH}}
            ],
        }
    ).encode()
    requests = []

    def send(adapter, request, *args, **kwargs):
        assert "If-None-Match" not in request.headers
        requests.append(request.url)
        response = HTTPResponse(
            body=BytesIO(body),
            preload_content=False,
            status=200,
            headers={
                "Content-Type": "application/vnd.pypi.simple.v1+json",
                "Date": formatdate(usegmt=True),
                "Cache-Control": "max-age=600",
                "Vary": "Accept, Accept-Encoding",
                "ETag": '"six-page"',
            },
        )
        adapter.controller.cache_response(request, response, body=body)
        return HTTPAdapter.build_response(adapter, request, response)

    def session(**kwargs):
        return get_requests_session(cache_dir=str(tmp_path), **kwargs)

    monkeypatch.setattr(HTTPAdapter, "send", send)
    monkeypatch.setattr("pipenv.utils.internet.get_requests_session", session)
    if legacy:
        # Seed the variant written by pylock before 2026.17.1.
        old_accept = (
            "application/vnd.pypi.simple.v1+json, "
            "application/vnd.pypi.simple.v1+html;q=0.2, text/html;q=0.1"
        )
        with session() as client:
            client.get(index + "six/", headers={"Accept": old_accept})
        requests.clear()

    for _ in range(2):
        with session() as client:
            assert PEP691Client(client).fetch(index, "six").status == "fresh"
        files = _files_for_lockfile_hashes("six", index, [f"sha256:{SDIST_HASH}"])
        assert files[0]["name"] == filename

    cache_warning.assert_not_called()
    assert requests == [index + "six/"]


def test_unreadable_cache_entry_still_warns(tmp_path, cache_warning):
    from pipenv.patched.pip._vendor.requests import Request
    from pipenv.utils.internet import get_requests_session

    url = "https://index.example/simple/six/"
    with get_requests_session(cache_dir=str(tmp_path)) as session:
        adapter = session.get_adapter(url)
        adapter.cache.set(url, b"unreadable metadata")
        adapter.cache.set_body(url, b"unused")
        request = session.prepare_request(Request("GET", url))
        assert not adapter.controller.cached_request(request)
    cache_warning.assert_called_once_with(
        "Cache entry deserialization failed, entry ignored"
    )
