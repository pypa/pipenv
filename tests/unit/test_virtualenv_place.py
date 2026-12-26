"""Where a virtualenv is created if ``.venv`` or ``VIRTUAL_ENV`` is in use."""

import subprocess
import sys

import pytest

from pipenv.project import Project
from pipenv.utils.virtualenv import _create_virtualenv_cmd, ensure_virtualenv

pytestmark = pytest.mark.utils


@pytest.fixture
def workon_home(tmp_path, monkeypatch):
    """The default place for virtualenvs. The current directory is a project."""
    workon_home = tmp_path / "virtualenvs"
    workon_home.mkdir()
    (tmp_path / "project").mkdir()
    (tmp_path / "project" / "Pipfile").write_text("[packages]\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path / "project")
    monkeypatch.setenv("WORKON_HOME", str(workon_home))
    monkeypatch.setenv("VIRTUALENV_NO_SEED", "1")
    monkeypatch.setenv("PIPENV_YES", "1")
    monkeypatch.delenv("PIPENV_ACTIVE", raising=False)
    monkeypatch.delenv("PIPENV_IGNORE_VIRTUALENVS", raising=False)
    monkeypatch.delenv("PIPENV_VENV_IN_PROJECT", raising=False)
    monkeypatch.delenv("VIRTUAL_ENV", raising=False)
    return workon_home


@pytest.mark.parametrize("active", [False, True])
def test_recreated_in_the_same_place(workon_home, tmp_path, monkeypatch, active):
    place = tmp_path / "project" / ".venv"
    if active:
        place = tmp_path / "elsewhere"
        monkeypatch.setenv("VIRTUAL_ENV", str(place))
    subprocess.run([sys.executable, "-m", "venv", "--without-pip", place], check=True)
    (place / "old").touch()

    ensure_virtualenv(Project(), python=sys.executable, site_packages=True)

    assert (place / ".project").is_file()
    assert (place / "pyvenv.cfg").is_file()
    assert not (place / "old").exists()
    assert not list(workon_home.iterdir())


@pytest.mark.parametrize("relative", [False, True])
def test_active_virtualenv_was_deleted(workon_home, tmp_path, monkeypatch, relative):
    place = tmp_path / "project" / ".venv"
    monkeypatch.setenv("VIRTUAL_ENV", ".venv" if relative else str(place))

    ensure_virtualenv(Project(), python=sys.executable)

    assert (place / ".project").is_file()
    assert (place / "pyvenv.cfg").is_file()
    assert not list(workon_home.iterdir())


def test_empty_directory(workon_home, tmp_path, monkeypatch):
    """E.g. a mounted volume, which stays when a virtualenv in it is removed."""
    place = tmp_path / "volume"
    place.mkdir()
    monkeypatch.setenv("VIRTUAL_ENV", str(place))

    ensure_virtualenv(Project(), python=sys.executable)

    assert (place / ".project").is_file()
    assert (place / "pyvenv.cfg").is_file()
    assert not list(workon_home.iterdir())


def test_directory_that_is_not_a_virtualenv(workon_home, tmp_path, monkeypatch):
    monkeypatch.setenv("VIRTUAL_ENV", str(tmp_path))

    cmd = _create_virtualenv_cmd(Project(), sys.executable)

    assert cmd[-1].parent == workon_home
