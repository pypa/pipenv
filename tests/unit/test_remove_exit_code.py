"""``pipenv remove`` exits non-zero when the virtualenv can't be removed."""

import sys
from unittest import mock

import pytest

from pipenv.cli import cli
from pipenv.utils import virtualenv


@pytest.fixture
def venv(monkeypatch, tmp_path):
    """The virtualenv of the project in the current directory."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("PIPENV_PIPFILE", raising=False)
    monkeypatch.setenv("PIPENV_IGNORE_VIRTUALENVS", "1")
    monkeypatch.setenv("PIPENV_VENV_IN_PROJECT", "1")
    (tmp_path / "Pipfile").touch()
    scripts = virtualenv.virtualenv_scripts_dir(tmp_path / ".venv")
    scripts.mkdir(parents=True)
    for name in ("activate", "activate.bat"):
        (scripts / name).touch()
    return tmp_path / ".venv"


def run(monkeypatch, command):
    monkeypatch.setattr(sys, "argv", ["pipenv", command])
    try:
        return cli()
    except SystemExit as e:
        return e.code


@pytest.mark.cli
@pytest.mark.parametrize("command", ["remove", "--rm"])
def test_removed(monkeypatch, venv, command):
    assert run(monkeypatch, command) == 0
    assert not venv.exists()


@pytest.mark.cli
@pytest.mark.parametrize("command", ["remove", "--rm"])
def test_not_removed(monkeypatch, capsys, venv, command):
    rmtree = mock.Mock(side_effect=PermissionError(13, "Permission denied"))
    monkeypatch.setattr(virtualenv.shutil, "rmtree", rmtree)

    assert run(monkeypatch, command) == 1
    assert "Permission denied" in capsys.readouterr().err
