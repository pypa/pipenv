import json
import os
import shutil
import sys

import pytest

from pipenv.cli.command import cli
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


@pytest.mark.cli
@pytest.mark.parametrize(
    "command, needs, parent, shared",
    [
        ("install", "newshared", "2.0", "2.0"),
        ("install", "newshared<2", "0.9", "1.0"),
        ("upgrade", "newshared", "2.0", "2.0"),
    ],
)
def test_new_package_keeps_the_lock_consistent(
    pipenv_instance_pypi, tmp_path, monkeypatch, command, needs, parent, shared
):
    """A new package can move a shared dependency out of the range of a locked parent."""
    add_to_index(tmp_path, "newshared", "1.0")
    add_to_index(tmp_path, "newparent", "0.9", requires=["newshared"])
    add_to_index(tmp_path, "newbystander", "1.0", requires=["newshared"])
    if parent == "2.0":
        add_to_index(tmp_path, "newparent", "1.0", requires=["newshared<2"])
    else:
        add_to_index(tmp_path, "newshared", "2.0")
        add_to_index(tmp_path, "newparent", "1.0", requires=["newshared>=2"])
    with pipenv_instance_pypi(index_url=tmp_path.as_uri()) as p:
        c = p.pipenv("install newparent newbystander")
        assert c.returncode == 0, c.stderr
        assert p.lockfile["default"]["newparent"]["version"] == "==1.0"

        add_to_index(tmp_path, "newpackage", "1.0", requires=[needs])
        add_to_index(tmp_path, "newbystander", "2.0", requires=["newshared"])
        if parent == "2.0":
            add_to_index(tmp_path, "newshared", "2.0")
            add_to_index(tmp_path, "newparent", "2.0", requires=["newshared>=2"])
        # Do not use the cached index pages.
        monkeypatch.setenv("PIPENV_CACHE_DIR", str(tmp_path / "cache"))
        c = p.pipenv(f"{command} newpackage")
        assert c.returncode == 0, c.stderr
        versions = {name: pin["version"] for name, pin in p.lockfile["default"].items()}
        assert versions == {
            "newpackage": "==1.0",
            "newparent": f"=={parent}",
            "newshared": f"=={shared}",
            "newbystander": "==1.0",
        }
        assert "Also locking newparent again" in c.stderr
        assert p.pipenv("sync").returncode == 0
        c = p.pipenv("run python -m pip check")
        assert c.returncode == 0, c.stdout


@pytest.mark.cli
@pytest.mark.parametrize("extra", ["", "[x]"])
def test_package_locked_again_gets_all_its_dependencies(
    pipenv_instance_pypi, tmp_path, monkeypatch, extra
):
    """Another package can require a version of the parent that needs more packages."""
    helper = "newhelper; extra == 'x'" if extra else "newhelper"
    add_to_index(tmp_path, "newshared", "1.0")
    add_to_index(tmp_path, "newparent", "1.0", requires=["newshared<2"], extras=["x"])
    add_to_index(tmp_path, "newlimit", "1.0", requires=[f"newparent{extra}<3"])
    with pipenv_instance_pypi(index_url=tmp_path.as_uri()) as p:
        c = p.pipenv("install newlimit")
        assert c.returncode == 0, c.stderr

        add_to_index(tmp_path, "newshared", "2.0")
        add_to_index(tmp_path, "newhelper", "1.0")
        requires = ["newshared>=2", helper]
        add_to_index(tmp_path, "newparent", "2.0", requires=requires, extras=["x"])
        add_to_index(tmp_path, "newparent", "3.0", requires=["newshared>=2"])
        add_to_index(tmp_path, "newpackage", "1.0", requires=["newshared>=2"])
        # Do not use the cached index pages.
        monkeypatch.setenv("PIPENV_CACHE_DIR", str(tmp_path / "cache"))
        c = p.pipenv("install newpackage")
        assert c.returncode == 0, c.stderr
        versions = {name: pin["version"] for name, pin in p.lockfile["default"].items()}
        assert versions == {
            "newpackage": "==1.0",
            "newparent": "==2.0",
            "newshared": "==2.0",
            "newlimit": "==1.0",
            "newhelper": "==1.0",
        }


@pytest.mark.cli
def test_upgrade_keeps_compatible_packages_if_the_environment_is_outdated(
    pipenv_instance_pypi, tmp_path, monkeypatch
):
    add_to_index(tmp_path, "newshared", "1.0")
    add_to_index(tmp_path, "newparent", "1.0", requires=["newshared<2"])
    with pipenv_instance_pypi(index_url=tmp_path.as_uri()) as p:
        c = p.pipenv("install newparent")
        assert c.returncode == 0, c.stderr

        add_to_index(tmp_path, "newshared", "2.0")
        add_to_index(tmp_path, "newparent", "2.0", requires=["newshared>=2"])
        add_to_index(tmp_path, "newpackage", "1.0", requires=["newshared>=2"])
        monkeypatch.setenv("PIPENV_CACHE_DIR", str(tmp_path / "cache1"))
        c = p.pipenv("upgrade newpackage")
        assert c.returncode == 0, c.stderr
        assert p.lockfile["default"]["newparent"]["version"] == "==2.0"

        # The environment still has newparent 1.0, which needs newshared<2.
        add_to_index(tmp_path, "newshared", "2.1")
        add_to_index(tmp_path, "newparent", "2.1", requires=["newshared>=2"])
        add_to_index(tmp_path, "newother", "1.0", requires=["newshared"])
        monkeypatch.setenv("PIPENV_CACHE_DIR", str(tmp_path / "cache2"))
        c = p.pipenv("upgrade newother")
        assert c.returncode == 0, c.stderr
        assert "Also locking" not in c.stderr
        assert p.lockfile["default"]["newshared"]["version"] == "==2.1"
        assert p.lockfile["default"]["newparent"]["version"] == "==2.0"


@pytest.mark.cli
@pytest.mark.parametrize("direct_extra", [True, False])
def test_install_respects_direct_requirements(
    pipenv_instance_pypi, tmp_path, monkeypatch, direct_extra
):
    add_to_index(tmp_path, "shared", "1.0")
    if direct_extra:
        add_to_index(
            tmp_path, "parent", "1.0", requires=["shared<2; extra == 'x'"], extras=["x"]
        )
    else:
        add_to_index(tmp_path, "middle", "1.0", requires=["shared<2"])
        add_to_index(tmp_path, "bridge", "1.0", requires=["middle"])
        add_to_index(tmp_path, "parent", "1.0", requires=["bridge"])
        add_to_index(tmp_path, "rootpkg", "1.0", requires=["parent"])
    with pipenv_instance_pypi(index_url=tmp_path.as_uri()) as p:
        result = p.pipenv("install parent[x]" if direct_extra else "install rootpkg")
        assert result.returncode == 0, result.stderr
        assert p.lockfile["default"]["shared"]["version"] == "==1.0"

        add_to_index(tmp_path, "shared", "2.0")
        add_to_index(tmp_path, "parent", "2.0", requires=["shared>=2"], extras=["x"])
        if not direct_extra:
            add_to_index(tmp_path, "rootpkg", "2.0", requires=["parent"])
        add_to_index(tmp_path, "newpkg", "1.0", requires=["shared>=2"])
        monkeypatch.setenv("PIPENV_CACHE_DIR", str(tmp_path / "cache"))
        result = p.pipenv("install newpkg")
        assert result.returncode == 0, result.stderr
        locked = p.lockfile["default"]
        assert locked["shared"]["version"] == "==2.0"
        assert locked["parent"]["version"] == "==2.0"
        if direct_extra:
            assert locked["parent"]["extras"] == ["x"]
        else:
            assert locked["rootpkg"]["version"] == "==1.0"
            assert "bridge" not in locked
            assert "middle" not in locked
