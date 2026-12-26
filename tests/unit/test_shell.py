import os
from pathlib import Path

import pytest

from pipenv.utils.shell import chdir, get_workon_home


@pytest.mark.parametrize("path", [None, ""])
def test_chdir_without_path_keeps_working_directory(path):
    original = Path.cwd()
    with chdir(path):
        assert Path.cwd() == original


@pytest.mark.parametrize(
    "workon_home",
    [
        "$VENVS/pipenv",
        "${VENVS}/pipenv",
        pytest.param(
            "%VENVS%/pipenv",
            marks=pytest.mark.skipif(os.name != "nt", reason="Windows syntax"),
        ),
    ],
)
def test_get_workon_home_expands_variables(monkeypatch, tmp_path, workon_home):
    monkeypatch.setenv("VENVS", str(tmp_path))
    monkeypatch.setenv("WORKON_HOME", workon_home)

    assert get_workon_home() == tmp_path / "pipenv"
