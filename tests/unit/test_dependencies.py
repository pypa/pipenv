import os
import shlex
from unittest.mock import MagicMock

import pytest

from pipenv.patched.pip._internal.index.package_finder import CandidateEvaluator
from pipenv.patched.pip._internal.models.candidate import InstallationCandidate
from pipenv.patched.pip._internal.models.release_control import ReleaseControl
from pipenv.patched.pip._internal.req.req_file import get_line_parser
from pipenv.patched.pip._internal.resolution.resolvelib.requirements import (
    SpecifierRequirement,
)
from pipenv.patched.pip._vendor.packaging.markers import Marker
from pipenv.patched.pip._vendor.packaging.requirements import Requirement
from pipenv.patched.pip._vendor.packaging.specifiers import SpecifierSet
from pipenv.patched.pip._vendor.packaging.version import Version as PipVersion
from pipenv.utils.dependencies import (
    HackedPythonVersion,
    _file_url_to_relative_path,
    clean_resolved_dep,
    expansive_install_req_from_line,
    file_path_from_pipfile,
    get_default_pins,
    install_req_from_pipfile,
    parse_metadata_file,
    parse_pkginfo_file,
    prepare_constraint_file,
    quote_editable_line_for_requirements_file,
    requirement_from_lockfile,
    translate_markers,
)

# T_F.3 Wave B1: the three former ``test_entry_get_cleaned_dict_*`` cases
# pinned the legacy ``Entry`` dataclass at ``pipenv/resolver/main.py``.
# ``Entry`` was deleted in B1 — file/path preservation and the
# "no-version-for-file-deps" invariant are now enforced on the typed
# ``LockedRequirement`` schema instead.  The equivalent assertions live
# in ``tests/unit/test_resolver_schema.py`` and the golden-snapshot
# fixtures under ``tests/unit/fixtures/resolver_schema/``.


def test_file_path_from_pipfile_passes_through_file_url_unchanged():
    """A `file:///...` Pipfile entry must be treated as an already-complete
    URL, not re-run through ensure_path_is_relative()'s Path(...).resolve()
    logic - which, given a string starting with "file:" instead of a real
    filesystem path, treats it as a plain relative path segment named
    "file:" and goes on to compute a nonsensical path relative to the
    current working directory (silently wrong on POSIX, a hard crash on
    Windows - see CI run 38462446912, test_file_urls_work). This
    regressed when `file` was dropped from the scheme allowlist during
    the refactor in cd961a41b (#6012).
    """
    file_url = "file:///D:/a/pipenv/pipenv/tests/pypi/six/six-1.11.0-py2.py3-none-any.whl"

    req_str = file_path_from_pipfile(file_url, {})

    assert req_str == file_url


def test_file_path_from_pipfile_with_extras_uses_pep_508_form_for_urls():
    """A `file:///...` (or http(s)://) Pipfile entry with `extras` must
    produce the PEP 508 "name[extras] @ url" direct-reference form, not
    "url[extras]" - the latter breaks pip's filename/extension-based
    archive detection, since the string it sees no longer ends in e.g.
    ".whl". This is the --skip-lock install path's version of the same
    bug already fixed for dependency_as_pip_install_line() in
    de2fbe696 (the locked/normal install path).
    """
    file_url = "file:///abs/path/to/examplepkg-1.0-py3-none-any.whl"

    req_str = file_path_from_pipfile(
        file_url, {"extras": ["validation"]}, name="examplepkg"
    )

    assert req_str == f"examplepkg[validation] @ {file_url}"


def test_file_path_from_pipfile_with_extras_appends_bracket_for_bare_paths():
    """A bare local path (not a URL) with `extras` keeps the
    "path[extras]" form - pip accepts this directly for local
    directory/archive installs, and there's no filename-extension
    detection to break since it isn't going through a URL download.
    """
    req_str = file_path_from_pipfile("./local/pkg", {"extras": ["dev"]}, name="pkg")

    assert req_str == "./local/pkg[dev]"


def test_clean_resolved_dep_preserves_skipped_version_specifier():
    dep = {"name": "demo", "version": ">=1.16.0", "markers": "sys_platform == 'darwin'"}
    assert clean_resolved_dep(None, dep)["demo"]["version"] == ">=1.16.0"


def test_clean_resolved_dep_deduplicates_differently_quoted_os_name():
    dep = {
        "name": "demo",
        "markers": 'os_name == "nt"',
        "os_name": "== 'nt'",
        "hashes": ["sha256:abc"],
    }
    locked = clean_resolved_dep(None, dep, is_top_level=True)
    assert locked["demo"]["markers"] == "os_name == 'nt'"


def test_clean_resolved_dep_with_vcs_url():
    project = {}  # Mock project object, adjust as needed
    dep = {
        "name": "example-package",
        "git": "git+https://${GIT_USERNAME}:${GIT_PASSWORD}@github.com/username/repo.git",
        "ref": "main",
    }

    result = clean_resolved_dep(project, dep)

    assert "example-package" in result
    assert (
        result["example-package"]["git"]
        == "git+https://${GIT_USERNAME}:${GIT_PASSWORD}@github.com/username/repo.git"
    )
    assert result["example-package"]["ref"] == "main"


def test_clean_resolved_dep_with_vcs_url_and_extras():
    project = {}  # Mock project object, adjust as needed
    dep = {
        "name": "example-package",
        "git": "git+https://${GIT_USERNAME}:${GIT_PASSWORD}@github.com/username/repo.git[extra1,extra2]",
        "ref": "main",
    }

    result = clean_resolved_dep(project, dep)

    assert "example-package" in result
    assert (
        result["example-package"]["git"]
        == "git+https://${GIT_USERNAME}:${GIT_PASSWORD}@github.com/username/repo.git[extra1,extra2]"
    )
    assert result["example-package"]["ref"] == "main"
    assert result["example-package"]["extras"] == ["extra1", "extra2"]


# ---------------------------------------------------------------------------
# Tests for GH-6119: transitive local-file sub-dependency path normalisation
# ---------------------------------------------------------------------------


class TestFileUrlToRelativePath:
    """Unit tests for the _file_url_to_relative_path helper."""

    def test_posix_file_url_becomes_relative(self):
        base = "/home/user/my-project"
        url = "file:///home/user/namespace-utils"
        result = _file_url_to_relative_path(url, base)
        assert result == "../namespace-utils"

    def test_already_relative_path_unchanged(self):
        base = "/home/user/my-project"
        result = _file_url_to_relative_path("../some-lib", base)
        assert result == "../some-lib"

    def test_http_url_unchanged(self):
        url = "https://example.com/packages/pkg-1.0.tar.gz"
        result = _file_url_to_relative_path(url, "/some/dir")
        assert result == url

    def test_non_string_input_unchanged(self):
        assert _file_url_to_relative_path(None, "/base") is None
        assert _file_url_to_relative_path(42, "/base") == 42

    def test_nested_subdirectory(self):
        base = "/home/user/my-project"
        url = "file:///home/user/my-project/vendor/local-pkg"
        result = _file_url_to_relative_path(url, base)
        assert result == "./vendor/local-pkg"

    def test_direct_child_keeps_dot_prefix(self):
        # pip reads a bare "local-pkg" as a package name to fetch from the
        # index; "./local-pkg" is the local directory.
        base = "/home/user/my-project"
        url = "file:///home/user/my-project/local-pkg"
        result = _file_url_to_relative_path(url, base)
        assert result == "./local-pkg"
        line = requirement_from_lockfile(
            "local-pkg", {"file": result}, include_hashes=False
        )
        assert line == "./local-pkg"


def test_clean_resolved_dep_converts_file_url_subdep():
    """Transitive local deps whose file:// URL is resolved by pip are
    converted to a project-relative path in the lockfile.

    Regression test for https://github.com/pypa/pipenv/issues/6119.
    """
    project = MagicMock()
    project.pipfile.project_directory = "/home/user/my-project"

    dep = {
        "name": "namespace-utils",
        "file": "file:///home/user/namespace-utils",
    }
    result = clean_resolved_dep(project, dep)

    assert "namespace-utils" in result
    entry = result["namespace-utils"]
    assert "file" in entry
    # Must be a relative path, not an absolute file:// URL
    assert not entry["file"].startswith("file://"), (
        f"Expected a relative path but got: {entry['file']!r}"
    )
    assert entry["file"] == "../namespace-utils"


def test_clean_resolved_dep_preserves_relative_file_toplevel():
    """Already-relative file paths are not modified by the normalisation logic.

    The normalisation only applies to absolute ``file://`` URLs; plain relative
    paths (as stored by top-level Pipfile entries after get_locked_dep merges
    the Pipfile data) must pass through unchanged.
    """
    project = MagicMock()
    project.pipfile.project_directory = "/home/user/my-project"

    # Use is_top_level=False to avoid the unearth_hashes_for_dep code path
    # that requires an actual filesystem path.  The normalisation logic under
    # test runs before is_top_level is considered.
    dep = {
        "name": "namespace-library",
        "file": "../namespace-library-file",
        "editable": True,
    }
    result = clean_resolved_dep(project, dep, is_top_level=False)

    assert "namespace-library" in result
    entry = result["namespace-library"]
    assert entry["file"] == "../namespace-library-file"
    assert entry["editable"] is True


def test_clean_resolved_dep_file_url_no_project():
    """When project has no project_directory attribute the file:// URL is
    stored as-is (graceful degradation, no crash).
    """
    dep = {
        "name": "namespace-utils",
        "file": "file:///home/user/namespace-utils",
    }
    # Use a plain dict as the project mock (no project_directory attribute)
    result = clean_resolved_dep({}, dep)

    assert "namespace-utils" in result
    # URL is unchanged when we cannot compute a relative path
    assert result["namespace-utils"]["file"] == "file:///home/user/namespace-utils"


class TestPrereleaseFiltering:
    """Tests for prerelease version filtering behavior.

    These tests verify the fix for https://github.com/pypa/pipenv/issues/6395
    where transitive dependencies with prerelease specifiers (e.g., ">=4.2.0rc1")
    would cause prereleases to be selected even when the user didn't request them.
    """

    def test_specifier_with_prerelease_version_enables_prereleases(self):
        """Verify that a specifier containing a prerelease version has prereleases=True.

        This is the root cause of issue #6395 - when a transitive dependency
        specifies a prerelease version (e.g., ">=4.2.0rc1"), the SpecifierSet's
        prereleases property returns True.
        """
        # A specifier with a prerelease version has prereleases=True
        spec_with_prerelease = SpecifierSet(">=4.2.0rc1")
        assert spec_with_prerelease.prereleases is True

        # A specifier without a prerelease version has prereleases that is falsy
        # (None or False depending on the packaging version)
        spec_without_prerelease = SpecifierSet(">=4.2.0")
        assert not spec_without_prerelease.prereleases

    def test_filter_with_explicit_false_excludes_prereleases(self):
        """Verify that filter(prereleases=False) excludes prereleases when stable versions exist."""
        spec = SpecifierSet(">=4.2.0rc1")
        versions = ["4.2.0rc1", "4.2.0", "4.3.0", "5.0.0b1", "5.0.0"]

        # With prereleases=False, only stable versions should be returned
        filtered = list(spec.filter(versions, prereleases=False))
        assert "4.2.0rc1" not in filtered
        assert "5.0.0b1" not in filtered
        assert "4.2.0" in filtered
        assert "4.3.0" in filtered
        assert "5.0.0" in filtered

    def test_filter_with_explicit_false_no_fallback(self):
        """Verify that filter(prereleases=False) does NOT fall back to prereleases.

        When prereleases=False is explicitly passed, prereleases are excluded
        even if no stable versions match. This is the expected behavior for
        pipenv when --pre is not specified - if no stable versions satisfy
        the constraints, the resolver should fail rather than silently
        selecting a prerelease.
        """
        spec = SpecifierSet(">=6.0.0")
        versions = ["4.2.0", "5.0.0", "6.0.0b1", "6.0.0rc1"]

        # With prereleases=False, no versions should be returned (no stable versions match)
        filtered = list(spec.filter(versions, prereleases=False))
        assert filtered == []

    def test_filter_with_none_uses_specifier_prereleases(self):
        """Verify that filter(prereleases=None) defers to the specifier's prereleases property.

        This is the problematic behavior that issue #6395 addresses - when
        prereleases=None is passed, the specifier's own prereleases property
        is used, which returns True if the specifier contains a prerelease version.
        """
        spec = SpecifierSet(">=4.2.0rc1")
        versions = ["4.2.0rc1", "4.2.0", "4.3.0", "5.0.0b1", "5.0.0"]

        # With prereleases=None, the specifier's prereleases property is used
        # Since spec.prereleases is True (due to "rc1" in the specifier),
        # prereleases will be included
        filtered = list(spec.filter(versions, prereleases=None))
        assert "4.2.0rc1" in filtered
        assert "5.0.0b1" in filtered

    def test_issue_6395_transitive_prerelease_specifier(self):
        """Test the exact scenario from issue #6395.

        When a transitive dependency specifies a prerelease version (e.g., pottery
        requires redis>=4.2.0rc1), the combined specifier's prereleases property
        returns True. If we pass prereleases=None to filter(), prereleases will
        be included. But if we pass prereleases=False, they will be excluded.
        """
        # Simulate the combined specifier from issue #6395:
        # User wants redis>=4.5.0, transitive dep wants redis>=4.2.0rc1
        user_spec = SpecifierSet(">=4.5.0")
        transitive_spec = SpecifierSet(">=4.2.0rc1")
        combined = user_spec & transitive_spec

        # The combined specifier has prereleases=True due to the transitive dep
        assert combined.prereleases is True

        versions = ["4.5.0", "5.0.0", "5.3.0b5", "5.2.0"]

        # With prereleases=None (the old behavior), prereleases are included
        filtered_none = list(combined.filter(versions, prereleases=None))
        assert "5.3.0b5" in filtered_none

        # With prereleases=False (the fix), prereleases are excluded
        filtered_false = list(combined.filter(versions, prereleases=False))
        assert "5.3.0b5" not in filtered_false
        assert "4.5.0" in filtered_false
        assert "5.0.0" in filtered_false
        assert "5.2.0" in filtered_false

    def test_prerelease_only_package_with_none_fallback(self):
        """Verify that prereleases=None allows prereleases when no stable versions exist.

        This is the PEP 440 behavior that we need to preserve for packages like
        opentelemetry-semantic-conventions that only have prerelease versions.
        See: https://github.com/pypa/pipenv/issues/6485
        """
        spec = SpecifierSet("")
        prerelease_only_versions = ["0.20b0", "0.21b0", "0.60b0"]

        # With prereleases=False, no versions should be returned
        filtered_false = list(spec.filter(prerelease_only_versions, prereleases=False))
        assert filtered_false == []

        # With prereleases=None, the PEP 440 fallback kicks in and returns prereleases
        filtered_none = list(spec.filter(prerelease_only_versions, prereleases=None))
        assert "0.20b0" in filtered_none
        assert "0.21b0" in filtered_none
        assert "0.60b0" in filtered_none

    def test_issue_6485_prerelease_only_package(self):
        """Test the exact scenario from issue #6485.

        The package opentelemetry-semantic-conventions only has prerelease versions
        (all versions are beta like 0.60b0). When prereleases=False is used, the
        package cannot be resolved. The fix is to fall back to prereleases=None
        when no stable versions match, which allows PEP 440's fallback behavior
        to accept prereleases when they are the only versions available.
        """
        spec = SpecifierSet("")
        versions = ["0.20b0", "0.21b0", "0.60b0"]

        # This simulates what get_applicable_candidates should do:
        # 1. First try with prereleases=False
        filtered_strict = list(spec.filter(versions, prereleases=False))
        assert filtered_strict == []  # No stable versions

        # 2. If no matches and candidates exist, try with prereleases=None
        if not filtered_strict and versions:
            filtered_fallback = list(spec.filter(versions, prereleases=None))
            assert len(filtered_fallback) == 3  # All prereleases are returned
            assert "0.60b0" in filtered_fallback

    def test_mixed_versions_no_fallback_to_prereleases(self):
        """Verify that when stable versions exist, prereleases are not selected.

        This ensures the fix for #6485 doesn't regress #6395 behavior.
        """
        spec = SpecifierSet(">=1.0.0")
        mixed_versions = ["1.0.0", "1.1.0", "2.0.0b1", "2.0.0"]

        # With prereleases=False, only stable versions should be returned
        filtered = list(spec.filter(mixed_versions, prereleases=False))
        assert "2.0.0b1" not in filtered
        assert "1.0.0" in filtered
        assert "1.1.0" in filtered
        assert "2.0.0" in filtered


class TestCandidateEvaluatorPrereleases:
    """Tests for CandidateEvaluator.get_applicable_candidates prerelease handling.

    These tests verify the fix for https://github.com/pypa/pipenv/issues/6485
    where packages with only prerelease versions could not be installed.
    """

    def _make_candidate(self, name, version):
        """Create a mock InstallationCandidate."""
        from pipenv.patched.pip._internal.models.link import Link

        link = Link(f"https://example.com/{name}-{version}.tar.gz")
        # InstallationCandidate expects a string version, not a parsed version
        return InstallationCandidate(name, version, link)

    def _make_evaluator(self, specifier="", allow_prereleases=False):
        """Create a CandidateEvaluator for testing."""
        # Use ReleaseControl to manage prerelease handling
        release_control = None
        if allow_prereleases:
            release_control = ReleaseControl(all_releases={":all:"})
        return CandidateEvaluator.create(
            project_name="test-package",
            target_python=None,
            release_control=release_control,
            specifier=SpecifierSet(specifier),
        )

    def test_prerelease_only_package_allowed(self):
        """Test that packages with only prereleases are allowed.

        This is the fix for issue #6485 - opentelemetry-semantic-conventions
        only has prerelease versions, so they should be allowed.
        """
        candidates = [
            self._make_candidate("test-package", "0.20b0"),
            self._make_candidate("test-package", "0.21b0"),
            self._make_candidate("test-package", "0.60b0"),
        ]
        evaluator = self._make_evaluator(allow_prereleases=False)

        applicable = evaluator.get_applicable_candidates(candidates)

        # All prereleases should be returned since there are no stable versions
        assert len(applicable) == 3
        versions = [str(c.version) for c in applicable]
        assert "0.60b0" in versions

    def test_mixed_versions_excludes_prereleases(self):
        """Test that prereleases are excluded when stable versions exist.

        This ensures the fix for #6485 doesn't regress #6395.
        """
        candidates = [
            self._make_candidate("test-package", "1.0.0"),
            self._make_candidate("test-package", "1.1.0"),
            self._make_candidate("test-package", "2.0.0b1"),
            self._make_candidate("test-package", "2.0.0"),
        ]
        evaluator = self._make_evaluator(allow_prereleases=False)

        applicable = evaluator.get_applicable_candidates(candidates)

        # Only stable versions should be returned
        versions = [str(c.version) for c in applicable]
        assert "2.0.0b1" not in versions
        assert "1.0.0" in versions
        assert "1.1.0" in versions
        assert "2.0.0" in versions

    def test_allow_prereleases_flag_includes_all(self):
        """Test that allow_prereleases=True includes all versions."""
        candidates = [
            self._make_candidate("test-package", "1.0.0"),
            self._make_candidate("test-package", "2.0.0b1"),
        ]
        evaluator = self._make_evaluator(allow_prereleases=True)

        applicable = evaluator.get_applicable_candidates(candidates)

        versions = [str(c.version) for c in applicable]
        assert "1.0.0" in versions
        assert "2.0.0b1" in versions

    def test_specifier_constraint_with_prerelease_only(self):
        """Test that specifier constraints work with prerelease-only packages."""
        candidates = [
            self._make_candidate("test-package", "0.20b0"),
            self._make_candidate("test-package", "0.50b0"),
            self._make_candidate("test-package", "0.60b0"),
        ]
        evaluator = self._make_evaluator(specifier=">=0.50b0", allow_prereleases=False)

        applicable = evaluator.get_applicable_candidates(candidates)

        # Only prereleases matching the constraint should be returned
        versions = [str(c.version) for c in applicable]
        assert "0.20b0" not in versions
        assert "0.50b0" in versions
        assert "0.60b0" in versions

    def test_compatible_release_accepts_prerelease_of_lower_bound(self):
        """Regression test for issue #6701."""
        candidates = [
            self._make_candidate("test-package", "2.10"),
            self._make_candidate("test-package", "2.11rc1"),
            self._make_candidate("test-package", "2.11rc3"),
        ]
        evaluator = self._make_evaluator(specifier="~=2.11")

        applicable = evaluator.get_applicable_candidates(candidates)

        assert [str(candidate.version) for candidate in applicable] == [
            "2.11rc1",
            "2.11rc3",
        ]

    def test_matching_final_suppresses_lower_bound_prerelease_fallback(self):
        candidates = [
            self._make_candidate("test-package", "2.11rc3"),
            self._make_candidate("test-package", "2.11"),
            self._make_candidate("test-package", "2.12rc1"),
        ]
        evaluator = self._make_evaluator(specifier="~=2.11")

        applicable = evaluator.get_applicable_candidates(candidates)

        assert [str(candidate.version) for candidate in applicable] == ["2.11"]

    def test_lower_bound_prerelease_fallback_honors_exclusions(self):
        candidates = [
            self._make_candidate("test-package", "2.11rc1"),
            self._make_candidate("test-package", "2.11rc3"),
        ]
        evaluator = self._make_evaluator(specifier="~=2.11,!=2.11rc3")

        applicable = evaluator.get_applicable_candidates(candidates)

        assert [str(candidate.version) for candidate in applicable] == ["2.11rc1"]

    def test_exact_final_pin_does_not_accept_its_prerelease(self):
        candidates = [self._make_candidate("test-package", "2.11rc3")]
        evaluator = self._make_evaluator(specifier="==2.11")

        assert evaluator.get_applicable_candidates(candidates) == []

    def test_only_final_disables_lower_bound_prerelease_fallback(self):
        candidates = [self._make_candidate("test-package", "2.11rc3")]
        evaluator = CandidateEvaluator.create(
            project_name="test-package",
            release_control=ReleaseControl(only_final={":all:"}),
            specifier=SpecifierSet("~=2.11"),
        )

        assert evaluator.get_applicable_candidates(candidates) == []

    def test_resolver_accepts_selected_lower_bound_prerelease(self):
        install_requirement = MagicMock()
        install_requirement.link = None
        install_requirement.extras = set()
        install_requirement.req.name = "test-package"
        install_requirement.req.specifier = SpecifierSet("~=2.11")
        requirement = SpecifierRequirement(install_requirement)
        candidate = MagicMock()
        candidate.name = requirement.name
        candidate.version = PipVersion("2.11rc3")

        assert requirement.is_satisfied_by(candidate)


# ---------------------------------------------------------------------------
# Tests for no_binary handling (GitHub issue #5362)
# ---------------------------------------------------------------------------


class TestNoBinaryCleanResolvedDep:
    """Ensure clean_resolved_dep preserves the no_binary flag."""

    def test_no_binary_true_is_preserved(self):
        """no_binary = True must survive clean_resolved_dep so the lockfile
        records it and batch_install can re-apply --no-binary."""
        project = MagicMock()
        project.pipfile.project_directory = None

        dep = {
            "name": "cartopy",
            "version": "==0.21.0",
            "no_binary": True,
        }
        result = clean_resolved_dep(project, dep)

        assert "cartopy" in result
        assert result["cartopy"].get("no_binary") is True

    def test_no_binary_false_is_not_written(self):
        """When no_binary is falsy it should not appear in the lockfile entry."""
        project = MagicMock()
        project.pipfile.project_directory = None

        dep = {
            "name": "requests",
            "version": "==2.28.0",
            "no_binary": False,
        }
        result = clean_resolved_dep(project, dep)

        assert "no_binary" not in result.get("requests", {})

    def test_no_binary_absent_is_not_written(self):
        """When no_binary is absent it should not appear in the lockfile entry."""
        project = MagicMock()
        project.pipfile.project_directory = None

        dep = {
            "name": "requests",
            "version": "==2.28.0",
        }
        result = clean_resolved_dep(project, dep)

        assert "no_binary" not in result.get("requests", {})

    def test_pip_args_are_preserved(self):
        """Per-package build arguments must survive lockfile generation."""
        project = MagicMock()
        project.pipfile.project_directory = None

        dep = {
            "name": "local-project",
            "path": ".",
            "editable": True,
            "pip_args": ["--config-settings", "editable_mode=strict"],
        }
        result = clean_resolved_dep(project, dep)

        assert result["local-project"]["pip_args"] == [
            "--config-settings",
            "editable_mode=strict",
        ]


class TestShouldUseNoBinary:
    """Tests for the _should_use_no_binary helper in routines/install.py."""

    def _call(self, pkg_name, extra_pip_args=None, env=None):
        import os
        from unittest.mock import patch

        from pipenv.routines.install import _should_use_no_binary

        env = env or {}
        with patch.dict(os.environ, env, clear=False):
            return _should_use_no_binary(pkg_name, extra_pip_args)

    def test_extra_pip_args_space_separated(self):
        assert self._call("cartopy", ["--no-binary", "cartopy"]) is True

    def test_extra_pip_args_equals_form(self):
        assert self._call("cartopy", ["--no-binary=cartopy"]) is True

    def test_extra_pip_args_all(self):
        assert self._call("cartopy", ["--no-binary", ":all:"]) is True

    def test_extra_pip_args_comma_list_matches(self):
        assert self._call("cartopy", ["--no-binary", "numpy,cartopy,scipy"]) is True

    def test_extra_pip_args_comma_list_no_match(self):
        assert self._call("cartopy", ["--no-binary", "numpy,scipy"]) is False

    def test_extra_pip_args_different_package(self):
        assert self._call("cartopy", ["--no-binary", "numpy"]) is False

    def test_pip_no_binary_env_var_matches(self):
        assert self._call("cartopy", env={"PIP_NO_BINARY": "cartopy"}) is True

    def test_pip_no_binary_env_var_all(self):
        assert self._call("cartopy", env={"PIP_NO_BINARY": ":all:"}) is True

    def test_pip_no_binary_env_var_no_match(self):
        assert self._call("cartopy", env={"PIP_NO_BINARY": "numpy"}) is False

    def test_case_insensitive_match(self):
        assert self._call("Cartopy", ["--no-binary", "cartopy"]) is True

    def test_normalised_name_match(self):
        # pip normalises dashes/underscores, ensure we do too
        assert self._call("some-package", ["--no-binary", "some_package"]) is True

    def test_empty_extra_pip_args(self):
        assert self._call("cartopy", []) is False

    def test_none_pkg_name(self):
        assert self._call(None, ["--no-binary", "cartopy"]) is False


class TestConfigSettingsPipArgs:
    def test_explicit_settings_are_converted_to_pip_args(self):
        from pipenv.routines.install import _config_settings_pip_args

        assert _config_settings_pip_args(["editable_mode=strict"], []) == [
            "--config-settings",
            "editable_mode=strict",
        ]

    def test_legacy_extra_pip_args_are_recordable(self):
        from pipenv.routines.install import _config_settings_pip_args

        assert _config_settings_pip_args(
            [], ["--config-settings=editable_mode=strict"]
        ) == ["--config-settings", "editable_mode=strict"]

    def test_config_settings_are_removed_from_generic_pip_args(self):
        from pipenv.routines.install import _split_config_settings_pip_args

        assert _split_config_settings_pip_args(
            ["editable_mode=strict"],
            ["--no-build-isolation", "--config-settings=build_number=42"],
        ) == (
            [
                "--config-settings",
                "editable_mode=strict",
                "--config-settings",
                "build_number=42",
            ],
            ["--no-build-isolation"],
        )

    def test_single_pip_arg_stays_one_argument(self):
        from pipenv.routines.install import _pip_args_for_dependency

        dependency = MagicMock()
        dependency.name = "demo"
        arg = "--config-settings=message=hello world"
        lockfile = {"demo": {"pip_args": arg}}

        assert _pip_args_for_dependency(dependency, lockfile) == (arg,)

    def test_package_args_match_normalized_lockfile_name(self):
        from pipenv.routines.install import _pip_args_for_dependency

        dependency = MagicMock(name="local-package")
        dependency.name = "local_package"
        lockfile = {
            "local-package": {
                "path": ".",
                "editable": True,
                "pip_args": ["--config-settings", "editable_mode=strict"],
            }
        }

        assert _pip_args_for_dependency(dependency, lockfile) == (
            "--config-settings",
            "editable_mode=strict",
        )

    def test_path_requirement_args_match_without_requirement_name(self):
        from pipenv.routines.install import _pip_args_for_dependency

        dependency = MagicMock()
        dependency.name = None
        lockfile = {
            "local-project": {
                "path": ".",
                "editable": True,
                "pip_args": ["--config-settings", "editable_mode=strict"],
            }
        }

        assert _pip_args_for_dependency(dependency, lockfile, "-e .") == (
            "--config-settings",
            "editable_mode=strict",
        )


# ---------------------------------------------------------------------------
# Tests for ensure_path_is_relative (issue #5925)
# ---------------------------------------------------------------------------


class TestEnsurePathIsRelative:
    """Unit tests for ensure_path_is_relative.

    The function must:
    * Return a ``./``-prefixed POSIX path for same-directory or subdirectory
      paths (so pip treats the string as a local path, not a bare package name).
    * Leave ``"."`` unchanged (it already means "current directory").
    * Leave paths that start with ``..`` unchanged.
    * Return the absolute path when the target is on a different drive (Windows).
    """

    def _call(self, file_path, cwd=None):
        from pathlib import Path
        from unittest.mock import patch

        from pipenv.utils.dependencies import ensure_path_is_relative

        if cwd is None:
            return ensure_path_is_relative(file_path)
        with patch("pipenv.utils.dependencies.Path.cwd", return_value=Path(cwd)):
            return ensure_path_is_relative(file_path)

    def test_subdirectory_gets_dotslash_prefix(self, tmp_path):
        """A subdirectory relative to cwd should be returned as './subdir'."""
        pkg_dir = tmp_path / "mypackage"
        pkg_dir.mkdir()
        result = self._call(str(pkg_dir), cwd=str(tmp_path))
        assert result == "./mypackage"

    def test_nested_subdirectory_gets_dotslash_prefix(self, tmp_path):
        """A nested subdirectory should be returned as './a/b'."""
        nested = tmp_path / "a" / "b"
        nested.mkdir(parents=True)
        result = self._call(str(nested), cwd=str(tmp_path))
        assert result == "./a/b"

    def test_current_dir_dot_unchanged(self, tmp_path):
        """When the path resolves to cwd itself, '.' is returned unchanged."""
        result = self._call(str(tmp_path), cwd=str(tmp_path))
        assert result == "."

    def test_parent_dir_traversal_unchanged(self, tmp_path):
        """Paths above cwd (e.g. '../sibling') must not gain a './' prefix."""
        sibling = tmp_path.parent / "sibling"
        sibling.mkdir(exist_ok=True)
        result = self._call(str(sibling), cwd=str(tmp_path))
        # Must start with '..' — the './' prefix must NOT be added.
        assert result.startswith(".."), f"Expected '../...' but got: {result!r}"
        assert not result.startswith("./")

    def test_already_dotslash_path_normalised(self, tmp_path):
        """An input that already has './' is resolved and re-emitted as './'."""
        pkg_dir = tmp_path / "mypkg"
        pkg_dir.mkdir()
        # Pass the path with an explicit './' prefix; the function should
        # resolve it and still return './mypkg'.
        result = self._call(str(tmp_path / "." / "mypkg"), cwd=str(tmp_path))
        assert result == "./mypkg"

    def test_uses_forward_slashes(self, tmp_path):
        """Result always uses forward slashes regardless of OS separator."""
        deep = tmp_path / "a" / "b" / "c"
        deep.mkdir(parents=True)
        result = self._call(str(deep), cwd=str(tmp_path))
        assert "\\" not in result
        assert result == "./a/b/c"

    @pytest.mark.skipif(os.name != "nt", reason="Windows drive letters only")
    def test_lowercase_drive_letter_in_cwd_is_still_same_drive(self, tmp_path):
        r"""A lowercase drive letter in cwd must not be mistaken for another drive.

        cmd.exe keeps the drive letter exactly as typed in ``cd /d c:\proj``,
        so ``Path.cwd()`` reports ``c:`` while ``Path(...).resolve()`` reports
        ``C:``.  The two refer to the same drive, so the result must still be
        a relative path, not the absolute one written for a foreign drive.
        """
        pkg_dir = tmp_path / "mypackage"
        pkg_dir.mkdir()
        lowered_cwd = tmp_path.drive.lower() + str(tmp_path)[len(tmp_path.drive) :]
        assert lowered_cwd != str(tmp_path)
        result = self._call(str(pkg_dir), cwd=lowered_cwd)
        assert result == "./mypackage"
        result = self._call(str(tmp_path), cwd=lowered_cwd)
        assert result == "."


# ---------------------------------------------------------------------------
# Tests for dependency_as_pip_install_line – editable local-path handling
# (issue #5925)
# ---------------------------------------------------------------------------


class TestDependencyAsPipInstallLineEditable:
    """Regression tests for the editable flag handling in
    dependency_as_pip_install_line.

    The function must prepend ``-e`` when ``editable=True`` regardless of
    whether the directory actually exists on the current filesystem.  This is
    important for CI environments and cross-machine lock file consumption.
    """

    def _call(self, dep_name, dep):
        from pipenv.utils.dependencies import dependency_as_pip_install_line

        return dependency_as_pip_install_line(
            dep_name,
            dep,
            include_hashes=False,
            include_markers=True,
            include_index=False,
            indexes=[],
        )

    def test_editable_path_dep_gets_dash_e(self):
        """Editable local-path dep produces '-e <path>' even when dir absent."""
        dep = {"path": "./mypackage", "editable": True}
        result = self._call("mypackage", dep)
        assert result == "-e ./mypackage"

    def test_non_editable_path_dep_no_dash_e(self):
        """Non-editable local-path dep must NOT get '-e'."""
        dep = {"path": "./mypackage"}
        result = self._call("mypackage", dep)
        assert result == "./mypackage"
        assert not result.startswith("-e")

    def test_editable_http_url_dep_no_dash_e(self):
        """Remote HTTP URL deps must never get '-e' even if editable=True."""
        dep = {
            "file": "https://example.com/mypackage-1.0.tar.gz",
            "editable": True,
        }
        result = self._call("mypackage", dep)
        assert "-e" not in result
        assert "mypackage @ https://example.com/mypackage-1.0.tar.gz" in result

    def test_editable_path_dep_without_dotslash(self):
        """Bare path without './' prefix is still treated as editable."""
        dep = {"path": "mypackage", "editable": True}
        result = self._call("mypackage", dep)
        assert result.startswith("-e ")
        assert "mypackage" in result

    def test_editable_path_dep_with_parent_traversal(self):
        """'../sibling' editable paths get '-e ../sibling'."""
        dep = {"path": "../sibling-lib", "editable": True}
        result = self._call("sibling-lib", dep)
        assert result == "-e ../sibling-lib"

    def test_non_editable_file_url_produces_pep508_line(self):
        """Non-editable remote-file dep produces a PEP 508 '@' line."""
        dep = {"file": "https://example.com/pkg-1.0-py3-none-any.whl"}
        result = self._call("pkg", dep)
        assert result == "pkg @ https://example.com/pkg-1.0-py3-none-any.whl"

    @pytest.mark.parametrize(
        "dep, expected",
        [
            (
                {"git": "file:///repo#egg=pkg", "ref": "v1", "editable": True},
                "-e git+file:///repo@v1#egg=pkg",
            ),
            (
                {"git": "file:///repo#egg=pkg", "ref": "v1", "subdirectory": "sub"},
                "-e git+file:///repo@v1#egg=pkg&subdirectory=sub",
            ),
            (
                {"git": "file:///repo#egg=pkg", "ref": "v1", "extras": ["x"]},
                "-e git+file:///repo@v1#egg=pkg[x]",
            ),
            # Without a fragment the line is unchanged.
            ({"git": "file:///repo", "ref": "v1"}, "-e git+file:///repo@v1#egg=pkg"),
            ({"git": "file:///repo#egg=pkg"}, "-e git+file:///repo#egg=pkg"),
        ],
    )
    def test_editable_vcs_ref_goes_before_url_fragment(self, dep, expected):
        """The ref must go before an ``#egg=`` fragment already in the URL.

        Appended after it, the egg name became ``pkg@v1`` and pip rejected the
        line with InvalidEggFragment, so ``pipenv lock`` failed.
        """
        from pipenv.patched.pip._internal.req.constructors import parse_editable

        result = self._call("pkg", {**dep, "editable": True})
        assert result == expected
        name, url, _ = parse_editable(result[len("-e ") :])
        assert name == "pkg"
        assert url.startswith("git+file:///repo")

    @pytest.mark.parametrize("editable", [None, False, True])
    def test_local_git_editability(self, editable):
        from pipenv.utils.dependencies import (
            requirement_from_lockfile,
            requirement_from_pipfile,
        )

        dep = {"git": "file:///repo", "ref": "v1", "subdirectory": "src"}
        if editable is not None:
            dep["editable"] = editable
        expected = (
            "-e git+file:///repo@v1#egg=pkg&subdirectory=src"
            if editable
            else "pkg @ git+file:///repo@v1#subdirectory=src"
        )
        assert self._call("pkg", dep) == expected
        assert requirement_from_pipfile("pkg", dep) == expected
        assert requirement_from_lockfile("pkg", dep) == expected


class TestRequirementFromLockfileEditable:
    """Editable local-path handling for the lockfile -> pip line readers.

    ``requirement_from_lockfile`` and ``requirement_from_pipfile`` must
    prepend ``-e`` whenever ``editable=True`` regardless of whether the
    directory exists on the current filesystem, matching
    ``dependency_as_pip_install_line`` (issue #5925).  On a CI or
    cross-machine run the directory is often absent, and a bare path with
    no ``-e`` would install the package non-editable or fail outright.
    """

    def _lockfile(self, path):
        from pipenv.utils.dependencies import requirement_from_lockfile

        return requirement_from_lockfile(
            "mylib", {"path": path, "editable": True}, include_hashes=False
        )

    def test_editable_absent_path_keeps_dash_e(self, tmp_path):
        """Editable local path that does not exist keeps '-e'."""
        missing = tmp_path / "does-not-exist"
        assert not missing.exists()
        result = self._lockfile(str(missing))
        assert result.startswith("-e ")

    def test_editable_existing_dir_keeps_dash_e(self, tmp_path):
        result = self._lockfile(str(tmp_path))
        assert result.startswith("-e ")

    def test_pipfile_variant_matches(self, tmp_path):
        """requirement_from_pipfile agrees on the absent-dir case."""
        from pipenv.utils.dependencies import requirement_from_pipfile

        missing = tmp_path / "does-not-exist"
        result = requirement_from_pipfile(
            "mylib", {"path": str(missing), "editable": True}, include_markers=True
        )
        assert result.startswith("-e ")

    def test_non_editable_path_no_dash_e(self, tmp_path):
        from pipenv.utils.dependencies import requirement_from_lockfile

        result = requirement_from_lockfile(
            "mylib", {"path": str(tmp_path)}, include_hashes=False
        )
        assert not result.startswith("-e ")

    def test_editable_remote_url_no_dash_e(self):
        from pipenv.utils.dependencies import requirement_from_lockfile

        result = requirement_from_lockfile(
            "mylib",
            {"file": "https://example.com/mylib-1.0.tar.gz", "editable": True},
            include_hashes=False,
        )
        assert "-e" not in result


class TestPep423Name:
    """Tests for pep423_name (lowercase + underscore-to-hyphen normalisation).

    These tests pin the post-W4 behaviour:
    * Plain names get lowercased and have ``_`` rewritten to ``-``.
    * Inputs that contain a VCS scheme prefix (``git+``, ``svn+``, ``hg+``, ``bzr+``)
      or URL scheme separator (``://``) are returned with
      only the lowercase rewrite applied; the ``_``->``-`` rewrite is
      *skipped* so URL/VCS specifiers are not mangled.

    The W4 bug fix corrects ``any(token not in name ...)`` (which was True
    for any name missing at least one scheme token, i.e. every real name,
    making the ``else`` branch dead) to
    ``not any(token in name ...)`` -- skip the rewrite only when a scheme
    token *is* present in the input.
    """

    def _call(self, name):
        from pipenv.utils.dependencies import pep423_name

        return pep423_name(name)

    def test_plain_lowercase_unchanged(self):
        assert self._call("requests") == "requests"

    def test_mixed_case_lowercased(self):
        assert self._call("MyPkg") == "mypkg"

    def test_underscore_to_hyphen_lowercase(self):
        assert self._call("my_pkg") == "my-pkg"

    def test_mixed_case_with_underscore(self):
        # Regression: the dead-`else` branch in the buggy version happened
        # to return this correctly because it took the early-return path.
        # After the fix this still must work.
        assert self._call("My_Pkg") == "my-pkg"

    def test_multiple_underscores(self):
        assert self._call("some_long_name") == "some-long-name"

    def test_dot_preserved(self):
        # pep423_name only rewrites underscores, not dots.
        assert self._call("zope.interface") == "zope.interface"

    def test_already_hyphenated(self):
        assert self._call("python-dateutil") == "python-dateutil"

    def test_vcs_token_in_name_skips_underscore_rewrite(self):
        # An input containing a VCS token (e.g. "git") should be returned
        # with the lowercase applied but underscores preserved -- this is
        # the corrected behaviour the dead-`else` was *meant* to express.
        # The function returns the input minus case-only changes.
        result = self._call("git+ssh://github.com/foo/some_repo")
        assert "_" in result
        assert result == "git+ssh://github.com/foo/some_repo"

    @pytest.mark.parametrize(
        "name, expected",
        [
            ("python_gitlab", "python-gitlab"),
            ("Flask_GitHub", "flask-github"),
            ("python_digitalocean", "python-digitalocean"),
            ("hg_evolve", "hg-evolve"),
            ("pysvn_tools", "pysvn-tools"),
            ("bzr_fastimport", "bzr-fastimport"),
        ],
    )
    def test_vcs_name_inside_plain_name_still_rewrites_underscore(self, name, expected):
        # "git", "hg", "svn" and "bzr" are also substrings of plain distribution
        # names, so only ``://`` or the ``<vcs>+`` prefix marks a URL or VCS line.
        assert self._call(name) == expected

    @pytest.mark.parametrize(
        "url", ["ssh://git@host/some_repo", "git+git@github.com:foo/some_repo.git"]
    )
    def test_other_url_and_vcs_forms_skip_underscore_rewrite(self, url):
        assert self._call(url) == url

    def test_https_url_skips_underscore_rewrite(self):
        result = self._call("https://example.com/pkg_with_underscore.tar.gz")
        assert "_" in result
        assert result == "https://example.com/pkg_with_underscore.tar.gz"

    def test_http_url_skips_underscore_rewrite(self):
        result = self._call("http://example.com/some_pkg")
        assert result == "http://example.com/some_pkg"

    def test_file_url_skips_underscore_rewrite(self):
        result = self._call("file:///tmp/local_pkg")
        assert result == "file:///tmp/local_pkg"

    def test_vcs_token_uppercase_input_still_lowercased(self):
        # The lowercase pass runs before the scheme-token check, so an
        # uppercase URL still gets lowercased and the token check then
        # matches the lowercase form.
        result = self._call("HTTPS://Example.com/pkg_name")
        assert result == "https://example.com/pkg_name"


def test_default_pins_include_unlocked_pipfile_entries():
    lockfile = {"default": {"locked-pkg": {"version": "==1.0"}}}
    packages = {
        "Locked.Pkg": "==2.0",
        "any": "*",
        "bare": "1.0",
        "invalid": 1.11,
        "local": {"path": "./local"},
        "New_Pkg": {"version": "<2", "markers": "sys_platform == 'linux'"},
    }

    assert get_default_pins(lockfile, packages) == {
        "locked-pkg": {"version": "==1.0"},
        "bare": {"version": "==1.0"},
        "new-pkg": {"version": "<2", "markers": "sys_platform == 'linux'"},
    }
    assert lockfile == {"default": {"locked-pkg": {"version": "==1.0"}}}


@pytest.mark.parametrize(
    "pin",
    [
        {"file": "https://example.org/pkg-1.0-py3-none-any.whl", "index": "pypi"},
        {"git": "https://example.org/pkg.git", "ref": "0123abc"},
        {"version": "*", "markers": "sys_platform == 'other'"},
        {"version": ">=1", "markers": "sys_platform == 'other'"},
        # How a range is read back from pylock.toml.
        {"version": "==>=1", "markers": "sys_platform == 'other'"},
    ],
)
def test_default_pins_use_the_pipfile_without_an_exact_version(pin):
    lockfile = {"default": {"pkg": pin}}

    assert get_default_pins(lockfile, {"pkg": "==2.0"}) == {"pkg": {"version": "==2.0"}}
    # Without a specifier only a URL is worth keeping: uv can use it.
    kept = {} if "version" in pin else {"pkg": pin}
    assert get_default_pins(lockfile, {"pkg": "*"}) == kept


class TestGetConstraintsFromResolvedDeps:
    """Tests for get_constraints_from_resolved_deps (gh-4665, gh-4473)."""

    def test_extracts_version_pins(self):
        from pipenv.utils.dependencies import get_constraints_from_resolved_deps

        resolved = {
            "sqlalchemy": {"version": "==1.4.5", "hashes": ["sha256:abc"]},
            "greenlet": {"version": "==1.0.0"},
        }
        constraints = get_constraints_from_resolved_deps(resolved)
        assert "sqlalchemy==1.4.5" in constraints
        assert "greenlet==1.0.0" in constraints

    def test_skips_vcs_deps(self):
        from pipenv.utils.dependencies import get_constraints_from_resolved_deps

        resolved = {
            "mylib": {"git": "https://github.com/foo/bar.git", "ref": "main"},
            "normal": {"version": "==1.0"},
        }
        constraints = get_constraints_from_resolved_deps(resolved)
        assert len(constraints) == 1
        assert "normal==1.0" in constraints

    def test_skips_path_deps(self):
        from pipenv.utils.dependencies import get_constraints_from_resolved_deps

        resolved = {
            "local": {"path": "../mylib", "editable": True},
            "normal": {"version": "==2.0"},
        }
        constraints = get_constraints_from_resolved_deps(resolved)
        assert len(constraints) == 1
        assert "normal==2.0" in constraints

    def test_skips_non_dict_entries(self):
        from pipenv.utils.dependencies import get_constraints_from_resolved_deps

        resolved = {
            "normal": {"version": "==1.0"},
            "bogus": "not-a-dict",
        }
        constraints = get_constraints_from_resolved_deps(resolved)
        assert constraints == {"normal==1.0"}

    def test_empty_deps(self):
        from pipenv.utils.dependencies import get_constraints_from_resolved_deps

        assert get_constraints_from_resolved_deps({}) == set()

    def test_skips_wildcard_versions(self):
        """A package whose markers exclude the locking platform is locked as "*".

        Writing it as ``colorama*`` made pip reject the constraints file, so
        locking a dev category failed (``Invalid requirement: 'colorama*'``).
        """
        from pipenv.utils.dependencies import get_constraints_from_resolved_deps

        resolved = {
            "colorama": {"markers": "sys_platform == 'win32'", "version": "*"},
            "normal": {"version": "==1.0"},
        }
        constraints = get_constraints_from_resolved_deps(resolved)
        assert constraints == {"normal==1.0"}

    def test_canonicalizes_names(self):
        from pipenv.utils.dependencies import get_constraints_from_resolved_deps

        resolved = {
            "My-Package": {"version": "==1.0"},
        }
        constraints = get_constraints_from_resolved_deps(resolved)
        assert "my-package==1.0" in constraints


class TestIsEditable:
    """Tests for is_editable (the canonical helper in pipenv.utils.dependencies).

    These tests pin the post-W5 consolidation: a single is_editable now
    serves every caller (project.py, utils/pipfile.py, utils/locking.py).
    Real callers iterate Pipfile/lockfile package values, which TOML
    parses as either Mapping (table) or str (version specifier).  A
    string ``"-e ./pkg"`` form is also accepted so behaviour matches the
    pre-consolidation requirementslib.is_editable that locking.py and
    utils/pipfile.py used.
    """

    def _call(self, value):
        from pipenv.utils.dependencies import is_editable

        return is_editable(value)

    def test_dict_with_editable_true(self):
        assert self._call({"editable": True, "path": "."}) is True

    def test_dict_with_editable_false(self):
        assert self._call({"editable": False, "path": "."}) is False

    def test_dict_without_editable_key(self):
        assert self._call({"version": "*"}) is False

    def test_empty_dict(self):
        assert self._call({}) is False

    def test_dict_with_editable_truthy_non_bool(self):
        # The mapping branch uses ``is True`` so a truthy-but-not-True
        # value (e.g. a non-empty string) is NOT treated as editable.
        # This matches the pre-W5 requirementslib semantics which every
        # active caller already imported.
        assert self._call({"editable": "yes"}) is False

    def test_string_with_dash_e_prefix(self):
        assert self._call("-e ./local-pkg") is True

    def test_string_with_dash_e_git(self):
        assert self._call("-e git+https://github.com/foo/bar.git#egg=bar") is True

    def test_string_plain_version_specifier(self):
        # The common Pipfile shape: ``mypkg = "*"`` or ``mypkg = ">=1.0"``.
        assert self._call("*") is False
        assert self._call(">=1.0") is False

    def test_string_url_without_dash_e(self):
        assert self._call("https://example.com/pkg.tar.gz") is False

    def test_none_returns_false(self):
        assert self._call(None) is False

    def test_other_type_returns_false(self):
        assert self._call(42) is False
        assert self._call(["editable"]) is False

    def test_tomlkit_inline_table_editable(self):
        # The realistic Pipfile path: parsed_pipfile values are tomlkit
        # InlineTable instances, not plain dicts.  They implement
        # collections.abc.Mapping so the canonical helper must recognise
        # them.  Use the vendored tomlkit (pipenv ships its own) rather
        # than importing a top-level `tomlkit` that isn't in test deps.
        from pipenv.vendor import tomlkit

        doc = tomlkit.parse(
            '[packages]\nfoo = {editable = true, path = "."}\nbar = "*"\n'
        )
        assert self._call(doc["packages"]["foo"]) is True
        assert self._call(doc["packages"]["bar"]) is False


class TestInstallReqFromPipfileVcsRef:
    """A VCS Pipfile entry without a ``ref`` must not produce a URL with an
    empty revision.

    ``install_req_from_pipfile`` formatted the requirement as
    ``f"{vcs_url}@{ref}"`` unconditionally, so the common refless entry
    (``{"git": "https://github.com/user/repo.git"}``) produced
    ``git+https://github.com/user/repo.git@``.  pip's VCS parser rejects
    such a URL with ``InstallationError: The URL ... has an empty revision
    (after @) which is not supported``, which broke e.g.
    ``pipenv install --skip-lock`` for VCS dependencies (the lockfile path
    via ``dependency_as_pip_install_line`` already guards the ``@`` with
    ``if dep.get("ref")``).
    """

    def test_refless_git_link_has_no_empty_revision(self):
        from pipenv.patched.pip._internal.vcs.versioncontrol import VcsSupport

        install_req, _, req_str = install_req_from_pipfile(
            "requests", {"git": "https://github.com/psf/requests.git"}
        )
        assert install_req.link.url == "git+https://github.com/psf/requests.git"
        # The produced URL must survive pip's own VCS URL parser.
        url, rev, _ = (
            VcsSupport().get_backend("git").get_url_rev_and_auth(install_req.link.url)
        )
        assert url == "https://github.com/psf/requests.git"
        assert rev is None

    def test_refless_git_editable_link_has_no_empty_revision(self):
        from pipenv.patched.pip._internal.vcs.versioncontrol import VcsSupport

        install_req, _, req_str = install_req_from_pipfile(
            "requests", {"git": "https://github.com/psf/requests.git", "editable": True}
        )
        assert req_str == "-e requests @ git+https://github.com/psf/requests.git"
        url, rev, _ = (
            VcsSupport().get_backend("git").get_url_rev_and_auth(install_req.link.url)
        )
        assert rev is None

    def test_explicit_ref_is_preserved(self):
        from pipenv.patched.pip._internal.vcs.versioncontrol import VcsSupport

        install_req, _, req_str = install_req_from_pipfile(
            "requests", {"git": "https://github.com/psf/requests.git", "ref": "v1.0"}
        )
        assert req_str == "requests @ git+https://github.com/psf/requests.git@v1.0"
        url, rev, _ = (
            VcsSupport().get_backend("git").get_url_rev_and_auth(install_req.link.url)
        )
        assert url == "https://github.com/psf/requests.git"
        assert rev == "v1.0"


class TestParseMetadataFile:
    """``parse_metadata_file``/``parse_pkginfo_file`` contract: return the
    project name, or None when it cannot be found — never raise.

    Both functions used ``line.split("Name: ")[1]``, which raised an
    IndexError on metadata lines without the space after the colon
    (``Name:pypa``), crashing best-effort package-name discovery for local
    directories and archives.
    """

    def test_name_with_space(self):
        assert parse_metadata_file("Metadata-Version: 2.1\nName: pypa\n") == "pypa"

    def test_name_without_space(self):
        assert parse_metadata_file("Metadata-Version: 2.1\nName:pypa\n") == "pypa"

    def test_empty_name_value_returns_none(self):
        assert parse_metadata_file("Name:\nVersion: 1.0\n") is None

    def test_missing_name_returns_none(self):
        assert parse_metadata_file("Version: 1.0\n") is None

    def test_pkginfo_name_without_space(self):
        assert parse_pkginfo_file("Name:no-space\nVersion: 1.0\n") == "no-space"

    def test_name_header_case_insensitive(self):
        # Core metadata headers are email headers: field names are
        # case-insensitive, so a lowercase ``name:`` still names the project.
        assert parse_metadata_file("Metadata-Version: 2.1\nname: mypkg\n") == "mypkg"
        assert parse_pkginfo_file("NAME: mypkg\nVersion: 1.0\n") == "mypkg"

    def test_name_in_description_body_is_not_a_header(self):
        # Everything after the first blank line is the long description;
        # a ``Name:`` line there must not be taken as the project name.
        content = "Metadata-Version: 2.1\nVersion: 1.0\n\nName: not-a-header\n"
        assert parse_metadata_file(content) is None

    def test_whitespace_only_line_continues_folded_header(self):
        # A whitespace-only line can continue a folded header; only a
        # genuinely empty line ends the header block, so a later ``Name:``
        # header is still found.
        content = (
            "Metadata-Version: 2.1\n"
            "Description: example\n"
            "        \n"
            "        more\n"
            "Name: actual\n"
            "Version: 1.0\n"
        )
        assert parse_metadata_file(content) == "actual"


class TestInstallReqFromPipfileVcsExtras:
    """A Pipfile VCS entry that carries ``extras`` must not glue the extras
    onto the VCS URL.

    ``install_req_from_pipfile`` builds the PEP 508 direct-reference form
    ``name[extras] @ <vcs_url>@<ref>`` itself, so appending the extras a
    second time to the raw URL produces ``...@<ref>[extra]`` — pip then
    treats ``<ref>[extra]`` as the VCS revision, and ``git checkout`` of
    that revision fails (brackets are invalid in git refnames).
    """

    def _build(self, pipfile_entry):
        from pipenv.utils.dependencies import install_req_from_pipfile

        return install_req_from_pipfile("requests", pipfile_entry)

    def test_vcs_with_ref_and_extras_keeps_extras_off_url(self):
        _install_req, _markers, req_str = self._build(
            {
                "git": "https://github.com/psf/requests.git",
                "ref": "v2.31.0",
                "extras": ["socks"],
            }
        )
        assert req_str == (
            "requests[socks] @ git+https://github.com/psf/requests.git@v2.31.0"
        )

    def test_vcs_with_ref_and_extras_link_has_clean_revision(self):
        from pipenv.utils.dependencies import get_vcs_backend

        install_req, _markers, _req_str = self._build(
            {
                "git": "https://github.com/psf/requests.git",
                "ref": "v2.31.0",
                "extras": ["socks"],
            }
        )
        url, rev, _auth = get_vcs_backend("git").get_url_rev_and_auth(
            install_req.link.url
        )
        assert url == "https://github.com/psf/requests.git"
        assert rev == "v2.31.0"

    def test_vcs_without_extras_with_ref_unchanged(self):
        _install_req, _markers, req_str = self._build(
            {"git": "https://github.com/psf/requests.git", "ref": "v2.31.0"}
        )
        assert req_str == ("requests @ git+https://github.com/psf/requests.git@v2.31.0")


class TestNameDiscoveryParsersMalformedInput:
    """The name-discovery parsers feed ``determine_package_name`` (best-effort,
    contract: return None when the name cannot be determined).  Malformed
    input files must not raise — ``determine_package_name`` only guards
    PermissionError, so any parser exception aborts ``pipenv install ./dir``.
    """

    def _setup(self, content):
        from pipenv.utils.dependencies import parse_setup_file

        return parse_setup_file(content)

    def _cfg(self, content):
        from pipenv.utils.dependencies import parse_cfg_file

        return parse_cfg_file(content)

    def _toml(self, content):
        from pipenv.utils.dependencies import parse_toml_file

        return parse_toml_file(content)

    # --- valid input still works (guards against over-broad try/except) ---

    def test_valid_setup_py(self):
        assert self._setup("NAME = 'mypkg'\nsetup(name=NAME)\n") == "mypkg"

    def test_setup_py_about_dict_literal(self):
        content = "about = {'__title__': 'mypkg'}\nsetup(name=about['__title__'])\n"
        assert self._setup(content) == "mypkg"

    def test_setup_py_about_subscript_assignment(self):
        content = (
            "about = {}\nabout['__title__'] = 'mypkg'\nsetup(name=about['__title__'])\n"
        )
        assert self._setup(content) == "mypkg"

    @pytest.mark.parametrize(
        ("change", "expected"),
        [
            ("metadata.update(name='new')", "new"),
            ("metadata.update({'name': 'new'})", "new"),
            ("metadata.update(version='1.0')", "old"),
            ("metadata.update(name=get_name())", None),
            ("metadata.update(runtime_values)", None),
            ("metadata['name'] = get_name()", None),
            ("metadata = load_metadata()", None),
            ("metadata.clear()", None),
            ("metadata.pop('name')", None),
            ("metadata.pop('version', None)", "old"),
            ("metadata |= other", None),
            ("metadata.update(**other)", None),
            ("del metadata['name']", None),
            ("metadata.update(name='new')\nmetadata['name'] = 'last'", "last"),
        ],
    )
    def test_setup_py_metadata_changes(self, change, expected):
        content = (
            f"metadata = {{'name': 'old'}}\n{change}\nsetup(name=metadata['name'])\n"
        )
        assert self._setup(content) == expected

    def test_setup_py_ignores_later_assignment(self):
        content = (
            "metadata = {'name': 'old'}\n"
            "setup(name=metadata['name'])\n"
            "metadata['name'] = 'later'\n"
        )
        assert self._setup(content) == "old"

    def test_setup_py_exec_filled_about_is_undetermined_not_key(self):
        # The requests-style about dict is filled by exec() at runtime; the
        # literal key must not be reported as the package name.
        content = (
            "about = {}\n"
            "with open('__version__.py') as f:\n"
            "    exec(f.read(), about)\n"
            "setup(name=about['__title__'])\n"
        )
        assert self._setup(content) is None

    def test_valid_cfg(self):
        assert self._cfg("[metadata]\nname = mypkg\n") == "mypkg"

    def test_valid_toml_project(self):
        assert self._toml('[project]\nname = "mypkg"\n') == "mypkg"

    # --- malformed input must return None, not raise ---

    def test_setup_py_syntax_error_returns_none(self):
        assert self._setup("def broken(\n") is None

    def test_cfg_duplicate_option_returns_none(self):
        assert self._cfg("[metadata]\nname = a\nname = b\n") is None

    def test_cfg_missing_section_header_returns_none(self):
        assert self._cfg("name = mypkg\n") is None

    def test_toml_decode_error_returns_none(self):
        assert self._toml("not [valid") is None

    def test_toml_poetry_without_name_returns_none(self):
        content = '[tool.poetry]\npackages = [{include = "mylib"}]\n'
        assert self._toml(content) is None

    @pytest.mark.parametrize(
        "content",
        [
            "project = 1",
            'project = ["name"]',
            "[project]\nname = 123",
            "tool = false",
            '[tool]\npoetry = "mylib"',
            '[tool.poetry]\nname = ["mylib"]',
        ],
    )
    def test_toml_invalid_metadata_shape_returns_none(self, content):
        assert self._toml(content) is None

    def test_toml_invalid_project_name_can_use_poetry_name(self):
        content = '[project]\nname = 123\n[tool.poetry]\nname = "mylib"\n'
        assert self._toml(content) == "mylib"

    def test_setup_py_annotated_name_assignment(self):
        content = "NAME: str = 'mypkg'\nsetup(name=NAME)\n"
        assert self._setup(content) == "mypkg"

    def test_setup_py_bare_annotation_keeps_earlier_name(self):
        content = "NAME = 'mypkg'\nNAME: str\nsetup(name=NAME)\n"
        assert self._setup(content) == "mypkg"

    def test_setup_py_nested_annotated_assignment_keeps_lexical_scope(self):
        # An annotated assignment inside a function or class body binds in
        # that scope, not at module level, so it must not replace the
        # module-level name setup() reads.
        content = (
            "NAME = 'actual'\n"
            "def helper():\n"
            "    NAME: str = 'unrelated'\n"
            "setup(name=NAME)\n"
        )
        assert self._setup(content) == "actual"
        content = (
            "NAME = 'actual'\n"
            "class Helper:\n"
            "    NAME: str = 'unrelated'\n"
            "setup(name=NAME)\n"
        )
        assert self._setup(content) == "actual"

    def test_setup_py_nested_setup_call_keeps_lexical_scope(self):
        # A setup() call inside a helper that never runs is not the
        # module-level call, and must not resolve its name against the
        # module bindings ahead of the real module-level setup().
        content = (
            'NAME: str = "example"\n'
            "\n"
            "def helper():\n"
            '    NAME: str = "helper"\n'
            "    setup(name=NAME)\n"
            "\n"
            'setup(name="actual")\n'
        )
        assert self._setup(content) == "actual"

    def test_setup_py_called_helper_setup_call(self):
        # A setup() call inside a helper the script actually invokes (the
        # common main() layout) is the project's setup call, even though it
        # is not at module level.
        content = (
            "from setuptools import setup\n"
            "\n"
            "def main():\n"
            '    setup(name="actual")\n'
            "\n"
            'if __name__ == "__main__":\n'
            "    main()\n"
        )
        assert self._setup(content) == "actual"

    def test_setup_py_module_setup_takes_precedence_over_called_helper(self):
        content = (
            'def main():\n    setup(name="helper")\n\nmain()\nsetup(name="actual")\n'
        )
        assert self._setup(content) == "actual"

    def test_setup_py_called_helper_name_resolution_scope(self):
        # The helper reads module bindings it does not shadow, and its own
        # local bindings where it does.
        content = 'NAME = "actual"\ndef main():\n    setup(name=NAME)\nmain()\n'
        assert self._setup(content) == "actual"
        content = (
            'NAME = "module"\n'
            "def main():\n"
            '    NAME = "actual"\n'
            "    setup(name=NAME)\n"
            "main()\n"
        )
        assert self._setup(content) == "actual"

    def test_setup_py_module_helper_ignores_caller_locals(self):
        # A module-level helper's free names resolve in the module
        # namespace, not in the calling function's locals.
        content = (
            "from setuptools import setup\n"
            'NAME = "actual"\n'
            "def publish():\n"
            "    setup(name=NAME)\n"
            "def main():\n"
            '    NAME = "wrong"\n'
            "    publish()\n"
            "main()\n"
        )
        assert self._setup(content) == "actual"

    def test_setup_py_default_argument_captured_at_definition(self):
        # Defaults are evaluated when the function is defined, so a later
        # module reassignment does not change what the default captured.
        content = (
            "from setuptools import setup\n"
            'NAME = "actual"\n'
            "def main(NAME=NAME):\n"
            "    setup(name=NAME)\n"
            'NAME = "wrong"\n'
            "main()\n"
        )
        assert self._setup(content) == "actual"

    @pytest.mark.parametrize(
        ("signature", "argument", "expected"),
        [
            ("NAME=NAME", "", "actual"),
            ("*, NAME=about['name']", "", "actual"),
            ("NAME=NAME", "NAME", "later"),
            ("NAME=NAME", "NAME=NAME", "later"),
        ],
    )
    def test_setup_py_nested_helper_default(self, signature, argument, expected):
        content = (
            "def main(NAME):\n"
            "    about = {'name': 'actual'}\n"
            f"    def publish({signature}):\n"
            "        setup(name=NAME)\n"
            "    NAME = 'later'\n"
            "    about['name'] = 'later'\n"
            f"    publish({argument})\n"
            "main('actual')\n"
        )
        assert self._setup(content) == expected

    def test_setup_py_unpacked_keyword_overrides_default(self):
        content = (
            "from setuptools import setup\n"
            'def main(name="default"):\n'
            "    setup(name=name)\n"
            'main(**{"name": "real"})\n'
        )
        assert self._setup(content) == "real"

    def test_setup_py_unknown_unpacked_keywords_return_none(self):
        # An unknown mapping could override the default, so the name is
        # undetermined rather than the default value.
        content = (
            "from setuptools import setup\n"
            'def main(name="default"):\n'
            "    setup(name=name)\n"
            "main(**OPTS)\n"
        )
        assert self._setup(content) is None

    def test_cfg_interpolation_error_returns_none(self):
        # A literal ``%`` in the value makes configparser interpolation
        # raise on access; best-effort discovery must return None.
        assert self._cfg("[metadata]\nname = 100%pkg\n") is None

    def test_non_utf8_metadata_still_yields_name(self):
        # Older sdists carry latin-1 bytes in the description; decoding
        # must not abort name discovery when the Name header is ASCII.
        import io

        from pipenv.utils.dependencies import find_package_name_from_filename

        content = b"Metadata-Version: 2.1\nName: mypkg\n\ncaf\xe9\n"
        assert find_package_name_from_filename("METADATA", io.BytesIO(content)) == "mypkg"

    @pytest.mark.parametrize(
        ("filename", "content"),
        [
            ("METADATA", b"Name: caf\xe9\n"),
            ("PKG-INFO", b"Name: caf\xe9\n"),
            ("setup.cfg", b"[metadata]\nname = caf\xe9\n"),
            ("pyproject.toml", b'[project]\nname = "caf\xe9"\n'),
        ],
    )
    def test_non_utf8_bytes_in_name_return_none(self, filename, content):
        # Tolerant decoding must not turn invalid bytes inside the name
        # itself into a replacement-character dependency key.
        import io

        from pipenv.utils.dependencies import find_package_name_from_filename

        assert find_package_name_from_filename(filename, io.BytesIO(content)) is None


def test_prepare_constraint_file_drops_cache_dir_value(tmp_path):
    cache_dir = "/home/Testin'User/.cache/pipenv"
    path = prepare_constraint_file(
        ["six==1.16.0"],
        directory=str(tmp_path),
        sources=[{"name": "pypi", "url": "https://pypi.org/simple", "verify_ssl": True}],
        pip_args=[
            "-i",
            "https://pypi.org/simple",
            "--cache-dir",
            cache_dir,
            "--pre",
            "--cache-dir=/other/cache",
            "--no-build-isolation",
        ],
    )
    with open(path) as f:
        lines = f.read().splitlines()

    assert lines[0] == "-i https://pypi.org/simple"
    assert "--pre" in lines
    assert "six==1.16.0" in lines
    assert not any("cache" in line for line in lines)
    assert not any("build-isolation" in line for line in lines)
    for line in lines:
        shlex.split(line)


def test_translate_markers_strips_extra_clause_and_preserves_sibling_conditions():
    entry = {
        "version": "==1.0.0",
        "markers": "sys_platform == 'win32' and extra == 'socks'",
    }

    assert translate_markers(entry) == {
        "version": "==1.0.0",
        "markers": "sys_platform == 'win32'",
    }


def test_translate_markers_preserves_non_extra_marker_literal_containing_extra():
    entry = {
        "version": "==1.0.0",
        "markers": "platform_release != '5.15-extra'",
    }

    assert translate_markers(entry) == {
        "version": "==1.0.0",
        "markers": "platform_release != '5.15-extra'",
    }


@pytest.mark.parametrize(
    "marker, expected",
    [
        ("python_version < '3.8' or extra == 'socks'", None),
        ("extra == 'socks' or python_version < '3.8'", None),
        (
            "sys_platform == 'win32' and (python_version < '3.8' or extra == 'socks')",
            "sys_platform == 'win32'",
        ),
        (
            "python_version < '3.8' or sys_platform == 'win32' and extra == 'socks'",
            "python_version < '3.8' or sys_platform == 'win32'",
        ),
        ("platform_release == 'extra'", "platform_release == 'extra'"),
    ],
)
def test_translate_markers_treats_extra_clause_as_met(marker, expected):
    entry = {"version": "==1.0.0", "markers": marker}

    assert translate_markers(entry).get("markers") == expected


def test_translate_markers_omits_bare_extra_clause():
    entry = {"version": "==1.0.0", "markers": "extra == 'socks'"}

    assert translate_markers(entry) == {"version": "==1.0.0"}


def test_translate_markers_keeps_os_name_shorthand():
    entry = {"version": "==1.0.0", "os_name": "== 'nt'"}

    assert translate_markers(entry) == {
        "version": "==1.0.0",
        "markers": "os_name == 'nt'",
    }


def test_translate_markers_merges_os_name_shorthand_with_markers():
    entry = {
        "version": "==1.0.0",
        "markers": "python_version >= '3.10'",
        "os_name": "== 'nt'",
    }

    marker = Marker(translate_markers(entry)["markers"])
    assert marker.evaluate({"os_name": "nt", "python_version": "3.12"})
    assert not marker.evaluate({"os_name": "posix", "python_version": "3.12"})
    assert not marker.evaluate({"os_name": "nt", "python_version": "3.9"})


def test_dependency_as_pip_install_line_keeps_os_name_shorthand_marker():
    from pipenv.utils.dependencies import dependency_as_pip_install_line

    line = dependency_as_pip_install_line(
        "six",
        {"version": "==1.17.0", "os_name": "== 'nt'"},
        include_hashes=False,
        include_markers=True,
        include_index=False,
        indexes=[],
    )

    assert line == "six==1.17.0; os_name == 'nt'"


@pytest.mark.parametrize(
    "entry",
    [
        {
            "version": "*",
            "markers": "sys_platform == 'linux' or sys_platform == 'darwin'",
            "python_version": ">= '3.12'",
        },
        {
            "version": "*",
            "markers": "(sys_platform == 'linux' or sys_platform == 'darwin')",
            "python_version": ">= '3.12'",
        },
    ],
)
def test_translate_markers_groups_or_before_joining_shorthand_keys(entry):
    marker = Marker(translate_markers(entry)["markers"])

    def matches(platform, python):
        return marker.evaluate({"sys_platform": platform, "python_version": python})

    assert not matches("linux", "3.11")
    assert not matches("darwin", "3.11")
    assert matches("linux", "3.12")
    assert matches("darwin", "3.12")
    assert not matches("win32", "3.12")


@pytest.mark.parametrize(
    "line, expected",
    [
        ("-e ./my pkg", '-e "./my pkg"'),
        ("--editable C:/Users/First Last/pkg", '--editable "C:/Users/First Last/pkg"'),
        ("-e ./pkg", "-e ./pkg"),
        ('-e "./my pkg"', '-e "./my pkg"'),
        ("./my pkg", "./my pkg"),
        (
            "requests==2.0; python_version >= '3.8'",
            "requests==2.0; python_version >= '3.8'",
        ),
    ],
)
def test_quote_editable_line_for_requirements_file(line, expected):
    assert quote_editable_line_for_requirements_file(line) == expected


@pytest.mark.parametrize(
    "target, marker_suffix",
    [
        ("./my pkg", "; python_version >= '3.8'"),
        ("./my pkg", " ; python_version >= '3.8'"),
        ("./pkg", "; python_version >= '3.8'"),
        ("./my pkg;sub dir", ""),
        ("./my pkg; sub dir", " ; platform_version == 'one;two'"),
        ("C:\\Users\\First Last\\pkg\\", ""),
        ("\\\\server\\my share\\pkg\\", ""),
        ('./my "pkg"', ""),
        ("./O'Brien", ""),
        ('./my"pkg"', " ; python_version >= '3.8'"),
        (r"C:\Users\Dev\pkg", ""),
    ],
)
def test_quoted_editable_line_preserves_target_for_pip(target, marker_suffix):
    line = quote_editable_line_for_requirements_file(f"-e {target}{marker_suffix}")
    _, options = get_line_parser(None)(line)
    assert options.editables == [target]
    if marker_suffix:
        assert line.endswith(f" {marker_suffix.lstrip()}")


def test_prepare_constraint_file_quotes_editable_path_with_space(tmp_path):
    """pip shlex-splits the option part of a requirements line, so an
    editable path containing a space must be quoted or pip reads ``-e ./my``."""
    path = prepare_constraint_file(
        ["-e ./my pkg", "six==1.16.0"], directory=str(tmp_path)
    )
    with open(path) as f:
        lines = f.read().splitlines()
    assert '-e "./my pkg"' in lines
    assert "six==1.16.0" in lines


def _raise_in_python_version(path):
    with HackedPythonVersion(path):
        raise ValueError("boom")


class TestHackedPythonVersion:
    """PIP_PYTHON_PATH must be scoped to the ``with`` block."""

    def test_exit_unsets_var_when_unset_on_entry(self, monkeypatch):
        monkeypatch.delenv("PIP_PYTHON_PATH", raising=False)
        with HackedPythonVersion("/path/to/python"):
            assert os.environ["PIP_PYTHON_PATH"] == "/path/to/python"
        assert "PIP_PYTHON_PATH" not in os.environ

    def test_exit_restores_prior_value(self, monkeypatch):
        monkeypatch.setenv("PIP_PYTHON_PATH", "/prior/python")
        with HackedPythonVersion("/new/python"):
            assert os.environ["PIP_PYTHON_PATH"] == "/new/python"
        assert os.environ["PIP_PYTHON_PATH"] == "/prior/python"

    def test_exception_inside_with_restores_prior_value(self, monkeypatch):
        monkeypatch.setenv("PIP_PYTHON_PATH", "/prior/python")
        with pytest.raises(ValueError, match="boom"):
            _raise_in_python_version("/new/python")
        assert os.environ["PIP_PYTHON_PATH"] == "/prior/python"

    def test_exception_inside_with_unsets_var_when_unset_on_entry(self, monkeypatch):
        monkeypatch.delenv("PIP_PYTHON_PATH", raising=False)
        with pytest.raises(ValueError, match="boom"):
            _raise_in_python_version("/new/python")
        assert "PIP_PYTHON_PATH" not in os.environ

    def test_falsy_python_path_is_noop_and_preserves_existing_var(self, monkeypatch):
        monkeypatch.setenv("PIP_PYTHON_PATH", "/existing/python")
        with HackedPythonVersion(None):
            assert os.environ["PIP_PYTHON_PATH"] == "/existing/python"
        assert os.environ["PIP_PYTHON_PATH"] == "/existing/python"

    def test_falsy_python_path_is_noop_and_stays_unset(self, monkeypatch):
        monkeypatch.delenv("PIP_PYTHON_PATH", raising=False)
        with HackedPythonVersion(""):
            assert "PIP_PYTHON_PATH" not in os.environ
        assert "PIP_PYTHON_PATH" not in os.environ

    def test_falsy_python_path_exit_is_noop_even_with_exception(self, monkeypatch):
        monkeypatch.setenv("PIP_PYTHON_PATH", "/existing/python")
        with pytest.raises(ValueError, match="boom"):
            _raise_in_python_version(None)
        assert os.environ["PIP_PYTHON_PATH"] == "/existing/python"

    def test_restore_same_value_case(self, monkeypatch):
        monkeypatch.setenv("PIP_PYTHON_PATH", "/same/python")
        with HackedPythonVersion("/same/python"):
            assert os.environ["PIP_PYTHON_PATH"] == "/same/python"
        assert os.environ["PIP_PYTHON_PATH"] == "/same/python"

    def test_exit_returns_falsy(self, monkeypatch):
        monkeypatch.delenv("PIP_PYTHON_PATH", raising=False)
        ctx = HackedPythonVersion("/path/to/python")
        ctx.__enter__()
        assert not ctx.__exit__(None, None, None)

    def test_falsy_path_exit_returns_falsy(self, monkeypatch):
        monkeypatch.setenv("PIP_PYTHON_PATH", "/existing/python")
        ctx = HackedPythonVersion(None)
        ctx.__enter__()
        assert not ctx.__exit__(None, None, None)
        assert os.environ["PIP_PYTHON_PATH"] == "/existing/python"


@pytest.mark.parametrize(
    "markers",
    [
        None,
        "python_version >= '3.8'",
        "'dev' in dependency_groups",
        "('dev' in dependency_groups) and (python_version >= '3.8')",
    ],
)
def test_pip_args_survive_hashed_archive_install_line(markers):
    """An unnamed archive is matched to its lock entry by its install line.

    That line carries the locked hashes (and markers), so the match must still
    find the entry's package-specific ``pip_args``.
    """
    from pipenv.routines.install import _pip_args_for_dependency
    from pipenv.utils.locking import Lockfile

    entry = {
        "file": "https://example.com/demo-1.0.tar.gz",
        "hashes": ["sha256:" + "0" * 64],
        "pip_args": ["--config-settings", "demo=1"],
    }
    if markers:
        entry["markers"] = markers
    section = {"demo": entry}
    lockfile = Lockfile(
        lockfile={"default": section, "develop": {}, "_meta": {}},
        projectfile=MagicMock(),
    )

    ((dependency, pip_line),) = lockfile.get_requirements(categories=["default"])

    assert "--hash=sha256:" in pip_line
    assert _pip_args_for_dependency(dependency, section, pip_line) == (
        "--config-settings",
        "demo=1",
    )


@pytest.mark.parametrize(
    "line, requirement, marker",
    [
        ("torch==2.1.0+cu118", "torch==2.1.0+cu118", None),
        ("torch===2.1.0+cu118", "torch===2.1.0+cu118", None),
        ("torch[opt]!=2.0.0+cpu,>=2", "torch[opt]!=2.0.0+cpu,>=2", None),
        (
            "torch==2.1.0+cu118 ; sys_platform == 'linux'",
            "torch==2.1.0+cu118",
            'sys_platform == "linux"',
        ),
        (
            "torch==2.1.0+cu118 -i https://example.com/a+b/simple",
            "torch==2.1.0+cu118",
            None,
        ),
    ],
)
def test_expansive_install_req_keeps_local_version_and_marker(line, requirement, marker):
    """Everything after a "+" used to be cut off, the marker included."""
    install_req, _ = expansive_install_req_from_line(line)

    assert install_req.req == Requirement(requirement)
    assert (str(install_req.markers) if install_req.markers else None) == marker


def test_expansive_install_req_keeps_vcs_link_without_spaces():
    """ "name@git+https://..." used to be cut to "name@git"."""
    install_req, _ = expansive_install_req_from_line(
        "six@git+https://github.com/benjaminp/six.git@1.16.0"
    )

    assert install_req.name == "six"
    assert install_req.link.url == "git+https://github.com/benjaminp/six.git@1.16.0"
