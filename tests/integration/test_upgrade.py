import json
import os
import shutil
import sys
from functools import partial
from hashlib import sha256

import pytest

from pipenv.cli.command import cli
from pipenv.utils.pylock import PylockFile
from tests.integration.package_fixtures import add_to_index


@pytest.mark.upgrade
def test_category_sorted_alphabetically_with_directive(pipenv_instance_file_pypi):
    with pipenv_instance_file_pypi() as p:
        with open(p.pipfile_path, "w") as f:
            contents = f"""
[[source]]
url = "{p.index_url}"
verify_ssl = true
name = "pypi"

[pipenv]
sort_pipfile = true

[packages]
zipp = "*"
six = 1.11
colorama = "*"
atomicwrites = "*"
            """.strip()
            f.write(contents)

        package_name = "six"
        c = p.pipenv(f"upgrade {package_name}")
        assert c.returncode == 0
        assert list(p.pipfile["packages"].keys()) == [
            "atomicwrites",
            "colorama",
            "six",
            "zipp",
        ]


@pytest.mark.upgrade
def test_category_not_sorted_without_directive(pipenv_instance_file_pypi):
    with pipenv_instance_file_pypi() as p:
        with open(p.pipfile_path, "w") as f:
            contents = f"""
[[source]]
url = "{p.index_url}"
verify_ssl = true
name = "pypi"

[packages]
zipp = "*"
six = 1.11
colorama = "*"
atomicwrites = "*"
            """.strip()
            f.write(contents)

        package_name = "six"
        c = p.pipenv(f"upgrade {package_name}")
        assert c.returncode == 0
        assert list(p.pipfile["packages"].keys()) == [
            "zipp",
            "six",
            "colorama",
            "atomicwrites",
        ]


@pytest.mark.cli
@pytest.mark.needs_internet
def test_pipenv_dependency_incompatibility_resolution(pipenv_instance_pypi):
    # NOTE: stays on real pypi.org - google-api-core/protobuf's real-world
    # version incompatibility is exactly what's under test; not something
    # a local fixture could reproduce faithfully. Was missing
    # needs_internet despite needing it.
    with pipenv_instance_pypi() as p:
        # Step 1: Install initial dependency version
        c = p.pipenv("install google-api-core==2.18.0")
        assert c.returncode == 0, f"Failed to install google-api-core: {c.stderr}"

        # Ensure initial state
        lockfile_path = os.path.join(p.path, "Pipfile.lock")
        with open(lockfile_path) as lockfile:
            lock_data = json.load(lockfile)
        assert "google-api-core" in lock_data["default"]
        assert lock_data["default"]["google-api-core"]["version"] == "==2.18.0"

        # Step 2: Update Pipfile to allow any version of google-api-core
        pipfile_path = os.path.join(p.path, "Pipfile")
        with open(pipfile_path) as pipfile:
            pipfile_content = pipfile.read()

        updated_pipfile_content = pipfile_content.replace(
            'google-api-core = "==2.18.0"', 'google-api-core = "*"'
        )
        with open(pipfile_path, "w") as pipfile:
            pipfile.write(updated_pipfile_content)

        # Step 3: Update protobuf to an incompatible version
        c = p.pipenv("update protobuf==5.27.5")
        assert c.returncode == 0, f"Failed to update protobuf: {c.stderr}"

        # Step 4: Check the lockfile for incompatible dependencies
        with open(lockfile_path) as lockfile:
            lock_data = json.load(lockfile)

        # Check if google-api-core is still at the old version
        google_api_core_version = (
            lock_data["default"].get("google-api-core", {}).get("version", "")
        )
        protobuf_version = lock_data["default"].get("protobuf", {}).get("version", "")

        assert google_api_core_version != "==2.18.0", (
            "google-api-core was not updated to a compatible version despite the protobuf update"
        )
        assert protobuf_version == "==5.27.5", "protobuf was not updated correctly"

        # Step 5: Run pipenv lock to check for dependency resolution errors
        c = p.pipenv("lock")
        assert c.returncode == 0, f"Failed to run pipenv lock: {c.stderr}"


@pytest.mark.upgrade
def test_upgrade_updates_lockfile_in_all_categories(pipenv_instance_file_pypi):
    """Test that upgrading a package updates it in all categories of the lockfile."""
    with pipenv_instance_file_pypi() as p:
        # Create a Pipfile with a package in default and a dev package that depends on it
        with open(p.pipfile_path, "w") as f:
            contents = f"""
[[source]]
url = "{p.index_url}"
verify_ssl = true
name = "pypi"

[packages]
requests = "==2.25.0"

[dev-packages]
pytest = "*"
            """.strip()
            f.write(contents)

        # Lock the dependencies
        c = p.pipenv("lock")
        assert c.returncode == 0, f"Failed to lock dependencies: {c.stderr}"

        # Verify initial state
        lockfile_path = os.path.join(p.path, "Pipfile.lock")
        with open(lockfile_path) as lockfile:
            lock_data = json.load(lockfile)

        # Check initial version in default section
        assert lock_data["default"]["requests"]["version"] == "==2.25.0"

        # Check if requests is in develop section (as a dependency of pytest)
        develop_has_requests = "requests" in lock_data["develop"]

        # Upgrade the package
        target_version = "2.28.0"
        c = p.pipenv(f"upgrade requests=={target_version}")
        assert c.returncode == 0, f"Failed to upgrade requests: {c.stderr}"

        # Verify the package was updated in the lockfile
        with open(lockfile_path) as lockfile:
            updated_lock_data = json.load(lockfile)

        # Check updated version in default section
        assert (
            updated_lock_data["default"]["requests"]["version"] == f"=={target_version}"
        )

        # If requests was in develop section, check it was updated there too
        if develop_has_requests:
            assert (
                updated_lock_data["develop"]["requests"]["version"]
                == f"=={target_version}"
            )


@pytest.mark.upgrade
def test_upgrade_only_adds_to_explicit_categories(pipenv_instance_file_pypi):
    """Test that upgrading a package only adds it to the Pipfile for explicitly requested categories."""
    with pipenv_instance_file_pypi() as p:
        # Create a Pipfile with a package in default but not in dev-packages
        with open(p.pipfile_path, "w") as f:
            contents = f"""
[[source]]
url = "{p.index_url}"
verify_ssl = true
name = "pypi"

[packages]
requests = "==2.25.0"

[dev-packages]
pytest = "*"
            """.strip()
            f.write(contents)

        # Lock the dependencies
        c = p.pipenv("lock")
        assert c.returncode == 0, f"Failed to lock dependencies: {c.stderr}"

        # Verify initial state
        with open(p.pipfile_path) as pipfile:
            initial_pipfile_content = pipfile.read()

        # Make sure requests is not in dev-packages initially
        assert (
            "requests"
            not in initial_pipfile_content.split("[dev-packages]")[1].split("[")[0]
        )

        # Upgrade the package
        target_version = "2.28.0"
        c = p.pipenv(f"upgrade requests=={target_version}")
        assert c.returncode == 0, f"Failed to upgrade requests: {c.stderr}"

        # Verify the Pipfile was updated correctly
        with open(p.pipfile_path) as pipfile:
            updated_pipfile_content = pipfile.read()

        # Check that requests was updated in packages section
        packages_section = updated_pipfile_content.split("[packages]")[1].split("[")[0]
        assert f'requests = "=={target_version}"' in packages_section

        # Check that requests was NOT added to dev-packages section
        if "[dev-packages]" in updated_pipfile_content:
            dev_packages_section = updated_pipfile_content.split("[dev-packages]")[
                1
            ].split("[")[0]
        else:
            dev_packages_section = ""
        assert "requests" not in dev_packages_section

        # Verify the lockfile was updated in both sections
        lockfile_path = os.path.join(p.path, "Pipfile.lock")
        with open(lockfile_path) as lockfile:
            updated_lock_data = json.load(lockfile)

        # Check that requests was updated in default section
        assert (
            updated_lock_data["default"]["requests"]["version"] == f"=={target_version}"
        )

        # Check if requests is in develop section (it might be there as a dependency of pytest)
        if "requests" in updated_lock_data["develop"]:
            # If it's there, it should be updated
            assert (
                updated_lock_data["develop"]["requests"]["version"]
                == f"=={target_version}"
            )


@pytest.mark.upgrade
def test_upgrade_all_categories_flag(pipenv_instance_file_pypi, monkeypatch):
    captured = {}

    def fake_upgrade(project, **kwargs):
        captured["categories"] = kwargs["categories"]

    def fake_ensure_project(*args, **kwargs):
        pass

    monkeypatch.setattr("pipenv.routines.update.upgrade", fake_upgrade)
    monkeypatch.setattr("pipenv.utils.project.ensure_project", fake_ensure_project)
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

        monkeypatch.setattr(sys, "argv", ["pipenv", "upgrade", "--all"])
        try:
            cli()
            exit_code = 0
        except SystemExit as e:
            exit_code = e.code if e.code is not None else 0

    assert exit_code == 0, captured
    assert "packages" in captured["categories"]
    assert "dev-packages" in captured["categories"]
    assert "docs" in captured["categories"]


@pytest.mark.upgrade
@pytest.mark.parametrize("command", ["upgrade", "update", "upgrade --lock-only"])
def test_upgrade_by_name_keeps_the_pipfile_entry(pipenv_instance_file_pypi, command):
    """`pipenv upgrade requests` stays within the Pipfile's specifier and keeps it."""
    with pipenv_instance_file_pypi() as p:
        contents = f"""
[[source]]
url = "{p.index_url}"
verify_ssl = true
name = "pypi"

[packages]
# keep below 2.19
requests = {{version = "<2.19", extras = ["socks"]}}
six = "*"
        """.strip()
        with open(p.pipfile_path, "w") as f:
            f.write(contents)

        c = p.pipenv(f"{command} requests")
        assert c.returncode == 0, c.stderr

        with open(p.pipfile_path) as f:
            assert f.read().strip() == contents
        assert p.lockfile["default"]["requests"]["version"] == "==2.18.4"
        assert p.lockfile["default"]["requests"]["extras"] == ["socks"]


@pytest.mark.upgrade
@pytest.mark.parametrize("command", ["upgrade", "update"])
def test_failed_upgrade_keeps_pipfile_and_lock_in_step(
    pipenv_instance_file_pypi, command
):
    with pipenv_instance_file_pypi() as p:
        c = p.pipenv("install six==1.12.0")
        assert c.returncode == 0, c.stderr
        pipfile = p.pipfile_path.read_bytes()
        lockfile = p.lockfile_path.read_bytes()

        c = p.pipenv(f"{command} six==99.0")
        assert c.returncode != 0

        assert p.pipfile_path.read_bytes() == pipfile
        assert p.lockfile_path.read_bytes() == lockfile
        c = p.pipenv("install --deploy")
        assert c.returncode == 0, c.stderr


@pytest.mark.upgrade
@pytest.mark.parametrize("option", ["--all", '--categories "packages dev-packages"'])
def test_upgrade_all_categories_locks_an_edited_pipfile(
    pipenv_instance_file_pypi, option
):
    with pipenv_instance_file_pypi() as p:
        contents = f"""
[[source]]
url = "{p.index_url}"
verify_ssl = true
name = "pypi"

[packages]
six = "==1.11.0"

[dev-packages]
colorama = "*"
        """.strip()
        p.pipfile_path.write_text(contents)
        c = p.pipenv("lock")
        assert c.returncode == 0, c.stderr
        develop = p.lockfile["develop"]

        p.pipfile_path.write_text(contents.replace("==1.11.0", "==1.12.0"))
        c = p.pipenv(f"upgrade {option}")
        assert c.returncode == 0, c.stderr

        lockfile = p.lockfile
        assert set(lockfile) == {"_meta", "default", "develop"}
        assert lockfile["default"]["six"]["version"] == "==1.12.0"
        assert lockfile["develop"] == develop


@pytest.mark.upgrade
def test_upgrade_locks_a_package_from_its_new_source(pipenv_instance_file_pypi):
    with pipenv_instance_file_pypi() as p:
        for version in ("1.11.0", "1.12.0"):
            project_dir = p.pipfile_path.parent / f"six-{version}"
            project_dir.mkdir()
            project_dir.joinpath("setup.py").write_text(
                f"from setuptools import setup\nsetup(name='six', version='{version}')\n"
            )

        def edit_pipfile(entry):
            p.pipfile_path.write_text(
                f"""
[[source]]
url = "{p.index_url}"
verify_ssl = true
name = "pypi"

[packages]
six = {entry}
                """.strip()
            )

        edit_pipfile('{path = "./six-1.11.0"}')
        c = p.pipenv("lock")
        assert c.returncode == 0, c.stderr

        edit_pipfile('{path = "./six-1.12.0"}')
        c = p.pipenv("upgrade")
        assert c.returncode == 0, c.stderr
        assert p.lockfile["default"]["six"]["path"] == "./six-1.12.0"

        edit_pipfile('"*"')
        c = p.pipenv("upgrade")
        assert c.returncode == 0, c.stderr
        assert "path" not in p.lockfile["default"]["six"]
        assert p.lockfile["default"]["six"]["version"].startswith("==")


@pytest.mark.upgrade
def test_upgrade_locks_a_package_from_the_default_index_again(
    pipenv_instance_file_pypi, local_pypi_index_root
):
    with pipenv_instance_file_pypi() as p:
        other_index = p.pipfile_path.parent / "other-index"
        shutil.copytree(local_pypi_index_root / "six", other_index / "six")

        def edit_pipfile(entry):
            p.pipfile_path.write_text(
                f"""
[[source]]
url = "{p.index_url}"
verify_ssl = true
name = "pypi"

[[source]]
url = "{other_index.as_uri()}"
verify_ssl = true
name = "alt"

[packages]
six = {entry}
                """.strip()
            )

        edit_pipfile('{version = "*", index = "alt"}')
        c = p.pipenv("lock")
        assert c.returncode == 0, c.stderr
        assert p.lockfile["default"]["six"]["index"] == "alt"

        edit_pipfile('"*"')
        c = p.pipenv("upgrade")
        assert c.returncode == 0, c.stderr
        upgraded = p.lockfile
        assert upgraded["default"]["six"]["index"] == "pypi"

        c = p.pipenv("lock")
        assert c.returncode == 0, c.stderr
        assert p.lockfile == upgraded


@pytest.mark.upgrade
def test_upgrade_uses_explicit_index_for_transitive_dependency(
    pipenv_instance_file_pypi, tmp_path
):
    default = tmp_path / "default"
    alt = tmp_path / "alt"
    add_to_index(default, "app", "1.0", requires=["shared"])
    add_to_index(default, "shared", "1.0")
    add_to_index(alt, "shared", "2.0")

    with pipenv_instance_file_pypi() as p:
        pipfile = f"""
[[source]]
url = "{default.as_uri()}"
verify_ssl = true
name = "pypi"

[[source]]
url = "{alt.as_uri()}"
verify_ssl = true
name = "alt"

[packages]
app = "*"
"""
        p.pipfile_path.write_text(pipfile)
        c = p.pipenv("lock")
        assert c.returncode == 0, c.stderr
        shared = p.lockfile["default"]["shared"]
        assert shared["version"] == "==1.0"
        assert "index" not in shared

        p.pipfile_path.write_text(pipfile + 'shared = {version = "*", index = "alt"}\n')
        c = p.pipenv("upgrade")
        assert c.returncode == 0, c.stderr
        upgraded = p.lockfile
        assert upgraded["default"]["shared"]["version"] == "==2.0"
        assert upgraded["default"]["shared"]["index"] == "alt"

        c = p.pipenv("lock")
        assert c.returncode == 0, c.stderr
        assert p.lockfile == upgraded


@pytest.mark.dev
@pytest.mark.upgrade
@pytest.mark.parametrize("backend", ["pip", "pure-python"])
@pytest.mark.parametrize("command", ["install", "upgrade", "update"])
def test_dev_package_is_locked_against_the_default_pins(
    pipenv_instance_file_pypi, tmp_path, command, backend
):
    index = tmp_path / "index"
    add_to_index(index, "app", "1.0", requires=["shared<2"])
    add_to_index(index, "shared", "1.0")
    add_to_index(index, "shared", "2.0")
    add_to_index(index, "tool", "1.0", requires=["shared"])
    add_to_index(index, "tool", "2.0", requires=["shared>=2"])

    with pipenv_instance_file_pypi() as p:
        p.pipfile_path.write_text(
            f"""
[[source]]
url = "{index.as_uri()}"
verify_ssl = true
name = "pypi"

[packages]
app = "*"
            """.strip()
        )
        c = p.pipenv("lock")
        assert c.returncode == 0, c.stderr

        c = p.pipenv(f"{command} --dev --resolver {backend} tool")
        assert c.returncode == 0, c.stderr
        lockfile = p.lockfile
        assert lockfile["default"]["shared"]["version"] == "==1.0"
        assert lockfile["develop"]["shared"]["version"] == "==1.0"
        # tool 2.0 requires shared>=2.
        assert lockfile["develop"]["tool"]["version"] == "==1.0"

        c = p.pipenv(f"update --categories dev-packages --resolver {backend}")
        assert c.returncode == 0, c.stderr
        assert p.lockfile == lockfile

        c = p.pipenv("lock")
        assert c.returncode == 0, c.stderr
        assert p.lockfile == lockfile


def _write_shared_project(p, index, packages, dev_packages, extra=""):
    p.pipfile_path.write_text(
        f"""
[[source]]
url = "{index.as_uri()}"
verify_ssl = true
name = "pypi"

[packages]
{packages}

[dev-packages]
{dev_packages}

{extra}
"""
    )


@pytest.mark.dev
@pytest.mark.upgrade
@pytest.mark.parametrize(
    "command, backend",
    [
        ("install", "pure-python"),
        ("update", "pure-python"),
        ("upgrade", "pure-python"),
        ("upgrade", "pip"),
    ],
)
def test_other_sections_follow_the_new_default_pins(
    pipenv_instance_file_pypi, tmp_path, monkeypatch, command, backend
):
    index = tmp_path / "index"
    add_to_index(index, "base", "1.0")
    add_to_index(index, "app", "1.0", requires=["shared<2"])
    add_to_index(index, "shared", "1.0")
    add_to_index(index, "shared", "2.0")
    add_to_index(index, "tool", "1.0", requires=["shared"])
    add_to_index(index, "tool", "2.0", requires=["shared>=2"])
    add_to_index(index, "unrelated", "1.0")

    with pipenv_instance_file_pypi() as p:
        _write_shared_project(
            p,
            index,
            'base = "*"',
            'tool = "*"\nunrelated = "*"',
            '[docs]\ntool = "*"\n',
        )
        c = p.pipenv(f"lock --resolver {backend}")
        assert c.returncode == 0, c.stderr
        assert p.lockfile["develop"]["tool"]["version"] == "==2.0"
        c = p.pipenv("sync --dev")
        assert c.returncode == 0, c.stderr

        add_to_index(index, "base", "2.0")
        add_to_index(index, "unrelated", "2.0")
        monkeypatch.setenv("PIPENV_CACHE_DIR", str(tmp_path / "fresh"))
        c = p.pipenv(f"{command} --resolver {backend} app")
        assert c.returncode == 0, c.stderr
        assert "Also updating shared, tool" in " ".join(c.stderr.split())
        lockfile = p.lockfile
        assert lockfile["default"]["shared"]["version"] == "==1.0"
        for section in ("develop", "docs"):
            assert lockfile[section]["shared"]["version"] == "==1.0"
            # tool 2.0 requires shared>=2.
            assert lockfile[section]["tool"]["version"] == "==1.0"
        # A newer release alone is no reason to change a pin.
        assert lockfile["default"]["base"]["version"] == "==1.0"
        assert lockfile["develop"]["unrelated"]["version"] == "==1.0"

        c = p.pipenv("sync --dev")
        assert c.returncode == 0, c.stderr
        c = p.pipenv("run python -m pip check")
        assert c.returncode == 0, c.stdout


def _add_with_hash(index, name, version, requires=()):
    """pylock.toml needs the artifact hashes from the index."""
    directory = add_to_index(index, name, version, requires=requires).parent
    links = "".join(
        f'<a href="{wheel.name}#sha256={sha256(wheel.read_bytes()).hexdigest()}">'
        f"{wheel.name}</a>"
        for wheel in sorted(directory.glob("*.whl"))
    )
    (directory / "index.html").write_text(f"<html><body>{links}</body></html>")


@pytest.mark.dev
@pytest.mark.upgrade
@pytest.mark.parametrize("lock_format", ["pipfile", "pylock"])
def test_dev_packages_follow_a_compatible_default_upgrade(
    pipenv_instance_file_pypi, tmp_path, monkeypatch, lock_format
):
    index = tmp_path / "index"
    add = partial(_add_with_hash, index)
    add("shared", "1.0")
    add("app", "1.0", ["shared"])
    add("tool", "1.0", ["shared"])

    with pipenv_instance_file_pypi() as p:
        _write_shared_project(
            p,
            index,
            'app = "*"',
            'tool = "*"',
            f'[pipenv]\nlock_format = "{lock_format}"\n',
        )
        for command in ("lock", "sync --dev"):
            c = p.pipenv(command)
            assert c.returncode == 0, c.stderr

        add("shared", "2.0")
        add("app", "2.0", ["shared>=2"])
        add("tool", "2.0", ["shared"])
        monkeypatch.setenv("PIPENV_CACHE_DIR", str(tmp_path / "fresh"))
        c = p.pipenv("upgrade app")
        assert c.returncode == 0, c.stderr

        if lock_format == "pylock":
            path = p.pipfile_path.with_name("pylock.toml")
            locked = {
                (package["name"], package["version"])
                for package in PylockFile.from_path(path).packages
            }
        else:
            locked = {
                (name, pin["version"].removeprefix("=="))
                for section in ("default", "develop")
                for name, pin in p.lockfile[section].items()
            }
        assert locked == {("app", "2.0"), ("shared", "2.0"), ("tool", "1.0")}
        for command in ("verify", "sync --dev"):
            c = p.pipenv(command)
            assert c.returncode == 0, c.stderr


@pytest.mark.upgrade
@pytest.mark.parametrize("backend", ["pip", "pure-python"])
def test_optional_dependencies_follow_the_new_default_pins(
    pipenv_instance_file_pypi, tmp_path, monkeypatch, backend
):
    index = tmp_path / "index"
    add = partial(_add_with_hash, index)
    add("shared", "1.0")
    add("app", "1.0", ["shared"])
    # unrelated is shared too, but its version does not change.
    add("tool", "1.0", ["shared", "unrelated"])
    add("other", "1.0", ["unrelated"])
    add("unrelated", "1.0")

    with pipenv_instance_file_pypi(pipfile=False) as p:
        root = p.pipfile_path.parent
        (root / "pyproject.toml").write_text(
            f"""
[project]
name = "demo"
version = "1.0"
requires-python = ">=3.11"
dependencies = ["app"]

[project.optional-dependencies]
fast = ["tool"]
other = ["other"]

[dependency-groups]
dev = ["tool"]

[[tool.pipenv.source]]
name = "pypi"
url = "{index.as_uri()}"
verify_ssl = true
"""
        )
        for command in (f"lock --resolver {backend}", "sync --dev"):
            c = p.pipenv(command)
            assert c.returncode == 0, c.stderr

        add("shared", "2.0")
        add("app", "2.0", ["shared>=2"])
        add("unrelated", "2.0")
        monkeypatch.setenv("PIPENV_CACHE_DIR", str(tmp_path / "fresh"))
        c = p.pipenv(f"upgrade --resolver {backend} app")
        assert c.returncode == 0, c.stderr
        locked = {
            (package["name"], package["version"])
            for package in PylockFile.from_path(root / "pylock.toml").packages
        }
        assert locked == {
            ("app", "2.0"),
            ("other", "1.0"),
            ("shared", "2.0"),
            ("tool", "1.0"),
            ("unrelated", "1.0"),
        }
        c = p.pipenv("sync --dev --extras fast,other")
        assert c.returncode == 0, c.stderr


@pytest.mark.dev
@pytest.mark.upgrade
@pytest.mark.parametrize("backend", ["pip", "pure-python"])
def test_dev_packages_stay_usable_on_other_platforms(
    pipenv_instance_file_pypi, tmp_path, backend
):
    marker = f"sys_platform == '{sys.platform}'"
    index = tmp_path / "index"
    add_to_index(index, "base", "1.0")
    add_to_index(index, "app", "1.0", requires=[f"shared<2; {marker}"])
    add_to_index(index, "shared", "1.0")
    add_to_index(index, "shared", "2.0")
    add_to_index(index, "tool", "1.0", requires=["shared"])

    with pipenv_instance_file_pypi() as p:
        other_marker = "sys_platform == 'other'"
        _write_shared_project(
            p,
            index,
            'base = "*"',
            f'tool = "*"\ndirect = {{version = "*", markers = "{other_marker}"}}',
        )
        c = p.pipenv(f"lock --resolver {backend}")
        assert c.returncode == 0, c.stderr
        # Locked on another platform, where tool has one more dependency.
        other = {"version": "==1.0", "markers": other_marker}
        lockfile = p.lockfile
        lockfile["develop"].update(direct=other, helper=other)
        p.lockfile_path.write_text(json.dumps(lockfile))

        c = p.pipenv(f"upgrade --resolver {backend} app")
        assert c.returncode == 0, c.stderr
        default, develop = p.lockfile["default"], p.lockfile["develop"]
        assert default["shared"]["version"] == develop["shared"]["version"] == "==1.0"
        assert default["shared"]["markers"] == marker
        # tool needs shared on every platform.
        assert "markers" not in develop["shared"]
        assert develop["direct"] == develop["helper"] == other
        message = " ".join(c.stderr.split())
        assert "Also updating shared to keep" in message
        assert "Also removing" not in message


@pytest.mark.dev
@pytest.mark.upgrade
@pytest.mark.parametrize("backend", ["pip", "pure-python"])
def test_dev_dependents_accept_the_replaced_shared_pin(
    pipenv_instance_file_pypi, tmp_path, monkeypatch, backend
):
    """The upgraded package is in both sections, but needs shared only in one."""
    index = tmp_path / "index"
    add_to_index(index, "shared", "1.0")
    add_to_index(index, "shared", "2.0")
    add_to_index(index, "app", "1.0", requires=["shared<2; extra == 'x'"], extras=["x"])
    add_to_index(index, "tool", "1.0", requires=["shared<2"])

    with pipenv_instance_file_pypi() as p:
        _write_shared_project(
            p,
            index,
            'app = {version = "*", extras = ["x"]}',
            'app = "*"\ntool = "*"',
        )
        for command in (f"lock --resolver {backend}", "sync --dev"):
            c = p.pipenv(command)
            assert c.returncode == 0, c.stderr

        add_to_index(
            index, "app", "2.0", requires=["shared>=2; extra == 'x'"], extras=["x"]
        )
        add_to_index(index, "tool", "2.0", requires=["shared"])
        monkeypatch.setenv("PIPENV_CACHE_DIR", str(tmp_path / "fresh"))
        c = p.pipenv(f"upgrade --resolver {backend} app")
        assert c.returncode == 0, c.stderr
        for section in ("default", "develop"):
            assert p.lockfile[section]["shared"]["version"] == "==2.0"
        # tool 1.0 requires shared<2.
        assert p.lockfile["develop"]["tool"]["version"] == "==2.0"


@pytest.mark.dev
@pytest.mark.upgrade
@pytest.mark.parametrize("section", ["develop", "docs"])
def test_edited_section_that_follows_keeps_pins_for_other_platforms(
    pipenv_instance_file_pypi, tmp_path, section
):
    index = tmp_path / "index"
    add_to_index(index, "base", "1.0")
    add_to_index(index, "app", "1.0", requires=["shared<2"])
    add_to_index(index, "plain", "1.0")
    add_to_index(index, "shared", "1.0")
    add_to_index(index, "shared", "2.0")
    add_to_index(index, "tool", "1.0", requires=["shared"])

    def write_pipfile(packages, others):
        in_docs = section == "docs"
        _write_shared_project(
            p,
            index,
            packages,
            "" if in_docs else others,
            f"[docs]\n{others}\n" if in_docs else "",
        )

    with pipenv_instance_file_pypi() as p:
        write_pipfile('base = "*"', 'tool = "*"')
        c = p.pipenv("lock")
        assert c.returncode == 0, c.stderr
        # Locked on another platform, where tool has one more dependency.
        helper = {"version": "==1.0", "markers": "sys_platform == 'other'"}
        lockfile = p.lockfile
        assert lockfile[section]["shared"]["version"] == "==2.0"
        lockfile[section]["helper"] = helper
        p.lockfile_path.write_text(json.dumps(lockfile))

        # Both are edited, but only "default" is upgraded without --dev.
        write_pipfile('base = "*"\napp = "*"', 'tool = "*"\nplain = "*"')
        c = p.pipenv("upgrade")
        assert c.returncode == 0, c.stderr
        locked = p.lockfile[section]
        assert locked["shared"]["version"] == "==1.0"
        assert locked["plain"]["version"] == "==1.0"
        assert locked["helper"] == helper
        c = p.pipenv("verify")
        assert c.returncode == 0, c.stderr


@pytest.mark.dev
@pytest.mark.upgrade
@pytest.mark.parametrize("marker", ["", "sys_platform == 'other'"])
def test_edited_ref_in_a_section_that_follows_is_not_hidden(
    pipenv_instance_file_pypi,
    local_pypi_index_root,
    local_git_repo_with_two_commits,
    monkeypatch,
    tmp_path,
    marker,
):
    repo, old, new = local_git_repo_with_two_commits
    index = tmp_path / "index"
    # The repository is built with setuptools. The pip backend gets it from the
    # source in the Pipfile, and the default backend from PIP_INDEX_URL.
    shutil.copytree(local_pypi_index_root / "setuptools", index / "setuptools")
    monkeypatch.setenv("PIP_INDEX_URL", index.as_uri())
    add_to_index(index, "base", "1.0")
    add_to_index(index, "app", "1.0", requires=["shared<2"])
    add_to_index(index, "shared", "1.0")
    add_to_index(index, "shared", "2.0")
    add_to_index(index, "tool", "1.0", requires=["shared"])

    def write_pipfile(packages, ref):
        entry = f'commitpkg = {{git = "{repo.as_uri()}", ref = "{ref}"'
        entry += f', markers = "{marker}"}}' if marker else "}"
        _write_shared_project(p, index, packages, f'tool = "*"\n{entry}')

    with pipenv_instance_file_pypi() as p:
        write_pipfile('base = "*"', old)
        c = p.pipenv("lock")
        assert c.returncode == 0, c.stderr
        assert p.lockfile["develop"]["commitpkg"]["ref"] == old

        # A branch does not contradict the old commit, but a commit does.
        write_pipfile('base = "*"\napp = "*"', new if marker else "main")
        c = p.pipenv("upgrade")
        assert c.returncode == 0, c.stderr
        locked = p.lockfile["develop"]
        assert locked["shared"]["version"] == "==1.0"
        # It cannot be resolved for another platform here, so the lock is stale.
        assert locked["commitpkg"]["ref"] == (old if marker else new)
        c = p.pipenv("verify")
        assert c.returncode == (1 if marker else 0), c.stderr


@pytest.mark.dev
@pytest.mark.upgrade
def test_dev_install_repairs_a_lock_with_different_shared_pins(
    pipenv_instance_file_pypi, tmp_path
):
    index = tmp_path / "index"
    add_to_index(index, "shared", "1.0")
    add_to_index(index, "shared", "2.0")
    add_to_index(index, "app", "1.0", requires=["shared<2"])
    add_to_index(index, "tool", "1.0", requires=["shared"])
    add_to_index(index, "tool", "2.0", requires=["shared>=2"])
    add_to_index(index, "plain", "1.0")

    with pipenv_instance_file_pypi() as p:
        _write_shared_project(p, index, 'app = "*"', 'tool = "*"')
        c = p.pipenv("lock")
        assert c.returncode == 0, c.stderr
        lockfile = p.lockfile
        for name in ("shared", "tool"):
            lockfile["develop"][name] = {"version": "==2.0"}
        p.lockfile_path.write_text(json.dumps(lockfile))

        c = p.pipenv("upgrade --dev plain")
        assert c.returncode == 0, c.stderr
        # Replacing only shared would leave tool 2.0, which requires shared>=2.
        assert p.lockfile["develop"]["shared"]["version"] == "==1.0"
        assert p.lockfile["develop"]["tool"]["version"] == "==1.0"


@pytest.mark.dev
@pytest.mark.upgrade
@pytest.mark.parametrize("backend", ["pip", "pure-python"])
@pytest.mark.parametrize("use_default_constraints", [True, False])
def test_upgrade_that_dev_packages_reject(
    pipenv_instance_file_pypi, tmp_path, use_default_constraints, backend
):
    index = tmp_path / "index"
    add_to_index(index, "base", "1.0")
    add_to_index(index, "app", "1.0", requires=["shared<2"])
    add_to_index(index, "shared", "1.0")
    add_to_index(index, "shared", "2.0")

    with pipenv_instance_file_pypi() as p:
        _write_shared_project(
            p,
            index,
            'base = "*"',
            'shared = "==2.0"',
            f"[pipenv]\nuse_default_constraints = {str(use_default_constraints).lower()}\n",
        )
        c = p.pipenv(f"lock --resolver {backend}")
        assert c.returncode == 0, c.stderr
        pipfile = p.pipfile_path.read_bytes()
        lock = p.lockfile_path.read_bytes()

        c = p.pipenv(f"upgrade --resolver {backend} app")
        if use_default_constraints:
            assert c.returncode == 1, c.stderr
            message = " ".join(c.stderr.split())
            assert "[dev-packages] has to work with the versions" in message
            assert p.pipfile_path.read_bytes() == pipfile
            assert p.lockfile_path.read_bytes() == lock
        else:
            assert c.returncode == 0, c.stderr
            assert p.lockfile["default"]["shared"]["version"] == "==1.0"
            assert p.lockfile["develop"]["shared"]["version"] == "==2.0"


@pytest.mark.dev
@pytest.mark.upgrade
@pytest.mark.parametrize(
    "command", ["upgrade --dev tool", "lock --categories dev-packages"]
)
def test_unlocked_default_entry_constrains_dev_packages(
    pipenv_instance_file_pypi, tmp_path, command
):
    index = tmp_path / "index"
    add_to_index(index, "other", "1.0")
    add_to_index(index, "shared", "1.0")
    add_to_index(index, "shared", "2.0")
    add_to_index(index, "tool", "1.0", requires=["shared"])
    add_to_index(index, "tool", "2.0", requires=["shared>=2"])

    with pipenv_instance_file_pypi() as p:
        pipfile = f"""
[[source]]
url = "{index.as_uri()}"
verify_ssl = true
name = "pypi"

[packages]
other = "*"
"""
        p.pipfile_path.write_text(pipfile)
        c = p.pipenv("lock")
        assert c.returncode == 0, c.stderr

        p.pipfile_path.write_text(
            pipfile + 'shared = "<2"\n\n[dev-packages]\ntool = "*"\n'
        )
        c = p.pipenv(command)
        assert c.returncode == 0, c.stderr
        assert p.lockfile["develop"]["shared"]["version"] == "==1.0"
        assert p.lockfile["develop"]["tool"]["version"] == "==1.0"


@pytest.mark.dev
@pytest.mark.upgrade
@pytest.mark.parametrize("backend", ["pip", "pure-python"])
@pytest.mark.parametrize("dev_package", ["tool", "unrelated"])
def test_partial_lock_rejects_an_outdated_default_pin(
    pipenv_instance_file_pypi, tmp_path, dev_package, backend
):
    index = tmp_path / "index"
    add_to_index(index, "shared", "1.0")
    add_to_index(index, "shared", "2.0")
    add_to_index(index, "tool", "1.0", requires=["shared<2"])
    add_to_index(index, "unrelated", "1.0")

    with pipenv_instance_file_pypi() as p:
        pipfile = f"""
[[source]]
url = "{index.as_uri()}"
verify_ssl = true
name = "pypi"

[packages]
shared = "==1.0"
"""
        p.pipfile_path.write_text(pipfile)
        c = p.pipenv("lock")
        assert c.returncode == 0, c.stderr
        lock = p.lockfile_path.read_bytes()

        p.pipfile_path.write_text(
            pipfile.replace("==1.0", "==2.0") + f'\n[dev-packages]\n{dev_package} = "*"\n'
        )
        for command in ["lock", "update"]:
            c = p.pipenv(f"{command} --categories dev-packages --resolver {backend}")
            assert c.returncode == 1, c.stderr
            message = " ".join(c.stderr.split())
            assert "[packages] does not allow the locked shared anymore" in message
            assert p.lockfile_path.read_bytes() == lock

        # A named package is locked against the old pin, but the lock stays stale.
        c = p.pipenv(f"upgrade --dev --resolver {backend} {dev_package}")
        assert c.returncode == 0, c.stderr
        assert "Lockfile is out of date for shared" in " ".join(c.stderr.split())
        assert p.lockfile["default"]["shared"]["version"] == "==1.0"
        c = p.pipenv("verify")
        assert c.returncode == 1, c.stdout


EXCLUDED = "markers = \"sys_platform == 'other'\""


@pytest.mark.dev
@pytest.mark.upgrade
@pytest.mark.parametrize("backend", ["pip", "pure-python"])
@pytest.mark.parametrize(
    "locked, edited",
    [
        ('app = "*"\nshared = "*"', 'app = "*"\nshared = "==2.0"'),
        (f'shared = {{version = "*", {EXCLUDED}}}', 'shared = "==2.0"'),
        ('shared = "==1.0"', f'shared = {{version = "==2.0", {EXCLUDED}}}'),
        (f'tool = "*"\nshared = {{version = "==2.0", {EXCLUDED}}}', None),
    ],
    ids=[
        "url-of-another-package",
        "excluded-by-marker",
        "newly-excluded-by-marker",
        "required-by-another-package",
    ],
)
def test_partial_lock_with_a_default_entry_that_is_not_comparable(
    pipenv_instance_file_pypi, tmp_path, locked, edited, backend
):
    index = tmp_path / "index"
    wheel = add_to_index(index, "shared", "1.0")
    add_to_index(index, "shared", "2.0")
    add_to_index(index, "app", "1.0", requires=[f"shared @ {wheel.as_uri()}"])
    add_to_index(index, "tool", "1.0", requires=["shared<2"])
    add_to_index(index, "unrelated", "1.0")
    add_to_index(index, "consumer", "1.0", requires=["shared"])
    add_to_index(index, "consumer", "2.0", requires=["shared>=2"])

    with pipenv_instance_file_pypi() as p:

        def edit_pipfile(packages, dev_packages):
            p.pipfile_path.write_text(
                f"""
[[source]]
url = "{index.as_uri()}"
verify_ssl = true
name = "pypi"

[packages]
{packages}

[dev-packages]
{dev_packages}
"""
            )

        edit_pipfile(locked, "")
        c = p.pipenv(f"lock --resolver {backend}")
        assert c.returncode == 0, c.stderr
        default = p.lockfile["default"]

        # The entry still matches a full lock.
        edit_pipfile(locked, 'unrelated = "*"')
        c = p.pipenv(f"lock --categories dev-packages --resolver {backend}")
        assert c.returncode == 0, c.stderr
        assert p.lockfile["default"] == default
        assert p.lockfile["develop"]["unrelated"]["version"] == "==1.0"

        if edited is None:
            # The excluded direct requirement must not hide tool's active shared<2.
            edit_pipfile(locked, 'consumer = "*"')
            c = p.pipenv(f"lock --categories dev-packages --resolver {backend}")
            assert c.returncode == 0, c.stderr
            partial = p.lockfile["develop"]
            c = p.pipenv(f"lock --resolver {backend}")
            assert c.returncode == 0, c.stderr
            assert partial == p.lockfile["develop"]
            assert partial["shared"]["version"] == default["shared"]["version"]
            if backend == "pure-python":
                assert partial["shared"]["version"] == "==1.0"
                assert partial["consumer"]["version"] == "==1.0"
        else:
            lock = p.lockfile_path.read_bytes()
            edit_pipfile(edited, 'tool = "*"')
            c = p.pipenv(f"lock --categories dev-packages --resolver {backend}")
            assert c.returncode == 1, c.stderr
            assert p.lockfile_path.read_bytes() == lock
            c = p.pipenv("verify")
            assert c.returncode == 1, c.stdout
