"""``--python`` with a name like ``python3`` or ``pypy3`` and an existing virtualenv."""

import subprocess
import sys
from types import SimpleNamespace

import pytest

from pipenv.project import Project
from pipenv.utils import virtualenv
from pipenv.utils.processes import subprocess_run
from pipenv.utils.project import ensure_project

pytestmark = pytest.mark.utils


class Removed(Exception):
    """Raised in the place of removing the virtualenv."""


@pytest.fixture
def project(tmp_path, monkeypatch):
    """A project with a virtualenv of the Python that runs the tests."""
    subprocess.run(
        [sys.executable, "-m", "venv", "--without-pip", tmp_path / ".venv"], check=True
    )
    (tmp_path / "Pipfile").write_text("[packages]\n", encoding="utf-8")

    def remove(project, bare=True):
        raise Removed

    monkeypatch.setattr(virtualenv, "cleanup_virtualenv", remove)
    monkeypatch.setenv("PIPENV_IGNORE_VIRTUALENVS", "1")
    monkeypatch.setenv("PIPENV_YES", "1")
    monkeypatch.setenv("PIP_PYTHON_PATH", "")
    monkeypatch.chdir(tmp_path)
    return Project()


def find(monkeypatch, path):
    monkeypatch.setattr(
        virtualenv, "find_a_system_python", lambda name, pyenv_only=False: path
    )


@pytest.mark.parametrize("name", ["python", "python3", "pypy3.11", "3.14t"])
def test_name_of_the_python_in_use(project, monkeypatch, name):
    find(monkeypatch, sys.executable)

    ensure_project(project, python=name)


def test_other_site_packages_setting(project, monkeypatch):
    find(monkeypatch, sys.executable)

    with pytest.raises(Removed):
        ensure_project(project, python="python3", site_packages=True)


def test_virtualenv_without_its_python(project, monkeypatch):
    find(monkeypatch, sys.executable)
    for path in project.venv_locator.scripts_location.glob("python*"):
        path.unlink()

    with pytest.raises(Removed):
        ensure_project(project, python="python3")


def test_another_python_of_the_same_version(project, monkeypatch):
    find(monkeypatch, "another-python")

    def run(cmd, **kwargs):
        if cmd[0] == "another-python":
            return SimpleNamespace(returncode=0, stdout=f"{sys.version} [PyPy]\n")
        return subprocess_run(cmd, **kwargs)

    monkeypatch.setattr(virtualenv, "subprocess_run", run)

    with pytest.raises(Removed):
        ensure_project(project, python="pypy3")


def test_python_that_does_not_start(tmp_path):
    missing = str(tmp_path / "python")

    assert not virtualenv._is_same_python(missing, sys.executable)
    assert not virtualenv._is_same_python(missing, missing)


def test_virtualenv_startup_output_does_not_trigger_removal(
    project, monkeypatch, tmp_path
):
    find(monkeypatch, sys.executable)
    packages = next((tmp_path / ".venv").rglob("site-packages"))
    (packages / "sitecustomize.py").write_text(
        'print("startup message")\n', encoding="utf-8"
    )

    ensure_project(project, python="python3")


@pytest.mark.parametrize("failed", ["requested", "existing"])
def test_failed_probe_cannot_confirm_a_match(monkeypatch, failed):
    def run(cmd):
        return SimpleNamespace(returncode=int(cmd[0] == failed), stdout="same output\n")

    monkeypatch.setattr(virtualenv, "subprocess_run", run)
    assert not virtualenv._is_same_python("requested", "existing")
