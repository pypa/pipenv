import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from pipenv.patched.pip._vendor.rich.text import Text
from pipenv.project import Project
from pipenv.utils.pylock import PylockFile, find_pylock_file
from tests.integration.package_fixtures import add_to_index


@pytest.mark.parametrize("command", [["sync"], ["install", "--ignore-pipfile"]])
@pytest.mark.parametrize(
    "body,field",
    [
        # Rejected by the structural check before extras/groups are read.
        ("packages = [1]\n", "packages[0]"),
        ('packages = [{name = "demo", version = 1}]\n', "version"),
        # Only conversion rejects this, after the environment check.
        (
            (
                "sources = [1]\n"
                'packages = [{name = "demo", version = "1.0", wheels = '
                '[{name = "demo-1.0-py3-none-any.whl", '
                'hashes = {sha256 = "abc"}}]}]\n'
            ),
            "sources[0]",
        ),
    ],
)
def test_malformed_pylock_cli_error_has_no_traceback(tmp_path, command, body, field):
    (tmp_path / "Pipfile").write_text("[packages]\n", encoding="utf-8")
    (tmp_path / "pylock.toml").write_text(
        'lock-version = "1.0"\ncreated-by = "test"\n' + body, encoding="utf-8"
    )
    result = subprocess.run(
        [sys.executable, "-m", "pipenv", *command, "--system"],
        check=False,
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=120,
    )
    output = " ".join((result.stdout + result.stderr).split())
    assert result.returncode != 0, output
    assert field in output
    assert "Traceback" not in output


@pytest.mark.parametrize("command", ["install", "sync"])
@pytest.mark.parametrize("source_name", ["custom", "pypi"])
def test_pylock_installs_from_custom_source(
    pipenv_instance_file_pypi, tmp_path, command, source_name
):
    empty_index = tmp_path / "empty-index"
    empty_index.mkdir()
    with pipenv_instance_file_pypi() as project:
        project.pipfile_path.write_text(
            f'[[source]]\nname = "{source_name}"\n'
            f'url = "{project.index_url}"\nverify_ssl = true\n'
            '[packages]\nsix = "==1.16.0"\n'
            "[pipenv]\nuse_pylock = true\n",
            encoding="utf-8",
        )
        result = project.pipenv("lock")
        assert result.returncode == 0, result.stderr
        if command == "sync":
            project.lockfile_path.unlink()
        else:
            legacy_lock = json.loads(project.lockfile_path.read_text(encoding="utf-8"))
            legacy_lock["default"]["six"]["version"] = "==0"
            project.lockfile_path.write_text(json.dumps(legacy_lock), encoding="utf-8")

        result = project.pipenv(f"{command} --pypi-mirror {empty_index.as_uri()}")
        assert result.returncode == 0, result.stdout + result.stderr
        assert "Installing dependencies from pylock.toml" in result.stdout
        installed = project.pipenv("run python -m pip show six")
        assert installed.returncode == 0, installed.stderr
        assert "Version: 1.16.0" in installed.stdout


@pytest.mark.parametrize(
    "selection, expected",
    [
        ("", {"six"}),
        ("--dev", {"six", "tomli"}),
        ("--categories=lint", {"attrs"}),
        ("--categories=packages,lint", {"six", "attrs"}),
    ],
)
def test_sync_installs_only_selected_pylock_groups(
    pipenv_instance_file_pypi, selection, expected
):
    wheels = Path(__file__).parent.parent / "test_artifacts" / "extra_pypi"
    packages = []
    for name, version, marker in [
        ("six", "1.16.0", "'default' in dependency_groups"),
        ("tomli", "2.0.1", "'dev'in dependency_groups"),
        ("attrs", "19.3.0", "'lint' in dependency_groups"),
        ("docutils", "0.19", "'docs' in dependency_groups"),
    ]:
        wheel = wheels / name / f"{name}-{version}-py3-none-any.whl"
        packages.append(
            {
                "name": name,
                "version": version,
                "marker": marker,
                "archive": {
                    "url": wheel.as_uri(),
                    "hashes": {"sha256": hashlib.sha256(wheel.read_bytes()).hexdigest()},
                },
            }
        )
    # An unselected group's Python requirement must not block the install.
    packages[-1]["requires-python"] = ">=99"
    with pipenv_instance_file_pypi() as project:
        project.pipfile_path.write_text("[packages]\n[dev-packages]\n[lint]\n[docs]\n")
        PylockFile(
            Path(project.path) / "pylock.toml",
            {
                "lock-version": "1.0",
                "created-by": "test",
                "dependency-groups": ["dev", "lint", "docs"],
                "default-groups": ["default"],
                "packages": packages,
            },
        ).write()

        result = project.pipenv(f"sync {selection}")
        assert result.returncode == 0, result.stderr
        installed = project.pipenv("run python -m pip list --format=json")
        assert installed.returncode == 0, installed.stderr
        names = {package["name"].lower() for package in json.loads(installed.stdout)}
        assert names & {"six", "tomli", "attrs", "docutils"} == expected


@pytest.mark.parametrize(
    "command, has_pyproject",
    [("sync", False), ("sync", True), ("install --ignore-pipfile", True)],
)
def test_extras_do_not_select_same_named_group(
    pipenv_instance_file_pypi, command, has_pyproject
):
    wheels = Path(__file__).parent.parent / "test_artifacts" / "extra_pypi"
    packages = []
    for name, version, marker in [
        ("six", "1.16.0", "'default' in dependency_groups"),
        ("attrs", "19.3.0", "'cli' in extras"),
        ("tomli", "2.0.1", "'cli' in dependency_groups"),
    ]:
        wheel = wheels / name / f"{name}-{version}-py3-none-any.whl"
        packages.append(
            {
                "name": name,
                "version": version,
                "marker": marker,
                "archive": {
                    "url": wheel.as_uri(),
                    "hashes": {"sha256": hashlib.sha256(wheel.read_bytes()).hexdigest()},
                },
            }
        )
    with pipenv_instance_file_pypi() as project:
        project.pipfile_path.unlink(missing_ok=True)
        if has_pyproject:
            (Path(project.path) / "pyproject.toml").write_text(
                "[project]\n"
                'name = "demo"\nversion = "1.0"\ndependencies = ["six"]\n'
                "[project.optional-dependencies]\n"
                'cli = ["attrs"]\n'
                "[dependency-groups]\n"
                'cli = ["tomli"]\n'
            )
        PylockFile(
            Path(project.path) / "pylock.toml",
            {
                "lock-version": "1.0",
                "created-by": "test",
                "extras": ["cli"],
                "dependency-groups": ["cli"],
                "default-groups": ["default"],
                "packages": packages,
            },
        ).write()

        result = project.pipenv(f"{command} --extras cli")
        assert result.returncode == 0, result.stdout + result.stderr
        installed = project.pipenv("run python -m pip list --format=json")
        assert installed.returncode == 0, installed.stderr
        names = {package["name"].lower() for package in json.loads(installed.stdout)}
        assert "six" in names
        assert "tomli" not in names


@pytest.mark.parametrize("state", ["matching", "drifted", "hashless", "invalid_hash"])
def test_deploy_install_from_pylock_preserves_lockfiles(pipenv_instance_file_pypi, state):
    with pipenv_instance_file_pypi() as project:
        pipfile = (
            f'[[source]]\nname = "pypi"\nurl = "{project.index_url}"\nverify_ssl = true\n'
            '[packages]\nsix = "==1.16.0"\n[pipenv]\nuse_pylock = true\n'
        )
        project.pipfile_path.write_text(pipfile, encoding="utf-8")
        result = project.pipenv("lock")
        assert result.returncode == 0, result.stdout + result.stderr
        pylock_path = Path(project.path) / "pylock.toml"
        project.lockfile_path.unlink()
        if state == "drifted":
            project.pipfile_path.write_text(
                pipfile.replace("1.16.0", "1.17.0"), encoding="utf-8"
            )
        elif state in ("hashless", "invalid_hash"):
            pylock = PylockFile.from_path(pylock_path)
            if state == "hashless":
                del pylock.tool["pipenv"]["pipfile_hash"]
            else:
                pylock.tool["pipenv"]["pipfile_hash"] = 42
            pylock.write()
        original_pylock = pylock_path.read_bytes()

        result = project.pipenv(f"install --deploy --pypi-mirror {project.index_url}")
        # Rich treats a carriage return as a line overwrite, including in CRLF.
        output = (result.stdout + result.stderr).replace("\r\n", "\n")
        output = Text.from_ansi(output).plain
        output = " ".join(output.split())
        if state == "drifted":
            assert result.returncode != 0, output
            assert "pylock.toml" in output and "out of date" in output
        elif state == "invalid_hash":
            assert result.returncode != 0, output
            assert "pipfile_hash field must be a string" in output
        else:
            assert result.returncode == 0, output
            if state == "hashless":
                assert "pylock.toml has no recorded Pipfile hash" in output
            installed = project.pipenv("run python -m pip show six")
            assert installed.returncode == 0, installed.stderr
            assert "Version: 1.16.0" in installed.stdout
        assert pylock_path.read_bytes() == original_pylock
        assert not project.lockfile_path.exists()


def test_lock_format_pylock_never_writes_pipfile_lock(pipenv_instance_file_pypi):
    """GH-6910: with ``lock_format = "pylock"`` pylock.toml is the only lock."""
    with pipenv_instance_file_pypi() as project:
        project.pipfile_path.write_text(
            f'[[source]]\nname = "pypi"\nurl = "{project.index_url}"\nverify_ssl = true\n'
            '[packages]\nsix = "==1.16.0"\n[pipenv]\nlock_format = "pylock"\n',
            encoding="utf-8",
        )
        pylock_path = Path(project.path) / "pylock.toml"
        outputs = {}
        for command in (
            "lock",
            "lock --clear",
            "sync",
            f"install --deploy --pypi-mirror {project.index_url}",
            "update",
            "verify",
            "requirements",
        ):
            result = project.pipenv(command)
            assert result.returncode == 0, (command, result.stdout + result.stderr)
            assert not project.lockfile_path.exists(), command
            outputs[command] = result.stdout + result.stderr
        assert "Updated pylock.toml" in outputs["lock"]
        assert "pylock.toml is up-to-date" in outputs["verify"]
        assert "six==1.16.0" in outputs["requirements"]
        assert pylock_path.is_file()
        installed = project.pipenv("run python -m pip show six")
        assert installed.returncode == 0, installed.stderr
        assert "Version: 1.16.0" in installed.stdout

        result = project.pipenv("upgrade six==1.17.0")
        assert result.returncode == 0, result.stdout + result.stderr
        assert not project.lockfile_path.exists()
        upgraded = PylockFile.from_path(pylock_path).packages
        assert [(p["name"], p["version"]) for p in upgraded] == [("six", "1.17.0")]

        result = project.pipenv("uninstall six")
        assert result.returncode == 0, result.stdout + result.stderr
        assert not project.lockfile_path.exists()
        assert PylockFile.from_path(pylock_path).packages == []


@pytest.mark.parametrize("manifest", ["Pipfile", "pyproject.toml"])
def test_install_shares_a_locked_dependency_of_the_dev_group(
    pipenv_instance_file_pypi, tmp_path, manifest
):
    """Both groups lock the same version, so there is nothing to resolve."""
    index = tmp_path / "index"
    for name, requires, extras in [
        ("extension", [], []),
        ("shared", ["extension; extra == 'x'"], ["x"]),
        ("tool", ["shared"], []),
        ("app", ["shared[x]"], []),
    ]:
        wheel = add_to_index(index, name, "1.0", requires=requires, extras=extras)
        # pylock.toml needs the artifact hashes from the index.
        digest = hashlib.sha256(wheel.read_bytes()).hexdigest()
        page = f'<a href="{wheel.name}#sha256={digest}">{wheel.name}</a>'
        (wheel.parent / "index.html").write_text(page)
    source = f'name = "local"\nurl = "{index.as_uri()}"\nverify_ssl = true\n'

    with pipenv_instance_file_pypi(pipfile=False) as p:
        root = Path(p.path)
        if manifest == "Pipfile":
            text = f'[[source]]\n{source}\n[pipenv]\nlock_format = "pylock"\n'
        else:
            text = (
                '[project]\nname = "demo"\nversion = "1.0"\nrequires-python = ">=3.11"\n'
                f"dependencies = []\n\n[[tool.pipenv.source]]\n{source}"
            )
        (root / manifest).write_text(text, encoding="utf-8")

        for command in ["install --dev tool", "install app"]:
            c = p.pipenv(command)
            assert c.returncode == 0, c.stderr

        packages = PylockFile.from_path(root / "pylock.toml").packages
        names = sorted(package["name"] for package in packages)
        assert names == ["app", "extension", "shared", "tool"]
        c = p.pipenv("sync --dev")
        assert c.returncode == 0, c.stderr


@pytest.fixture
def pylock_project(tmp_path):
    """Create a temporary project with a pylock.toml file."""
    # Copy the example pylock.toml to the temporary directory
    example_pylock = Path(__file__).parent.parent.parent / "examples" / "pylock.toml"
    tmp_pylock = tmp_path / "pylock.toml"

    # Create a simple Pipfile
    pipfile_content = """
[[source]]
url = "https://pypi.org/simple"
verify_ssl = true
name = "pypi"

[packages]
requests = "*"

[dev-packages]

[requires]
python_version = "3.8"
"""

    with open(tmp_path / "Pipfile", "w") as f:
        f.write(pipfile_content)

    shutil.copy(example_pylock, tmp_pylock)

    # Change to the temporary directory
    old_cwd = os.getcwd()
    os.chdir(tmp_path)

    try:
        yield tmp_path
    finally:
        os.chdir(old_cwd)


def test_find_pylock_file(pylock_project):
    """Test that find_pylock_file correctly finds the pylock.toml file."""
    pylock_path = find_pylock_file(pylock_project)
    assert pylock_path is not None
    assert pylock_path.name == "pylock.toml"
    assert pylock_path.exists()


def test_pylock_file_loading(pylock_project):
    """Test loading a pylock.toml file."""
    pylock_path = pylock_project / "pylock.toml"
    pylock = PylockFile.from_path(pylock_path)

    assert pylock.lock_version == "1.0"
    assert pylock.created_by == "pipenv"
    assert pylock.requires_python == ">=3.8"
    # Updated example now has 5 packages: requests, urllib3, certifi, pytest, cryptography
    assert len(pylock.packages) == 5
    assert pylock.packages[0]["name"] == "requests"
    assert pylock.packages[0]["version"] == "2.28.1"
    # Check new index field
    assert pylock.packages[0].get("index") == "https://pypi.org/simple/"


def test_project_pylock_integration(pylock_project):
    """Test that Project class correctly detects and uses pylock.toml."""
    # Create a project instance
    project = Project(chdir=False)

    # Check that pylock.toml is detected
    assert project.lockfile.pylock_exists
    assert project.lockfile.pylock_location is not None
    assert Path(project.lockfile.pylock_location).name == "pylock.toml"

    # Check that lockfile.content returns the converted pylock content
    lockfile_content = project.lockfile.content
    assert "_meta" in lockfile_content
    assert "default" in lockfile_content
    assert "requests" in lockfile_content["default"]
    assert "urllib3" in lockfile_content["default"]
    assert "certifi" in lockfile_content["default"]
    # pytest should be in develop section due to dependency_groups marker
    assert "develop" in lockfile_content
    assert "pytest" in lockfile_content["develop"]

    # Check that the converted content has the correct format
    requests_entry = lockfile_content["default"]["requests"]
    assert requests_entry["version"] == "==2.28.1"
    assert "hashes" in requests_entry
    assert len(requests_entry["hashes"]) == 1
    assert requests_entry["hashes"][0].startswith("sha256:")


@pytest.fixture
def pylock_write_project(tmp_path):
    """Create a temporary project with a Pipfile that has use_pylock enabled."""
    # Create a simple Pipfile with use_pylock enabled
    pipfile_content = """
[[source]]
url = "https://pypi.org/simple"
verify_ssl = true
name = "pypi"

[packages]
requests = "*"

[dev-packages]

[requires]
python_version = "3.8"

[pipenv]
use_pylock = true
"""

    # Create a simple Pipfile.lock
    lockfile_content = """
{
    "_meta": {
        "hash": {
            "sha256": "b8c2e1580c53e383cfe4254c1f16560b855d984c674dc07bcce19a8b5b28c6b2"
        },
        "pipfile-spec": 6,
        "requires": {
            "python_version": "3.8"
        },
        "sources": [
            {
                "name": "pypi",
                "url": "https://pypi.org/simple",
                "verify_ssl": true
            }
        ]
    },
    "default": {
        "certifi": {
            "hashes": [
                "sha256:0d9c601124e5a6ba9712dbc60d9c53c21e34f5f641fe83002317394311bdce14"
            ],
            "version": "==2022.9.24"
        },
        "charset-normalizer": {
            "hashes": [
                "sha256:83e9a75d1911279afd89352c68b45348559d1fc0506b054b346651b5e7fee29f"
            ],
            "version": "==2.1.1"
        },
        "idna": {
            "hashes": [
                "sha256:90b77e79eaa3eba6de819a0c442c0b4ceefc341a7a2ab77d7562bf49f425c5c2"
            ],
            "version": "==3.4"
        },
        "requests": {
            "hashes": [
                "sha256:b8aa58f8cf793ffd8782d3d8cb19e66ef36f7aba4353eec859e74678b01b07a7"
            ],
            "index": "pypi",
            "version": "==2.28.1"
        },
        "urllib3": {
            "hashes": [
                "sha256:b930dd878d5a8afb066a637fbb35144fe7901e3b209d1cd4f524bd0e9deee997"
            ],
            "version": "==1.26.12"
        }
    },
    "develop": {}
}
"""

    with open(tmp_path / "Pipfile", "w") as f:
        f.write(pipfile_content)

    with open(tmp_path / "Pipfile.lock", "w") as f:
        f.write(lockfile_content)

    # Change to the temporary directory
    old_cwd = os.getcwd()
    os.chdir(tmp_path)

    try:
        yield tmp_path
    finally:
        os.chdir(old_cwd)


def test_write_pylock_file(pylock_write_project):
    """Test that Project class correctly writes pylock.toml files."""
    # Create a project instance
    project = Project(chdir=False)

    # Check that use_pylock is enabled
    assert project.settings.use_pylock is True

    # Check that pylock_output_path is correct
    assert project.lockfile.pylock_output_path == str(
        pylock_write_project / "pylock.toml"
    )

    # Load the lockfile content
    lockfile_content = project.lockfile.content

    # Write the lockfile (which should also write pylock.toml)
    project.lockfile.write(lockfile_content)

    # Check that pylock.toml was created
    pylock_path = pylock_write_project / "pylock.toml"
    assert pylock_path.exists()

    # Load the pylock.toml file and verify its contents
    pylock = PylockFile.from_path(pylock_path)

    # Check basic properties
    assert pylock.lock_version == "1.0"
    assert pylock.created_by == "pipenv"

    # Check that all packages are included
    package_names = [p["name"] for p in pylock.packages]
    assert "requests" in package_names
    assert "urllib3" in package_names
    assert "certifi" in package_names
    assert "charset-normalizer" in package_names
    assert "idna" in package_names

    # Check that the tool.pipenv section exists
    assert "pipenv" in pylock.tool
    assert "generated_from" in pylock.tool["pipenv"]
    assert pylock.tool["pipenv"]["generated_from"] == "Pipfile.lock"


@pytest.fixture
def pylock_write_named_project(tmp_path):
    """Create a temporary project with a Pipfile that has use_pylock and pylock_name enabled."""
    # Create a simple Pipfile with use_pylock and pylock_name enabled
    pipfile_content = """
[[source]]
url = "https://pypi.org/simple"
verify_ssl = true
name = "pypi"

[packages]
requests = "*"

[dev-packages]

[requires]
python_version = "3.8"

[pipenv]
use_pylock = true
pylock_name = "dev"
"""

    # Create a simple Pipfile.lock (same as in pylock_write_project)
    lockfile_content = """
{
    "_meta": {
        "hash": {
            "sha256": "b8c2e1580c53e383cfe4254c1f16560b855d984c674dc07bcce19a8b5b28c6b2"
        },
        "pipfile-spec": 6,
        "requires": {
            "python_version": "3.8"
        },
        "sources": [
            {
                "name": "pypi",
                "url": "https://pypi.org/simple",
                "verify_ssl": true
            }
        ]
    },
    "default": {
        "certifi": {
            "hashes": [
                "sha256:0d9c601124e5a6ba9712dbc60d9c53c21e34f5f641fe83002317394311bdce14"
            ],
            "version": "==2022.9.24"
        },
        "charset-normalizer": {
            "hashes": [
                "sha256:83e9a75d1911279afd89352c68b45348559d1fc0506b054b346651b5e7fee29f"
            ],
            "version": "==2.1.1"
        },
        "idna": {
            "hashes": [
                "sha256:90b77e79eaa3eba6de819a0c442c0b4ceefc341a7a2ab77d7562bf49f425c5c2"
            ],
            "version": "==3.4"
        },
        "requests": {
            "hashes": [
                "sha256:b8aa58f8cf793ffd8782d3d8cb19e66ef36f7aba4353eec859e74678b01b07a7"
            ],
            "index": "pypi",
            "version": "==2.28.1"
        },
        "urllib3": {
            "hashes": [
                "sha256:b930dd878d5a8afb066a637fbb35144fe7901e3b209d1cd4f524bd0e9deee997"
            ],
            "version": "==1.26.12"
        }
    },
    "develop": {}
}
"""

    with open(tmp_path / "Pipfile", "w") as f:
        f.write(pipfile_content)

    with open(tmp_path / "Pipfile.lock", "w") as f:
        f.write(lockfile_content)

    # Change to the temporary directory
    old_cwd = os.getcwd()
    os.chdir(tmp_path)

    try:
        yield tmp_path
    finally:
        os.chdir(old_cwd)


def test_write_named_pylock_file(pylock_write_named_project):
    """Test that Project class correctly writes named pylock.toml files."""
    # Create a project instance
    project = Project(chdir=False)

    # Check that use_pylock is enabled
    assert project.settings.use_pylock is True

    # Check that pylock_name is set
    assert project.settings.get("pylock_name") == "dev"

    # Check that pylock_output_path is correct
    assert project.lockfile.pylock_output_path == str(
        pylock_write_named_project / "pylock.dev.toml"
    )

    # Load the lockfile content
    lockfile_content = project.lockfile.content

    # Write the lockfile (which should also write pylock.dev.toml)
    project.lockfile.write(lockfile_content)

    # Check that pylock.dev.toml was created
    pylock_path = pylock_write_named_project / "pylock.dev.toml"
    assert pylock_path.exists()

    # Load the pylock.dev.toml file and verify its contents
    pylock = PylockFile.from_path(pylock_path)

    # Check basic properties
    assert pylock.lock_version == "1.0"
    assert pylock.created_by == "pipenv"

    # Check that all packages are included
    package_names = [p["name"] for p in pylock.packages]
    assert "requests" in package_names
    assert "urllib3" in package_names
    assert "certifi" in package_names
    assert "charset-normalizer" in package_names
    assert "idna" in package_names
