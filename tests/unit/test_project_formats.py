from pathlib import Path

import pytest

from pipenv.exceptions import PipenvUsageError
from pipenv.project import Project
from pipenv.routines.migrate import migrate
from pipenv.utils.project_formats import read_manifest, write_manifest
from pipenv.vendor import tomlkit


@pytest.fixture
def root(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("PIPENV_PIPFILE", raising=False)
    return tmp_path


@pytest.mark.parametrize(
    "files,manifest,lock",
    [
        (["Pipfile"], "Pipfile", "pipfile"),
        (["Pipfile", "Pipfile.lock"], "Pipfile", "pipfile"),
        (["Pipfile", "pylock.toml"], "Pipfile", "pylock"),
        (["Pipfile", "Pipfile.lock", "pylock.toml"], "Pipfile", "pipfile"),
        (["Pipfile", "pyproject.toml"], "Pipfile", "pipfile"),
        (["pyproject.toml"], "pyproject.toml", "pylock"),
        (["pyproject.toml", "pylock.toml"], "pyproject.toml", "pylock"),
    ],
)
def test_discovery(root, files, manifest, lock):
    for name in files:
        (root / name).write_text("[project]\n" if name == "pyproject.toml" else "")
    project = Project(chdir=False)
    assert Path(project.pipfile.location) == root / manifest
    assert project.settings.lock_format == lock


def test_named_lock(root):
    (root / "Pipfile").touch()
    (root / "pylock.ci.toml").touch()
    project = Project(chdir=False)
    assert Path(project.lockfile.pylock_output_path).name == "pylock.ci.toml"
    (root / "pylock.docs.toml").touch()
    with pytest.raises(PipenvUsageError, match="pylock_name"):
        _ = project.lockfile.pylock_output_path


def test_edit_preserves_project_metadata(root):
    path = root / "pyproject.toml"
    path.write_text("""[project]
name = "demo"
version = "1"
dependencies = [
    "Demo[extra]>=1", # keep this
]
[tool.other]
flag = true # unrelated
""")
    project = Project(chdir=False)
    data = project.pipfile.parsed
    data["packages"]["six"] = "==1.17.0"
    project.pipfile.write_toml(data)
    assert "keep this" in path.read_text()
    assert "flag = true # unrelated" in path.read_text()
    assert project.pipfile.parsed["packages"]["six"] == "==1.17.0"


@pytest.mark.parametrize(
    "body",
    [
        '[project]\ndynamic = ["dependencies"]',
        '[project]\ndependencies = ["foo", "Foo==2"]',
        '[dependency-groups]\ndev = [{include-group="lint"}]',
        "[dependency-groups]\nmy_docs=[]\nmy-docs=[]",
        '[project]\nrequires-python="invalid"',
    ],
)
def test_ambiguous_input(root, body):
    with pytest.raises(PipenvUsageError):
        read_manifest(tomlkit.parse(body))


def test_round_trip_sources_scripts_and_categories(root):
    data = {
        "source": [
            {"url": "https://example.org/simple", "name": "private", "verify_ssl": True}
        ],
        "packages": {
            "demo": {
                "version": ">=1",
                "extras": ["foo"],
                "index": "private",
                "markers": 'sys_platform == "linux"',
            }
        },
        "dev-packages": {"local": {"path": "./local", "editable": True}},
        "docs": {"sphinx": {"git": "https://example.org/sphinx.git", "ref": "main"}},
        "scripts": {"docs": "make docs"},
        "requires": {"python_version": "3.11"},
        "pipenv": {"resolver_backend": "pip"},
    }
    text = write_manifest(tomlkit.document(), data, root)
    assert read_manifest(tomlkit.parse(text)).unwrap() == data


def test_preview_and_keep_legacy(root):
    legacy = root / "Pipfile"
    legacy.write_text('[packages]\nsix="*"\n')
    project = Project(chdir=False)
    migrate(project, dry_run=True)
    assert list(root.iterdir()) == [legacy]
    migrate(project, keep_legacy=True)
    assert Path(Project(chdir=False).pipfile.location) == legacy
    assert (root / "pyproject.toml").is_file()


def test_migrate_conflict(root):
    (root / "Pipfile").write_text('[packages]\nsix="*"\n')
    existing = root / "pyproject.toml"
    text = '[project]\ndependencies=["demo"]\n'
    existing.write_text(text)
    with pytest.raises(PipenvUsageError, match="manual merge"):
        migrate(Project(chdir=False))
    assert existing.read_text() == text
    assert (root / "Pipfile").exists()


def test_rollback(root, monkeypatch):
    legacy = root / "Pipfile"
    legacy.write_text('[packages]\nsix="*"\n')
    existing = root / "pyproject.toml"
    text = "[tool.other]\nflag=true\n"
    existing.write_text(text)
    replace = Path.replace

    def fail(self, target):
        if self == legacy:
            raise OSError("no space")
        return replace(self, target)

    monkeypatch.setattr(Path, "replace", fail)
    with pytest.raises(OSError, match="no space"):
        migrate(Project(chdir=False))
    assert existing.read_text() == text
    assert legacy.is_file()
    assert not (root / "Pipfile.bak").exists()


def test_stale_lock_preserves_checkout(root):
    (root / "Pipfile").write_text('[packages]\nsix="*"\n')
    (root / "Pipfile.lock").write_text('{"_meta": {"hash": {"sha256": "old"}}}')
    before = {p: p.read_bytes() for p in root.iterdir()}
    with pytest.raises(PipenvUsageError, match="stale"):
        migrate(Project(chdir=False))
    assert before == {p: p.read_bytes() for p in root.iterdir()}


def test_migrate_preserves_tool_comments_and_paths(root):
    (root / "Pipfile").write_text(
        '[packages]\nlocal = {path = "./local", editable = true}\n'
        '[scripts]\ntest = "pytest"\n'
    )
    path = root / "pyproject.toml"
    path.write_text("[tool.other]\nflag = true # keep\n")
    migrate(Project(chdir=False))
    assert "# keep" in path.read_text()
    doc = tomlkit.parse(path.read_text())
    assert doc["project"]["dependencies"] == []
    assert read_manifest(doc)["packages"]["local"]["editable"] is True
    assert (root / "Pipfile.bak").is_file()
