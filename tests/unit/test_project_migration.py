import json

import pytest

from pipenv.exceptions import PipenvUsageError
from pipenv.project import Project
from pipenv.routines.migrate import migrate
from pipenv.utils.manifest_edits import EditTarget, remove_requirement
from pipenv.utils.project_formats import read_manifest, write_manifest
from pipenv.utils.pylock import PylockFile
from pipenv.vendor import tomlkit

PROJECT_EXTRAS = (
    b'[project]\nname = "mig"\nversion = "1"\n\n[project.optional-dependencies]\n'
)
MIGRATION_MODES = ["normal", "dry-run", "keep-legacy"]
MIGRATION_OPTIONS = [{}, {"dry_run": True}, {"keep_legacy": True}]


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
    ("inline", "tool"),
    [
        (False, "[tool.example]\nsetting = true # existing setting\n"),
        (True, "[tool.example]\nsetting = true # existing setting\n"),
        (False, "tool = {example = {setting = true}} # existing setting\n"),
    ],
    ids=["section", "inline-scripts", "inline-tool"],
)
def test_migrate_preserves_scripts(root, inline, tool):
    entries = (
        'plain = "echo hello"',
        'steps = ["echo first", "echo second"]',
        '"say.hello" = {call = "tasks:hello()"}',
        'goodbye = {call = "tasks:goodbye()"}',
    )
    scripts = (
        "scripts = {" + ", ".join(entries) + "} # script settings\n"
        if inline
        else "[scripts] # script settings\n" + "\n".join(entries) + "\n"
    )
    (root / "Pipfile").write_text(scripts, encoding="utf-8")
    dest = root / "pyproject.toml"
    dest.write_text(
        tool + '\n[project]\nname = "example"\nversion = "1"\n', encoding="utf-8"
    )

    migrate(Project(chdir=False))

    migrated = Project(chdir=False).pipfile
    assert migrated.build_script("plain").cmd_args == ["echo", "hello"]
    assert migrated.build_script("steps").is_sequence
    assert migrated.build_script("say.hello").is_callable
    assert migrated.build_script("goodbye").is_callable
    text = dest.read_text(encoding="utf-8")
    assert "# existing setting" in text


@pytest.mark.parametrize("options", MIGRATION_OPTIONS, ids=MIGRATION_MODES)
def test_migrate_legacy_lock_with_empty_extras(root, locked_project, options):
    project, pin = locked_project
    (root / "pyproject.toml").write_bytes(PROJECT_EXTRAS + b"HTTP = []\nDev_Tools = []\n")
    before = {path.name: path.read_bytes() for path in root.iterdir()}

    migrate(project, **options)

    if options.get("dry_run"):
        assert {path.name: path.read_bytes() for path in root.iterdir()} == before
        return

    suffix = "" if options.get("keep_legacy") else ".bak"
    for name in ("Pipfile", "Pipfile.lock"):
        assert (root / (name + suffix)).read_bytes() == before[name]
        other_suffix = ".bak" if not suffix else ""
        assert not (root / (name + other_suffix)).exists()

    lock = PylockFile.from_path(root / "pylock.toml")
    assert lock.extras == ["http", "dev-tools"]
    assert lock.get_packages_for_environment(extras={"http"}) == (
        lock.get_packages_for_environment()
    )
    entry = lock.convert_to_pipenv_lockfile(extras=["http"])["default"]["idna"]
    assert entry["version"] == pin["version"]
    assert entry["hashes"] == pin["hashes"]


@pytest.mark.parametrize("options", MIGRATION_OPTIONS, ids=MIGRATION_MODES)
@pytest.mark.parametrize(
    "extras",
    [
        b'http = ["six==1.17.0"]\n',
        b'http = []\nother = ["six==1.17.0"]\n',
        b'http = []\nother = ["mig[http]"]\n',
    ],
    ids=["nonempty", "mixed", "self-reference"],
)
def test_migrate_refuses_legacy_lock_with_nonempty_extras(
    root, locked_project, options, extras
):
    project, _ = locked_project
    (root / "pyproject.toml").write_bytes(PROJECT_EXTRAS + extras)
    before = {path: path.read_bytes() for path in root.iterdir()}
    with pytest.raises(
        PipenvUsageError,
        match="does not record the project's own optional dependency groups",
    ):
        migrate(project, **options)
    assert {path: path.read_bytes() for path in root.iterdir()} == before


def test_migrate_extras_without_legacy_lock(root):
    dest = root / "pyproject.toml"
    dest.write_bytes(PROJECT_EXTRAS + b'http = ["six==1.17.0"]\n')
    migrate(Project(chdir=False))
    metadata = tomlkit.parse(dest.read_text(encoding="utf-8"))["project"]
    assert metadata["dependencies"] == ["idna==3.10"]
    assert metadata["optional-dependencies"] == {"http": ["six==1.17.0"]}
    assert not (root / "pylock.toml").exists()


def test_migrate_legacy_lock_preserves_pin_and_hash(root, locked_project):
    project, pin = locked_project
    migrate(project)
    pylock = PylockFile.from_path(root / "pylock.toml")
    assert "extras" not in pylock.data
    lock = pylock.convert_to_pipenv_lockfile()
    assert lock["default"]["idna"]["version"] == pin["version"]
    assert lock["default"]["idna"]["hashes"] == pin["hashes"]


@pytest.mark.parametrize("path", [".", "libs/local", "./libs/local"])
def test_migrate_legacy_lock_with_editable_local_path(root, path):
    (root / "Pipfile").write_text(
        f'[packages]\nlocal = {{path = "{path}", editable = true}}\n\n[dev-packages]\n',
        encoding="utf-8",
    )
    project = Project(chdir=False)
    data = {
        "_meta": project.lockfile.meta(),
        "default": {"local": {"editable": True, "path": path}},
        "develop": {},
    }
    (root / "Pipfile.lock").write_text(json.dumps(data), encoding="utf-8")

    migrate(project)

    lock = PylockFile.from_path(root / "pylock.toml").convert_to_pipenv_lockfile()
    entry = lock["default"]["local"]
    assert entry["editable"] is True
    assert (root / entry["path"]).resolve() == (root / path).resolve()


@pytest.mark.parametrize("file", [".", "libs/local", "./libs/local.whl"])
def test_migrate_editable_local_file(root, file):
    (root / "Pipfile").write_text(
        "[packages]\n\n[dev-packages]\n"
        f'basketcase = {{file = "{file}", editable = true}}\nbuild = "~=1.6.0"\n',
        encoding="utf-8",
    )
    dest = root / "pyproject.toml"
    dest.write_text('[project]\nname = "basketcase"\nversion = "1"\n', encoding="utf-8")

    migrate(Project(chdir=False))

    text = dest.read_text(encoding="utf-8")
    # A bare local path is not a PEP 508 direct reference ("basketcase @ .").
    assert f"@ {file}" not in text
    manifest = tomlkit.parse(text)
    assert manifest["dependency-groups"]["dev"] == ["build~=1.6.0"]
    migrated = read_manifest(manifest).unwrap()
    assert migrated["dev-packages"]["basketcase"] == {
        "file": file,
        "editable": True,
    }


@pytest.mark.parametrize("other", [True, False], ids=["with-other", "empty-group"])
def test_migrate_local_file_then_uninstall(root, other):
    dev = 'basketcase = {file = ".", editable = true}\n'
    if other:
        dev += 'build = "~=1.6.0"\n'
    (root / "Pipfile").write_text(
        f"[packages]\n\n[dev-packages]\n{dev}", encoding="utf-8"
    )
    dest = root / "pyproject.toml"
    dest.write_text('[project]\nname = "basketcase"\nversion = "1"\n', encoding="utf-8")

    migrate(Project(chdir=False))

    manifest = tomlkit.parse(dest.read_text(encoding="utf-8"))
    assert manifest["dependency-groups"]["dev"] == (["build~=1.6.0"] if other else [])
    result = remove_requirement(dest, "basketcase", EditTarget("group", "dev"))

    assert result.changed
    migrated = read_manifest(tomlkit.parse(dest.read_text(encoding="utf-8"))).unwrap()
    assert "basketcase" not in migrated["dev-packages"]
    if other:
        assert migrated["dev-packages"]["build"] == "~=1.6.0"
    else:
        assert migrated["dev-packages"] == {}


@pytest.mark.parametrize(
    "file", ['"https://example.org/dep.whl"', "42"], ids=["url", "non-string"]
)
def test_standalone_file_override_must_be_local(file):
    doc = tomlkit.parse(
        '[project]\nname = "demo"\nversion = "1"\ndependencies = []\n'
        f"[tool.pipenv.overrides.packages.dep]\nfile = {file}\n"
    )

    with pytest.raises(
        PipenvUsageError, match="Missing dependency for Pipenv override dep"
    ):
        read_manifest(doc)


def test_migrate_file_url_stays_direct_reference(root):
    url = "https://example.test/basketcase-1.0-py3-none-any.whl"
    (root / "Pipfile").write_text(
        f'[packages]\nbasketcase = {{file = "{url}"}}\n\n[dev-packages]\n',
        encoding="utf-8",
    )

    migrate(Project(chdir=False))

    manifest = tomlkit.parse((root / "pyproject.toml").read_text(encoding="utf-8"))
    assert manifest["project"]["dependencies"] == [f"basketcase @ {url}"]


def test_migrate_refuses_changed_local_path(root, monkeypatch):
    (root / "Pipfile").write_text(
        '[packages]\nlocal = {path = "libs/local", editable = true}\n\n[dev-packages]\n',
        encoding="utf-8",
    )
    project = Project(chdir=False)
    data = {
        "_meta": project.lockfile.meta(),
        "default": {"local": {"editable": True, "path": "libs/local"}},
        "develop": {},
    }
    (root / "Pipfile.lock").write_text(json.dumps(data), encoding="utf-8")
    convert = PylockFile.convert_to_pipenv_lockfile

    def changed(self, *args, **kwargs):
        result = convert(self, *args, **kwargs)
        result["default"]["local"]["path"] = "./libs/other"
        return result

    monkeypatch.setattr(PylockFile, "convert_to_pipenv_lockfile", changed)
    with pytest.raises(
        PipenvUsageError, match="Cannot preserve the pin for default.local"
    ):
        migrate(project)


@pytest.mark.parametrize(
    "shorthand",
    [
        "git@example.test:org/repo.git",
        "git+git@example.test:org/repo.git",
        "git@example.test:org/repo.git@old",
        "git+git@example.test:org/repo.git@old",
    ],
)
def test_migrate_git_ssh_shorthand(root, shorthand):
    commit = "a" * 40
    (root / "Pipfile").write_text(
        f'[packages]\npkg = {{git = "{shorthand}", ref = "v1"}}\n\n[dev-packages]\n',
        encoding="utf-8",
    )
    project = Project(chdir=False)
    data = {
        "_meta": project.lockfile.meta(),
        "default": {"pkg": {"git": shorthand, "ref": commit}},
        "develop": {},
    }
    (root / "Pipfile.lock").write_text(json.dumps(data), encoding="utf-8")

    migrate(project)

    manifest = tomlkit.parse((root / "pyproject.toml").read_text(encoding="utf-8"))
    assert manifest["project"]["dependencies"] == [
        "pkg @ git+ssh://git@example.test/org/repo.git@v1"
    ]
    lock = PylockFile.from_path(root / "pylock.toml").convert_to_pipenv_lockfile()
    assert lock["default"]["pkg"]["ref"] == commit


@pytest.mark.parametrize(
    ("entry", "expected"),
    [
        ('git = "https://example.test/repo.git@old", ref = "v1"', "repo.git@v1"),
        ('git = "https://example.test/repo.git@old"', "repo.git@old"),
        ('git = "git+https://example.test/repo.git", ref = "v1"', "repo.git@v1"),
        (
            'git = "https://example.test/repo.git@old", ref = "v1", subdirectory = "src"',
            "repo.git@v1#subdirectory=src",
        ),
    ],
)
def test_migrate_git_ref_in_url(root, entry, expected):
    (root / "Pipfile").write_text(f"[packages]\npkg = {{{entry}}}\n", encoding="utf-8")

    migrate(Project(chdir=False))

    manifest = tomlkit.parse((root / "pyproject.toml").read_text(encoding="utf-8"))
    assert manifest["project"]["dependencies"] == [
        f"pkg @ git+https://example.test/{expected}"
    ]


@pytest.mark.parametrize("query", ["project=one", "user=me@example.test"])
def test_migrate_git_url_with_query(root, query):
    url = f"https://example.test/repo.git?{query}"
    (root / "Pipfile").write_text(
        f'[packages]\npkg = {{git = "{url}", ref = "v1"}}\n', encoding="utf-8"
    )

    migrate(Project(chdir=False))

    doc = tomlkit.parse((root / "pyproject.toml").read_text(encoding="utf-8"))
    data = read_manifest(doc)
    assert data["packages"]["pkg"] == {"git": url, "ref": "v1"}

    data["packages"]["pkg"]["ref"] = "v2"
    updated = tomlkit.parse(write_manifest(doc, data, root))
    assert updated["project"]["dependencies"] == [
        f"pkg @ git+https://example.test/repo.git@v2?{query}"
    ]


@pytest.mark.parametrize("extra", [{}, {"ref": "v1"}, {"ref": "feature/x"}])
def test_migrate_git_url_with_at_sign_in_path(root, extra):
    url = "https://example.test/@scope/repo.git"
    ref = "".join(f', ref = "{value}"' for value in extra.values())
    (root / "Pipfile").write_text(
        f'[packages]\npkg = {{git = "{url}"{ref}}}\n', encoding="utf-8"
    )

    migrate(Project(chdir=False))

    doc = tomlkit.parse((root / "pyproject.toml").read_text(encoding="utf-8"))
    suffix = "".join(f"@{value}" for value in extra.values())
    assert doc["project"]["dependencies"] == [f"pkg @ git+{url}{suffix}"]
    assert read_manifest(doc)["packages"]["pkg"] == {"git": url, **extra}


def test_migrate_legacy_lock_with_editable_git_package(root):
    url = "https://example.test/org/repo.git"
    (root / "Pipfile").write_text(
        f'[packages]\npkg = {{git = "{url}", ref = "v1", editable = true}}\n\n'
        "[dev-packages]\n",
        encoding="utf-8",
    )
    project = Project(chdir=False)
    pin = {"editable": True, "git": url, "ref": "a" * 40}
    data = {"_meta": project.lockfile.meta(), "default": {"pkg": pin}, "develop": {}}
    (root / "Pipfile.lock").write_text(json.dumps(data), encoding="utf-8")

    migrate(project)

    lock = PylockFile.from_path(root / "pylock.toml").convert_to_pipenv_lockfile()
    entry = lock["default"]["pkg"]
    assert {key: entry.get(key) for key in pin} == pin
