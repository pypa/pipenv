"""Unit tests for pipenv.utils.versions (PEP 440 helpers)."""

import pytest

from pipenv.utils.versions import (
    NoProjectError,
    VersionBumpError,
    VersionError,
    bump,
    detect_dynamic,
    has_dynamic_dependencies,
    normalize_version,
    parse_version,
    read_project_version,
)


class TestParseVersion:
    @pytest.mark.parametrize(
        "version",
        [
            "1.2",
            "1.2.3",
            "1.2.3.4",
            "1.2.3rc1",
            "1.2.3.post1",
            "1.2.3.dev4",
            "1!2.3.0",
            "1.2.3+local",
            "2.0.0RC1",
        ],
    )
    def test_parse_accepts(self, version):
        parsed = parse_version(version)
        assert parsed is not None

    def test_parse_rejects_garbage(self):
        with pytest.raises(VersionError):
            parse_version("not a version!!")

    def test_parse_rejects_empty(self):
        with pytest.raises(VersionError):
            parse_version("")

    def test_normalize_version(self):
        assert normalize_version("2.0.0RC1") == "2.0.0rc1"
        assert normalize_version("1.0RC1") == "1.0rc1"

    def test_normalize_version_rejects_garbage(self):
        with pytest.raises(VersionError):
            normalize_version("nonsense!!")


class TestBump:
    def test_patch(self):
        assert bump("1.2.3", "patch") == "1.2.4"

    def test_minor(self):
        assert bump("1.2.3", "minor") == "1.3.0"

    def test_major(self):
        assert bump("1.2.3", "major") == "2.0.0"

    @pytest.mark.parametrize(
        "version",
        [
            "1.2",
            "1.2.3.4",
            "1.2.3rc1",
            "1.2.3.post1",
            "1.2.3.dev4",
            "1!2.3.0",
            "1.2.3+local",
        ],
    )
    def test_bump_refused(self, version):
        for kind in ("patch", "minor", "major"):
            with pytest.raises(VersionBumpError):
                bump(version, kind)

    def test_bump_refused_message_mentions_explicit(self):
        with pytest.raises(VersionBumpError) as excinfo:
            bump("1.2.3rc1", "patch")
        assert "explicit" in str(excinfo.value).lower()

    def test_bump_unknown_kind(self):
        with pytest.raises(ValueError):
            bump("1.2.3", "huge")


def _doc(project=None, tool=None):
    doc = {}
    if project is not None:
        doc["project"] = project
    if tool is not None:
        doc["tool"] = tool
    return doc


class TestDetectDynamic:
    def test_setuptools_attr_string(self):
        doc = _doc(
            project={"dynamic": ["version"]},
            tool={"setuptools": {"dynamic": {"version": "attr: pkg.__version__"}}},
        )
        assert detect_dynamic(doc) == (True, "setuptools")

    def test_setuptools_attr_dict(self):
        doc = _doc(
            project={"dynamic": ["version"]},
            tool={"setuptools": {"dynamic": {"version": {"attr": "pkg.__version__"}}}},
        )
        assert detect_dynamic(doc) == (True, "setuptools")

    def test_setuptools_file(self):
        doc = _doc(
            project={"dynamic": ["version"]},
            tool={"setuptools": {"dynamic": {"version": {"file": "VERSION"}}}},
        )
        assert detect_dynamic(doc) == (True, "setuptools")

    def test_hatch_path(self):
        doc = _doc(
            project={"dynamic": ["version"]},
            tool={"hatch": {"version": {"path": "src/pkg/__init__.py"}}},
        )
        assert detect_dynamic(doc) == (True, "hatch")

    def test_hatch_bare_string(self):
        doc = _doc(
            project={"dynamic": ["version"]},
            tool={"hatch": {"version": "src/pkg/__init__.py"}},
        )
        assert detect_dynamic(doc) == (True, "hatch")

    def test_hatch_source_vcs(self):
        doc = _doc(
            project={"dynamic": ["version"]},
            tool={"hatch": {"version": {"source": "vcs"}}},
        )
        assert detect_dynamic(doc) == (True, "hatch")

    def test_poetry_version(self):
        doc = _doc(
            project={"dynamic": ["version"]},
            tool={"poetry": {"version": "1.2.3"}},
        )
        assert detect_dynamic(doc) == (True, "poetry")

    def test_dynamic_no_provider(self):
        doc = _doc(project={"dynamic": ["version"]})
        assert detect_dynamic(doc) == (True, None)

    def test_no_dynamic(self):
        doc = _doc(project={"version": "1.2.3"})
        assert detect_dynamic(doc) == (False, None)

    def test_no_dynamic_key(self):
        doc = _doc(project={})
        assert detect_dynamic(doc) == (False, None)

    def test_empty_document(self):
        assert detect_dynamic({}) == (False, None)

    def test_has_dynamic_dependencies_true(self):
        doc = _doc(project={"dynamic": ["dependencies"]})
        assert has_dynamic_dependencies(doc) is True

    def test_has_dynamic_dependencies_false(self):
        doc = _doc(project={"dynamic": ["version"]})
        assert has_dynamic_dependencies(doc) is False

    def test_has_dynamic_dependencies_no_project(self):
        assert has_dynamic_dependencies({}) is False


class TestReadProjectVersion:
    def test_static_version(self):
        doc = _doc(project={"version": "1.2.3"})
        assert read_project_version(doc) == ("1.2.3", False, None)

    def test_dynamic_version(self):
        doc = _doc(
            project={"dynamic": ["version"]},
            tool={"hatch": {"version": {"path": "src/pkg/__init__.py"}}},
        )
        assert read_project_version(doc) == ("", True, "hatch")

    def test_dynamic_version_no_provider(self):
        doc = _doc(project={"dynamic": ["version"]})
        assert read_project_version(doc) == ("", True, None)

    def test_missing_project(self):
        with pytest.raises(NoProjectError):
            read_project_version({})

    def test_project_without_version_and_without_dynamic(self):
        with pytest.raises(VersionError):
            read_project_version(_doc(project={"name": "pkg"}))

    def test_dynamic_takes_precedence_over_static(self):
        doc = _doc(
            project={"version": "1.2.3", "dynamic": ["version"]},
            tool={"poetry": {"version": "1.2.3"}},
        )
        assert read_project_version(doc) == ("", True, "poetry")


def test_error_hierarchy():
    assert issubclass(VersionError, ValueError)
    assert issubclass(VersionBumpError, ValueError)
    assert issubclass(NoProjectError, ValueError)
