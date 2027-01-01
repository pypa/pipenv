"""Removing a virtualenv with read-only files, such as those of a git checkout."""

import os
import stat
from unittest import mock

import pytest

from pipenv.utils import virtualenv

windows_only = pytest.mark.skipif(
    os.name != "nt", reason="only Windows refuses to delete read-only files"
)


@pytest.fixture
def venv(tmp_path):
    path = tmp_path / "venv"
    path.mkdir()
    return path


def cleanup(location):
    project = mock.MagicMock()
    project.venv_locator.location = location
    return virtualenv.cleanup_virtualenv(project)


def add_read_only_file(directory):
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "pack.idx"
    path.touch()
    path.chmod(stat.S_IREAD)
    return path


@pytest.fixture
def add_read_only_junction():
    import _winapi

    paths = []

    def add(path, target):
        _winapi.CreateJunction(str(target), str(path))
        paths.append(path)
        # Path.chmod() would change the target from Python 3.13.
        os.chmod(path, stat.S_IREAD)
        assert path.lstat().st_file_attributes & stat.FILE_ATTRIBUTE_READONLY

    yield add
    # pytest can't delete a read-only junction from its temporary directory.
    for path in paths:
        if os.path.lexists(path):
            os.chmod(path, stat.S_IWRITE)


@pytest.mark.utils
def test_read_only_files_are_removed(venv, capsys):
    objects = venv / "src" / "demo" / ".git" / "objects"
    add_read_only_file(objects / "pack")
    (objects / "info").mkdir()
    (objects / "info").chmod(stat.S_IREAD)

    assert cleanup(venv) is True
    assert not venv.exists()
    assert "Error" not in capsys.readouterr().err


@pytest.mark.utils
@windows_only
def test_read_only_file_in_use_is_reported(venv, capsys):
    path = add_read_only_file(venv)
    # With this, handle_remove_readonly would report success.
    venv.chmod(stat.S_IREAD)

    with path.open():
        assert cleanup(venv) is False

    assert path.exists()
    assert "WinError 32" in capsys.readouterr().err


@pytest.mark.utils
@windows_only
def test_target_of_a_junction_is_not_changed(venv, tmp_path, add_read_only_junction):
    outside = add_read_only_file(tmp_path / "outside")
    add_read_only_junction(venv / "link", outside.parent)

    assert cleanup(venv) is True
    assert not venv.exists()
    assert not outside.stat().st_mode & stat.S_IWRITE


@pytest.mark.utils
@windows_only
def test_read_only_junction_as_virtualenv_is_not_removed(
    tmp_path, capsys, add_read_only_junction
):
    outside = add_read_only_file(tmp_path / "outside")
    add_read_only_junction(tmp_path / "venv", outside.parent)

    assert cleanup(tmp_path / "venv") is False
    assert not outside.stat().st_mode & stat.S_IWRITE
    assert "symbolic link" in capsys.readouterr().err
