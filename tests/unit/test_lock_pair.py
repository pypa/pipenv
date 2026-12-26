"""Publication failures must leave both lock formats unchanged."""

from pathlib import Path

import pytest

from pipenv.project import Project
from pipenv.utils.pylock import PylockFile, PylockGenerationError


@pytest.mark.parametrize("existing_json", [True, False])
@pytest.mark.parametrize("existing_toml", [True, False])
@pytest.mark.parametrize("failure", ["generate", "serialize", "first", "second"])
def test_failed_pair_write(tmp_path, monkeypatch, existing_json, existing_toml, failure):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "Pipfile").write_text(
        '[packages]\n[pipenv]\nlock_format = "both"\npylock_name = "ci"\n'
    )
    project = Project(chdir=False)
    path = tmp_path / "Pipfile.lock"
    pylock = tmp_path / "pylock.ci.toml"
    if existing_json:
        path.write_bytes(b'{"default": {}, "develop": {}}\r\n')
    if existing_toml:
        pylock.write_bytes(b'lock-version = "1.0"\npackages = []\n')
    candidate = {"_meta": project.lockfile.meta(), "default": {}, "develop": {}}

    def snapshot():
        return {p: p.read_bytes() for p in tmp_path.iterdir() if p.is_file()}

    before = snapshot()

    def fail(*args, **kwargs):
        assert snapshot() == before
        raise OSError(failure)

    replace = Path.replace

    def fail_publish(source, target):
        if target == (path if failure == "first" else pylock):
            if failure == "second":
                assert path.read_bytes() != before.get(path)
            raise OSError(failure)
        return replace(source, target)

    if failure == "generate":
        monkeypatch.setattr(PylockFile, "from_lockfile", fail)
    elif failure == "serialize":
        monkeypatch.setattr(PylockFile, "write", fail)
    else:
        monkeypatch.setattr(Path, "replace", fail_publish)

    with pytest.raises(PylockGenerationError, match=failure):
        project.lockfile.write(candidate)
    assert snapshot() == before


def test_failed_second_rename_preserves_concurrent_json_edit(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "Pipfile").write_text('[packages]\n[pipenv]\nlock_format = "both"\n')
    project = Project(chdir=False)
    target = tmp_path / "Pipfile.lock"
    target.write_bytes(b"original")
    external = b"external"
    candidate = {"_meta": project.lockfile.meta(), "default": {}, "develop": {}}
    replace = Path.replace

    def fail_second(source, destination):
        if destination == tmp_path / "pylock.toml":
            target.write_bytes(external)
            raise OSError("second rename failed")
        return replace(source, destination)

    monkeypatch.setattr(Path, "replace", fail_second)
    with pytest.raises(PylockGenerationError, match="second rename failed"):
        project.lockfile.write(candidate)
    assert target.read_bytes() == external
