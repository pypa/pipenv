from pathlib import Path

import pytest

from pipenv.cli.options import build_parser, build_state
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


def test_edit_does_not_copy_requires_python(root):
    path = root / "pyproject.toml"
    path.write_text(
        '[project]\nname = "demo"\nversion = "1"\nrequires-python = ">=3.10"\n'
    )
    data = Project(chdir=False).pipfile.parsed
    assert data["requires"] == {"python_version": ">=3.10"}
    data["pipenv"] = {"allow_prereleases": True}
    Project(chdir=False).pipfile.write_toml(data)

    manifest = tomlkit.parse(path.read_text())
    assert manifest["project"]["requires-python"] == ">=3.10"
    assert manifest["tool"]["pipenv"] == {"allow_prereleases": True}

    # So removing requires-python removes the requirement.
    del manifest["project"]["requires-python"]
    path.write_text(tomlkit.dumps(manifest))
    assert "requires" not in Project(chdir=False).pipfile.parsed


def test_edit_keeps_requires_table(root):
    path = root / "pyproject.toml"
    path.write_text("""[project]
name = "demo"
version = "1"
requires-python = ">=3.10"
[tool.pipenv.requires]
python_version = "3.10"
""")
    project = Project(chdir=False)
    data = project.pipfile.parsed
    data["packages"]["six"] = "*"
    project.pipfile.write_toml(data)

    manifest = tomlkit.parse(path.read_text())
    assert manifest["project"]["requires-python"] == ">=3.10"
    assert manifest["tool"]["pipenv"]["requires"] == {"python_version": "3.10"}


@pytest.mark.parametrize(
    "body",
    [
        '[project]\ndynamic = ["dependencies"]',
        '[project]\ndependencies = ["foo", "Foo==2"]',
        '[dependency-groups]\ndev = [{include-group=""}]',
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


@pytest.mark.parametrize(
    ("version", "expected"),
    [("1.2.3", "six==1.2.3"), ("1.2.*", "six==1.2.*"), ("", "six"), ("*", "six")],
)
@pytest.mark.parametrize("entry", ['"{}"', '{{version = "{}"}}'])
def test_migrate_version_without_operator(root, version, expected, entry):
    (root / "Pipfile").write_text(f"[packages]\nsix = {entry.format(version)}\n")

    migrate(Project(chdir=False))

    manifest = tomlkit.parse((root / "pyproject.toml").read_text())
    assert manifest["project"]["dependencies"] == [expected]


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


@pytest.mark.parametrize(
    "config",
    [
        '[tool.poetry]\nname = "sample"\n[tool.poetry.dependencies]\nrequests = "^2"',
        (
            '[build-system]\nrequires = ["hatchling"]\nbuild-backend = "hatchling.build"\n'
            '[tool.hatch.build.targets.wheel]\npackages = ["src/sample"]'
        ),
        '[tool.setuptools.packages.find]\nwhere = ["src"]',
        "[tool.ruff]\nline-length = 90 # keep",
        (
            '[project]\nname = "sample"\nversion = "1"\n'
            '[project.optional-dependencies]\ndocs = ["sphinx"]'
        ),
    ],
)
def test_nested_migration_preserves_packaging_config(root, monkeypatch, config):
    parent = root / "Pipfile"
    parent.write_text('[packages]\nparent="*"\n')
    child = root / "services" / "api"
    child.mkdir(parents=True)
    monkeypatch.chdir(child)
    (child / "Pipfile").write_text('[packages]\nsix="*"\n')
    dest = child / "pyproject.toml"
    dest.write_text(config + "\n")
    migrate(Project(chdir=False))
    result = tomlkit.parse(dest.read_text())
    for table, entries in tomlkit.parse(config).items():
        for key, value in entries.items():
            assert result[table][key] == value
    assert result["project"]["dependencies"] == ["six"]
    assert parent.read_text() == '[packages]\nparent="*"\n'
    assert not (root / "pyproject.toml").exists()
    assert Path(Project(chdir=False).pipfile.location) == dest


@pytest.mark.parametrize(
    "changed", ["Pipfile", "Pipfile.lock", "pyproject.toml", "pylock.toml"]
)
def test_migration_rejects_concurrent_edit(root, monkeypatch, changed):
    from pipenv.utils.pylock import PylockFile

    (root / "Pipfile").write_text("[packages]\n")
    project = Project(chdir=False)
    project.lockfile.write(
        {"_meta": project.lockfile.meta(), "default": {}, "develop": {}}
    )
    before = {p: p.read_bytes() for p in root.iterdir()}
    write = PylockFile.write

    def edit_during_staging(self):
        write(self)
        (root / changed).write_bytes(b"concurrent change")

    monkeypatch.setattr(PylockFile, "write", edit_during_staging)
    with pytest.raises(PipenvUsageError, match="changed during migration"):
        migrate(project)
    before[root / changed] = b"concurrent change"
    assert {p: p.read_bytes() for p in root.iterdir()} == before


@pytest.mark.parametrize("failure", ["pylock.toml", "Pipfile.bak", "Pipfile.lock.bak"])
def test_interrupted_migration_restores_all_files(root, monkeypatch, failure):
    (root / "Pipfile").write_text("[packages]\n")
    (root / "pyproject.toml").write_bytes(b"[tool.ruff]\r\nline-length = 90\r\n")
    project = Project(chdir=False)
    project.lockfile.write(
        {"_meta": project.lockfile.meta(), "default": {}, "develop": {}}
    )
    before = {p: p.read_bytes() for p in root.iterdir()}
    replace = Path.replace

    def interrupt(self, target):
        if target == root / failure:
            raise KeyboardInterrupt
        return replace(self, target)

    monkeypatch.setattr(Path, "replace", interrupt)
    with pytest.raises(KeyboardInterrupt):
        migrate(project)
    assert {p: p.read_bytes() for p in root.iterdir()} == before


@pytest.mark.parametrize("lock_format", ["both", "pylock"])
def test_standard_lock_records_manifest_for_each_output_mode(root, lock_format):
    from pipenv.utils.pylock import PylockFile

    (root / "pyproject.toml").write_text(
        '[project]\nname="example"\nversion="1"\ndependencies=[]\n'
        f'[tool.pipenv]\nlock_format="{lock_format}"\n'
    )
    project = Project(chdir=False)
    project.lockfile.write(
        {"_meta": project.lockfile.meta(), "default": {}, "develop": {}}
    )
    assert (root / "Pipfile.lock").exists() == (lock_format == "both")
    lock = PylockFile.from_path(root / "pylock.toml")
    assert lock.tool["pipenv"]["generated_from"] == "pyproject.toml"


@pytest.mark.parametrize("name", ["setup.py", "setup.cfg"])
@pytest.mark.parametrize("argv", [["install", "six"], ["install", "-e", "."], ["lock"]])
def test_setuptools_package_keeps_its_metadata(tmp_path, monkeypatch, name, argv):
    """setuptools would prefer a new [project] table to these files."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("PIPENV_PIPFILE", raising=False)
    (tmp_path / name).touch()

    project = build_state(build_parser().parse_args(argv)).project
    project.create_pipfile()

    assert (tmp_path / "Pipfile").exists()
    assert not (tmp_path / "pyproject.toml").exists()


@pytest.mark.parametrize(
    ("url", "expanded"),
    [
        ("git@example.test:org/repo.git", "ssh://git@example.test/org/repo.git"),
        ("git+git@example.test:org/repo.git", "ssh://git@example.test/org/repo.git"),
        ("example.test:org/repo.git", "ssh://example.test/~/org/repo.git"),
        ("ssh://git@example.test/org/repo.git", "ssh://git@example.test/org/repo.git"),
    ],
)
@pytest.mark.parametrize(
    "extra", [{}, {"ref": "v1"}, {"ref": "v1", "subdirectory": "src", "editable": True}]
)
def test_git_ssh_shorthand_round_trip(root, url, expanded, extra):
    data = {"packages": {"pkg": {"git": url, **extra}}}

    text = write_manifest(tomlkit.document(), data, root)

    entry = read_manifest(tomlkit.parse(text))["packages"]["pkg"]
    assert entry == {"git": expanded, **extra}
