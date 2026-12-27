"""``--python`` with a path that is relative to the project."""

import os
import sys
from pathlib import Path

import pytest

from pipenv.utils.virtualenv import find_a_system_python

pytestmark = pytest.mark.utils


@pytest.fixture
def python(monkeypatch):
    """The only Python in the ``PATH``."""
    python = Path(sys.executable)
    monkeypatch.setenv("PATH", str(python.parent))
    return python


def test_relative_path_becomes_absolute(python, monkeypatch):
    monkeypatch.chdir(python.parent)

    found = find_a_system_python(os.path.join(os.curdir, python.name))

    assert os.path.isabs(found)
    assert os.path.samefile(found, python)


def test_relative_path_through_a_symlink(python, tmp_path, monkeypatch):
    """Keep the final symlink while resolving ".." as the platform does."""
    # Windows normalizes ".." before following link. POSIX follows link first.
    parent = tmp_path / ("project" if os.name == "nt" else "pythons")
    (tmp_path / "pythons" / "current").mkdir(parents=True)
    (tmp_path / "project").mkdir()
    try:
        (parent / "bin").symlink_to(python.parent, target_is_directory=True)
        (tmp_path / "project" / "link").symlink_to(
            tmp_path / "pythons" / "current", target_is_directory=True
        )
    except OSError:
        pytest.skip("cannot create symlinks")
    monkeypatch.chdir(tmp_path / "project")

    found = find_a_system_python(os.path.join("link", os.pardir, "bin", python.name))

    # "bin" is a symlink too, but it doesn't have to be resolved.
    assert found == str(parent.resolve() / "bin" / python.name)


def test_folder_with_the_name_of_a_python(python, tmp_path, monkeypatch):
    (tmp_path / python.name).mkdir()
    monkeypatch.chdir(tmp_path)

    assert find_a_system_python(python.name) == str(python)
