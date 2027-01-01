"""Tests for pipenv.utils.manifest_edits (T10).

Routing matrix for library vs application manifests, add/remove/upgrade of
requirements, PEP 735 include handling and preview mode.
"""

import pytest

from pipenv.utils.manifest_edits import (
    EditError,
    EditRefusedError,
    EditTarget,
    add_requirement,
    remove_requirement,
    upgrade_requirement,
)
from pipenv.utils.project_formats import read_manifest
from pipenv.vendor import tomlkit

LIB = """\
[project]
name = "demo"
version = "0.1.0"
dependencies = [
    "click>=8",
    "requests>=2",
]
"""

LIB_NO_DEPS = """\
[project]
name = "demo"
version = "0.1.0"
"""

LIB_NO_GROUPS = LIB

APP = """\
[dependency-groups]
app = [
    "click>=8",
]
"""

APP_NO_APP_GROUP = """\
[dependency-groups]
dev = [
    "pytest>=8",
]
"""

HALF_CONFIGURED = """\
[build-system]
requires = ["setuptools>=68"]
build-backend = "setuptools.build_meta"
"""

DYNAMIC = """\
[project]
name = "demo"
version = "0.1.0"
dynamic = ["dependencies"]
"""

INCLUDE_BEFORE = """\
[dependency-groups]
base = [
    "pytest>=8",
]
test = [
    {include-group = "base"}, # keep this include
    "click>=8",
]
"""

INCLUDE_BOTH = """\
[dependency-groups]
base = [
    "pytest>=7",
]
test = [
    {include-group = "base"},
    "pytest>=8",
]
"""

INCLUDE_TWO_OWNERS = """\
[dependency-groups]
a = [
    "pytest>=7",
]
b = [
    "pytest>=7",
]
test = [
    {include-group = "a"},
    {include-group = "b"},
    "click>=8",
]
"""

INCLUDE_UNKNOWN = """\
[dependency-groups]
test = [
    {include-group = "nope"},
    "click>=8",
]
"""

INCLUDE_CYCLE = """\
[dependency-groups]
a = [
    {include-group = "b"},
]
b = [
    {include-group = "a"},
    "pytest>=8",
]
"""

MARKER_REQ = """\
[project]
name = "demo"
version = "0.1.0"
dependencies = [
    "pytest>=8; python_version < '3.12'",
]
"""


def _write(tmp_path, text):
    path = tmp_path / "pyproject.toml"
    path.write_text(text)
    return path


def _project():
    return EditTarget("project", None)


def _group(name):
    return EditTarget("group", name)


def _optional(name):
    return EditTarget("optional", name)


# --- routing: library manifests -------------------------------------------


def test_lib_default_adds_to_project_dependencies(tmp_path):
    path = _write(tmp_path, LIB)
    result = add_requirement(path, "httpx>=0.27", _project())
    assert result.changed
    assert result.action == "added"
    text = path.read_text()
    assert '"httpx>=0.27"' in text
    assert '"requests>=2"' in text


def test_lib_default_creates_dependencies_table(tmp_path):
    path = _write(tmp_path, LIB_NO_DEPS)
    result = add_requirement(path, "httpx>=0.27", _project())
    assert result.changed
    text = path.read_text()
    assert "dependencies = [" in text
    assert "httpx>=0.27" in text


def test_lib_group_creates_group(tmp_path):
    path = _write(tmp_path, LIB_NO_GROUPS)
    assert "[dependency-groups]" not in path.read_text()
    result = add_requirement(path, "pytest>=8", _group("test"))
    assert result.changed
    assert result.action == "added"
    text = path.read_text()
    assert "[dependency-groups]" in text
    assert "test = [" in text
    assert "pytest>=8" in text


def test_lib_group_appends_to_existing_group(tmp_path):
    path = _write(tmp_path, INCLUDE_BEFORE)
    result = add_requirement(path, "httpx>=0.27", _group("test"))
    assert result.changed
    assert "httpx>=0.27" in path.read_text()


def test_lib_optional_creates_optional_dependencies(tmp_path):
    path = _write(tmp_path, LIB)
    result = add_requirement(path, "psycopg[binary]>=3", _optional("postgres"))
    assert result.changed
    text = path.read_text()
    assert "[project.optional-dependencies]" in text
    assert "postgres = [" in text
    assert "psycopg[binary]>=3" in text


def test_same_requirement_add_is_noop(tmp_path):
    path = _write(tmp_path, LIB)
    before = path.read_bytes()
    result = add_requirement(path, "requests>=2", _project())
    assert not result.changed
    assert result.action == "unchanged"
    assert path.read_bytes() == before


def test_same_name_different_specifier_replaces_in_place(tmp_path):
    path = _write(tmp_path, LIB)
    result = add_requirement(path, "requests>=2.31", _project())
    assert result.changed
    data = path.read_text()
    entries = [
        line.strip().strip(",").strip('"')
        for line in data.splitlines()
        if line.strip().startswith('"')
    ]
    assert entries == ["click>=8", "requests>=2.31"]
    # position of the replaced entry is preserved (index 1)
    assert data.index("click>=8") < data.index("requests>=2.31")


def test_remove_removes_only_matching_entry(tmp_path):
    path = _write(tmp_path, LIB)
    result = remove_requirement(path, "click", _project())
    assert result.changed
    assert result.action == "removed"
    text = path.read_text()
    assert "click" not in text
    assert "requests>=2" in text


# --- routing: application manifests ----------------------------------------


def test_app_add_goes_to_app_group(tmp_path):
    path = _write(tmp_path, APP)
    result = add_requirement(path, "httpx>=0.27", _group("app"))
    assert result.changed
    text = path.read_text()
    assert "httpx>=0.27" in text
    assert "[project]" not in text


def test_app_optional_refused(tmp_path):
    path = _write(tmp_path, APP)
    before = path.read_bytes()
    with pytest.raises(EditRefusedError) as excinfo:
        add_requirement(path, "httpx>=0.27", _optional("extra"))
    assert "extras" in str(excinfo.value)
    assert path.read_bytes() == before


def test_app_missing_app_group_created(tmp_path):
    path = _write(tmp_path, APP_NO_APP_GROUP)
    result = add_requirement(path, "httpx>=0.27", _group("app"))
    assert result.changed
    text = path.read_text()
    assert "app = [" in text
    assert "httpx>=0.27" in text
    assert "dev = [" in text


# --- refusals ---------------------------------------------------------------


def test_half_configured_refused_for_all_operations(tmp_path):
    path = _write(tmp_path, HALF_CONFIGURED)
    before = path.read_bytes()
    for op in (
        lambda: add_requirement(path, "requests>=2", _project()),
        lambda: remove_requirement(path, "requests", _project()),
        lambda: upgrade_requirement(path, "requests", "requests>=3", _project()),
    ):
        with pytest.raises(EditRefusedError) as excinfo:
            op()
        message = str(excinfo.value)
        assert "pipenv init --package" in message
        assert "remove the [build-system] table" in message
    assert path.read_bytes() == before


def test_dynamic_dependencies_refused(tmp_path):
    path = _write(tmp_path, DYNAMIC)
    before = path.read_bytes()
    with pytest.raises(EditRefusedError) as excinfo:
        add_requirement(path, "requests>=2", _project())
    assert "dynamic" in str(excinfo.value)
    with pytest.raises(EditRefusedError):
        remove_requirement(path, "requests", _project())
    with pytest.raises(EditRefusedError):
        upgrade_requirement(path, "requests", "requests>=3", _project())
    assert path.read_bytes() == before


def test_app_manifest_project_target_refused(tmp_path):
    path = _write(tmp_path, APP)
    with pytest.raises(EditError):
        add_requirement(path, "httpx>=0.27", _project())


# --- include handling --------------------------------------------------------


def test_include_line_byte_identical_after_add(tmp_path):
    path = _write(tmp_path, INCLUDE_BEFORE)
    result = add_requirement(path, "httpx>=0.27", _group("test"))
    assert result.changed
    text = path.read_text()
    assert '{include-group = "base"}, # keep this include' in text
    assert "httpx>=0.27" in text


def test_remove_include_only_refused_and_names_owner(tmp_path):
    path = _write(tmp_path, INCLUDE_BEFORE)
    before = path.read_bytes()
    with pytest.raises(EditRefusedError) as excinfo:
        remove_requirement(path, "pytest", _group("test"))
    assert "base" in str(excinfo.value)
    assert path.read_bytes() == before


def test_remove_direct_and_include_keeps_include(tmp_path):
    path = _write(tmp_path, INCLUDE_BOTH)
    result = remove_requirement(path, "pytest", _group("test"))
    assert result.changed
    assert result.action == "removed"
    text = path.read_text()
    assert '{include-group = "base"}' in text
    assert "pytest>=8" not in text
    assert "pytest>=7" in text  # provided by base, untouched
    assert "base" in result.message  # include-provided copies reported


def test_remove_reports_multiple_owners(tmp_path):
    path = _write(tmp_path, INCLUDE_TWO_OWNERS)
    with pytest.raises(EditRefusedError) as excinfo:
        remove_requirement(path, "pytest", _group("test"))
    message = str(excinfo.value)
    assert "a" in message
    assert "b" in message
    assert path.read_text() == INCLUDE_TWO_OWNERS


def test_unknown_included_group_refused(tmp_path):
    path = _write(tmp_path, INCLUDE_UNKNOWN)
    before = path.read_bytes()
    with pytest.raises(EditRefusedError):
        remove_requirement(path, "click", _group("test"))
    assert path.read_bytes() == before


def test_include_cycle_refused_not_traceback(tmp_path):
    path = _write(tmp_path, INCLUDE_CYCLE)
    before = path.read_bytes()
    with pytest.raises(EditRefusedError):
        remove_requirement(path, "pytest", _group("a"))
    assert path.read_bytes() == before


def test_add_alongside_include_is_allowed(tmp_path):
    path = _write(tmp_path, INCLUDE_BEFORE)
    result = add_requirement(path, "pytest>=8", _group("test"))
    assert result.changed
    text = path.read_text()
    assert '"pytest>=8",' in text
    assert '{include-group = "base"}' in text


def test_upgrade_via_include_only_refused(tmp_path):
    path = _write(tmp_path, INCLUDE_BEFORE)
    before = path.read_bytes()
    with pytest.raises(EditRefusedError) as excinfo:
        upgrade_requirement(path, "pytest", "pytest>=9", _group("test"))
    assert "base" in str(excinfo.value)
    assert path.read_bytes() == before


# --- targeting / edge cases -------------------------------------------------


def test_add_to_missing_group_creates_it(tmp_path):
    path = _write(tmp_path, LIB_NO_GROUPS)
    result = add_requirement(path, "pytest>=8", _group("newgroup"))
    assert result.changed
    assert "newgroup = [" in path.read_text()


def test_remove_from_missing_group_is_noop(tmp_path):
    path = _write(tmp_path, LIB_NO_GROUPS)
    before = path.read_bytes()
    result = remove_requirement(path, "pytest", _group("newgroup"))
    assert not result.changed
    assert result.action == "unchanged"
    assert "newgroup" in result.message
    assert path.read_bytes() == before


def test_remove_absent_name_is_noop(tmp_path):
    path = _write(tmp_path, LIB)
    before = path.read_bytes()
    result = remove_requirement(path, "httpx", _project())
    assert not result.changed
    assert result.action == "unchanged"
    assert path.read_bytes() == before


def test_invalid_requirement_string_rejected(tmp_path):
    path = _write(tmp_path, LIB)
    with pytest.raises(EditError):
        add_requirement(path, "??? !!!", _project())


def test_reserved_group_name_rejected(tmp_path):
    path = _write(tmp_path, LIB)
    with pytest.raises(EditError):
        add_requirement(path, "pytest>=8", _group("packages"))


def test_preview_returns_diff_and_writes_nothing(tmp_path):
    path = _write(tmp_path, LIB)
    before = path.read_bytes()
    result = add_requirement(path, "httpx>=0.27", _project(), preview=True)
    assert result.changed
    assert result.action == "added"
    assert "+" in result.diff
    assert "httpx>=0.27" in result.diff
    assert path.read_bytes() == before


def test_preview_remove_returns_diff_and_writes_nothing(tmp_path):
    path = _write(tmp_path, LIB)
    before = path.read_bytes()
    result = remove_requirement(path, "requests", _project(), preview=True)
    assert result.changed
    assert "requests>=2" in result.diff
    assert path.read_bytes() == before


# --- upgrade and markers ------------------------------------------------------


def test_upgrade_preserves_marker_byte_identical(tmp_path):
    path = _write(tmp_path, MARKER_REQ)
    result = upgrade_requirement(path, "pytest", "pytest>=9", _project())
    assert result.changed
    text = path.read_text()
    assert "pytest>=9; python_version < '3.12'" in text
    assert "pytest>=8" not in text


def test_upgrade_marker_dropped_when_explicitly_changed(tmp_path):
    path = _write(tmp_path, MARKER_REQ)
    result = upgrade_requirement(
        path, "pytest", "pytest>=9; python_version >= '3.12'", _project()
    )
    assert result.changed
    text = path.read_text()
    assert "python_version >= '3.12'" in text
    assert "python_version < '3.12'" not in text


def test_upgrade_none_requirement_keeps_entry(tmp_path):
    path = _write(tmp_path, LIB)
    before = path.read_bytes()
    result = upgrade_requirement(path, "requests", None, _project())
    assert not result.changed
    assert result.action == "unchanged"
    assert path.read_bytes() == before


def test_upgrade_absent_name_adds(tmp_path):
    path = _write(tmp_path, LIB)
    result = upgrade_requirement(path, "httpx", "httpx>=0.27", _project())
    assert result.changed
    assert result.action == "added"
    assert "httpx>=0.27" in path.read_text()


def test_upgrade_replaces_specifier_in_place(tmp_path):
    path = _write(tmp_path, LIB)
    result = upgrade_requirement(path, "requests", "requests>=2.31", _project())
    assert result.changed
    assert result.action == "upgraded"
    text = path.read_text()
    assert "requests>=2.31" in text
    assert text.index("click>=8") < text.index("requests>=2.31")


def test_group_entries_are_requirement_strings(tmp_path):
    path = _write(tmp_path, INCLUDE_BEFORE)
    add_requirement(path, "httpx>=0.27", _group("test"))
    from pipenv.vendor import tomlkit

    doc = tomlkit.parse(path.read_text())
    entries = doc["dependency-groups"]["test"]
    strings = [e for e in entries if isinstance(e, str)]
    tables = [e for e in entries if isinstance(e, dict)]
    assert any("httpx>=0.27" == s for s in strings)
    assert tables and tables[0]["include-group"] == "base"
    # every requirement string parses
    from pipenv.patched.pip._vendor.packaging.requirements import Requirement

    for s in strings:
        Requirement(s)


# --- direct URLs and markers --------------------------------------------------
# PEP 508: a URL runs up to the next whitespace, so the ";" that starts a marker
# must be preceded by whitespace and a ";" inside the URL belongs to the URL.


def _dependencies(path):
    return list(tomlkit.parse(path.read_text())["project"]["dependencies"])


def test_same_url_requirement_with_marker_add_is_noop(tmp_path):
    requirement = "pytest @ https://example.com/pytest.zip ; python_version < '3.12'"
    path = _write(
        tmp_path, MARKER_REQ.replace("pytest>=8; python_version < '3.12'", requirement)
    )
    before = path.read_bytes()
    assert _dependencies(path) == [requirement]
    result = add_requirement(path, requirement, _project())
    assert not result.changed
    assert result.action == "unchanged"
    assert path.read_bytes() == before


def test_add_url_with_marker_replaces_in_place(tmp_path):
    path = _write(tmp_path, LIB)
    requirement = "requests @ https://example.com/requests.zip ; python_version < '3.12'"
    result = add_requirement(path, requirement, _project())
    assert result.changed
    assert _dependencies(path) == ["click>=8", requirement]


def test_add_url_carries_over_marker(tmp_path):
    path = _write(tmp_path, MARKER_REQ)
    result = add_requirement(path, "pytest @ https://example.com/pytest.zip", _project())
    assert result.changed
    assert _dependencies(path) == [
        "pytest @ https://example.com/pytest.zip ; python_version < '3.12'"
    ]


def test_upgrade_url_carries_over_marker(tmp_path):
    path = _write(tmp_path, MARKER_REQ)
    result = upgrade_requirement(
        path, "pytest", "pytest @ https://example.com/pytest.zip", _project()
    )
    assert result.changed
    assert _dependencies(path) == [
        "pytest @ https://example.com/pytest.zip ; python_version < '3.12'"
    ]


@pytest.mark.parametrize("marker", ["", " ; python_version < '3.12'"])
def test_semicolon_inside_url_is_not_a_marker(tmp_path, marker):
    path = _write(tmp_path, LIB)
    requirement = f"requests @ https://example.com/repo;v=1/requests.zip{marker}"
    result = add_requirement(path, requirement, _project())
    assert result.changed
    assert _dependencies(path) == ["click>=8", requirement]


@pytest.mark.parametrize("old", ["requests", "requests @ https://example.com/old.zip"])
def test_add_changed_url_replaces_in_place(tmp_path, old):
    path = _write(tmp_path, LIB.replace("requests>=2", old))
    requirement = "requests @ https://example.com/new.zip"
    result = add_requirement(path, requirement, _project())
    assert result.changed
    assert _dependencies(path) == ["click>=8", requirement]


@pytest.mark.parametrize("old", ["requests", "requests @ https://example.com/old.zip"])
def test_upgrade_changed_url_replaces_in_place(tmp_path, old):
    path = _write(tmp_path, LIB.replace("requests>=2", old))
    requirement = "requests @ https://example.com/new.zip"
    result = upgrade_requirement(path, "requests", requirement, _project())
    assert result.changed
    assert _dependencies(path) == ["click>=8", requirement]


def test_add_bare_name_replaces_url(tmp_path):
    path = _write(
        tmp_path, LIB.replace("requests>=2", "requests @ https://example.com/old.zip")
    )
    result = add_requirement(path, "requests", _project())
    assert result.changed
    assert _dependencies(path) == ["click>=8", "requests"]


@pytest.mark.parametrize("edit", ["add", "upgrade"])
@pytest.mark.parametrize(
    ("target", "category"),
    [
        (EditTarget("project"), "packages"),
        (EditTarget("group", "Dev"), "dev-packages"),
        (EditTarget("group", "docs"), "docs"),
    ],
)
@pytest.mark.parametrize(
    "tail",
    [
        "",
        "\n[tool.ruff]\nline-length = 90\n",
        '\n[tool.pipenv.overrides.packages.click]\nindex = "other"\n',
    ],
)
def test_index_is_recorded(tmp_path, edit, target, category, tail):
    path = tmp_path / "pyproject.toml"
    path.write_text(LIB + tail)

    def apply():
        if edit == "add":
            return add_requirement(path, "My.Lib>=1", target, index="private")
        return upgrade_requirement(path, "my-lib", "My.Lib>=1", target, index="private")

    assert apply().changed
    text = path.read_text()
    assert tail in text
    overrides = tomlkit.parse(text)["tool"]["pipenv"]["overrides"]
    assert overrides[category]["My.Lib"] == {"index": "private"}
    section = read_manifest(tomlkit.parse(text))[category]
    assert section["My.Lib"] == {"version": ">=1", "index": "private"}
    # The same command again changes nothing.
    assert not apply().changed


@pytest.mark.parametrize(
    "edit",
    [
        lambda path, target: add_requirement(path, "click>=8", target, index="private"),
        lambda path, target: upgrade_requirement(
            path, "click", None, target, index="private"
        ),
    ],
)
def test_index_of_an_existing_requirement(tmp_path, edit):
    path = tmp_path / "pyproject.toml"
    path.write_text(
        LIB + "\n[tool.pipenv.overrides.packages]\nclick = {editable = true}\n"
    )
    assert edit(path, EditTarget("project")).changed
    doc = tomlkit.parse(path.read_text())
    assert doc["project"]["dependencies"] == ["click>=8", "requests>=2"]
    entry = doc["tool"]["pipenv"]["overrides"]["packages"]["click"]
    assert entry == {"editable": True, "index": "private"}


@pytest.mark.parametrize(
    "edit",
    [
        add_requirement,
        lambda path, line, **kwargs: upgrade_requirement(path, "click", line, **kwargs),
    ],
)
@pytest.mark.parametrize("line", ["click", "click>=9", "Click>=9"])
def test_default_index_replaces_a_recorded_one(tmp_path, edit, line):
    path = tmp_path / "pyproject.toml"
    path.write_text(LIB)
    target = EditTarget("project")
    edit(path, line, target=target, index="pypi", default_index="pypi")
    assert "overrides" not in path.read_text()

    edit(path, line, target=target, index="private", default_index="pypi")
    assert edit(path, line, target=target, index="pypi", default_index="pypi").changed
    (entry,) = tomlkit.parse(path.read_text())["tool"]["pipenv"]["overrides"][
        "packages"
    ].values()
    assert entry == {"index": "pypi"}


@pytest.mark.parametrize(
    "tail",
    [
        "[tool.pipenv]\noverrides = {packages = {click = {editable = true}}}\n",
        "[tool]\npipenv = {allow_prereleases = true}\n",
    ],
)
def test_index_in_an_inline_table(tmp_path, tail):
    path = tmp_path / "pyproject.toml"
    path.write_text(f"{LIB}\n{tail}")
    add_requirement(path, "six", EditTarget("group", "docs"), index="private")
    section = read_manifest(tomlkit.parse(path.read_text()))["docs"]
    assert section["six"] == {"version": "*", "index": "private"}


def test_index_of_an_optional_dependency_is_refused(tmp_path):
    path = tmp_path / "pyproject.toml"
    path.write_text(LIB)
    with pytest.raises(EditRefusedError, match="optional dependencies"):
        add_requirement(path, "six", EditTarget("optional", "web"), index="private")
    assert path.read_text() == LIB


def test_no_index_for_a_direct_url(tmp_path):
    path = tmp_path / "pyproject.toml"
    path.write_text(LIB)
    url = "six @ https://example.org/six-1.0.tar.gz"
    add_requirement(path, url, EditTarget("project"), index="private")
    assert "overrides" not in path.read_text()


@pytest.mark.parametrize(
    "edit",
    [
        lambda path, target: add_requirement(path, "Click>=9", target),
        lambda path, target: upgrade_requirement(path, "click", "Click>=9", target),
    ],
)
@pytest.mark.parametrize(
    "overrides",
    [
        '[tool.pipenv.overrides.packages]\nclick = {index = "private"}\n',
        '[tool.pipenv.overrides.packages.click]\nindex = "private"\n',
        '[tool.pipenv.overrides]\npackages.click.index = "private"\n',
        # An override for the new spelling stays, the old one would be invalid.
        """[tool.pipenv.overrides.packages]
click = {index = "old"}
Click = {index = "private"}
""",
    ],
)
def test_override_follows_a_new_spelling(tmp_path, edit, overrides):
    path = tmp_path / "pyproject.toml"
    path.write_text(f"{LIB}\n{overrides}")
    assert edit(path, EditTarget("project")).changed
    packages = read_manifest(tomlkit.parse(path.read_text()))["packages"]
    assert packages["Click"] == {"version": ">=9", "index": "private"}
    assert "click" not in packages
