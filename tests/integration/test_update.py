import io
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest

from pipenv.cli.command import cli
from pipenv.project import Project
from pipenv.routines.update import get_modified_pipfile_entries
from pipenv.utils.pylock import PylockFile


@pytest.mark.parametrize("cmd_option", ["", "--dev"])
@pytest.mark.basic
@pytest.mark.update
@pytest.mark.skipif(
    "os.name == 'nt' and sys.version_info[:2] == (3, 8)",
    reason="Seems to work on 3.8 but not via the CI",
)
def test_update_outdated_with_outdated_package(pipenv_instance_file_pypi, cmd_option):
    with pipenv_instance_file_pypi() as p:
        package_name = "six"
        p.pipenv(f"install {cmd_option} {package_name}==1.11")
        c = p.pipenv(f"update {package_name} {cmd_option} --outdated")
        assert f"Package '{package_name}' out-of-date:" in c.stdout


@pytest.mark.update
def test_update_uses_default_categories_envvar(pipenv_instance_file_pypi, monkeypatch):
    captured = {}

    def fake_do_update(project, ctx):
        # Post T_C.8: do_update receives RoutineContext; categories live on
        # ctx.package_selection. The CLI hands us a tuple; coerce to list to
        # preserve the historical assertion shape.
        captured["categories"] = list(ctx.package_selection.categories)

    monkeypatch.setattr("pipenv.routines.update.do_update", fake_do_update)
    monkeypatch.setenv("PIPENV_DEFAULT_CATEGORIES", "packages,dev-packages")
    with pipenv_instance_file_pypi() as _:
        monkeypatch.setattr(sys, "argv", ["pipenv", "update", "six"])
        try:
            cli()
            exit_code = 0
        except SystemExit as e:
            exit_code = e.code if e.code is not None else 0

    assert exit_code == 0, captured
    assert captured["categories"] == ["packages", "dev-packages"]


@pytest.mark.update
def test_update_all_categories_flag(pipenv_instance_file_pypi, monkeypatch):
    captured = {}

    def fake_do_update(project, ctx):
        # Post T_C.8: do_update receives RoutineContext; categories live on
        # ctx.package_selection.
        captured["categories"] = list(ctx.package_selection.categories)

    monkeypatch.setattr("pipenv.routines.update.do_update", fake_do_update)
    with pipenv_instance_file_pypi() as p:
        with open(p.pipfile_path, "w") as f:
            contents = """
[packages]
six = "*"

[dev-packages]
pytest = "*"

[docs]
sphinx = "*"
            """.strip()
            f.write(contents)

        monkeypatch.setattr(sys, "argv", ["pipenv", "update", "--all"])
        try:
            cli()
            exit_code = 0
        except SystemExit as e:
            exit_code = e.code if e.code is not None else 0

    assert exit_code == 0, captured
    assert "packages" in captured["categories"]
    assert "dev-packages" in captured["categories"]
    assert "docs" in captured["categories"]


def test_get_modified_pipfile_entries_new_package(pipenv_instance_file_pypi):
    with pipenv_instance_file_pypi() as p:
        # Add package to Pipfile
        p.pipenv("install requests==2.31.0")

        # Add new package to Pipfile
        pipfile = p.pipfile_path
        content = pipfile.read_text()
        content = content.replace("[packages]", '[packages]\nurllib3 = "==2.0.0"')
        pipfile.write_text(content)
        project = Project()
        modified = get_modified_pipfile_entries(project, ["packages"])
        assert "urllib3" in modified["default"]


def test_get_modified_pipfile_entries_changed_version(pipenv_instance_file_pypi):
    with pipenv_instance_file_pypi() as p:
        # Install and lock initial version
        p.pipenv("install requests==2.31.0")

        # Update version in Pipfile
        pipfile = p.pipfile_path
        content = pipfile.read_text()
        content = content.replace('requests = "==2.31.0"', 'requests = "==2.32.0"')
        pipfile.write_text(content)
        project = Project()
        modified = get_modified_pipfile_entries(project, ["packages"])
        assert "requests" in modified["default"]


def test_get_modified_pipfile_entries_vcs_changes(
    pipenv_instance_file_pypi, local_requests_git_repo
):
    with pipenv_instance_file_pypi() as p:
        # Install VCS package
        p.pipenv(f"install git+{local_requests_git_repo.as_uri()}@main#egg=requests")

        # Change ref
        pipfile = p.pipfile_path
        content = pipfile.read_text()
        content = content.replace('ref = "main"', 'ref = "master"')
        pipfile.write_text(content)
        project = Project()
        modified = get_modified_pipfile_entries(project, ["packages"])
        assert "requests" in modified["default"]


def test_update_without_lockfile(pipenv_instance_file_pypi):
    with pipenv_instance_file_pypi() as p:
        # Install without creating lockfile
        p.pipenv("install --skip-lock requests==2.31.0")

        # Update should work without existing lockfile
        c = p.pipenv("update requests")
        assert c.returncode == 0


@pytest.mark.parametrize(
    "initial_content,modified_content,expected_updates",
    [
        # Test no changes case
        ('[packages]\nrequests = "==2.31.0"', '[packages]\nrequests = "==2.31.0"', set()),
        # Test version change
        (
            '[packages]\nrequests = "==2.31.0"',
            '[packages]\nrequests = "==2.32.0"',
            {"requests"},
        ),
        # Test multiple package changes
        (
            '[packages]\nrequests = "==2.31.0"',
            '[packages]\nrequests = "==2.32.0"\nurllib3 = "==2.0.0"',
            {"requests", "urllib3"},
        ),
        # Test dev packages
        (
            '[packages]\nrequests = "==2.31.0"\n[dev-packages]',
            '[packages]\nrequests = "==2.31.0"\n[dev-packages]\npytest = "==7.4.0"',
            {"pytest"},
        ),
        # Test VCS package - uses a local git fixture (file:// URL),
        # substituted in below via the "{VCS_REPO}" placeholder.
        (
            '[packages]\nrequests = {git = "{VCS_REPO}", ref = "main"}',
            '[packages]\nrequests = {git = "{VCS_REPO}", ref = "v2.31.0"}',
            {"requests"},
        ),
        # Test extras change
        (
            '[packages]\nrequests = {version = "==2.31.0", extras = ["security"]}',
            '[packages]\nrequests = {version = "==2.31.0", extras = ["security", "socks"]}',
            {"requests"},
        ),
    ],
)
def test_update_modified_packages(
    pipenv_instance_file_pypi,
    local_requests_git_repo,
    initial_content,
    modified_content,
    expected_updates,
):
    with pipenv_instance_file_pypi() as p:
        vcs_repo_uri = local_requests_git_repo.as_uri()
        initial_content = initial_content.replace("{VCS_REPO}", vcs_repo_uri)
        modified_content = modified_content.replace("{VCS_REPO}", vcs_repo_uri)
        # Write initial Pipfile (prefixed with our offline [[source]])
        source_block = (
            f'[[source]]\nurl = "{p.index_url}"\nverify_ssl = true\nname = "pypi"\n\n'
        )
        p.pipfile_path.write_text(source_block + initial_content)
        p.pipenv("lock")  # Generate initial lockfile

        # Modify Pipfile
        p.pipfile_path.write_text(source_block + modified_content)

        project = Project()
        # Verify correct packages identified for update
        modified = get_modified_pipfile_entries(project, ["packages", "dev-packages"])
        all_modified = set()
        for category in modified.values():
            all_modified.update(
                entry if isinstance(entry, str) else entry.get("name", "")
                for entry in category
            )

        assert all_modified == expected_updates


@pytest.mark.update
@pytest.mark.lock
def test_update_locks(pipenv_instance_file_pypi):
    with pipenv_instance_file_pypi() as p:
        c = p.pipenv("install jdcal==1.3")
        assert c.returncode == 0
        assert p.lockfile["default"]["jdcal"]["version"] == "==1.3"
        with open(p.pipfile_path) as fh:
            pipfile_contents = fh.read()
        assert "==1.3" in pipfile_contents
        pipfile_contents = pipfile_contents.replace("==1.3", "*")
        with open(p.pipfile_path, "w") as fh:
            fh.write(pipfile_contents)
        c = p.pipenv("update jdcal")
        assert c.returncode == 0
        assert p.lockfile["default"]["jdcal"]["version"] == "==1.4"
        c = p.pipenv("run pip freeze")
        assert c.returncode == 0
        lines = c.stdout.splitlines()
        assert "jdcal==1.4" in [line.strip() for line in lines]


@pytest.mark.update
@pytest.mark.parametrize("backend", ["pip", "pure-python"])
def test_upgrade_dotted_name_warns_and_updates_parent(
    pipenv_instance_pypi, tmp_path, backend
):
    from tests.integration.package_fixtures import add_to_index

    index = tmp_path / "simple"
    add_to_index(index, "foo-bar", "2")
    add_to_index(index, "parent", "1", requires=["foo-bar<3"])
    add_to_index(index, "foo-bar", "4")
    add_to_index(index, "parent", "2", requires=["foo-bar>=4"])
    with pipenv_instance_pypi(index_url=index.as_uri()) as p:
        p._pipfile.install("parent", "*")
        p._pipfile.install("foo-bar", "==2")
        result = p.pipenv(f"install --resolver {backend}")
        assert result.returncode == 0, result.stderr

        assert p.lockfile["default"]["parent"]["version"] == "==1"
        result = p.pipenv(f"upgrade --resolver {backend} Foo.Bar==4")
        assert result.returncode == 0, result.stderr
        assert "conflicts with the installed versions of parent" in result.stderr
        assert p.lockfile["default"]["parent"]["version"] == "==2"
        assert p.lockfile["default"]["foo-bar"]["version"] == "==4"
        assert set(p.lockfile["default"]) == {"parent", "foo-bar"}


@pytest.mark.update
def test_update_extras_locks_and_installs(pipenv_instance_pypi, tmp_path):
    from tests.integration.package_fixtures import add_to_index

    add_to_index(tmp_path, "app", "1.0")
    add_to_index(tmp_path, "optional", "1.0")
    add_to_index(tmp_path, "optional", "2.0")
    with pipenv_instance_pypi(index_url=tmp_path.as_uri()) as p:
        p._pipfile.install("app", "*")
        contents = p.pipfile_path.read_text() + '\n[web]\noptional = "==1.0"\n'
        p.pipfile_path.write_text(contents)
        result = p.pipenv("lock")
        assert result.returncode == 0, result.stderr
        assert p.lockfile["web"]["optional"]["version"] == "==1.0"

        p.pipfile_path.write_text(contents.replace("==1.0", "==2.0"))
        result = p.pipenv("update --extras web")
        assert result.returncode == 0, result.stderr
        assert p.lockfile["web"]["optional"]["version"] == "==2.0"
        result = p.pipenv("run pip freeze")
        assert result.returncode == 0, result.stderr
        assert "app==1.0" in result.stdout.splitlines()
        assert "optional==2.0" in result.stdout.splitlines()


@pytest.mark.update
@pytest.mark.sync
@pytest.mark.parametrize("command", ["update", "sync"])
def test_extras_include_default_categories(
    pipenv_instance_file_pypi, monkeypatch, command
):
    with pipenv_instance_file_pypi() as p:
        p._pipfile.install("six", "*")
        with p.pipfile_path.open("a") as f:
            f.write('\n[docs]\ncolorama = "*"\n[web]\npytz = "*"\n')
        result = p.pipenv("lock")
        assert result.returncode == 0, result.stderr

        monkeypatch.setenv("PIPENV_DEFAULT_CATEGORIES", "docs")
        result = p.pipenv(f"{command} --extras web")
        assert result.returncode == 0, result.stderr
        result = p.pipenv('run python -c "import six, colorama, pytz"')
        assert result.returncode == 0, result.stderr


@pytest.fixture
def conflict_index(tmp_path):
    from tests.integration.package_fixtures import add_to_index

    add_to_index(tmp_path, "shared", "1.0")
    add_to_index(tmp_path, "shared", "2.0")
    add_to_index(tmp_path, "sphinxlike", "1.0", requires=["shared==1.0"])
    add_to_index(tmp_path, "weblike", "1.0", requires=["shared==2.0"])
    return tmp_path


@pytest.mark.update
@pytest.mark.sync
@pytest.mark.parametrize("command", ["update", "sync"])
def test_conflicting_pins_leave_environment_intact(
    pipenv_instance_pypi, conflict_index, monkeypatch, command
):
    with pipenv_instance_pypi(index_url=conflict_index.as_uri()) as p:
        with p.pipfile_path.open("a") as f:
            f.write('\n[docs]\nsphinxlike = "*"\n[web]\nweblike = "*"\n')
        result = p.pipenv("lock")
        assert result.returncode == 0, result.stderr
        monkeypatch.setenv("PIPENV_DEFAULT_CATEGORIES", "docs")
        result = p.pipenv("sync")
        assert result.returncode == 0, result.stderr
        before = p.pipenv("run pip freeze").stdout.splitlines()
        assert "shared==1.0" in before

        result = p.pipenv(f"{command} --extras web")
        assert result.returncode != 0
        assert "Conflicting pins for shared" in result.stderr
        assert "[docs] requires ==1.0" in result.stderr
        assert "[web] requires ==2.0" in " ".join(result.stderr.split())
        assert p.pipenv("run pip freeze").stdout.splitlines() == before
        result = p.pipenv("run python -m pip check")
        assert result.returncode == 0, result.stderr


@pytest.mark.update
def test_named_update_can_repair_conflicting_groups(
    pipenv_instance_pypi, conflict_index, monkeypatch
):
    from tests.integration.package_fixtures import add_to_index

    add_to_index(conflict_index, "sphinxlike", "2.0", requires=["shared==2.0"])
    add_to_index(conflict_index, "oldreader", "1.0", requires=["legacydep"])
    add_to_index(conflict_index, "legacydep", "1.0")
    with pipenv_instance_pypi(index_url=conflict_index.as_uri()) as p:
        with p.pipfile_path.open("a") as f:
            f.write(
                '\n[web]\nweblike = "*"\n[docs]\nsphinxlike = "==1.0"\noldreader = "*"\n'
            )
        result = p.pipenv("lock")
        assert result.returncode == 0, result.stderr

        # Only the installed graph tells upgrade that oldreader 1.0 still
        # needs legacydep after its latest release drops the dependency.
        add_to_index(conflict_index, "oldreader", "2.0")
        monkeypatch.setenv("PIPENV_CACHE_DIR", str(conflict_index / "fresh-cache"))
        result = p.pipenv("update --categories web,docs sphinxlike==2.0")
        assert result.returncode == 0, result.stderr
        assert p.lockfile["docs"]["shared"]["version"] == "==2.0"
        assert p.lockfile["docs"]["oldreader"]["version"] == "==1.0"
        assert "legacydep" in p.lockfile["docs"]
        result = p.pipenv("run python -m pip check")
        assert result.returncode == 0, result.stderr


@pytest.mark.update
def test_update_with_new_range_excluded_by_marker_in_pylock(pipenv_instance_file_pypi):
    manifest = """\
[project]
name = "demo"
version = "0.1.0"
dependencies = []

[dependency-groups]
tools = ["six"{}]
"""
    with pipenv_instance_file_pypi(pipfile=False) as p:
        root = Path(p.path)
        (root / "pyproject.toml").write_text(manifest.format(""))
        c = p.pipenv(f"lock --pypi-mirror {p.index_url}")
        assert c.returncode == 0, c.stderr

        excluded = """, "colorama>=0.4; sys_platform == 'other'\""""
        (root / "pyproject.toml").write_text(manifest.format(excluded))
        c = p.pipenv(f"update --categories tools --pypi-mirror {p.index_url}")
        assert c.returncode == 0, c.stderr
        assert "Omitting 'colorama' from pylock.toml" in " ".join(c.stderr.split())
        pylock = PylockFile.from_path(root / "pylock.toml")
        assert [package["name"] for package in pylock.packages] == ["six"]
        c = p.pipenv("verify")
        assert c.returncode == 0, c.stderr


@pytest.mark.update
@pytest.mark.parametrize("backend", ["pip", "pure-python"])
@pytest.mark.parametrize("backtrack", [False, True])
def test_install_changes_shared_dependency(
    pipenv_instance_pypi, tmp_path, backend, monkeypatch, backtrack
):
    from tests.integration.package_fixtures import add_to_index

    add_to_index(tmp_path, "shared", "2")
    add_to_index(tmp_path, "parent", "2", requires=["shared>=2"])
    add_to_index(tmp_path, "outer", "2", requires=["parent==2"])
    add_to_index(tmp_path, "leaf", "1")
    add_to_index(tmp_path, "bystander", "1", requires=["shared", "leaf"])
    with pipenv_instance_pypi(index_url=tmp_path.as_uri()) as p:
        add_to_index(tmp_path, "limit", "1")
        result = p.pipenv(f"install --resolver {backend} outer bystander limit==1")
        assert result.returncode == 0, result.stderr

        add_to_index(tmp_path, "shared", "1")
        add_to_index(tmp_path, "parent", "1", requires=["shared<2"])
        add_to_index(tmp_path, "outer", "1", requires=["parent==1"])
        add_to_index(tmp_path, "leaf", "2")
        add_to_index(tmp_path, "bystander", "2", requires=["shared", "leaf"])
        add_to_index(tmp_path, "newpkg", "1", requires=["shared<2"])
        if backtrack:
            # The subset chooses newpkg 2, which does not require shared.
            # Only the full resolution sees the constraint on limit.
            add_to_index(tmp_path, "limit", "2")
            add_to_index(tmp_path, "newpkg", "2", requires=["limit>=2"])
        monkeypatch.setenv("PIPENV_CACHE_DIR", str(tmp_path / "fresh"))
        result = p.pipenv(f"install --resolver {backend} newpkg")
        assert result.returncode == 0, result.stderr
        assert "Locking Failed!" not in result.stdout + result.stderr
        assert "Resolution impossible" not in result.stderr
        assert "outer" in result.stderr and "parent" in result.stderr
        locked = p.lockfile["default"]
        assert locked["outer"]["version"] == "==1"
        assert locked["leaf"]["version"] == "==1"
        assert locked["parent"]["version"] == "==1"
        assert locked["bystander"]["version"] == "==1"
        result = p.pipenv("run python -m pip check")
        assert result.returncode == 0, result.stdout


@pytest.mark.update
@pytest.mark.parametrize("backend", ["pip", "pure-python"])
def test_install_keeps_unrelated_transitive_pin(
    pipenv_instance_pypi, tmp_path, monkeypatch, backend
):
    from tests.integration.package_fixtures import add_to_index

    add_to_index(tmp_path, "shared", "1")
    add_to_index(tmp_path, "cap", "1", requires=["shared<3"])
    add_to_index(tmp_path, "leaf", "1")
    add_to_index(tmp_path, "other", "1", requires=["leaf"])
    with pipenv_instance_pypi(index_url=tmp_path.as_uri()) as p:
        result = p.pipenv(f"install --resolver {backend} cap other")
        assert result.returncode == 0, result.stderr
        add_to_index(tmp_path, "shared", "2")
        add_to_index(tmp_path, "shared", "3")
        add_to_index(tmp_path, "leaf", "2")
        add_to_index(tmp_path, "newpkg", "1", requires=["shared"])
        monkeypatch.setenv("PIPENV_CACHE_DIR", str(tmp_path / "fresh"))
        result = p.pipenv(f"install --resolver {backend} newpkg")
        assert result.returncode == 0, result.stderr
        locked = p.lockfile["default"]
        assert locked["shared"]["version"] == "==2"
        assert locked["leaf"]["version"] == "==1"


@pytest.mark.update
@pytest.mark.parametrize("backend", ["pip", "pure-python"])
def test_upgrade_keeps_extra_from_retained_parent(
    pipenv_instance_pypi, tmp_path, monkeypatch, backend
):
    from tests.integration.package_fixtures import add_to_index

    add_to_index(tmp_path, "shared", "1", extras=["x"])
    add_to_index(tmp_path, "parent", "1", requires=["shared[x]"])
    with pipenv_instance_pypi(index_url=tmp_path.as_uri()) as p:
        result = p.pipenv(f"install --resolver {backend} parent")
        assert result.returncode == 0, result.stderr
        add_to_index(tmp_path, "parent", "2", requires=["shared"])
        add_to_index(tmp_path, "helper", "1")
        add_to_index(
            tmp_path, "shared", "2", extras=["x"], requires=["helper; extra == 'x'"]
        )
        add_to_index(tmp_path, "newpkg", "1", requires=["shared>=2"])
        monkeypatch.setenv("PIPENV_CACHE_DIR", str(tmp_path / "fresh"))
        result = p.pipenv(f"upgrade --resolver {backend} newpkg")
        assert result.returncode == 0, result.stderr
        locked = p.lockfile["default"]
        assert locked["parent"]["version"] == "==1"
        assert locked["shared"]["version"] == "==2"
        assert "helper" in locked


@pytest.mark.update
@pytest.mark.parametrize("backend", ["pip", "pure-python"])
def test_lock_only_releases_only_unavailable_pin(
    pipenv_instance_pypi, tmp_path, monkeypatch, backend
):
    from tests.integration.package_fixtures import add_to_index

    add_to_index(tmp_path, "target", "1")
    add_to_index(tmp_path, "leaf", "1")
    add_to_index(tmp_path, "other", "1", requires=["leaf"])
    unavailable = add_to_index(tmp_path, "removed", "1")
    with pipenv_instance_pypi(index_url=tmp_path.as_uri()) as p:
        result = p.pipenv(f"install --resolver {backend} target other removed")
        assert result.returncode == 0, result.stderr
        unavailable.unlink()
        add_to_index(tmp_path, "removed", "2")
        add_to_index(tmp_path, "target", "1.5")
        add_to_index(tmp_path, "target", "2")
        add_to_index(tmp_path, "leaf", "2")
        add_to_index(tmp_path, "other", "2", requires=["leaf"])
        monkeypatch.setenv("PIPENV_CACHE_DIR", str(tmp_path / "fresh"))
        result = p.pipenv(f"upgrade --lock-only --resolver {backend} target==1.5")
        assert result.returncode == 0, result.stderr
        assert "Locking Failed!" not in result.stdout + result.stderr
        assert "Also updating removed" in result.stderr
        locked = p.lockfile["default"]
        assert locked["removed"]["version"] == "==2"
        assert locked["other"]["version"] == locked["leaf"]["version"] == "==1"


@pytest.mark.update
@pytest.mark.parametrize("backend", ["pip", "pure-python"])
def test_upgrade_of_edited_entry_updates_its_locked_parent(
    pipenv_instance_pypi, tmp_path, monkeypatch, backend
):
    from tests.integration.package_fixtures import add_to_index

    add_to_index(tmp_path, "shared", "2")
    add_to_index(tmp_path, "parent", "2", requires=["shared>=2"])
    add_to_index(tmp_path, "other", "1")
    with pipenv_instance_pypi(index_url=tmp_path.as_uri()) as p:
        result = p.pipenv(f"install --resolver {backend} shared parent other")
        assert result.returncode == 0, result.stderr
        add_to_index(tmp_path, "shared", "1")
        add_to_index(tmp_path, "parent", "1", requires=["shared<2"])
        add_to_index(tmp_path, "other", "2")
        pipfile = Path(p.pipfile_path)
        content = pipfile.read_text()
        assert 'shared = "*"' in content
        pipfile.write_text(content.replace('shared = "*"', 'shared = "<2"'))
        monkeypatch.setenv("PIPENV_CACHE_DIR", str(tmp_path / "fresh"))
        result = p.pipenv(f"upgrade --resolver {backend}")
        assert result.returncode == 0, result.stderr
        assert "Also updating parent to" in result.stderr
        locked = p.lockfile["default"]
        assert locked["shared"]["version"] == locked["parent"]["version"] == "==1"
        assert locked["other"]["version"] == "==1"


@pytest.mark.update
@pytest.mark.parametrize("backend", ["pip", "pure-python"])
def test_upgrade_releases_pin_that_cannot_be_built(
    pipenv_instance_pypi, tmp_path, monkeypatch, backend
):
    from tests.integration.package_fixtures import add_to_index

    add_to_index(tmp_path, "shared", "1")
    add_to_index(tmp_path, "cap", "1", requires=["shared"])
    wheel = add_to_index(tmp_path, "old", "1")
    with pipenv_instance_pypi(index_url=tmp_path.as_uri()) as p:
        result = p.pipenv(f"install --resolver {backend} cap old")
        assert result.returncode == 0, result.stderr
        # Only a source distribution is left of the locked version.
        wheel.unlink()
        add_to_index(tmp_path, "old", "2")
        files = {
            "pyproject.toml": "[build-system]\nrequires = []\n"
            'build-backend = "backend"\nbackend-path = ["."]\n',
            "backend.py": 'raise RuntimeError("cannot build")\n',
            "PKG-INFO": "Metadata-Version: 1.0\nName: old\nVersion: 1\n",
        }
        with tarfile.open(tmp_path / "old" / "old-1.tar.gz", "w:gz") as archive:
            for name, text in files.items():
                info = tarfile.TarInfo(f"old-1/{name}")
                info.size = len(text)
                archive.addfile(info, io.BytesIO(text.encode()))
        page = tmp_path / "old" / "index.html"
        page.write_text(
            page.read_text().replace(
                "</body>", '<a href="old-1.tar.gz">old-1.tar.gz</a></body>'
            )
        )
        add_to_index(tmp_path, "shared", "2")
        add_to_index(tmp_path, "newpkg", "1", requires=["shared"])
        monkeypatch.setenv("PIPENV_CACHE_DIR", str(tmp_path / "fresh"))
        result = p.pipenv(f"upgrade --resolver {backend} newpkg")
        assert result.returncode == 0, result.stderr
        assert "Traceback" not in result.stderr
        locked = p.lockfile["default"]
        assert locked["old"]["version"] == locked["shared"]["version"] == "==2"
        assert locked["cap"]["version"] == "==1"


def _make_vcs_dependency(tmp_path):
    """Create a Git repository with one commit of a package named gitdep."""
    repo = tmp_path / "repo"
    repo.mkdir()
    # Build without setuptools, which the local index does not have.
    (repo / "pyproject.toml").write_text(
        "[build-system]\nrequires = []\n"
        'build-backend = "backend"\nbackend-path = ["."]\n'
        '[project]\nname = "gitdep"\nversion = "1"\n'
    )
    (repo / "backend.py").write_text(
        """import os, zipfile

def build_wheel(directory, config_settings=None, metadata_directory=None):
    name = "gitdep-1-py3-none-any.whl"
    info = "gitdep-1.dist-info/"
    files = {
        "gitdep.py": "",
        info + "METADATA": "Metadata-Version: 2.1\\nName: gitdep\\nVersion: 1\\n",
        info + "WHEEL": "Wheel-Version: 1.0\\nGenerator: test\\n"
        "Root-Is-Purelib: true\\nTag: py3-none-any\\n",
    }
    files[info + "RECORD"] = "".join(f"{path},,\\n" for path in [*files, info + "RECORD"])
    with zipfile.ZipFile(os.path.join(directory, name), "w") as wheel:
        for path, text in files.items():
            wheel.writestr(path, text)
    return name
"""
    )

    def git(*args):
        identity = ["-c", "user.name=test", "-c", "user.email=test@example.com"]
        command = ["git", "-C", str(repo), *identity, *args]
        return subprocess.run(
            command, check=True, capture_output=True, text=True
        ).stdout.strip()

    git("init", "-b", "main")
    git("add", ".")
    git("commit", "-m", "first")
    return repo, git


@pytest.mark.update
@pytest.mark.parametrize("backend", ["pip", "pure-python"])
@pytest.mark.parametrize(
    "branch, available", [("main", True), ("main", False), ("deadbeef", True)]
)
def test_install_keeps_commit_of_unrelated_vcs_dependency(
    pipenv_instance_pypi, tmp_path, monkeypatch, backend, branch, available
):
    from tests.integration.package_fixtures import add_to_index

    repo, git = _make_vcs_dependency(tmp_path)
    if branch != "main":
        git("branch", "-m", branch)
    first = git("rev-parse", "HEAD")
    index = tmp_path / "index"
    add_to_index(index, "shared", "1")
    add_to_index(index, "cap", "1", requires=["shared"])
    with pipenv_instance_pypi(index_url=index.as_uri()) as p:
        pipfile = Path(p.pipfile_path)
        entry = f'gitdep = {{git = "{repo.as_uri()}", ref = "{branch}"}}'
        pipfile.write_text(
            pipfile.read_text().replace("[packages]", f'[packages]\ncap = "*"\n{entry}')
        )
        result = p.pipenv(f"install --resolver {backend}")
        assert result.returncode == 0, result.stderr
        assert p.lockfile["default"]["gitdep"]["ref"] == first

        if available:
            git("commit", "--allow-empty", "-m", "second")
        else:
            # A force-pushed branch no longer has the locked commit.
            git("commit", "--amend", "--allow-empty", "-m", "rewritten")
            git("reflog", "expire", "--expire=now", "--all")
            git("gc", "--prune=now")
        second = git("rev-parse", "HEAD")
        add_to_index(index, "shared", "2")
        add_to_index(index, "cap", "2", requires=["shared"])
        add_to_index(index, "newpkg", "1", requires=["shared"])
        monkeypatch.setenv("PIPENV_CACHE_DIR", str(tmp_path / "fresh"))
        # Do not install: that would need the commit for the first sync.
        result = p.pipenv(f"upgrade --resolver {backend} newpkg")
        assert result.returncode == 0, result.stderr
        locked = p.lockfile["default"]
        assert locked["shared"]["version"] == "==2"
        assert locked["cap"]["version"] == "==1"
        assert locked["gitdep"]["ref"] == (first if available else second)
        report = next(
            line for line in result.stderr.splitlines() if "Also updating" in line
        )
        assert ("gitdep" in report) is not available
        assert entry in pipfile.read_text()


@pytest.mark.update
@pytest.mark.parametrize("backend", ["pip", "pure-python"])
@pytest.mark.parametrize(
    "shared_changes, section",
    [(True, "default"), (False, "default"), (True, "develop")],
)
def test_upgrade_does_not_hide_an_edited_commit(
    pipenv_instance_pypi, tmp_path, monkeypatch, backend, shared_changes, section
):
    from tests.integration.package_fixtures import add_to_index

    repo, git = _make_vcs_dependency(tmp_path)
    first = git("rev-parse", "HEAD")
    index = tmp_path / "index"
    add_to_index(index, "shared", "1")
    add_to_index(index, "cap", "1", requires=["shared"])
    with pipenv_instance_pypi(index_url=index.as_uri()) as p:
        pipfile = Path(p.pipfile_path)
        entry = f'gitdep = {{git = "{repo.as_uri()}", ref = "main"}}'
        header = "[packages]" if section == "default" else "[dev-packages]"
        manifest = pipfile.read_text().replace("[packages]", '[packages]\ncap = "*"')
        pipfile.write_text(manifest.replace(header, f"{header}\n{entry}"))
        result = p.pipenv(f"lock --resolver {backend}")
        assert result.returncode == 0, result.stderr
        assert p.lockfile[section]["gitdep"]["ref"] == first

        git("commit", "--allow-empty", "-m", "second")
        second = git("rev-parse", "HEAD")
        pipfile.write_text(
            pipfile.read_text().replace('ref = "main"', f'ref = "{second}"')
        )
        if shared_changes:
            add_to_index(index, "shared", "2")
        add_to_index(index, "newpkg", "1", requires=["shared"])
        monkeypatch.setenv("PIPENV_CACHE_DIR", str(tmp_path / "fresh"))
        result = p.pipenv(f"upgrade --resolver {backend} newpkg")
        assert result.returncode == 0, result.stderr
        verified = p.pipenv("verify").returncode == 0
        if shared_changes and section == "default":
            # The whole category was resolved again, so the lock is complete.
            assert p.lockfile[section]["gitdep"]["ref"] == second
            assert verified
        else:
            # The edited commit was outside the part of the lock being updated.
            assert p.lockfile[section]["gitdep"]["ref"] == first
            assert "out of date for gitdep" in result.stderr
            assert not verified
            result = p.pipenv(f"lock --resolver {backend}")
            assert result.returncode == 0, result.stderr
            assert p.lockfile[section]["gitdep"]["ref"] == second
            assert p.pipenv("verify").returncode == 0


@pytest.mark.update
@pytest.mark.parametrize("backend", ["pip", "pure-python"])
def test_upgrade_without_environment_updates_incompatible_parent(
    pipenv_instance_pypi, tmp_path, monkeypatch, backend
):
    from tests.integration.package_fixtures import add_to_index

    add_to_index(tmp_path, "shared", "1")
    add_to_index(tmp_path, "parent", "1", requires=["shared<2"])
    add_to_index(tmp_path, "other", "1")
    with pipenv_instance_pypi(index_url=tmp_path.as_uri()) as p:
        pipfile = Path(p.pipfile_path)
        pipfile.write_text(
            pipfile.read_text().replace(
                "[packages]", '[packages]\nshared = "*"\nparent = "*"\nother = "*"'
            )
        )
        # Nothing is installed, so the parents of shared are not known.
        result = p.pipenv(f"lock --resolver {backend}")
        assert result.returncode == 0, result.stderr
        add_to_index(tmp_path, "shared", "2")
        add_to_index(tmp_path, "parent", "2", requires=["shared>=2"])
        add_to_index(tmp_path, "other", "2")
        monkeypatch.setenv("PIPENV_CACHE_DIR", str(tmp_path / "fresh"))
        result = p.pipenv(f"upgrade --resolver {backend} shared")
        assert result.returncode == 0, result.stderr
        locked = p.lockfile["default"]
        assert locked["shared"]["version"] == locked["parent"]["version"] == "==2"
        assert locked["other"]["version"] == "==1"
        result = p.pipenv("sync")
        assert result.returncode == 0, result.stderr
        result = p.pipenv("run python -m pip check")
        assert result.returncode == 0, result.stdout


@pytest.mark.update
@pytest.mark.parametrize("backend", ["pip", "pure-python"])
def test_install_keeps_dependency_of_a_rejected_release(
    pipenv_instance_pypi, tmp_path, monkeypatch, backend
):
    from tests.integration.package_fixtures import add_to_index

    add_to_index(tmp_path, "limit", "1")
    add_to_index(tmp_path, "stray", "1")
    add_to_index(tmp_path, "other", "1", requires=["stray"])
    with pipenv_instance_pypi(index_url=tmp_path.as_uri()) as p:
        result = p.pipenv(f"install --resolver {backend} limit==1 other")
        assert result.returncode == 0, result.stderr
        add_to_index(tmp_path, "limit", "2")
        add_to_index(tmp_path, "stray", "2")
        add_to_index(tmp_path, "newpkg", "1")
        # Alone, newpkg resolves to a release that the Pipfile does not allow.
        add_to_index(tmp_path, "newpkg", "2", requires=["limit>=2", "stray"])
        monkeypatch.setenv("PIPENV_CACHE_DIR", str(tmp_path / "fresh"))
        result = p.pipenv(f"install --resolver {backend} newpkg")
        assert result.returncode == 0, result.stderr
        locked = p.lockfile["default"]
        assert locked["newpkg"]["version"] == "==1"
        assert locked["stray"]["version"] == "==1"


@pytest.mark.update
@pytest.mark.parametrize("backend", ["pip", "pure-python"])
@pytest.mark.parametrize("pylock", [False, True])
def test_named_upgrade_checks_parent_with_selected_extra(
    pipenv_instance_pypi, local_package_server, monkeypatch, backend, pylock
):
    from hashlib import sha256

    from tests.integration.package_fixtures import write_wheel

    index, url = local_package_server

    def add(name, version, **kwargs):
        wheel = write_wheel(index / name, name, version, **kwargs)
        # pylock.toml needs the artifact hashes from the index.
        digest = sha256(wheel.read_bytes()).hexdigest()
        with (wheel.parent / "index.html").open("a") as page:
            page.write(f'<a href="{wheel.name}#sha256={digest}">{wheel.name}</a>\n')

    add("shared", "1")
    add("parent", "1", requires=["shared<2; extra == 'x'"], extras=["x"])
    with pipenv_instance_pypi(index_url=url) as p:
        if pylock:
            with p.pipfile_path.open("a") as manifest:
                manifest.write('\n[pipenv]\nlock_format = "pylock"\n')
        result = p.pipenv(f"install --resolver {backend} parent[x] shared")
        assert result.returncode == 0, result.stderr

        add("shared", "2")
        add("parent", "2", requires=["shared>=2; extra == 'x'"], extras=["x"])
        monkeypatch.setenv("PIPENV_CACHE_DIR", str(index / "fresh"))
        result = p.pipenv(f"upgrade --resolver {backend} shared==2")
        assert result.returncode == 0, result.stderr
        if pylock:
            packages = PylockFile.from_path(Path(p.path) / "pylock.toml").packages
            assert {pkg["name"]: pkg["version"] for pkg in packages} == {
                "parent": "2",
                "shared": "2",
            }
        else:
            locked = p.lockfile["default"]
            assert locked["shared"]["version"] == locked["parent"]["version"] == "==2"
            assert locked["parent"]["extras"] == ["x"]
        assert p.pipenv("verify").returncode == 0


@pytest.mark.update
@pytest.mark.parametrize("backend", ["pip", "pure-python"])
@pytest.mark.parametrize("kind", ["date", "hash"])
def test_install_accepts_a_locked_tag_that_looks_like_a_commit(
    pipenv_instance_pypi, tmp_path, backend, kind
):
    from tests.integration.package_fixtures import add_to_index

    repo, git = _make_vcs_dependency(tmp_path)
    git("tag", "20240101")
    git("tag", "-a", "v1", "-m", "v1")
    git("commit", "--allow-empty", "-m", "second")
    git("tag", "20240202")
    ref = "20240101" if kind == "date" else git("rev-parse", "v1")
    index = tmp_path / "index"
    add_to_index(index, "newpkg", "1")
    add_to_index(index, "another", "1")
    with pipenv_instance_pypi(index_url=index.as_uri()) as p:
        pipfile = Path(p.pipfile_path)
        entry = f'gitdep = {{git = "{repo.as_uri()}", ref = "{ref}"}}'
        pipfile.write_text(
            pipfile.read_text().replace("[dev-packages]", f"[dev-packages]\n{entry}")
        )
        result = p.pipenv(f"lock --resolver {backend}")
        assert result.returncode == 0, result.stderr
        if sys.platform.startswith("linux"):
            # An unrelated ref can contain bytes that are invalid in UTF-8.
            git("tag", b"caf\xe9")
        result = p.pipenv(f"install --resolver {backend} newpkg")
        assert result.returncode == 0, result.stderr
        assert "out of date" not in result.stderr
        assert p.pipenv("verify").returncode == 0

        # Another tag is an edit that the lock does not have yet.
        pipfile.write_text(pipfile.read_text().replace(ref, "20240202"))
        result = p.pipenv(f"install --resolver {backend} another")
        assert result.returncode == 0, result.stderr
        assert "out of date for gitdep" in result.stderr
        assert p.pipenv("verify").returncode != 0


@pytest.mark.update
@pytest.mark.parametrize("backend", ["pip", "pure-python"])
def test_upgrade_without_environment_keeps_retained_parents_dependency(
    pipenv_instance_pypi, tmp_path, monkeypatch, backend
):
    from tests.integration.package_fixtures import add_to_index

    add_to_index(tmp_path, "shared", "1")
    add_to_index(tmp_path, "parent", "1", requires=["shared<2"])
    add_to_index(tmp_path, "other", "1")
    with pipenv_instance_pypi(index_url=tmp_path.as_uri()) as p:
        pipfile = Path(p.pipfile_path)
        pipfile.write_text(
            pipfile.read_text().replace("[packages]", '[packages]\nparent = "*"')
        )
        result = p.pipenv(f"lock --resolver {backend}")
        assert result.returncode == 0, result.stderr

        # Only the newer parent drops shared. No installed metadata is available.
        add_to_index(tmp_path, "parent", "2")
        monkeypatch.setenv("PIPENV_CACHE_DIR", str(tmp_path / "fresh"))
        result = p.pipenv(f"upgrade --resolver {backend} other")
        assert result.returncode == 0, result.stderr
        locked = p.lockfile["default"]
        assert locked["parent"]["version"] == locked["shared"]["version"] == "==1"
        assert p.pipenv("verify").returncode == 0
        result = p.pipenv("sync")
        assert result.returncode == 0, result.stderr
        result = p.pipenv("run python -m pip check")
        assert result.returncode == 0, result.stdout

        # Once the parent itself is upgraded, shared really is unused.
        result = p.pipenv(f"upgrade --resolver {backend} parent")
        assert result.returncode == 0, result.stderr
        assert p.lockfile["default"]["parent"]["version"] == "==2"
        assert "shared" not in p.lockfile["default"]


@pytest.mark.update
@pytest.mark.parametrize("backend", ["pip", "pure-python"])
@pytest.mark.parametrize("change_repo", [False, True])
def test_install_checks_repository_of_moved_hexadecimal_branch(
    pipenv_instance_pypi, tmp_path, monkeypatch, backend, change_repo
):
    from tests.integration.package_fixtures import add_to_index

    repo, git = _make_vcs_dependency(tmp_path)
    git("branch", "-m", "deadbeef")
    first = git("rev-parse", "HEAD")
    index = tmp_path / "index"
    add_to_index(index, "newpkg", "1")
    with pipenv_instance_pypi(index_url=index.as_uri()) as p:
        pipfile = Path(p.pipfile_path)
        entry = f'gitdep = {{git = "{repo.as_uri()}", ref = "deadbeef"}}'
        pipfile.write_text(
            pipfile.read_text().replace("[packages]", f"[packages]\n{entry}")
        )
        result = p.pipenv(f"lock --resolver {backend}")
        assert result.returncode == 0, result.stderr
        git("commit", "--allow-empty", "-m", "second")
        monkeypatch.setenv("PIPENV_CACHE_DIR", str(tmp_path / "fresh"))
        if change_repo:
            other = tmp_path / "other"
            subprocess.run(["git", "clone", str(repo), str(other)], check=True)
            pipfile.write_text(pipfile.read_text().replace(repo.as_uri(), other.as_uri()))
        result = p.pipenv(f"install --resolver {backend} newpkg")
        assert result.returncode == 0, result.stderr
        assert p.lockfile["default"]["gitdep"]["ref"] == first
        assert p.lockfile["default"]["gitdep"]["git"] == repo.as_uri()
        if change_repo:
            assert "out of date for gitdep" in result.stderr
            assert p.pipenv("verify").returncode != 0
            result = p.pipenv(f"lock --resolver {backend}")
            assert result.returncode == 0, result.stderr
            assert p.lockfile["default"]["gitdep"]["git"] == other.as_uri()
        else:
            assert "out of date" not in result.stderr
        assert p.pipenv("verify").returncode == 0


@pytest.mark.update
@pytest.mark.parametrize("backend", ["pip", "pure-python"])
def test_upgrade_reports_removed_packages_separately(
    pipenv_instance_pypi, tmp_path, monkeypatch, backend
):
    from tests.integration.package_fixtures import add_to_index

    add_to_index(tmp_path, "shared", "2")
    add_to_index(tmp_path, "helper", "1")
    add_to_index(tmp_path, "parent", "2", requires=["shared>=2", "helper"])
    with pipenv_instance_pypi(index_url=tmp_path.as_uri()) as p:
        result = p.pipenv(f"install --resolver {backend} parent")
        assert result.returncode == 0, result.stderr
        add_to_index(tmp_path, "shared", "1")
        # The only compatible parent does not need helper.
        add_to_index(tmp_path, "parent", "1", requires=["shared<2"])
        add_to_index(tmp_path, "newpkg", "1", requires=["shared<2"])
        monkeypatch.setenv("PIPENV_CACHE_DIR", str(tmp_path / "fresh"))
        result = p.pipenv(f"upgrade --resolver {backend} newpkg")
        assert result.returncode == 0, result.stderr
        assert "helper" not in p.lockfile["default"]
        output = " ".join(result.stderr.split())
        assert "Also updating parent, shared to keep" in output
        assert "Also removing helper, not required in this environment." in output
