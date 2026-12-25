"""Tests for group-only (application) manifests and PEP 735 includes.

Application manifests are pyproject.toml files with [dependency-groups]
(and optionally [tool.*]) but no [project] table and no [build-system].
They must stay distribution-free: installing into them routes to the
default ``app`` group and never synthesizes a [project] table.
"""

import pytest

from pipenv.exceptions import PipenvUsageError
from pipenv.project import Project
from pipenv.utils import project_formats
from pipenv.utils.project_formats import read_manifest, write_manifest
from pipenv.vendor import tomlkit


def _doc(text):
    return tomlkit.parse(text)


APP_MANIFEST = """\
[dependency-groups]
dev = [
    "pytest>=8",
]

[tool.other]
flag = true # unrelated
"""


def test_application_manifest_routes_packages_to_app_group(tmp_path):
    doc = _doc(APP_MANIFEST)
    rendered = write_manifest(doc, {"packages": {"requests": ">=2"}}, tmp_path)
    assert "[project]" not in rendered
    assert "[build-system]" not in rendered
    parsed = tomlkit.parse(rendered)
    assert project_formats.APPLICATION_GROUP == "app"
    assert "app" in parsed["dependency-groups"]
    app_lines = [str(line) for line in parsed["dependency-groups"]["app"]]
    assert any("requests" in line for line in app_lines)
    # Dev group and tool table untouched.
    assert "pytest>=8" in rendered
    assert "flag = true # unrelated" in rendered


def test_application_manifest_appends_to_existing_app_group(tmp_path):
    source = """\
[dependency-groups]
# keep this comment
app = [
    "click>=8", # keep this too
]

[tool.other]
flag = true # unrelated
"""
    doc = _doc(source)
    data = {"packages": {"click": ">=8", "requests": ">=2"}}
    rendered = write_manifest(doc, data, tmp_path)
    parsed = tomlkit.parse(rendered)
    app_lines = [str(line) for line in parsed["dependency-groups"]["app"]]
    assert any("click" in line for line in app_lines)
    assert any("requests" in line for line in app_lines)
    # Pre-existing content is preserved byte-for-byte.
    assert "# keep this comment" in rendered
    assert "# keep this too" in rendered
    assert "flag = true # unrelated" in rendered
    assert "[project]" not in rendered


def test_package_manifest_keeps_project_dependencies(tmp_path):
    source = """\
[project]
name = "demo"
version = "0.1.0"
dependencies = [
    "requests>=2",
]
"""
    doc = _doc(source)
    # write_manifest data is the full desired dependency set.
    rendered = write_manifest(
        doc, {"packages": {"requests": ">=2", "six": "==1.17.0"}}, tmp_path
    )
    parsed = tomlkit.parse(rendered)
    deps = [str(line) for line in parsed["project"]["dependencies"]]
    assert any("six" in line for line in deps)
    assert any("requests" in line for line in deps)
    # No app group is created for a package manifest.
    assert not parsed.get("dependency-groups", {})


def test_fresh_empty_manifest_synthesizes_project(tmp_path):
    directory = tmp_path / "my-app"
    directory.mkdir()
    rendered = write_manifest(tomlkit.document(), {"packages": {"six": "*"}}, directory)
    parsed = tomlkit.parse(rendered)
    assert parsed["project"]["name"] == "my-app"
    assert parsed["project"]["version"] == "0.1.0"


def test_half_configured_manifest_refuses_with_remedies(tmp_path):
    source = """\
[build-system]
requires = ["setuptools>=68"]
build-backend = "setuptools.build_meta"
"""
    path = tmp_path / "pyproject.toml"
    path.write_text(source)
    doc = tomlkit.parse(source)
    with pytest.raises(PipenvUsageError) as excinfo:
        write_manifest(doc, {"packages": {"six": "*"}}, tmp_path)
    message = str(excinfo.value)
    assert "build-system" in message
    assert "project" in message
    assert "pipenv init --package" in message
    assert "dependency-group application" in message
    assert "remove the" in message
    # The document was not mutated and the file was not touched.
    assert "project" not in doc
    assert path.read_text() == source


def test_include_group_round_trips_byte_for_byte(tmp_path):
    source = (
        "[dependency-groups]\n"
        'lint = [{include-group = "test"}]\n'
        "dev = [\n"
        '    "pytest>=8",\n'
        "]\n"
    )
    doc = _doc(source)
    # Rewrite the file via an unrelated edit (dev group gains a requirement).
    data = {"dev-packages": {"pytest": ">=8", "tox": ">=4"}}
    rendered = write_manifest(doc, data, tmp_path)
    assert 'lint = [{include-group = "test"}]' in rendered
    # read_manifest does not raise and does not surface the include.
    parsed = read_manifest(tomlkit.parse(rendered))
    assert "tox" in parsed["dev-packages"]


def test_include_only_group_round_trips(tmp_path):
    source = '[dependency-groups]\nlint = [{include-group = "test"}]\n'
    doc = _doc(source)
    # No entries in data for the lint group: it must survive untouched.
    # (write_manifest may still append an empty [tool.pipenv] table.)
    rendered = write_manifest(doc, {}, tmp_path)
    assert 'lint = [{include-group = "test"}]' in rendered
    parsed = read_manifest(tomlkit.parse(rendered)).unwrap()
    assert parsed["lint"] == {}


def test_new_group_created_alongside_include_only_group(tmp_path):
    source = '[dependency-groups]\nlint = [{include-group = "test"}]\n'
    doc = _doc(source)
    rendered = write_manifest(doc, {"packages": {"requests": ">=2"}}, tmp_path)
    assert 'lint = [{include-group = "test"}]' in rendered
    assert "app" in tomlkit.parse(rendered)["dependency-groups"]


@pytest.mark.parametrize(
    "entry,match",
    [
        ('{include-group = ""}', "non-empty"),
        ("{include-group = 123}", "non-empty string"),
        ('{include-group = "test", extra = "x"}', "include-group"),
        ('{include-group = "-leading"}', "leading or trailing"),
        ('{include-group = "trailing-"}', "leading or trailing"),
    ],
)
def test_invalid_include_entries_raise(tmp_path, entry, match):
    source = f"[dependency-groups]\ntest = [{entry}]\n"
    with pytest.raises(PipenvUsageError, match=match):
        read_manifest(tomlkit.parse(source))


def test_invalid_include_rejected_on_write_path(tmp_path):
    source = '[dependency-groups]\nlint = [{include-group = ""}]\n'
    doc = _doc(source)
    with pytest.raises(PipenvUsageError, match="non-empty"):
        write_manifest(doc, {}, tmp_path)


def test_calculate_hash_handles_include_manifest(tmp_path, monkeypatch):
    source = (
        "[dependency-groups]\n"
        'lint = [{include-group = "test"}]\n'
        'test = ["pytest>=8"]\n'
    )
    (tmp_path / "pyproject.toml").write_text(source)
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("PIPENV_PIPFILE", raising=False)
    project = Project(chdir=False)
    digest = project.pipfile.calculate_hash()
    assert isinstance(digest, str)
    assert len(digest) == 64


def test_read_manifest_include_only_group_is_empty(tmp_path):
    doc = _doc('[dependency-groups]\ntest = [{include-group = "base"}]\n')
    data = read_manifest(doc).unwrap()
    assert data["test"] == {}


def test_app_round_trip_preserves_comments_and_default_additions(tmp_path):
    doc = _doc('[dependency-groups]\napp = [\n    "click", # keep me\n]\n')
    data = read_manifest(doc)
    data["packages"]["requests"] = ">=2"
    rendered = write_manifest(doc, data, tmp_path)
    assert '"click", # keep me' in rendered
    assert read_manifest(_doc(rendered))["app"] == {"click": "*", "requests": ">=2"}


def test_project_dependencies_cannot_include_groups():
    doc = _doc('[project]\ndependencies = [{include-group = "test"}]\n')
    with pytest.raises(PipenvUsageError, match="project.dependencies"):
        read_manifest(doc)
