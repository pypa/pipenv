import datetime
import json

from pipenv.utils.pylock import (
    PylockFile,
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
                "_meta": {"sources": [{"name": "pypi", "url": "https://pypi.org/simple"}]},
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
        f"sha256:{WHEEL_HASH}", f"sha256:{SDIST_HASH}"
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
                "_meta": {"sources": [{"name": "pypi", "url": "https://pypi.org/simple"}]},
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
        f"sha256:{WHEEL_HASH}", f"sha256:{SDIST_HASH}"
    }


def test_unknown_hash_does_not_create_a_fake_wheel(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "pipenv.utils.pylock._files_for_lockfile_hashes", lambda *args: []
    )
    lockfile = tmp_path / "Pipfile.lock"
    lockfile.write_text(
        json.dumps(
            {
                "_meta": {"sources": [{"name": "pypi", "url": "https://pypi.org/simple"}]},
                "default": {"six": {"version": "==1.17.0", "hashes": [f"sha256:{SDIST_HASH}"]}},
                "develop": {},
            }
        )
    )

    pylock = PylockFile.from_lockfile(lockfile)
    package = pylock.packages[0]
    assert "wheels" not in package
    assert "sdist" not in package
    assert package["tool"]["pipenv"]["hashes"] == [f"sha256:{SDIST_HASH}"]

    pylock.write()
    converted = PylockFile.from_path(pylock.path).convert_to_pipenv_lockfile()
    assert converted["default"]["six"]["hashes"] == [f"sha256:{SDIST_HASH}"]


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
