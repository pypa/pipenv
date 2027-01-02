"""``pipenv --clear`` removes ``PIPENV_CACHE_DIR``, which can be any directory."""

import os
from pathlib import Path
from unittest import mock

import pytest

from pipenv.environments import Setting
from pipenv.exceptions import PipenvUsageError
from pipenv.resolver.manifest_cache import ParsedManifestCache
from pipenv.routines import clear
from pipenv.utils.fileutils import extended_length_path


@pytest.fixture
def project(tmp_path, monkeypatch):
    """A project that is neither in the home nor in the current directory."""
    for name in ("home", "project", "work"):
        (tmp_path / name).mkdir()
    for name in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(tmp_path / "home"))
    monkeypatch.setenv("PROJECT", str(tmp_path / "project"))
    monkeypatch.setenv("EMPTY", "")
    monkeypatch.chdir(tmp_path / "work")
    project = mock.MagicMock()
    project.pipfile.project_directory = str(tmp_path / "project")
    return project


def _clear(project, monkeypatch, cache_dir):
    """Return the directories that ``shutil.rmtree`` was asked to remove."""
    removed = []
    monkeypatch.setattr(
        clear.shutil, "rmtree", lambda path, **kwargs: removed.append(Path(path))
    )
    monkeypatch.setenv("PIPENV_CACHE_DIR", cache_dir)
    project.s = Setting()
    try:
        clear.do_clear(project)
    except PipenvUsageError as error:
        assert "Refusing to remove" in str(error)
        assert removed == []
    return removed


@pytest.mark.utils
@pytest.mark.parametrize("cache_dir", ["${EMPTY}/", "~", ".", "$PROJECT", "~/.."])
def test_clear_refuses_a_directory_that_holds_more(project, monkeypatch, cache_dir):
    assert _clear(project, monkeypatch, cache_dir) == []


@pytest.mark.utils
def test_clear_refuses_long_cache_dir_containing_project(project, tmp_path, monkeypatch):
    cache_dir = tmp_path / ("project-cache/" * 20)
    project_dir = cache_dir / "project"
    extended_length_path(project_dir).mkdir(parents=True)
    project.pipfile.project_directory = str(project_dir)

    assert _clear(project, monkeypatch, str(cache_dir)) == []


@pytest.mark.utils
def test_clear_refuses_the_root_of_another_drive(project, monkeypatch):
    monkeypatch.setattr(clear, "_contains", lambda directory, path: False)
    assert _clear(project, monkeypatch, "${EMPTY}/") == []


@pytest.mark.utils
@pytest.mark.skipif(os.name == "nt", reason="creating links needs special rights")
def test_clear_follows_links(project, tmp_path, monkeypatch):
    (tmp_path / "disk" / "home").mkdir(parents=True)
    (tmp_path / "link").symlink_to(tmp_path / "disk" / "home")
    monkeypatch.setenv("HOME", str(tmp_path / "link"))
    assert _clear(project, monkeypatch, str(tmp_path / "disk")) == []


@pytest.mark.utils
@pytest.mark.parametrize("exists", [True, False])
def test_clear_removes_a_cache_directory(project, tmp_path, monkeypatch, exists):
    if exists:
        (tmp_path / "home" / "cache").mkdir()
    expected = extended_length_path(tmp_path / "home" / "cache")
    assert _clear(project, monkeypatch, "~/cache")[0] == expected


@pytest.mark.utils
def test_clear_removes_long_cache_paths(project, tmp_path, monkeypatch):
    pip_cache = tmp_path / "pip-cache"
    pip_cache.mkdir()
    monkeypatch.setattr(
        "pipenv.patched.pip._internal.locations.USER_CACHE_DIR", str(pip_cache)
    )
    # The manifests add more than 100 characters, which exceeds the Windows limit.
    cache_dir = tmp_path / ("project-cache/" * 13)
    manifests = ParsedManifestCache(cache_dir / "pipenv-manifests")
    manifests.put("https://pypi.org/simple", "six", [], etag="v1", ttl_seconds=600)
    assert manifests.get("https://pypi.org/simple", "six") is not None
    monkeypatch.setenv("PIPENV_CACHE_DIR", str(cache_dir))
    project.s = Setting()

    clear.do_clear(project)

    # On Windows, exists() is False for a path this long without the prefix.
    assert not extended_length_path(cache_dir).exists()


@pytest.mark.utils
def test_clear_removes_the_default_if_the_value_is_empty(project, monkeypatch):
    default = _clear(project, monkeypatch, "")
    assert Path(default[0]).name in ("pipenv", "Cache")
    assert _clear(project, monkeypatch, "$EMPTY") == default
