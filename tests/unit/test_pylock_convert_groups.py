"""Converting a pylock.toml back to Pipfile.lock keeps dev groups and the Python requirement."""

import json

import pytest

from pipenv.patched.pip._vendor.packaging.markers import Marker
from pipenv.utils.pylock import PylockFile


def _convert(tmp_path, content, environment=None):
    path = tmp_path / "pylock.toml"
    path.write_text(content)
    return PylockFile.from_path(path).convert_to_pipenv_lockfile(environment)


PYLOCK = """
lock-version = '1.0'
requires-python = '{requires}'
created-by = 'pipenv'
dependency-groups = ['lint']
default-groups = ['default']

[[packages]]
name = 'requests'
version = '2.28.1'

[[packages]]
name = 'ruff'
version = '0.5.0'
marker = "'lint' in dependency_groups"
"""


def test_packages_of_a_custom_group_keep_their_category(tmp_path):
    lockfile = _convert(tmp_path, PYLOCK.format(requires=">=3.12"))

    assert "requests" in lockfile["default"]
    assert "ruff" in lockfile["lint"]
    assert "ruff" not in lockfile["develop"]
    assert "ruff" not in lockfile["default"]


@pytest.mark.parametrize(
    "requires, expected",
    [
        (">=3.12", {"python_version": "3.12"}),
        (">=3.9", {"python_version": "3.9"}),
        ("==3.12.1", {"python_full_version": "3.12.1"}),
    ],
)
def test_requires_python_becomes_pipfile_lock_requires(tmp_path, requires, expected):
    lockfile = _convert(tmp_path, PYLOCK.format(requires=requires))

    assert lockfile["_meta"]["requires"] == expected


def test_complex_requires_python_is_kept_as_is(tmp_path):
    lockfile = _convert(tmp_path, PYLOCK.format(requires=">=3.9,<3.13"))

    assert lockfile["_meta"]["requires"] == {"python_version": ">=3.9,<3.13"}


@pytest.mark.parametrize("requires", [">=3.9,<3.13", "==3.12.*", "~=3.11.0"])
def test_requires_python_specifier_survives_round_trip(tmp_path, requires):
    content = (
        f"lock-version = '1.0'\ncreated-by = 'test'\nrequires-python = '{requires}'\n"
    )
    lockfile = _convert(tmp_path, content)
    path = tmp_path / "Pipfile.lock"
    path.write_text(json.dumps(lockfile), encoding="utf-8")

    assert PylockFile.from_lockfile(path).requires_python == requires


SHARED_PYLOCK = """
lock-version = '1.0'
requires-python = '>=3.9'
created-by = 'pipenv'
dependency-groups = ['lint']
default-groups = ['default']

[[packages]]
name = 'tomli'
version = '2.0.1'
marker = "(python_version < '3.11') or ('lint' in dependency_groups)"
"""


def test_shared_package_with_a_narrower_default_marker_stays_in_default(tmp_path):
    lockfile = _convert(tmp_path, SHARED_PYLOCK, {"python_version": "3.10"})

    # It installs without the lint group on 3.10, so production needs it
    assert "tomli" in lockfile["default"]
    assert "tomli" in lockfile["lint"]


def test_shared_package_only_the_lint_group_installs_keeps_its_default_marker(tmp_path):
    lockfile = _convert(tmp_path, SHARED_PYLOCK, {"python_version": "3.12"})

    assert not Marker(lockfile["default"]["tomli"]["markers"]).evaluate(
        {"python_version": "3.12"}
    )
    assert "tomli" in lockfile["lint"]
    assert "markers" not in lockfile["lint"]["tomli"]


def test_package_excluded_by_the_environment_keeps_its_group_section(tmp_path):
    content = SHARED_PYLOCK.replace(
        "(python_version < '3.11') or ('lint' in dependency_groups)",
        "python_version < '3.8'",
    )
    lockfile = _convert(tmp_path, content, {"python_version": "3.12"})

    assert "tomli" in lockfile["default"]
    assert "tomli" not in lockfile["develop"]


EXTRAS_PYLOCK = """
lock-version = '1.0'
requires-python = '>=3.9'
created-by = 'pipenv'
extras = ['cli']
dependency-groups = ['lint']
default-groups = ['default']

[[packages]]
name = 'requests'
version = '2.32.3'

[[packages]]
name = 'iniconfig'
version = '2.0.0'
marker = "'cli' in extras"

[[packages]]
name = 'tomli'
version = '2.0.1'
marker = "(python_version < '3.11') or ('cli' in extras)"

[[packages]]
name = 'ruff'
version = '0.5.0'
marker = "('lint' in dependency_groups) and ('cli' in extras)"
"""


def test_unrequested_extra_is_excluded_from_default_selection(tmp_path):
    path = tmp_path / "pylock.toml"
    path.write_text(EXTRAS_PYLOCK, encoding="utf-8")
    pylock = PylockFile.from_path(path)

    default_only = pylock.convert_to_pipenv_lockfile(categories=["default"])
    assert "requests" in default_only["default"]
    assert "iniconfig" not in default_only["default"]
    assert not Marker(default_only["default"]["tomli"]["markers"]).evaluate(
        {"python_version": "3.12"}
    )

    whole_lock = pylock.convert_to_pipenv_lockfile()
    assert "requests" in whole_lock["default"]
    assert "iniconfig" not in whole_lock["default"]

    lint_only = pylock.convert_to_pipenv_lockfile(categories=["lint"])
    assert "ruff" not in lint_only["lint"]
