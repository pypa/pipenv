"""Lock freshness for ``--group``/``--optional`` manifest edits (T12).

A manifest edit made through ``pipenv install --group`` changes
``project.pipfile.calculate_hash()``; the pylock.toml written by the
previous resolve records the pre-edit hash, so the deploy-style check in
``handle_lockfile`` must fail. Uses the offline file:// index fixture.
"""

from pathlib import Path

import pytest

from pipenv.utils.pylock import PylockFile

PYPROJECT = """\
[project]
name = "demo"
version = "0.1.0"
requires-python = ">=3.8"
dependencies = []

[dependency-groups]
test = []
"""


@pytest.mark.install
@pytest.mark.basic
def test_group_install_makes_pylock_stale(pipenv_instance_file_pypi):
    with pipenv_instance_file_pypi(pipfile=False) as p:
        project_dir = Path(p.path)
        (project_dir / "pyproject.toml").write_text(PYPROJECT, encoding="utf-8")

        locked = p.pipenv(f"lock --pypi-mirror {p.index_url}")
        assert locked.returncode == 0, locked.stdout + locked.stderr

        pylock_path = project_dir / "pylock.toml"
        assert pylock_path.exists()
        recorded = PylockFile.from_path(pylock_path).pipfile_hash
        assert recorded, "pipenv lock should record a pipfile hash in pylock.toml"

        # Edit the manifest through the --group selector (no re-lock).
        install = p.pipenv(
            f"install --group test six --skip-lock --pypi-mirror {p.index_url}"
        )
        assert install.returncode == 0, install.stdout + install.stderr
        text = (project_dir / "pyproject.toml").read_text(encoding="utf-8")
        assert "six" in text

        # The lock was not refreshed by --skip-lock: the recorded hash is stale.
        assert PylockFile.from_path(pylock_path).pipfile_hash == recorded

        # The deploy check flags the manifest as changed.
        deploy = p.pipenv(f"install --deploy --pypi-mirror {p.index_url}")
        output = " ".join((deploy.stdout + deploy.stderr).split())
        assert deploy.returncode != 0, output
        assert "out of date" in output


@pytest.mark.install
@pytest.mark.parametrize(
    ("manifest", "selector", "group"),
    [(PYPROJECT, "--group test", "test"), ("[dependency-groups]\napp = []\n", "", "app")],
)
def test_group_install_and_upgrade(pipenv_instance_file_pypi, manifest, selector, group):
    with pipenv_instance_file_pypi(pipfile=False) as p:
        root = Path(p.path)
        source = f'[[tool.pipenv.source]]\nname="local"\nurl="{p.index_url}"\nverify_ssl=true\n'
        (root / "pyproject.toml").write_text(manifest + source, encoding="utf-8")
        result = p.pipenv(f"install {selector} six==1.16.0")
        assert result.returncode == 0, result.stdout + result.stderr
        lock = root / "pylock.toml"
        [package] = PylockFile.from_path(lock).packages
        assert package["version"] == "1.16.0"
        assert f"'{group}' in dependency_groups" in package["marker"]
        result = p.pipenv('run python -c "import six; print(six.__version__)"')
        assert result.returncode == 0, result.stdout + result.stderr
        assert "1.16.0" in result.stdout
        result = p.pipenv(f"upgrade {selector} six==1.17.0")
        assert result.returncode == 0, result.stdout + result.stderr
        [package] = PylockFile.from_path(lock).packages
        assert package["version"] == "1.17.0"
        assert f"'{group}' in dependency_groups" in package["marker"]


def test_clean_sync_and_export_application_group(pipenv_instance_file_pypi):
    with pipenv_instance_file_pypi(pipfile=False) as p:
        root = Path(p.path)
        (root / "pyproject.toml").write_text(
            '[dependency-groups]\napp = ["six==1.16.0"]\ntest = ["idna==2.7"]\n'
            f'[[tool.pipenv.source]]\nname="local"\nurl="{p.index_url}"\nverify_ssl=true\n',
            encoding="utf-8",
        )
        result = p.pipenv("lock")
        assert result.returncode == 0, result.stdout + result.stderr
        lock = root / "pylock.toml"
        before = lock.read_bytes()
        pylock = PylockFile.from_path(lock)
        assert "app" in pylock.default_groups
        assert "app" not in pylock.dependency_groups
        assert pylock.groups_for_categories(["app"]) == {"app"}
        for command in ("requirements", "requirements --no-lock"):
            result = p.pipenv(command)
            assert "six==1.16.0" in result.stdout
            assert "idna" not in result.stdout
        result = p.pipenv("sync")
        assert result.returncode == 0, result.stdout + result.stderr
        result = p.pipenv('run python -c "import six; print(six.__version__)"')
        assert "1.16.0" in result.stdout
        assert before == lock.read_bytes()


INCLUDE = '{include-group = "Test_Tools"}'


def _write_including_manifest(root, index_url, dev):
    manifest = root / "pyproject.toml"
    manifest.write_text(
        '[dependency-groups]\ntest-tools = ["idna<2.7"]\nempty = []\n'
        f"dev = [{dev}] # keep\n"
        f'[[tool.pipenv.source]]\nname="local"\nurl="{index_url}"\nverify_ssl=true\n',
        encoding="utf-8",
    )
    return manifest


def _locked_packages(root):
    """Map each package to its version and to the groups that need it."""
    return {
        package["name"]: (
            package["version"],
            [
                group
                for group in ("dev", "test-tools")
                if f"'{group}'" in package["marker"]
            ],
        )
        for package in PylockFile.from_path(root / "pylock.toml").packages
    }


@pytest.mark.install
def test_included_group_is_installed_and_part_of_the_hash(pipenv_instance_file_pypi):
    with pipenv_instance_file_pypi(pipfile=False) as p:
        root = Path(p.path)
        _write_including_manifest(root, p.index_url, f'{INCLUDE}, "idna", "six==1.16.0"')
        result = p.pipenv("lock")
        assert result.returncode == 0, result.stdout + result.stderr
        assert _locked_packages(root) == {
            "idna": ("2.6", ["dev", "test-tools"]),
            "six": ("1.16.0", ["dev"]),
        }
        result = p.pipenv("sync --dev")
        assert result.returncode == 0, result.stdout + result.stderr
        result = p.pipenv('run python -c "import idna, six; print(idna.__version__)"')
        assert "2.6" in result.stdout, result.stdout + result.stderr
        assert p.pipenv("verify").returncode == 0

        for include in (
            "",
            '{include-group = "empty"},',
            INCLUDE + ', {include-group = "empty"},',
        ):
            _write_including_manifest(
                root, p.index_url, f'{include} "idna", "six==1.16.0"'
            )
            assert p.pipenv("verify").returncode == 1
            result = p.pipenv("install --deploy")
            assert result.returncode != 0
            assert "out of date" in " ".join((result.stdout + result.stderr).split())


@pytest.mark.install
def test_edits_of_an_included_group(pipenv_instance_file_pypi):
    with pipenv_instance_file_pypi(pipfile=False) as p:
        root = Path(p.path)
        dev = f'{INCLUDE}, "colorama==0.3.9"'
        manifest = _write_including_manifest(root, p.index_url, dev)
        for command, version in (
            ("install --group test-tools six==1.16.0", "1.16.0"),
            ("upgrade --group test-tools six==1.17.0", "1.17.0"),
            ("uninstall --group test-tools six", None),
        ):
            result = p.pipenv(command)
            assert result.returncode == 0, result.stdout + result.stderr
            assert f"dev = [{dev}] # keep\n" in manifest.read_text(encoding="utf-8")
            expected = {
                "idna": ("2.6", ["dev", "test-tools"]),
                "colorama": ("0.3.9", ["dev"]),
            }
            if version:
                expected["six"] = (version, ["dev", "test-tools"])
            assert _locked_packages(root) == expected

        before = manifest.read_bytes(), (root / "pylock.toml").read_bytes()
        result = p.pipenv('install --dev "idna>=2.7"')
        assert result.returncode != 0
        assert "Cannot combine the requirements for idna" in result.stderr
        assert "Traceback" not in result.stderr
        assert before == (manifest.read_bytes(), (root / "pylock.toml").read_bytes())


@pytest.mark.install
def test_optional_dependencies_lock_sync_and_staleness(pipenv_instance_file_pypi):
    with pipenv_instance_file_pypi(pipfile=False) as p:
        root = Path(p.path)
        source = f'[[tool.pipenv.source]]\nname="local"\nurl="{p.index_url}"\nverify_ssl=true\n'
        manifest = root / "pyproject.toml"
        manifest.write_text(
            '[project]\nname = "demo"\nversion = "0.1.0"\n'
            'dependencies = ["six==1.16.0"]\n\n'
            "[project.optional-dependencies]\n"
            'cli = ["idna==2.6"]\n'
            'all = ["demo[cli]"]\n' + source,
            encoding="utf-8",
        )

        result = p.pipenv("lock")
        assert result.returncode == 0, result.stdout + result.stderr

        lock = root / "pylock.toml"
        pylock = PylockFile.from_path(lock)
        assert pylock.extras == ["all", "cli"]
        by_name = {pkg["name"]: pkg for pkg in pylock.packages}
        assert by_name["six"]["marker"] == "'default' in dependency_groups"
        assert "'cli' in extras" in by_name["idna"]["marker"]
        assert "'all' in extras" in by_name["idna"]["marker"]

        # Plain sync installs only six, not idna.
        result = p.pipenv("sync")
        assert result.returncode == 0, result.stdout + result.stderr
        assert p.pipenv('run python -c "import six"').returncode == 0
        assert p.pipenv('run python -c "import idna"').returncode != 0

        # Unknown extra fails cleanly.
        unknown = p.pipenv("sync --extras nope")
        assert unknown.returncode != 0
        assert "nope" in (unknown.stdout + unknown.stderr)

        # Selecting cli installs both six and idna.
        result = p.pipenv("sync --extras cli")
        assert result.returncode == 0, result.stdout + result.stderr
        assert p.pipenv('run python -c "import six, idna"').returncode == 0

        # Conflicting extras fail naming both extras and leave pylock.toml untouched.
        before = lock.read_bytes()
        manifest.write_text(
            '[project]\nname = "demo"\nversion = "0.1.0"\n'
            'dependencies = ["six==1.16.0"]\n\n'
            "[project.optional-dependencies]\n"
            'alpha = ["idna>=2.7"]\n'
            'beta = ["idna<2.7"]\n' + source,
            encoding="utf-8",
        )
        conflict = p.pipenv("lock")
        assert conflict.returncode != 0
        assert "alpha" in conflict.stderr and "beta" in conflict.stderr
        assert lock.read_bytes() == before

        # Changing an extra makes the lock stale for verify and install --deploy.
        manifest.write_text(
            '[project]\nname = "demo"\nversion = "0.1.0"\n'
            'dependencies = ["six==1.16.0"]\n\n'
            "[project.optional-dependencies]\n"
            'cli = ["idna==2.7"]\n'
            'all = ["demo[cli]"]\n' + source,
            encoding="utf-8",
        )
        assert p.pipenv("verify").returncode == 1
        deploy = p.pipenv("install --deploy --extras cli")
        assert deploy.returncode != 0
        assert "out of date" in " ".join((deploy.stdout + deploy.stderr).split())


@pytest.mark.install
@pytest.mark.parametrize(
    "dev,message",
    [
        (
            f'{INCLUDE}, "idna>=2.7"',
            "Cannot combine the requirements for idna: idna>=2.7 (group dev); idna<2.7 (group test-tools).",
        ),
        (
            f"""{INCLUDE}, 'idna[windows]; sys_platform == "win32"'""",
            'for idna: idna[windows]; sys_platform == "win32" (group dev); idna<2.7 (group test-tools).',
        ),
        ('{include-group = "nope"}', "Dependency group 'nope' not found"),
    ],
)
def test_include_that_cannot_be_locked(pipenv_instance_file_pypi, dev, message):
    with pipenv_instance_file_pypi(pipfile=False) as p:
        root = Path(p.path)
        _write_including_manifest(root, p.index_url, dev)
        result = p.pipenv("lock")
        assert result.returncode != 0
        assert message in " ".join((result.stdout + result.stderr).split())
        assert not (root / "pylock.toml").exists()


@pytest.mark.install
def test_lock_rejects_conditional_index_in_included_group(pipenv_instance_file_pypi):
    with pipenv_instance_file_pypi(pipfile=False) as p:
        root = Path(p.path)
        manifest = _write_including_manifest(
            root, p.index_url, f"""{INCLUDE}, 'idna; sys_platform == "win32"'"""
        )
        with manifest.open("a", encoding="utf-8") as f:
            f.write('[tool.pipenv.overrides.dev-packages.idna]\nindex = "local"\n')
        result = p.pipenv("lock")
        assert result.returncode != 0
        output = " ".join((result.stdout + result.stderr).split())
        assert "Cannot combine the requirements for idna" in output
        assert "index='local' (group dev)" in output
        assert "index cannot have a narrower one" in output
        assert not (root / "pylock.toml").exists()
