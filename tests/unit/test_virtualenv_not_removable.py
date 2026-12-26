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
