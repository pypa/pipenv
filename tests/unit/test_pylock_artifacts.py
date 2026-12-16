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


def test_unknown_hash_fails_pylock_generation(tmp_path, monkeypatch):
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

    monkeypatch.setattr(
        "pipenv.utils.internet.get_requests_session", fake_session
    )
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
