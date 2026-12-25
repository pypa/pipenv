from pathlib import Path

import pytest

from pipenv.utils.pipfile import find_pipfile
from pipenv.utils.shell import find_requirements


@pytest.mark.parametrize("find", [find_pipfile, find_requirements])
def test_no_inherit_skips_parent_listing(tmp_path, monkeypatch, find):
    monkeypatch.chdir(tmp_path)
    listed = []
    iterdir = Path.iterdir

    def record_listing(path):
        listed.append(path)
        return iterdir(path)

    monkeypatch.setattr(Path, "iterdir", record_listing)
    with pytest.raises(RuntimeError):
        find(max_depth=2)
    assert listed == [tmp_path.resolve()]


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
