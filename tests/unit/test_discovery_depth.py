import errno
import os
from pathlib import Path

import pytest

from pipenv.utils.pipfile import find_pipfile
from pipenv.utils.shell import find_requirements


@pytest.mark.parametrize(
    ("find", "filenames"),
    [
        (find_pipfile, ("Pipfile", "pyproject.toml")),
        (find_requirements, ("requirements.txt",)),
    ],
)
def test_no_inherit_skips_parents(tmp_path, monkeypatch, find, filenames):
    monkeypatch.chdir(tmp_path)
    checked = []
    isfile = os.path.isfile

    def record_check(path):
        checked.append(Path(path))
        return isfile(path)

    monkeypatch.setattr(os.path, "isfile", record_check)
    with pytest.raises(RuntimeError):
        find(max_depth=2)
    assert checked == [tmp_path.resolve() / name for name in filenames]


@pytest.mark.parametrize(
    ("find", "filename"),
    [(find_pipfile, "Pipfile"), (find_requirements, "requirements.txt")],
)
def test_discovery_includes_last_allowed_parent(tmp_path, monkeypatch, find, filename):
    child = tmp_path / "child"
    child.mkdir()
    monkeypatch.chdir(child)
    candidate = tmp_path / filename
    candidate.touch()
    with pytest.raises(RuntimeError):
        find(max_depth=2)
    assert find(max_depth=3) == str(candidate.resolve())


@pytest.mark.parametrize("child", [".", "child"])
@pytest.mark.parametrize(
    ("find", "filename"),
    [(find_pipfile, "Pipfile"), (find_requirements, "requirements.txt")],
)
def test_discovery_ignores_inaccessible_neighbours(
    tmp_path, monkeypatch, find, filename, child
):
    """A stale mount or a socket next to the project must not stop the search."""
    candidate = tmp_path / filename
    candidate.touch()
    neighbour = tmp_path / "neighbour"
    neighbour.touch()
    (tmp_path / child).mkdir(exist_ok=True)
    monkeypatch.chdir(tmp_path / child)
    stat = Path.stat

    def fail_for_neighbour(path, **kwargs):
        if path.name == neighbour.name:
            raise OSError(errno.EIO, "Input/output error", str(path))
        return stat(path, **kwargs)

    monkeypatch.setattr(Path, "stat", fail_for_neighbour)
    assert find(max_depth=3) == str(candidate.resolve())


@pytest.mark.parametrize(
    ("find", "filename"),
    [(find_pipfile, "Pipfile"), (find_requirements, "requirements.txt")],
)
def test_discovery_skips_a_directory_with_the_searched_name(
    tmp_path, monkeypatch, find, filename
):
    candidate = tmp_path / filename
    candidate.touch()
    child = tmp_path / "child"
    (child / filename).mkdir(parents=True)
    monkeypatch.chdir(child)
    assert find(max_depth=3) == str(candidate.resolve())
