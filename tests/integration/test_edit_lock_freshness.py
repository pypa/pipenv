"""Lock freshness for ``--group``/``--optional`` manifest edits (T12).

A manifest edit made through ``pipenv install --group`` changes
``project.pipfile.calculate_hash()``; the pylock.toml written by the
previous resolve records the pre-edit hash, so the deploy-style check in
``handle_lockfile`` must fail. Uses the offline file:// index fixture.
"""

from hashlib import sha256
from pathlib import Path

import pytest

from pipenv.utils.pylock import PylockFile
from tests.integration.package_fixtures import add_to_index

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


@pytest.mark.upgrade
def test_failed_upgrade_keeps_the_project_deployable(pipenv_instance_file_pypi):
    with pipenv_instance_file_pypi(pipfile=False) as p:
        manifest = Path(p.path, "pyproject.toml")
        lock = Path(p.path, "pylock.toml")
        manifest.write_text(
            '[project]\nname = "demo"\nversion = "1.0"\n'
            'requires-python = ">=3.8"\ndependencies = ["requests==2.18.4"]\n'
            f'[[tool.pipenv.source]]\nname="local"\nurl="{p.index_url}"\nverify_ssl=true\n',
            encoding="utf-8",
        )
        result = p.pipenv("install")
        assert result.returncode == 0, result.stderr
        before = manifest.read_bytes(), lock.read_bytes()

        # There is no requests 99, and requests 2.18.4 needs idna<2.7.
        for command in ("upgrade requests==99", "update idna==2.7"):
            result = p.pipenv(command)
            assert result.returncode != 0
            assert "was edited" not in result.stderr
            assert (manifest.read_bytes(), lock.read_bytes()) == before
        result = p.pipenv("install --deploy")
        assert result.returncode == 0, result.stderr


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


LOCK_FORMATS = ["pipfile", "pylock", "both", "pyproject"]


def _add_with_hash(index, name, version):
    """Add a wheel to the index, with the hashes that pylock.toml needs."""
    directory = add_to_index(index, name, version).parent
    links = "".join(
        f'<a href="{wheel.name}#sha256={sha256(wheel.read_bytes()).hexdigest()}">'
        f"{wheel.name}</a>"
        for wheel in sorted(directory.glob("*.whl"))
    )
    (directory / "index.html").write_text(f"<html><body>{links}</body></html>")


@pytest.fixture
def partial_lock_index(tmp_path):
    index = tmp_path / "index"
    for name in ("app", "tool", "shared"):
        for version in ("1.0", "2.0"):
            _add_with_hash(index, name, version)
    return index


def _write_manifest(p, index, lock_format, *, packages, dev, extra=()):
    source = f'name = "local"\nurl = "{index.as_uri()}"\nverify_ssl = true\n'
    if lock_format == "pyproject":
        text = (
            '[project]\nname = "demo"\nversion = "0.1.0"\n'
            f"dependencies = {[n + v for n, v in packages.items()]}\n"
        )
        if extra:
            text += f"[project.optional-dependencies]\ncli = {list(extra)}\n"
        text += (
            f"[dependency-groups]\ndev = {[n + v for n, v in dev.items()]}\n"
            f"[[tool.pipenv.source]]\n{source}"
        )
        Path(p.path, "pyproject.toml").write_text(text, encoding="utf-8")
        return
    sections = {"packages": packages, "dev-packages": dev}
    text = f'[[source]]\n{source}[pipenv]\nlock_format = "{lock_format}"\n'
    for section, entries in sections.items():
        text += f"[{section}]\n"
        text += "".join(f'{n} = "{v or "*"}"\n' for n, v in entries.items())
    Path(p.pipfile_path).write_text(text, encoding="utf-8")


def _assert_deploy_is_rejected(p, name):
    assert p.pipenv("verify").returncode == 1
    deploy = p.pipenv("install --deploy --dev")
    assert deploy.returncode != 0
    assert "out of date" in " ".join((deploy.stdout + deploy.stderr).split())
    assert p.pipenv(f'run python -c "import {name}"').returncode != 0


def _assert_deploy_installs(p, **versions):
    c = p.pipenv("verify")
    assert c.returncode == 0, c.stderr
    c = p.pipenv("install --deploy --dev")
    assert c.returncode == 0, c.stderr
    for name, version in versions.items():
        c = p.pipenv(
            f"run python -c \"from importlib.metadata import version as v; print(v('{name}'))\""
        )
        assert c.stdout.strip() == version


@pytest.mark.lock
@pytest.mark.parametrize("lock_format", LOCK_FORMATS)
@pytest.mark.parametrize("has_lock", [False, True], ids=["initial", "changed-pin"])
def test_partial_lock_does_not_certify_other_categories(
    pipenv_instance_file_pypi, partial_lock_index, lock_format, has_lock
):
    index = partial_lock_index
    with pipenv_instance_file_pypi(pipfile=lock_format != "pyproject") as p:
        if has_lock:
            _write_manifest(
                p, index, lock_format, packages={"app": "==1.0"}, dev={"tool": "==1.0"}
            )
            c = p.pipenv("lock")
            assert c.returncode == 0, c.stderr

        _write_manifest(
            p, index, lock_format, packages={"app": "==1.0"}, dev={"tool": "==2.0"}
        )
        c = p.pipenv("lock --categories packages")
        assert c.returncode == 0, c.stderr
        message = " ".join(c.stderr.split())
        assert "Lockfile is out of date for tool. Run pipenv lock" in message
        _assert_deploy_is_rejected(p, "app")

        c = p.pipenv("lock --categories dev-packages")
        assert c.returncode == 0, c.stderr
        assert "out of date" not in c.stderr
        _assert_deploy_installs(p, app="1.0", tool="2.0")


@pytest.mark.lock
@pytest.mark.parametrize("lock_format", LOCK_FORMATS)
def test_partial_lock_of_the_only_changed_category_is_current(
    pipenv_instance_file_pypi, partial_lock_index, lock_format
):
    index = partial_lock_index
    with pipenv_instance_file_pypi(pipfile=lock_format != "pyproject") as p:
        _write_manifest(
            p, index, lock_format, packages={"app": "==1.0"}, dev={"tool": "<2"}
        )
        assert p.pipenv("lock").returncode == 0

        _write_manifest(
            p, index, lock_format, packages={"app": "==2.0"}, dev={"tool": "<2"}
        )
        # Resolving dev-packages again would select a newer tool.
        _add_with_hash(index, "tool", "1.5")
        c = p.pipenv("lock --categories packages")
        assert c.returncode == 0, c.stderr
        assert "out of date" not in c.stderr
        _assert_deploy_installs(p, app="2.0", tool="1.0")


@pytest.mark.lock
def test_partial_lock_reports_a_new_default_package(
    pipenv_instance_file_pypi, partial_lock_index
):
    index = partial_lock_index
    with pipenv_instance_file_pypi() as p:
        _write_manifest(p, index, "pipfile", packages={"app": ""}, dev={"tool": ""})
        assert p.pipenv("lock").returncode == 0

        packages = {"app": "", "shared": ""}
        _write_manifest(p, index, "pipfile", packages=packages, dev={"tool": ""})
        c = p.pipenv("lock --categories dev-packages")
        assert c.returncode == 0, c.stderr
        assert "Lockfile is out of date for shared." in " ".join(c.stderr.split())
        _assert_deploy_is_rejected(p, "app")


@pytest.mark.lock
def test_partial_lock_reports_a_pin_that_differs_from_default(
    pipenv_instance_file_pypi, partial_lock_index
):
    index = partial_lock_index
    dev = {"tool": "", "shared": ""}
    with pipenv_instance_file_pypi() as p:
        _write_manifest(p, index, "pipfile", packages={"shared": "==1.0"}, dev=dev)
        assert p.pipenv("lock").returncode == 0

        _write_manifest(p, index, "pipfile", packages={"shared": "==2.0"}, dev=dev)
        c = p.pipenv("lock --categories packages")
        assert c.returncode == 0, c.stderr
        assert "Lockfile is out of date for shared." in " ".join(c.stderr.split())
        _assert_deploy_is_rejected(p, "shared")

        assert p.pipenv("lock").returncode == 0
        _assert_deploy_installs(p, shared="2.0")


@pytest.mark.lock
def test_partial_lock_reports_a_changed_source(
    pipenv_instance_file_pypi, partial_lock_index
):
    index = partial_lock_index
    with pipenv_instance_file_pypi() as p:
        _write_manifest(p, index, "pipfile", packages={"app": ""}, dev={"tool": ""})
        assert p.pipenv("lock").returncode == 0

        pipfile = Path(p.pipfile_path)
        pipfile.write_text(
            pipfile.read_text(encoding="utf-8").replace(
                'tool = "*"', 'tool = {path = "./tool"}'
            ),
            encoding="utf-8",
        )
        c = p.pipenv("lock --categories packages")
        assert c.returncode == 0, c.stderr
        assert "Lockfile is out of date for tool." in " ".join(c.stderr.split())
        assert p.pipenv("verify").returncode == 1


@pytest.mark.lock
@pytest.mark.parametrize("lock_format", ["pipfile", "pylock"])
@pytest.mark.parametrize("alias_is_same_url", [True, False])
def test_partial_lock_compares_index_urls(
    pipenv_instance_file_pypi,
    partial_lock_index,
    tmp_path,
    lock_format,
    alias_is_same_url,
):
    index = partial_lock_index
    other = index
    if not alias_is_same_url:
        other = tmp_path / "other"
        _add_with_hash(other, "tool", "1.0")

    with pipenv_instance_file_pypi() as p:
        pipfile = Path(p.pipfile_path)

        def write(app, tool):
            _write_manifest(
                p, index, lock_format, packages={"app": app}, dev={"shared": ""}
            )
            text = pipfile.read_text(encoding="utf-8")
            alias = (
                f'[[source]]\nname = "other"\nurl = "{other.as_uri()}"\n'
                "verify_ssl = true\n[pipenv]"
            )
            pipfile.write_text(
                text.replace("[pipenv]", alias) + f"tool = {tool}\n", encoding="utf-8"
            )

        write("==1.0", '{version = "==1.0", index = "other"}')
        c = p.pipenv("lock")
        assert c.returncode == 0, c.stderr

        write("==2.0", '{version = "==1.0", index = "other"}')
        c = p.pipenv("lock --categories packages")
        assert c.returncode == 0, c.stderr
        assert "out of date" not in c.stderr
        assert p.pipenv("verify").returncode == 0

        write("==2.0", '"==1.0"')
        c = p.pipenv("lock --categories packages")
        assert c.returncode == 0, c.stderr
        assert ("Lockfile is out of date for tool." in " ".join(c.stderr.split())) is (
            not alias_is_same_url
        )
        assert p.pipenv("verify").returncode == (0 if alias_is_same_url else 1)


@pytest.mark.lock
def test_partial_lock_reports_changed_optional_dependencies(
    pipenv_instance_file_pypi, partial_lock_index
):
    index = partial_lock_index
    entries = {"packages": {"app": "==1.0"}, "dev": {"tool": "==1.0"}}
    with pipenv_instance_file_pypi(pipfile=False) as p:
        _write_manifest(p, index, "pyproject", **entries, extra=["shared==1.0"])
        assert p.pipenv("lock").returncode == 0

        entries["dev"] = {"tool": "==2.0"}
        _write_manifest(p, index, "pyproject", **entries, extra=["shared==1.0"])
        c = p.pipenv("lock --categories dev-packages")
        assert c.returncode == 0, c.stderr
        assert p.pipenv("verify").returncode == 0

        _write_manifest(p, index, "pyproject", **entries, extra=["shared==2.0"])
        c = p.pipenv("lock --categories dev-packages")
        assert c.returncode == 0, c.stderr
        assert "Lockfile is out of date for shared." in " ".join(c.stderr.split())
        assert p.pipenv("verify").returncode == 1


@pytest.mark.lock
def test_partial_lock_reports_a_new_empty_extra(
    pipenv_instance_file_pypi, partial_lock_index
):
    entries = {"packages": {"app": "==1.0"}, "dev": {}}
    with pipenv_instance_file_pypi(pipfile=False) as p:
        _write_manifest(p, partial_lock_index, "pyproject", **entries)
        assert p.pipenv("lock").returncode == 0

        manifest = Path(p.path, "pyproject.toml")
        manifest.write_text(
            manifest.read_text(encoding="utf-8")
            + "[project.optional-dependencies]\nhttp = []\n",
            encoding="utf-8",
        )
        c = p.pipenv("lock --categories dev-packages")
        assert c.returncode == 0, c.stderr
        assert "Lockfile is out of date for http." in " ".join(c.stderr.split())
        assert p.pipenv("verify").returncode == 1

        assert p.pipenv("lock").returncode == 0
        c = p.pipenv("lock --categories dev-packages")
        assert "out of date" not in c.stderr
        assert p.pipenv("verify").returncode == 0
        assert p.pipenv("sync --extras http").returncode == 0


@pytest.mark.lock
@pytest.mark.parametrize("command", ["lock --categories docs", "upgrade app"])
@pytest.mark.parametrize("use_default_constraints", [True, False])
def test_changed_dev_pin_that_equals_the_default_pin_is_stale(
    pipenv_instance_file_pypi, partial_lock_index, command, use_default_constraints
):
    packages = {"app": "==1.0", "shared": "==1.0"}
    with pipenv_instance_file_pypi() as p:

        def write(dev_version):
            _write_manifest(
                p,
                partial_lock_index,
                "pipfile",
                packages=packages,
                dev={"shared": dev_version},
            )
            pipfile = Path(p.pipfile_path)
            pipfile.write_text(
                pipfile.read_text(encoding="utf-8").replace(
                    "[pipenv]\n",
                    "[pipenv]\nuse_default_constraints = "
                    f"{str(use_default_constraints).lower()}\n",
                )
                + "[docs]\n",
                encoding="utf-8",
            )

        write("==1.0")
        assert p.pipenv("lock").returncode == 0

        write("==2.0")
        c = p.pipenv(command)
        assert c.returncode == 0, c.stderr
        assert "Lockfile is out of date for shared." in " ".join(c.stderr.split())
        assert p.pipenv("verify").returncode == 1

        c = p.pipenv("lock --categories dev-packages")
        if use_default_constraints:
            assert c.returncode != 0
            assert p.pipenv("verify").returncode == 1
        else:
            assert c.returncode == 0, c.stderr
            assert p.lockfile["develop"]["shared"]["version"] == "==2.0"
            assert p.pipenv("verify").returncode == 0


@pytest.mark.lock
@pytest.mark.parametrize("lock_format", ["pipfile", "pylock"])
def test_failed_partial_lock_keeps_the_previous_lock(
    pipenv_instance_file_pypi, partial_lock_index, lock_format
):
    index = partial_lock_index
    with pipenv_instance_file_pypi() as p:
        _write_manifest(p, index, lock_format, packages={"app": ""}, dev={"tool": ""})
        assert p.pipenv("lock").returncode == 0
        name = "Pipfile.lock" if lock_format == "pipfile" else "pylock.toml"
        lock = Path(p.path, name)
        before = lock.read_bytes()

        _write_manifest(
            p, index, lock_format, packages={"app": "==9"}, dev={"tool": "==1.0"}
        )
        assert p.pipenv("lock --categories packages").returncode != 0
        assert lock.read_bytes() == before
