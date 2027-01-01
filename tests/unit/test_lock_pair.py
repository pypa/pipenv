"""Publication failures must leave both lock formats unchanged."""

import json
from pathlib import Path

import pytest

from pipenv.project import Project
from pipenv.routines.install import restore_files_on_failure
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


@pytest.fixture
def linked_pair(tmp_path, monkeypatch):
    """A project whose lock files are symlinks into two other directories."""
    root = tmp_path / "project"
    root.mkdir()
    (root / "Pipfile").write_text('[packages]\n[pipenv]\nlock_format = "both"\n')
    links = {}
    for name, original in (
        ("Pipfile.lock", b'{"default": {}, "develop": {}}\n'),
        ("pylock.toml", b'lock-version = "1.0"\npackages = []\n'),
    ):
        shared = tmp_path / f"shared-{name}"
        shared.mkdir()
        (shared / name).write_bytes(original)
        try:
            (root / name).symlink_to(Path("..", shared.name, name))
        except OSError:
            pytest.skip("cannot create symlinks")
        links[root / name] = shared / name
    monkeypatch.chdir(root)
    return links


def test_pair_write_follows_symlinks(linked_pair):
    project = Project(chdir=False)
    candidate = {"_meta": project.lockfile.meta(), "default": {}, "develop": {}}

    project.lockfile.write(candidate)

    assert all(link.is_symlink() for link in linked_pair)
    json_target, pylock_target = linked_pair.values()
    assert json.loads(json_target.read_bytes())["_meta"] == candidate["_meta"]
    assert PylockFile.from_path(pylock_target).data["created-by"] == "pipenv"


def test_pair_write_follows_symlink_to_backup_name(linked_pair):
    # The staged lock must not share a path with the backup of the old one.
    json_link, pylock_link = linked_pair
    target = linked_pair[json_link].rename(linked_pair[json_link].with_name("original"))
    json_link.unlink()
    json_link.symlink_to(target)
    project = Project(chdir=False)
    candidate = {"_meta": project.lockfile.meta(), "default": {}, "develop": {}}

    project.lockfile.write(candidate)

    assert json_link.is_symlink()
    assert json.loads(target.read_bytes())["_meta"] == candidate["_meta"]
    assert PylockFile.from_path(linked_pair[pylock_link]).data["created-by"] == "pipenv"


def test_failed_second_rename_preserves_symlinks(linked_pair, monkeypatch):
    project = Project(chdir=False)
    candidate = {"_meta": project.lockfile.meta(), "default": {}, "develop": {}}
    before = {target: target.read_bytes() for target in linked_pair.values()}
    json_link, pylock_link = linked_pair
    replace = Path.replace

    def fail_second(source, destination):
        # Match both the link and the file it points to.
        if Path(destination).resolve() == linked_pair[pylock_link].resolve():
            assert json_link.read_bytes() != before[linked_pair[json_link]]
            # A rename works only within one filesystem.
            assert source.parent.parent == Path(destination).parent
            raise OSError("second rename failed")
        return replace(source, destination)

    monkeypatch.setattr(Path, "replace", fail_second)
    with pytest.raises(PylockGenerationError, match="second rename failed"):
        project.lockfile.write(candidate)

    assert all(link.is_symlink() for link in linked_pair)
    assert {target: target.read_bytes() for target in linked_pair.values()} == before


@pytest.mark.parametrize("existing", [True, False])
def test_failed_command_restores_symlinked_locks(linked_pair, existing):
    project = Project(chdir=False)
    candidate = {"_meta": project.lockfile.meta(), "default": {}, "develop": {}}
    if not existing:
        for target in linked_pair.values():
            target.unlink()
    before = {t: t.read_bytes() if existing else None for t in linked_pair.values()}

    with pytest.raises(RuntimeError), restore_files_on_failure(project):
        project.lockfile.write(candidate)
        assert all(t.read_bytes() != before[t] for t in linked_pair.values())
        raise RuntimeError("install failed")

    assert all(link.is_symlink() for link in linked_pair)
    after = {t: t.read_bytes() if t.exists() else None for t in linked_pair.values()}
    assert after == before


@pytest.mark.parametrize("existing", [True, False])
@pytest.mark.parametrize("chained", [True, False])
def test_pair_write_rejects_shared_target(linked_pair, existing, chained):
    # Both links lead to one file, directly or through each other.
    json_link, pylock_link = linked_pair
    shared = linked_pair[json_link]
    if not existing:
        shared.unlink()
    pylock_link.unlink()
    pylock_link.symlink_to(json_link.name if chained else json_link.readlink())
    links = {link: link.readlink() for link in linked_pair}
    before = shared.read_bytes() if existing else None
    files = sorted(shared.parent.iterdir())
    project = Project(chdir=False)
    candidate = {"_meta": project.lockfile.meta(), "default": {}, "develop": {}}

    with pytest.raises(PylockGenerationError, match="same file"):
        project.lockfile.write(candidate)

    assert {link: link.readlink() for link in linked_pair} == links
    assert (shared.read_bytes() if shared.exists() else None) == before
    assert sorted(shared.parent.iterdir()) == files
