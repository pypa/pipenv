import os
import tempfile
from pathlib import Path

import pytest

from pipenv.patched.pip._vendor.rich.text import Text
from pipenv.utils.pylock import (
    PylockEnvironmentError,
    PylockFile,
    PylockFormatError,
    PylockVersionError,
    find_pylock_file,
)


@pytest.fixture
def valid_pylock_content():
    return """
lock-version = '1.0'
environments = ["sys_platform == 'win32'", "sys_platform == 'linux'"]
requires-python = '==3.12'
created-by = 'test-tool'

[[packages]]
name = 'requests'
version = '2.28.1'
requires-python = '>=3.7'

[[packages.wheels]]
name = 'requests-2.28.1-py3-none-any.whl'
upload-time = '2022-07-13T14:00:00Z'
url = 'https://files.pythonhosted.org/packages/example/requests-2.28.1-py3-none-any.whl'
size = 61000
hashes = {sha256 = 'abcdef1234567890abcdef1234567890abcdef1234567890abcdef1234567890'}

[[packages]]
name = 'pytest'
version = '7.0.0'
marker = "'dev' in dependency_groups or 'test' in dependency_groups"
requires-python = '>=3.6'

[[packages.wheels]]
name = 'pytest-7.0.0-py3-none-any.whl'
upload-time = '2022-02-03T12:00:00Z'
url = 'https://files.pythonhosted.org/packages/example/pytest-7.0.0-py3-none-any.whl'
size = 45000
hashes = {sha256 = '1234567890abcdef1234567890abcdef1234567890abcdef1234567890abcdef'}
"""


@pytest.fixture
def invalid_version_pylock_content():
    return """
lock-version = '2.0'
created-by = 'test-tool'

[[packages]]
name = 'requests'
version = '2.28.1'
"""


@pytest.fixture
def missing_version_pylock_content():
    return """
created-by = 'test-tool'

[[packages]]
name = 'requests'
version = '2.28.1'
"""


@pytest.fixture
def pylock_file(valid_pylock_content):
    with tempfile.NamedTemporaryFile(mode="w+", suffix=".toml", delete=False) as f:
        f.write(valid_pylock_content)
        f.flush()
        path = f.name

    yield path

    # Clean up
    if os.path.exists(path):
        os.unlink(path)


def test_pylock_file_from_path(pylock_file):
    """Test loading a pylock file from a path."""
    pylock = PylockFile.from_path(pylock_file)

    assert pylock.lock_version == "1.0"
    assert pylock.created_by == "test-tool"
    assert pylock.requires_python == "==3.12"
    assert len(pylock.packages) == 2
    assert pylock.packages[0]["name"] == "requests"
    assert pylock.packages[0]["version"] == "2.28.1"
    assert pylock.packages[1]["name"] == "pytest"
    assert (
        pylock.packages[1]["marker"]
        == "'dev' in dependency_groups or 'test' in dependency_groups"
    )


def test_pylock_file_invalid_version(invalid_version_pylock_content):
    """Test loading a pylock file with an invalid version."""
    with tempfile.NamedTemporaryFile(mode="w+", suffix=".toml", delete=False) as f:
        f.write(invalid_version_pylock_content)
        f.flush()
        path = f.name

    try:
        with pytest.raises(PylockVersionError):
            PylockFile.from_path(path)
    finally:
        if os.path.exists(path):
            os.unlink(path)


def test_pylock_file_missing_version(missing_version_pylock_content):
    """Test loading a pylock file with a missing version."""
    with tempfile.NamedTemporaryFile(mode="w+", suffix=".toml", delete=False) as f:
        f.write(missing_version_pylock_content)
        f.flush()
        path = f.name

    try:
        with pytest.raises(PylockFormatError):
            PylockFile.from_path(path)
    finally:
        if os.path.exists(path):
            os.unlink(path)


def test_find_pylock_file():
    """Test finding a pylock file."""
    with tempfile.TemporaryDirectory() as tmpdir:
        # No pylock file
        assert find_pylock_file(tmpdir) is None

        # Create pylock.toml
        pylock_path = os.path.join(tmpdir, "pylock.toml")
        with open(pylock_path, "w") as f:
            f.write("lock-version = '1.0'")

        assert find_pylock_file(tmpdir) == Path(pylock_path)

        # Create pylock.dev.toml
        os.unlink(pylock_path)  # Remove pylock.toml
        pylock_dev_path = os.path.join(tmpdir, "pylock.dev.toml")
        with open(pylock_dev_path, "w") as f:
            f.write("lock-version = '1.0'")

        assert find_pylock_file(tmpdir) == Path(pylock_dev_path)


def test_convert_to_pipenv_lockfile(pylock_file):
    """Test converting a pylock file to a Pipfile.lock format."""
    pylock = PylockFile.from_path(pylock_file)
    lockfile = pylock.convert_to_pipenv_lockfile()

    # Check structure
    assert "_meta" in lockfile
    assert "default" in lockfile
    assert "develop" in lockfile

    # Check packages
    assert "requests" in lockfile["default"]
    assert "pytest" in lockfile["develop"]

    # Check package details
    assert lockfile["default"]["requests"]["version"] == "==2.28.1"
    assert "hashes" in lockfile["default"]["requests"]
    assert lockfile["develop"]["pytest"]["version"] == "==7.0.0"
    assert "markers" not in lockfile["develop"]["pytest"]
    assert lockfile["test"]["pytest"]["version"] == "==7.0.0"


def test_convert_to_pipenv_lockfile_expands_env_vars_in_source_urls(
    tmp_path, monkeypatch
):
    """Regression test for gh-6670: pylock-converted sources must expand
    ``${VAR}`` tokens in URLs just like ``Pipfile.lock`` reads do, otherwise
    users with ``[pipenv] use_pylock = true`` see env-var auth silently
    fall through to literal placeholders.
    """
    pylock_path = tmp_path / "pylock.toml"
    pylock_path.write_text(
        'lock-version = "1.0"\n'
        'created-by = "pipenv"\n'
        "\n"
        "[[sources]]\n"
        'name = "nexus"\n'
        'url = "https://${NEXUS_USERNAME}:${NEXUS_PASSWORD}@nexus.example.com/repository/pypi/simple"\n'
        "verify_ssl = true\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("NEXUS_USERNAME", "alice")
    monkeypatch.setenv("NEXUS_PASSWORD", "s3cret")

    pylock = PylockFile.from_path(pylock_path)
    lockfile = pylock.convert_to_pipenv_lockfile()
    sources = lockfile["_meta"]["sources"]
    assert sources[0]["url"] == (
        "https://alice:s3cret@nexus.example.com/repository/pypi/simple"
    )


def test_from_lockfile(tmp_path):
    """Test creating a PylockFile from a Pipfile.lock file."""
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
        "requests": {
            "index": "pypi",
            "version": "==2.28.1"
        }
    },
    "develop": {
        "pytest": {
            "version": "==7.0.0"
        }
    }
}
"""
    lockfile_path = tmp_path / "Pipfile.lock"
    pylock_path = tmp_path / "pylock.toml"

    with open(lockfile_path, "w") as f:
        f.write(lockfile_content)

    # Create a PylockFile from the Pipfile.lock
    pylock = PylockFile.from_lockfile(lockfile_path, pylock_path)

    # Check basic properties
    assert pylock.lock_version == "1.0"
    assert pylock.created_by == "pipenv"
    assert pylock.requires_python == ">=3.8"

    # Check that packages were correctly converted
    package_names = [p["name"] for p in pylock.packages]
    assert "requests" in package_names
    assert "pytest" in package_names

    # Check that the tool.pipenv section exists
    assert "pipenv" in pylock.tool
    assert "generated_from" in pylock.tool["pipenv"]
    assert pylock.tool["pipenv"]["generated_from"] == "Pipfile.lock"


def test_from_lockfile_omits_empty_environments_and_extras(tmp_path):
    """An empty environments list is specified but can never match, so omit it."""
    import json

    lockfile_path = tmp_path / "Pipfile.lock"
    lockfile_path.write_text(
        json.dumps(
            {
                "_meta": {
                    "hash": {"sha256": "abc123"},
                    "pipfile-spec": 6,
                    "requires": {},
                    "sources": [],
                },
                "default": {"requests": {"version": "==2.28.1"}},
                "develop": {},
            }
        )
    )
    pylock_path = tmp_path / "pylock.toml"

    pylock = PylockFile.from_lockfile(lockfile_path, pylock_path)
    assert "environments" not in pylock.data
    assert "extras" not in pylock.data

    pylock.write()
    content = pylock_path.read_text()
    assert "environments" not in content
    assert "extras" not in content

    loaded = PylockFile.from_path(pylock_path)
    assert loaded.environments == []
    assert loaded.extras == []
    converted = loaded.convert_to_pipenv_lockfile()
    assert converted["default"]["requests"]["version"] == "==2.28.1"


def test_from_path_accepts_legacy_empty_environments(tmp_path):
    """Older pylock files with environments = [] stay readable."""
    pylock_path = tmp_path / "pylock.toml"
    pylock_path.write_text(
        "lock-version = '1.0'\n"
        "environments = []\n"
        "extras = []\n"
        "created-by = 'old-tool'\n\n"
        "[[packages]]\n"
        "name = 'six'\n"
        "version = '1.17.0'\n"
    )

    pylock = PylockFile.from_path(pylock_path)
    assert pylock.environments == []
    pylock.check_environment()
    assert pylock.convert_to_pipenv_lockfile()["default"]["six"]["version"] == "==1.17.0"

    # Rewriting drops the empty lists.
    pylock.write()
    content = pylock_path.read_text()
    assert "environments" not in content
    assert "extras" not in content


def test_wildcard_version_handling(tmp_path, capsys):
    """Wildcard versions have no pinned artifact and are omitted with a warning.

    Pipfile.lock records platform-excluded packages with ``"version": "*"`` and
    no hashes. Keeping them in pylock.toml produces an entry with no version,
    wheels or sdist, which pip rejects as an invalid lock file.
    """
    # Create a Pipfile.lock with a wildcard version
    lockfile_content = """
{
    "_meta": {
        "hash": {"sha256": "test"},
        "pipfile-spec": 6,
        "requires": {"python_version": "3.10"},
        "sources": []
    },
    "default": {
        "legacy-cgi": {
            "markers": "python_version >= '3.13'",
            "version": "*"
        },
        "requests": {
            "version": "==2.28.1"
        }
    },
    "develop": {}
}
"""
    lockfile_path = tmp_path / "Pipfile.lock"
    pylock_path = tmp_path / "pylock.toml"

    with open(lockfile_path, "w") as f:
        f.write(lockfile_content)

    # Create a PylockFile from the Pipfile.lock
    pylock = PylockFile.from_lockfile(lockfile_path, pylock_path)

    # The unpinned package is left out instead of writing an invalid entry.
    assert [p["name"] for p in pylock.packages] == ["requests"]
    output = Text.from_ansi(capsys.readouterr().err).plain
    assert "legacy-cgi" in output
    assert "pylock.toml" in output

    # Check that requests has a version
    requests_pkg = next((p for p in pylock.packages if p["name"] == "requests"), None)
    assert requests_pkg is not None
    assert requests_pkg["version"] == "2.28.1"

    # Now write and reload the pylock.toml
    pylock.write()
    loaded_pylock = PylockFile.from_path(pylock_path)

    # Convert back to Pipfile.lock format
    converted_lockfile = loaded_pylock.convert_to_pipenv_lockfile()

    # The omitted package cannot be restored from pylock.toml.
    assert "legacy-cgi" not in converted_lockfile["default"]

    # Check that requests keeps its pinned version
    assert "requests" in converted_lockfile["default"]
    assert converted_lockfile["default"]["requests"]["version"] == "==2.28.1"


@pytest.mark.parametrize("version", ["*", ">=0.4", "~=0.4", ">=0.4,<1", "==0.4.*"])
def test_from_lockfile_skips_unpinned_marker_excluded_package(tmp_path, capsys, version):
    """Marker-excluded packages without an exact version must not break the lock."""
    lockfile_content = """
{
    "_meta": {
        "hash": {"sha256": "test"},
        "pipfile-spec": 6,
        "requires": {"python_version": "3.11"},
        "sources": [{"name": "pypi", "url": "https://pypi.org/simple"}]
    },
    "default": {
        "colorama": {
            "markers": "sys_platform == 'win32'",
            "version": "VERSION"
        },
        "requests": {
            "version": "==2.28.1"
        }
    },
    "develop": {}
}
""".replace("VERSION", version)
    lockfile_path = tmp_path / "Pipfile.lock"
    pylock_path = tmp_path / "pylock.toml"
    lockfile_path.write_text(lockfile_content)

    pylock = PylockFile.from_lockfile(lockfile_path, pylock_path)

    assert [p["name"] for p in pylock.packages] == ["requests"]
    output = Text.from_ansi(capsys.readouterr().err).plain
    assert "colorama" in output
    assert "sys_platform == 'win32'" in output

    pylock.write()
    reloaded = PylockFile.from_path(pylock_path)
    assert [p["name"] for p in reloaded.packages] == ["requests"]
    for package in reloaded.packages:
        assert package.get("version") or package.get("wheels") or package.get("sdist")


def test_write_method(tmp_path):
    """Test writing a PylockFile to disk."""
    # Create a simple PylockFile
    pylock_data = {
        "lock-version": "1.0",
        "environments": ["sys_platform == 'linux'"],
        "requires-python": ">=3.8",
        "extras": [],
        "dependency-groups": [],
        "default-groups": [],
        "created-by": "test",
        "packages": [
            {
                "name": "requests",
                "version": "2.28.1",
                "wheels": [
                    {
                        "name": "requests-2.28.1-py3-none-any.whl",
                        "hashes": {"sha256": "test-hash"},
                    }
                ],
            }
        ],
        "tool": {"pipenv": {"generated_from": "test"}},
    }

    pylock_path = tmp_path / "pylock.toml"
    pylock = PylockFile(path=pylock_path, data=pylock_data)

    # Write the file
    pylock.write()

    # Check that the file was created
    assert pylock_path.exists()

    # Load the file and check its contents
    loaded_pylock = PylockFile.from_path(pylock_path)

    # Check basic properties
    assert loaded_pylock.lock_version == "1.0"
    assert loaded_pylock.created_by == "test"
    assert loaded_pylock.requires_python == ">=3.8"

    # Check that packages were correctly written
    assert len(loaded_pylock.packages) == 1
    assert loaded_pylock.packages[0]["name"] == "requests"
    assert loaded_pylock.packages[0]["version"] == "2.28.1"

    # Check that the tool.pipenv section was correctly written
    assert "pipenv" in loaded_pylock.tool
    assert loaded_pylock.tool["pipenv"]["generated_from"] == "test"


def test_get_packages_for_environment_marker_evaluation(tmp_path):
    """Test that get_packages_for_environment correctly evaluates markers.

    This test verifies that:
    - Packages without markers are always included
    - Packages with dependency_groups markers are filtered based on provided groups
    - Packages with extras markers are filtered based on provided extras

    Note: PEP 751 marker syntax uses 'value' in marker_variable, e.g.:
    - 'dev' in dependency_groups
    - 'crypto' in extras
    """
    # Create a pylock file with various markers using PEP 751 syntax
    pylock_content = """
lock-version = '1.0'
created-by = 'test-tool'

[[packages]]
name = 'requests'
version = '2.28.1'

[[packages]]
name = 'pytest'
version = '7.0.0'
marker = "'dev' in dependency_groups or 'test' in dependency_groups"

[[packages]]
name = 'sphinx'
version = '6.0.0'
marker = "'docs' in dependency_groups"

[[packages]]
name = 'cryptography'
version = '41.0.0'
marker = "'crypto' in extras"

[[packages]]
name = 'validators'
version = '0.22.0'
marker = "'validation' in extras"

[[packages]]
name = 'dev-only-tool'
version = '1.0.0'
marker = "'dev' in dependency_groups"
"""
    pylock_path = tmp_path / "pylock.toml"
    with open(pylock_path, "w") as f:
        f.write(pylock_content)

    pylock = PylockFile.from_path(pylock_path)

    # Test 1: No extras, no dependency_groups - only packages without markers
    packages = pylock.get_packages_for_environment(extras=set(), dependency_groups=set())
    package_names = [p["name"] for p in packages]
    assert "requests" in package_names
    assert "pytest" not in package_names
    assert "sphinx" not in package_names
    assert "cryptography" not in package_names
    assert "validators" not in package_names
    assert "dev-only-tool" not in package_names

    # Test 2: With 'dev' dependency_group
    packages = pylock.get_packages_for_environment(
        extras=set(), dependency_groups={"dev"}
    )
    package_names = [p["name"] for p in packages]
    assert "requests" in package_names
    assert "pytest" in package_names  # 'dev' in dependency_groups evaluates to True
    assert "sphinx" not in package_names  # 'docs' not provided
    assert (
        "dev-only-tool" in package_names
    )  # 'dev' in dependency_groups evaluates to True
    assert "cryptography" not in package_names

    # Test 3: With 'docs' dependency_group
    packages = pylock.get_packages_for_environment(
        extras=set(), dependency_groups={"docs"}
    )
    package_names = [p["name"] for p in packages]
    assert "requests" in package_names
    assert "pytest" not in package_names
    assert "sphinx" in package_names  # 'docs' in dependency_groups evaluates to True
    assert "dev-only-tool" not in package_names

    # Test 4: With 'crypto' extra
    packages = pylock.get_packages_for_environment(
        extras={"crypto"}, dependency_groups=set()
    )
    package_names = [p["name"] for p in packages]
    assert "requests" in package_names
    assert "cryptography" in package_names  # 'crypto' in extras evaluates to True
    assert "validators" not in package_names  # 'validation' not provided
    assert "pytest" not in package_names

    # Test 5: With multiple dependency_groups and extras
    packages = pylock.get_packages_for_environment(
        extras={"crypto", "validation"}, dependency_groups={"dev", "docs"}
    )
    package_names = [p["name"] for p in packages]
    assert "requests" in package_names
    assert "pytest" in package_names
    assert "sphinx" in package_names
    assert "cryptography" in package_names
    assert "validators" in package_names
    assert "dev-only-tool" in package_names


def test_from_lockfile_prefers_full_python_version(tmp_path):
    import json

    lockfile_path = tmp_path / "Pipfile.lock"
    lockfile_path.write_text(
        json.dumps(
            {
                "_meta": {
                    "requires": {
                        "python_version": "3.12",
                        "python_full_version": "3.12.10",
                    }
                },
                "default": {},
                "develop": {},
            }
        ),
        encoding="utf-8",
    )

    assert PylockFile.from_lockfile(lockfile_path).requires_python == "==3.12.10"


def test_from_lockfile_with_custom_dev_groups(tmp_path):
    """Test from_lockfile with custom dev_groups parameter."""
    lockfile_content = {
        "_meta": {
            "sources": [
                {"name": "pypi", "url": "https://pypi.org/simple/", "verify_ssl": True}
            ],
            "requires": {"python_version": "3.10"},
        },
        "default": {
            "requests": {"version": "==2.28.1"},
        },
        "develop": {
            "pytest": {"version": "==7.0.0"},
        },
    }

    lockfile_path = tmp_path / "Pipfile.lock"
    import json

    with open(lockfile_path, "w") as f:
        json.dump(lockfile_content, f)

    # Test with custom dev groups
    pylock = PylockFile.from_lockfile(
        lockfile_path, dev_groups=["testing", "development"]
    )

    # Check that the dependency-groups includes our custom groups
    assert "testing" in pylock.dependency_groups
    assert "development" in pylock.dependency_groups

    # Check that the marker for develop packages uses the custom groups
    pytest_pkg = next(p for p in pylock.packages if p["name"] == "pytest")
    assert "'testing' in dependency_groups" in pytest_pkg["marker"]
    assert "'development' in dependency_groups" in pytest_pkg["marker"]


@pytest.mark.parametrize(
    "default_markers, develop_markers",
    [
        (None, None),
        ("python_version >= '3.9'", "python_version >= '3.9'"),
        ("sys_platform == 'win32'", None),
        ("sys_platform == 'win32'", "python_version >= '3.9'"),
    ],
)
def test_from_lockfile_package_in_default_and_develop_has_one_entry(
    tmp_path, default_markers, develop_markers
):
    """A package locked in both sections must narrow down to one entry (PEP 751).

    Pipfile.lock repeats a shared dependency in "default" and "develop".  Two
    pylock.toml entries for it both match when the dev group is selected.
    """
    import json

    from pipenv.patched.pip._vendor.packaging.markers import Marker

    default_entry = {"version": "==26.3"}
    develop_entry = {"version": "==26.3"}
    if default_markers:
        default_entry["markers"] = default_markers
    if develop_markers:
        develop_entry["markers"] = develop_markers
    lockfile_content = {
        "_meta": {"sources": [], "requires": {"python_version": "3.13"}},
        "default": {"packaging": default_entry},
        "develop": {"packaging": develop_entry, "pytest": {"version": "==9.0.0"}},
    }
    lockfile_path = tmp_path / "Pipfile.lock"
    lockfile_path.write_text(json.dumps(lockfile_content))

    pylock = PylockFile.from_lockfile(lockfile_path)

    entries = [p for p in pylock.packages if p["name"] == "packaging"]
    assert len(entries) == 1
    for environment in [
        {"python_version": "3.8", "sys_platform": "win32"},
        {"python_version": "3.12", "sys_platform": "linux"},
    ]:
        for groups in [{"default"}, {"dev"}, {"default", "dev"}]:
            expected = (
                "default" in groups
                and (not default_markers or Marker(default_markers).evaluate(environment))
            ) or (
                "dev" in groups
                and (not develop_markers or Marker(develop_markers).evaluate(environment))
            )
            selected = pylock.get_packages_for_environment(
                dependency_groups=groups, environment=environment
            )
            assert any(package["name"] == "packaging" for package in selected) == expected
    names = [p["name"] for p in pylock._narrow_package_entries()]
    assert names.count("packaging") == 1


@pytest.mark.parametrize(
    "default_entry, develop_entry, entries",
    [
        # Only the entry that was read from pylock.toml names the default index.
        ({}, {"index": "pypi"}, 1),
        ({"index": "pypi"}, {}, 1),
        # pylock.toml does not record these settings.
        (
            {"extras": ["socks"], "no_binary": True, "pip_args": ["--pre"]},
            {"index": "pypi"},
            1,
        ),
        # A mirror, for example: the file gets the default index for it as well.
        ({}, {"index": "not-a-source"}, 1),
        ({}, {"index": "private"}, 2),
        ({}, {"index": "pypi", "version": "==2.29.0"}, 2),
    ],
)
def test_from_lockfile_merges_entries_for_the_same_artifact(
    tmp_path, default_entry, develop_entry, entries
):
    lockfile_content = {
        "_meta": {
            "sources": [
                {"name": "pypi", "url": "https://pypi.org/simple", "verify_ssl": True},
                {"name": "private", "url": "https://example.com/simple"},
            ],
        },
        "default": {"requests": {"version": "==2.28.1", **default_entry}},
        "develop": {"requests": {"version": "==2.28.1", **develop_entry}},
    }

    pylock = PylockFile.from_lockfile(
        tmp_path / "Pipfile.lock",
        lockfile_data=lockfile_content,
        extras_data={"fast": lockfile_content["develop"]},
    )

    assert len(pylock.packages) == entries


def test_from_lockfile_adds_package_index(tmp_path):
    """Test that from_lockfile adds packages.index field (PEP 751)."""
    lockfile_content = {
        "_meta": {
            "sources": [
                {"name": "pypi", "url": "https://pypi.org/simple/", "verify_ssl": True}
            ],
            "requires": {"python_version": "3.10"},
        },
        "default": {
            "requests": {"version": "==2.28.1"},
        },
        "develop": {},
    }

    lockfile_path = tmp_path / "Pipfile.lock"
    import json

    with open(lockfile_path, "w") as f:
        json.dump(lockfile_content, f)

    pylock = PylockFile.from_lockfile(lockfile_path)

    # Check that packages have index field
    requests_pkg = next(p for p in pylock.packages if p["name"] == "requests")
    assert "index" in requests_pkg
    assert requests_pkg["index"] == "https://pypi.org/simple/"


def test_from_pyproject(tmp_path):
    """Test creating a PylockFile from pyproject.toml."""
    pyproject_content = """
[project]
name = "my-project"
version = "1.0.0"
requires-python = ">=3.9"
dependencies = [
    "requests>=2.28.0",
    "click>=8.0.0",
]

[project.optional-dependencies]
crypto = [
    "cryptography>=40.0.0",
]

[dependency-groups]
dev = [
    "pytest>=7.0.0",
    "black>=23.0.0",
]
"""
    pyproject_path = tmp_path / "pyproject.toml"
    with open(pyproject_path, "w") as f:
        f.write(pyproject_content)

    pylock = PylockFile.from_pyproject(pyproject_path)

    # Check basic metadata
    assert pylock.lock_version == "1.0"
    assert pylock.created_by == "pipenv"
    assert pylock.requires_python == ">=3.9"

    # Check extras
    assert "crypto" in pylock.extras

    # Check dependency groups
    assert "dev" in pylock.dependency_groups

    # Check packages
    package_names = [p["name"] for p in pylock.packages]
    assert "requests" in package_names
    assert "click" in package_names
    assert "cryptography" in package_names
    assert "pytest" in package_names
    assert "black" in package_names

    # Check markers for extras
    crypto_pkg = next(p for p in pylock.packages if p["name"] == "cryptography")
    assert "'crypto' in extras" in crypto_pkg["marker"]

    # Check markers for dependency groups
    pytest_pkg = next(p for p in pylock.packages if p["name"] == "pytest")
    assert "'dev' in dependency_groups" in pytest_pkg["marker"]


def test_from_pyproject_expands_nested_dependency_group_includes(tmp_path):
    pyproject_path = tmp_path / "pyproject.toml"
    pyproject_path.write_text(
        """
[dependency-groups]
test = ["pytest; python_version >= '3.12'"]
qa = [{include-group = "TEST"}, "ruff"]
ci = [{include-group = "qa"}, "coverage"]
""",
        encoding="utf-8",
    )
    pylock = PylockFile.from_pyproject(pyproject_path)

    for groups in ({"ci"}, {"test", "qa", "ci"}):
        packages = pylock.get_packages_for_environment(
            dependency_groups=groups, environment={"python_version": "3.12"}
        )
        assert sorted(package["name"] for package in packages) == [
            "coverage",
            "pytest",
            "ruff",
        ]

    packages = pylock.get_packages_for_environment(
        dependency_groups={"ci"}, environment={"python_version": "3.11"}
    )
    assert sorted(package["name"] for package in packages) == ["coverage", "ruff"]


def test_from_pyproject_missing_file(tmp_path):
    """Test from_pyproject raises error for missing file."""
    pyproject_path = tmp_path / "pyproject.toml"

    with pytest.raises(FileNotFoundError):
        PylockFile.from_pyproject(pyproject_path)


def test_from_pyproject_normalizes_package_names(tmp_path):
    pyproject_path = tmp_path / "pyproject.toml"
    pyproject_path.write_text(
        """
[project]
name = "example"
dependencies = ["Example_Package"]

[project.optional-dependencies]
extra = ["Example.Tools"]

[dependency-groups]
dev = ["Example_Test"]
""",
        encoding="utf-8",
    )

    pylock = PylockFile.from_pyproject(pyproject_path)

    assert [package["name"] for package in pylock.data["packages"]] == [
        "example-package",
        "example-tools",
        "example-test",
    ]


# --- Tests for pylock.toml as primary lockfile (no Pipfile.lock) ---


def test_any_lockfile_exists_with_pylock_only(tmp_path):
    """Test that any_lockfile_exists returns True when only pylock.toml exists."""
    from pipenv.project import Project

    # Create a minimal Pipfile (needed for Project to initialize)
    pipfile_content = """
[[source]]
url = "https://pypi.org/simple"
verify_ssl = true
name = "pypi"

[packages]

[dev-packages]
"""
    with open(tmp_path / "Pipfile", "w") as f:
        f.write(pipfile_content)

    # Create a pylock.toml but no Pipfile.lock
    pylock_content = """
lock-version = '1.0'
created-by = 'pipenv'

[[packages]]
name = 'requests'
version = '2.28.1'
"""
    with open(tmp_path / "pylock.toml", "w") as f:
        f.write(pylock_content)

    old_cwd = os.getcwd()
    os.chdir(tmp_path)
    try:
        project = Project(chdir=False)
        assert project.lockfile.pylock_exists is True
        assert project.lockfile.exists is False
        assert project.lockfile.any_exists is True
    finally:
        os.chdir(old_cwd)


def test_any_lockfile_exists_with_pipfile_lock_only(tmp_path):
    """Test that any_lockfile_exists returns True when only Pipfile.lock exists."""
    import json

    from pipenv.project import Project

    pipfile_content = """
[[source]]
url = "https://pypi.org/simple"
verify_ssl = true
name = "pypi"

[packages]

[dev-packages]
"""
    with open(tmp_path / "Pipfile", "w") as f:
        f.write(pipfile_content)

    lockfile_content = {
        "_meta": {
            "hash": {"sha256": "abc123"},
            "pipfile-spec": 6,
            "requires": {},
            "sources": [
                {"name": "pypi", "url": "https://pypi.org/simple", "verify_ssl": True}
            ],
        },
        "default": {},
        "develop": {},
    }
    with open(tmp_path / "Pipfile.lock", "w") as f:
        json.dump(lockfile_content, f)

    old_cwd = os.getcwd()
    os.chdir(tmp_path)
    try:
        project = Project(chdir=False)
        assert project.lockfile.exists is True
        assert project.lockfile.any_exists is True
    finally:
        os.chdir(old_cwd)


def test_any_lockfile_exists_with_neither(tmp_path):
    """Test that any_lockfile_exists returns False when neither lockfile exists."""
    from pipenv.project import Project

    pipfile_content = """
[[source]]
url = "https://pypi.org/simple"
verify_ssl = true
name = "pypi"

[packages]

[dev-packages]
"""
    with open(tmp_path / "Pipfile", "w") as f:
        f.write(pipfile_content)

    old_cwd = os.getcwd()
    os.chdir(tmp_path)
    try:
        project = Project(chdir=False)
        assert project.lockfile.exists is False
        assert project.lockfile.pylock_exists is False
        assert project.lockfile.any_exists is False
    finally:
        os.chdir(old_cwd)


def test_lockfile_content_from_pylock_only(tmp_path):
    """Test that lockfile_content works when only pylock.toml exists (no Pipfile.lock)."""
    from pipenv.project import Project

    pipfile_content = """
[[source]]
url = "https://pypi.org/simple"
verify_ssl = true
name = "pypi"

[packages]

[dev-packages]
"""
    with open(tmp_path / "Pipfile", "w") as f:
        f.write(pipfile_content)

    pylock_content = """
lock-version = '1.0'
created-by = 'pipenv'

[[packages]]
name = 'requests'
version = '2.28.1'

[[packages]]
name = 'pytest'
version = '7.0.0'
marker = "'dev' in dependency_groups or 'test' in dependency_groups"
"""
    with open(tmp_path / "pylock.toml", "w") as f:
        f.write(pylock_content)

    old_cwd = os.getcwd()
    os.chdir(tmp_path)
    try:
        project = Project(chdir=False)
        content = project.lockfile.content
        # Should have the standard Pipfile.lock structure
        assert "_meta" in content
        assert "default" in content
        assert "develop" in content
        # requests should be in default
        assert "requests" in content["default"]
        assert content["default"]["requests"]["version"] == "==2.28.1"
        # pytest should be in develop (due to dependency_groups marker)
        assert "pytest" in content["develop"]
    finally:
        os.chdir(old_cwd)


def test_load_lockfile_without_pipfile(tmp_path):
    """Test that load_lockfile provides minimal _meta when Pipfile doesn't exist."""
    from pipenv.project import Project

    # Create only a Pipfile (needed for initialization) then remove it
    pipfile_content = """
[[source]]
url = "https://pypi.org/simple"
verify_ssl = true
name = "pypi"

[packages]

[dev-packages]
"""
    with open(tmp_path / "Pipfile", "w") as f:
        f.write(pipfile_content)

    old_cwd = os.getcwd()
    os.chdir(tmp_path)
    try:
        project = Project(chdir=False)
        # Now remove Pipfile to simulate pylock-only scenario
        os.unlink(tmp_path / "Pipfile")
        # load_lockfile should not crash even without Pipfile or Pipfile.lock
        result = project.lockfile.load()
        assert "_meta" in result
        assert "default" in result
        assert result["_meta"]["pipfile-spec"] == 6
    finally:
        os.chdir(old_cwd)


def test_lockfile_method_from_pylock(tmp_path):
    """Test that the lockfile() method can load from pylock.toml when no Pipfile.lock."""
    from pipenv.project import Project

    pipfile_content = """
[[source]]
url = "https://pypi.org/simple"
verify_ssl = true
name = "pypi"

[packages]

[dev-packages]
"""
    with open(tmp_path / "Pipfile", "w") as f:
        f.write(pipfile_content)

    pylock_content = """
lock-version = '1.0'
created-by = 'pipenv'

[[packages]]
name = 'six'
version = '1.16.0'
"""
    with open(tmp_path / "pylock.toml", "w") as f:
        f.write(pylock_content)

    old_cwd = os.getcwd()
    os.chdir(tmp_path)
    try:
        project = Project(chdir=False)
        assert project.lockfile.exists is False
        assert project.lockfile.pylock_exists is True
        lf = project.lockfile.as_dict()
        assert "default" in lf
        assert "six" in lf["default"]
    finally:
        os.chdir(old_cwd)


def test_get_or_create_lockfile_from_pylock(tmp_path):
    """Test get_or_create_lockfile works with only pylock.toml present."""
    from pipenv.project import Project

    pipfile_content = """
[[source]]
url = "https://pypi.org/simple"
verify_ssl = true
name = "pypi"

[packages]

[dev-packages]
"""
    with open(tmp_path / "Pipfile", "w") as f:
        f.write(pipfile_content)

    pylock_content = """
lock-version = '1.0'
created-by = 'pipenv'

[[packages]]
name = 'click'
version = '8.1.3'
index = 'https://pypi.org/simple/'
"""
    with open(tmp_path / "pylock.toml", "w") as f:
        f.write(pylock_content)

    old_cwd = os.getcwd()
    os.chdir(tmp_path)
    try:
        project = Project(chdir=False)
        lockfile = project.get_or_create_lockfile(categories=["packages"])
        # Should succeed without errors
        assert lockfile is not None
        assert lockfile.lockfile is not None
    finally:
        os.chdir(old_cwd)


PY310 = {"python_version": "3.10", "python_full_version": "3.10.20"}
PY312 = {"python_version": "3.12", "python_full_version": "3.12.4"}


def _write_pylock(tmp_path, content):
    path = tmp_path / "pylock.toml"
    path.write_text("lock-version = '1.0'\ncreated-by = 'test-tool'\n" + content)
    return PylockFile.from_path(path)


@pytest.mark.parametrize(
    "content, message",
    [
        ("requires-python = '>=3.12'\n", "requires-python '>=3.12'"),
        ("environments = [\"python_version >= '3.12'\"]\n", "environments"),
        (
            "[[packages]]\nname = 'click'\nversion = '8.5.0'\nrequires-python = '>=3.12'\n",
            "of package 'click'",
        ),
    ],
)
def test_check_environment_rejects_lock_that_excludes_target_python(
    tmp_path, content, message
):
    pylock = _write_pylock(tmp_path, content)

    with pytest.raises(PylockEnvironmentError, match=message):
        pylock.check_environment(environment=PY310)


def test_check_environment_accepts_matching_python(tmp_path):
    pylock = _write_pylock(
        tmp_path,
        "requires-python = '>=3.12'\n"
        "environments = [\"python_version >= '3.12'\"]\n"
        "[[packages]]\nname = 'click'\nversion = '8.5.0'\nrequires-python = '>=3.12'\n",
    )

    pylock.check_environment(environment=PY312)


def test_check_environment_skips_packages_excluded_by_marker(tmp_path):
    pylock = _write_pylock(
        tmp_path,
        "[[packages]]\nname = 'tomli'\nversion = '2.2.1'\n"
        "marker = \"python_version < '3.11'\"\nrequires-python = '<3.11'\n",
    )

    pylock.check_environment(environment=PY312)


def test_check_environment_only_checks_selected_dependency_groups(tmp_path):
    pylock = _write_pylock(
        tmp_path,
        "dependency-groups = ['dev']\n"
        "[[packages]]\nname = 'pytest'\nversion = '9.0.0'\n"
        "marker = \"'dev' in dependency_groups\"\nrequires-python = '>=3.12'\n",
    )

    pylock.check_environment(environment=PY310)
    with pytest.raises(PylockEnvironmentError, match="of package 'pytest'"):
        pylock.check_environment(dependency_groups={"dev"}, environment=PY310)


def test_check_environment_rejects_invalid_requires_python(tmp_path):
    pylock = _write_pylock(tmp_path, "requires-python = 'not a specifier'\n")

    with pytest.raises(PylockFormatError, match="Invalid requires-python"):
        pylock.check_environment(environment=PY312)


def test_install_aborts_when_pylock_excludes_target_python(tmp_path):
    from unittest import mock

    from pipenv.exceptions import PipenvException
    from pipenv.routines.install import _check_pylock_environment

    path = tmp_path / "pylock.toml"
    path.write_text(
        "lock-version = '1.0'\ncreated-by = 'test-tool'\nrequires-python = '<3'\n"
    )
    project = mock.Mock()
    project.lockfile.pylock_location = str(path)

    with pytest.raises(PipenvException, match="requires-python '<3'"):
        _check_pylock_environment(project, ["packages"], allow_global=True)


# --- GH-6879: ``--deploy`` with pipenv-generated ``pylock.toml`` ---

_PIPFILE_TEMPLATE = """\
[[source]]
url = "https://pypi.org/simple"
verify_ssl = true
name = "pypi"

[packages]
six = "=={version}"

[pipenv]
use_pylock = true
"""


def _write_project_pipfile(tmp_path, version="1.16.0"):
    (tmp_path / "Pipfile").write_text(
        _PIPFILE_TEMPLATE.format(version=version), encoding="utf-8"
    )


def _write_project_pylock(tmp_path, pipfile_hash=None):
    tool = "[tool.pipenv]\ngenerated_from = 'Pipfile.lock'\n"
    if pipfile_hash:
        tool += f"pipfile_hash = '{pipfile_hash}'\n"
    (tmp_path / "pylock.toml").write_text(
        "lock-version = '1.0'\ncreated-by = 'pipenv'\n\n"
        "[[packages]]\nname = 'six'\nversion = '1.16.0'\n\n" + tool,
        encoding="utf-8",
    )


def test_from_lockfile_records_pipfile_hash(tmp_path):
    import json

    lockfile_path = tmp_path / "Pipfile.lock"
    lockfile_path.write_text(
        json.dumps(
            {
                "_meta": {
                    "hash": {"sha256": "abc123"},
                    "pipfile-spec": 6,
                    "requires": {},
                    "sources": [],
                },
                "default": {},
                "develop": {},
            }
        )
    )

    pylock_path = tmp_path / "pylock.toml"
    pylock = PylockFile.from_lockfile(
        lockfile_path=lockfile_path, pylock_path=pylock_path
    )
    assert pylock.pipfile_hash == "abc123"

    pylock.write()
    assert PylockFile.from_path(pylock_path).pipfile_hash == "abc123"


@pytest.mark.parametrize("with_legacy_lock", [False, True])
def test_deploy_checks_selected_pylock_for_pipfile_drift(tmp_path, with_legacy_lock):
    import json

    from pipenv import exceptions
    from pipenv.project import Project
    from pipenv.routines.context import RoutineContext
    from pipenv.routines.install import handle_lockfile

    _write_project_pipfile(tmp_path, "1.16.0")
    old_cwd = os.getcwd()
    os.chdir(tmp_path)
    try:
        project = Project(chdir=False)
        locked_hash = project.pipfile.calculate_hash()
        _write_project_pylock(tmp_path, locked_hash)
        original_pylock = (tmp_path / "pylock.toml").read_bytes()

        # Edit the Pipfile without re-locking.
        _write_project_pipfile(tmp_path, "1.17.0")
        legacy_lock = tmp_path / "Pipfile.lock"
        if with_legacy_lock:
            legacy_lock.write_text(
                json.dumps(
                    {
                        "_meta": {
                            "hash": {"sha256": project.pipfile.calculate_hash()},
                            "pipfile-spec": 6,
                            "requires": {},
                            "sources": [],
                        },
                        "default": {},
                        "develop": {},
                    }
                ),
                encoding="utf-8",
            )
        original_legacy = legacy_lock.read_bytes() if with_legacy_lock else None

        with pytest.raises(exceptions.DeployException):
            handle_lockfile(project, RoutineContext.from_cli(deploy=True))

        assert legacy_lock.exists() == with_legacy_lock
        if with_legacy_lock:
            assert legacy_lock.read_bytes() == original_legacy
        assert (tmp_path / "pylock.toml").read_bytes() == original_pylock
    finally:
        os.chdir(old_cwd)


@pytest.mark.parametrize("with_legacy_lock", [False, True])
def test_deploy_accepts_matching_pylock_hash_without_relocking(
    tmp_path, with_legacy_lock
):
    import json

    from pipenv.project import Project
    from pipenv.routines.context import RoutineContext
    from pipenv.routines.install import handle_lockfile

    _write_project_pipfile(tmp_path, "1.16.0")
    old_cwd = os.getcwd()
    os.chdir(tmp_path)
    try:
        project = Project(chdir=False)
        _write_project_pylock(tmp_path, project.pipfile.calculate_hash())
        original_pylock = (tmp_path / "pylock.toml").read_bytes()
        legacy_lock = tmp_path / "Pipfile.lock"
        if with_legacy_lock:
            meta = project.lockfile.meta()
            meta["hash"]["sha256"] = "stale"
            legacy_lock.write_text(
                json.dumps(
                    {
                        "_meta": meta,
                        "default": {"six": {"version": "==1.17.0"}},
                        "develop": {},
                    }
                ),
                encoding="utf-8",
            )
        original_legacy = legacy_lock.read_bytes() if with_legacy_lock else None

        handle_lockfile(project, RoutineContext.from_cli(deploy=True))

        assert (
            project.get_or_create_lockfile(["packages"])["default"]["six"]["version"]
            == "==1.16.0"
        )
        assert legacy_lock.exists() == with_legacy_lock
        if with_legacy_lock:
            assert legacy_lock.read_bytes() == original_legacy
        assert (tmp_path / "pylock.toml").read_bytes() == original_pylock
    finally:
        os.chdir(old_cwd)


def test_deploy_warns_and_preserves_hashless_pylock(tmp_path, capsys):
    """A pylock.toml without a recorded hash must not be silently rebuilt."""
    from pipenv.project import Project
    from pipenv.routines.context import RoutineContext
    from pipenv.routines.install import handle_lockfile

    _write_project_pipfile(tmp_path, "1.17.0")
    old_cwd = os.getcwd()
    os.chdir(tmp_path)
    try:
        project = Project(chdir=False)
        _write_project_pylock(tmp_path, None)
        original_pylock = (tmp_path / "pylock.toml").read_bytes()

        handle_lockfile(project, RoutineContext.from_cli(deploy=True))

        output = Text.from_ansi(capsys.readouterr().err).plain
        assert "pylock.toml has no recorded Pipfile hash" in " ".join(output.split())
        assert not (tmp_path / "Pipfile.lock").exists()
        assert (tmp_path / "pylock.toml").read_bytes() == original_pylock
    finally:
        os.chdir(old_cwd)


def test_non_deploy_drifted_pylock_relocks(tmp_path, monkeypatch):
    from pipenv.project import Project
    from pipenv.routines import install as install_routine
    from pipenv.routines.context import RoutineContext

    _write_project_pipfile(tmp_path, "1.16.0")
    old_cwd = os.getcwd()
    os.chdir(tmp_path)
    try:
        project = Project(chdir=False)
        _write_project_pylock(tmp_path, project.pipfile.calculate_hash())
        _write_project_pipfile(tmp_path, "1.17.0")

        calls = []
        monkeypatch.setattr(
            install_routine,
            "handle_outdated_lockfile",
            lambda *args, **kwargs: calls.append((args, kwargs)),
        )

        install_routine.handle_lockfile(project, RoutineContext.from_cli())

        assert len(calls) == 1
    finally:
        os.chdir(old_cwd)


@pytest.mark.parametrize(
    ("contents", "diagnostic"),
    [
        ("not = valid [ toml", "corrupt or unreadable"),
        ("tool = 'not a table'", "tool field must be a table"),
        ("[tool]\npipenv = 'not a table'", "tool.pipenv field must be a table"),
        ("[tool.pipenv]\npipfile_hash = 42", "pipfile_hash field must be a string"),
    ],
)
def test_deploy_aborts_on_corrupt_pylock(tmp_path, capsys, contents, diagnostic):
    """``--deploy`` aborts instead of installing from an unreadable pylock.toml."""
    from pipenv import exceptions
    from pipenv.project import Project
    from pipenv.routines.context import RoutineContext
    from pipenv.routines.install import handle_lockfile

    _write_project_pipfile(tmp_path, "1.16.0")
    old_cwd = os.getcwd()
    os.chdir(tmp_path)
    try:
        project = Project(chdir=False)
        (tmp_path / "pylock.toml").write_text(
            "lock-version = '1.0'\ncreated-by = 'test'\n" + contents, encoding="utf-8"
        )
        corrupt_bytes = (tmp_path / "pylock.toml").read_bytes()

        with pytest.raises(exceptions.DeployException):
            handle_lockfile(project, RoutineContext.from_cli(deploy=True))

        output = Text.from_ansi(capsys.readouterr().out).plain
        assert diagnostic in " ".join(output.split())
        assert not (tmp_path / "Pipfile.lock").exists()
        assert (tmp_path / "pylock.toml").read_bytes() == corrupt_bytes
    finally:
        os.chdir(old_cwd)


@pytest.mark.parametrize("metadata", ["", "[tool.pipenv]\npipfile_hash = 42"])
def test_non_deploy_unverifiable_pylock_relocks(tmp_path, monkeypatch, capsys, metadata):
    from pipenv.project import Project
    from pipenv.routines import install as install_routine
    from pipenv.routines.context import RoutineContext

    _write_project_pipfile(tmp_path, "1.17.0")
    old_cwd = os.getcwd()
    os.chdir(tmp_path)
    try:
        project = Project(chdir=False)
        (tmp_path / "pylock.toml").write_text(
            "lock-version = '1.0'\ncreated-by = 'test'\n" + metadata, encoding="utf-8"
        )

        calls = []
        outdated = []
        monkeypatch.setattr(
            install_routine,
            "do_lock",
            lambda *args, **kwargs: calls.append((args, kwargs)),
        )
        monkeypatch.setattr(
            install_routine,
            "handle_outdated_lockfile",
            lambda *args, **kwargs: outdated.append((args, kwargs)),
        )

        install_routine.handle_lockfile(project, RoutineContext.from_cli())

        assert len(calls) == 1
        assert not outdated
        output = Text.from_ansi(capsys.readouterr().err).plain
        assert "Re-locking because pylock.toml could not be verified." in " ".join(
            output.split()
        )
    finally:
        os.chdir(old_cwd)
