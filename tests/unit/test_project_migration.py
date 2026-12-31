import json

import pytest

from pipenv.exceptions import PipenvUsageError
from pipenv.project import Project
from pipenv.routines.migrate import migrate
from pipenv.utils.pylock import PylockFile
from pipenv.vendor import tomlkit


@pytest.fixture
def root(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("PIPENV_PIPFILE", raising=False)
    (tmp_path / "Pipfile").write_bytes(b'[packages]\nidna = "==3.10"\n\n[dev-packages]\n')
    return tmp_path


@pytest.fixture
def locked_project(root, monkeypatch):
    project = Project(chdir=False)
    digest = "a" * 64
    data = {
        "_meta": project.lockfile.meta(),
        "default": {"idna": {"version": "==3.10", "hashes": [f"sha256:{digest}"]}},
        "develop": {},
    }
    (root / "Pipfile.lock").write_bytes(json.dumps(data).encode("utf-8"))
    wheel = "idna-3.10-py3-none-any.whl"
    monkeypatch.setattr(
        "pipenv.utils.pylock._files_for_lockfile_hashes",
        lambda *args, **kwargs: [
            {
                "name": wheel,
                "url": f"https://example.org/{wheel}",
                "hashes": {"sha256": digest},
            }
        ],
    )
    return project, data["default"]["idna"]


@pytest.mark.parametrize(
    "options",
    [{}, {"dry_run": True}, {"keep_legacy": True}],
    ids=["normal", "dry-run", "keep-legacy"],
)
@pytest.mark.parametrize("extra", [b'["six==1.17.0"]', b"[]"], ids=["http", "empty"])
def test_migrate_refuses_legacy_lock_with_extras(root, locked_project, options, extra):
    project, _ = locked_project
    (root / "pyproject.toml").write_bytes(
        b'[project]\nname = "mig"\nversion = "1"\n\n'
        b"[project.optional-dependencies]\nhttp = " + extra + b"\n"
    )
    before = {path: path.read_bytes() for path in root.iterdir()}
    with pytest.raises(PipenvUsageError, match="Pipfile.lock cannot represent"):
        migrate(project, **options)
    assert set(root.iterdir()) == set(before)
    assert {path: path.read_bytes() for path in before} == before


def test_migrate_extras_without_legacy_lock(root):
    dest = root / "pyproject.toml"
    dest.write_bytes(
        b'[project]\nname = "mig"\nversion = "1"\n\n'
        b'[project.optional-dependencies]\nhttp = ["six==1.17.0"]\n'
    )
    migrate(Project(chdir=False))
    metadata = tomlkit.parse(dest.read_text(encoding="utf-8"))["project"]
    assert metadata["dependencies"] == ["idna==3.10"]
    assert metadata["optional-dependencies"] == {"http": ["six==1.17.0"]}
    assert not (root / "pylock.toml").exists()


def test_migrate_legacy_lock_preserves_pin_and_hash(root, locked_project):
    project, pin = locked_project
    migrate(project)
    lock = PylockFile.from_path(root / "pylock.toml").convert_to_pipenv_lockfile()
    assert lock["default"]["idna"]["version"] == pin["version"]
    assert lock["default"]["idna"]["hashes"] == pin["hashes"]
