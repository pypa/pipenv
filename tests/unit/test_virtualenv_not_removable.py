"""``--python`` if the existing virtualenv can't be removed."""

from unittest import mock

import pytest

from pipenv.utils import virtualenv


@pytest.mark.utils
def test_only_one_attempt(monkeypatch, capsys):
    # The error for a .venv that is a symbolic link.
    rmtree = mock.Mock(side_effect=OSError("Cannot call rmtree on a symbolic link"))
    monkeypatch.setattr(virtualenv.shutil, "rmtree", rmtree)
    monkeypatch.setattr(virtualenv, "ensure_python", lambda project, python: python)
    monkeypatch.setenv("PIPENV_YES", "1")
    project = mock.MagicMock()
    project.s.PIPENV_USE_SYSTEM = False
    project.venv_locator.exists = True
    project.venv_locator.location = "/project/.venv"

    with pytest.raises(SystemExit) as exit_info:
        virtualenv.ensure_virtualenv(project, python="/usr/bin/python3")

    assert exit_info.value.code == 1
    assert rmtree.call_count == 1


@pytest.mark.utils
def test_partial_removal_stops_recreation(monkeypatch, tmp_path):
    from pipenv.project import Project

    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("PIPENV_PIPFILE", raising=False)
    monkeypatch.setenv("PIPENV_VENV_IN_PROJECT", "1")
    monkeypatch.setenv("PIPENV_IGNORE_VIRTUALENVS", "1")
    monkeypatch.setenv("PIPENV_YES", "1")
    (tmp_path / "Pipfile").touch()
    project = Project(chdir=False)
    scripts = project.venv_locator.scripts_location
    assert scripts.parent == tmp_path / ".venv"
    scripts.mkdir(parents=True)
    activate = scripts / ("activate.bat" if scripts.name == "Scripts" else "activate")
    activate.touch()
    assert project.venv_locator.exists

    def partial_removal(path, **kwargs):
        activate.unlink()
        raise PermissionError("Cannot remove remaining files")

    create = mock.Mock()
    monkeypatch.setattr(virtualenv.shutil, "rmtree", partial_removal)
    monkeypatch.setattr(virtualenv, "ensure_python", lambda project, python: python)
    monkeypatch.setattr(virtualenv, "do_create_virtualenv", create)

    with pytest.raises(SystemExit) as exit_info:
        virtualenv.ensure_virtualenv(project, python="python")

    assert exit_info.value.code == 1
    assert not project.venv_locator.exists
    create.assert_not_called()


@pytest.mark.utils
@pytest.mark.parametrize("leftovers, removed", [([], True), (["lib"], False)])
def test_empty_mounted_volume_counts_as_removed(
    monkeypatch, tmp_path, leftovers, removed
):
    for name in leftovers:
        (tmp_path / name).mkdir()
    rmtree = mock.Mock(side_effect=OSError(16, "Device or resource busy"))
    monkeypatch.setattr(virtualenv.shutil, "rmtree", rmtree)
    project = mock.MagicMock()
    project.venv_locator.location = tmp_path

    assert virtualenv.cleanup_virtualenv(project) is removed
