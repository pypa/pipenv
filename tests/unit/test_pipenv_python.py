"""``PIPENV_PYTHON`` is the Python of new virtualenvs, existing ones stay."""

import os
import subprocess
import sys

import pytest

from pipenv.project import Project
from pipenv.utils import project as project_utils


@pytest.mark.cli
@pytest.mark.parametrize(
    "args, output",
    [(["run", "python", "-c", "print('it ran')"], "it ran"), ([], "usage: pipenv")],
)
def test_existing_virtualenv_stays(tmp_path, monkeypatch, args, output):
    venv = tmp_path / ".venv"
    subprocess.run([sys.executable, "-m", "venv", "--without-pip", venv], check=True)
    package = venv / "package"
    package.touch()
    (tmp_path / "Pipfile").write_text("[packages]\n", encoding="utf-8")
    monkeypatch.setenv("PIPENV_PYTHON", "python3")
    monkeypatch.setenv("PIPENV_IGNORE_VIRTUALENVS", "1")
    monkeypatch.delenv("PIPENV_PIPFILE", raising=False)

    result = subprocess.run(
        [sys.executable, "-m", "pipenv", *args],
        cwd=tmp_path,
        capture_output=True,
        check=False,
        text=True,
    )

    assert package.exists()
    assert output in result.stdout, result.stderr


@pytest.mark.utils
@pytest.mark.parametrize("option, expected", [(None, "3.11"), ("3.12", "3.12")])
def test_system_uses_the_setting(tmp_path, monkeypatch, option, expected):
    """With ``--system``, there is no virtualenv that could be replaced."""
    (tmp_path / "Pipfile").write_text("[packages]\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PIPENV_PYTHON", "3.11")
    monkeypatch.setenv("PIP_PYTHON_PATH", "")
    monkeypatch.setattr(
        project_utils,
        "find_a_system_python",
        lambda python, pyenv_only=False: f"/pythons/{python}",
    )

    project_utils.ensure_project(Project(), python=option, system=True)

    assert os.environ["PIP_PYTHON_PATH"] == f"/pythons/{expected}"
