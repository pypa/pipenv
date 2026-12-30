"""Tests for the packages of included dependency groups (PEP 735).

``Pipfile.parsed`` is the view to edit: a group has only its own packages.
``Pipfile.expanded`` is the view to lock and install: a group has the packages
of the groups it includes, too.
"""

from itertools import permutations
from unittest import mock

import pytest

from pipenv.exceptions import PipenvUsageError
from pipenv.project import Project
from pipenv.routines.context import RoutineContext
from pipenv.utils.project_formats import expand_includes
from pipenv.vendor import tomlkit

EXAMPLE = """\
[dependency-groups]
test = ["iniconfig"]
dev = [{include-group = "test"}, "six"]
docs = []
"""


def _expand(groups):
    return expand_includes(tomlkit.parse(f"[dependency-groups]\n{groups}\n")).unwrap()


@pytest.fixture
def make_project(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("PIPENV_PIPFILE", raising=False)

    def make(source=EXAMPLE):
        (tmp_path / "pyproject.toml").write_text(source, encoding="utf-8")
        return Project(chdir=False)

    return make


def test_group_has_the_packages_it_includes():
    data = _expand('test = ["iniconfig"]\ndev = [{include-group = "test"}, "six"]')
    assert data["test"] == {"iniconfig": "*"}
    assert data["dev-packages"] == {"six": "*", "iniconfig": "*"}


def test_nested_and_differently_spelled_includes():
    data = _expand(
        'Test_Tools = ["iniconfig"]\n'
        'docs = [{include-group = "test-tools"}]\n'
        'all = ["six", {include-group = "Docs"}]\n'
        'twice = [{include-group = "docs"}, {include-group = "TEST.TOOLS"}]'
    )
    assert data["Test_Tools"] == {"iniconfig": "*"}
    assert data["docs"] == {"iniconfig": "*"}
    assert data["all"] == {"six": "*", "iniconfig": "*"}
    assert data["twice"] == {"iniconfig": "*"}


@pytest.mark.parametrize(
    "direct,included,name,entry",
    [
        ("pytest>=8", "pytest<9", "pytest", "<9,>=8"),
        ("pytest", "pytest<9", "pytest", "<9"),
        ("pytest==8.4.1", "pytest>=8", "pytest", "==8.4.1,>=8"),
        ("PyTest>=8", "pytest", "PyTest", ">=8"),
        (
            "coverage[toml]",
            "coverage[extra]>=7",
            "coverage",
            {"version": ">=7", "extras": ["extra", "toml"]},
        ),
        # Needed wherever one of the groups needs it.
        (
            "six; python_version < '3.10'",
            "six; sys_platform == 'win32'",
            "six",
            {
                "version": "*",
                "markers": "python_version < '3.10' or sys_platform == 'win32'",
            },
        ),
        ("six", "six; sys_platform == 'win32'", "six", "*"),
        (
            "six @ https://example.com/six.whl",
            "six",
            "six",
            {"file": "https://example.com/six.whl"},
        ),
        # An extra or a URL that is wanted wherever the package is.
        (
            "coverage[toml]",
            "coverage[TOML]; sys_platform == 'win32'",
            "coverage",
            {"version": "*", "extras": ["toml"]},
        ),
        (
            "coverage[toml]; sys_platform=='win32'",
            "coverage[extra] ; sys_platform == 'win32'",
            "coverage",
            {
                "version": "*",
                "extras": ["extra", "toml"],
                "markers": "sys_platform == 'win32'",
            },
        ),
        (
            "coverage[toml]; sys_platform == 'win32'",
            "coverage[toml]; sys_platform == 'linux'",
            "coverage",
            {
                "version": "*",
                "extras": ["toml"],
                "markers": "sys_platform == 'win32' or sys_platform == 'linux'",
            },
        ),
        (
            "six @ https://example.com/six.whl",
            "six; sys_platform == 'win32'",
            "six",
            {"file": "https://example.com/six.whl"},
        ),
    ],
)
def test_requirements_of_a_package_are_combined(direct, included, name, entry):
    data = _expand(f'test = ["{included}"]\ndev = ["{direct}", {{include-group="test"}}]')
    assert data["dev-packages"] == {name: entry}


@pytest.mark.parametrize(
    "direct,included",
    [
        ("six>=2", "six<2"),
        ("six==1.16.0", "six==1.17.0"),
        ("six @ https://example.com/six.whl", "six>=1"),
        ("six @ https://example.com/a/six.whl", "six @ https://example.com/b/six.whl"),
    ],
)
def test_conflict_names_the_package_and_the_groups(direct, included):
    with pytest.raises(PipenvUsageError) as error:
        _expand(f'test = ["{included}"]\ndev = ["{direct}", {{include-group="test"}}]')
    message = str(error.value)
    assert "Cannot combine the requirements for six" in message
    assert f"{direct} (group dev)" in message
    assert f"{included} (group test)" in message
    assert "Pipenv locks one version of a package" in message


@pytest.mark.parametrize(
    "direct,included",
    [
        ("demo", 'demo[windows]; sys_platform == "win32"'),
        ('demo[windows]; sys_platform == "win32"', "demo"),
        ("demo[toml]", 'demo[windows]; sys_platform == "win32"'),
        ('demo[windows]; sys_platform == "win32"', 'demo; sys_platform == "linux"'),
        ('demo @ https://example.com/demo.whl ; sys_platform == "win32"', "demo"),
    ],
)
def test_extra_or_url_with_a_narrower_marker_than_the_package(direct, included):
    """The lock can't say that only some platforms need the extra or the URL."""
    with pytest.raises(PipenvUsageError) as error:
        _expand(f"test = ['{included}']\ndev = ['{direct}', {{include-group = 'test'}}]")
    message = str(error.value).replace("\\[", "[")  # escaped for Rich
    assert "Cannot combine the requirements for demo" in message
    assert f"{direct} (group dev)" in message
    assert f"{included} (group test)" in message
    assert "Pipenv locks one marker for a package" in message


def test_extra_that_another_group_wants_without_a_marker():
    # Which group comes first makes no difference.
    groups = {
        "a": "demo",
        "b": "demo[windows]; sys_platform == 'win32'",
        "c": "demo[windows]",
    }
    lists = "\n".join(f'{name} = ["{line}"]' for name, line in groups.items())
    for order in permutations(groups):
        includes = ", ".join(f'{{include-group = "{name}"}}' for name in order)
        data = _expand(f"{lists}\ndev = [{includes}]")
        assert data["dev-packages"] == {"demo": {"version": "*", "extras": ["windows"]}}


@pytest.mark.parametrize("indexed_group", ["test", "dev-packages"])
def test_index_with_a_narrower_marker_than_the_package(indexed_group):
    windows = "six; sys_platform == 'win32'"
    direct, included = ("six", windows) if indexed_group == "test" else (windows, "six")
    groups = (
        f'test = ["{included}"]\ndev = ["{direct}", {{include-group = "test"}}]\n'
        f'[tool.pipenv.overrides.{indexed_group}.six]\nindex = "private"\n'
    )
    with pytest.raises(PipenvUsageError, match="index.*narrower"):
        _expand(groups)


def test_index_with_the_same_marker_as_the_package():
    windows = "six; sys_platform == 'win32'"
    groups = (
        f'test = ["{windows}"]\ndev = ["{windows}", {{include-group = "test"}}]\n'
        '[tool.pipenv.overrides.test.six]\nindex = "private"\n'
    )
    entry = _expand(groups)["dev-packages"]["six"]
    assert entry["index"] == "private"
    assert entry["markers"] == "sys_platform == 'win32'"


def test_index_of_an_included_package():
    groups = (
        'test = ["six"]\ndev = ["six", {include-group = "test"}]\n'
        '[tool.pipenv.overrides.test.six]\nindex = "private"\n'
    )
    data = _expand(groups)
    assert data["dev-packages"] == {"six": {"version": "*", "index": "private"}}

    groups += '[tool.pipenv.overrides.dev-packages.six]\nindex = "other"\n'
    with pytest.raises(PipenvUsageError, match="six, index='private' .group test."):
        _expand(groups)


@pytest.mark.parametrize(
    "groups,message",
    [
        ('dev = [{include-group = "nope"}]', "'dev'.*'nope' not found"),
        (
            'a = [{include-group = "b"}]\nb = [{include-group = "a"}]',
            "Cannot resolve dependency group 'a': Cyclic",
        ),
    ],
)
def test_unknown_group_and_cycle(groups, message):
    with pytest.raises(PipenvUsageError, match=message):
        _expand(groups)


def test_edits_do_not_see_included_packages(make_project):
    project = make_project()
    assert project.pipfile.get_section("dev-packages") == {"six": "*", "iniconfig": "*"}
    assert project.pipfile.parsed["dev-packages"] == {"six": "*"}

    project.pipfile.add_entry("attrs", "attrs", ">=25", category="dev-packages")
    text = project.pipfile.read()
    assert 'dev = [{include-group = "test"}, "six", "attrs>=25"]' in text
    assert project.pipfile.get_section("dev-packages") == {
        "six": "*",
        "attrs": ">=25",
        "iniconfig": "*",
    }


@pytest.mark.parametrize(
    "dev",
    [
        '["six"]',
        '[{include-group = "docs"}, "six"]',
        '[{include-group = "test"}, {include-group = "docs"}, "six"]',
        '["iniconfig", "six"]',
    ],
)
def test_changing_an_include_changes_the_hash(make_project, dev):
    before = make_project().pipfile.calculate_hash()
    changed = EXAMPLE.replace('[{include-group = "test"}, "six"]', dev)
    assert changed != EXAMPLE
    assert make_project(changed).pipfile.calculate_hash() != before
    assert make_project().pipfile.calculate_hash() == before


def test_order_of_includes_does_not_change_the_hash(make_project):
    includes = ['{include-group = "test"}', '{include-group = "docs"}']
    hashes = set()
    for order in (includes, includes[::-1]):
        source = EXAMPLE.replace(includes[0], ", ".join(order))
        hashes.add(make_project(source).pipfile.calculate_hash())
    assert len(hashes) == 1


def test_lock_resolves_included_packages(make_project, monkeypatch):
    from pipenv.routines.lock import do_lock

    resolve = mock.Mock(return_value=None)
    monkeypatch.setattr("pipenv.utils.resolver.venv_resolve_deps", resolve)
    monkeypatch.setattr(
        "pipenv.routines.install.install_build_system_packages", mock.Mock()
    )
    do_lock(make_project(), RoutineContext.from_cli())
    resolved = {
        call.kwargs["pipfile_category"]: sorted(call.args[0])
        for call in resolve.call_args_list
    }
    assert resolved["dev-packages"] == ["iniconfig", "six"]
    assert resolved["test"] == ["iniconfig"]


def test_upgrade_finds_included_packages_that_are_not_locked(make_project):
    from pipenv.routines.update import get_modified_pipfile_entries

    modified = get_modified_pipfile_entries(make_project(), ["dev-packages"])
    assert modified == {"develop": {"six": "*", "iniconfig": "*"}}
