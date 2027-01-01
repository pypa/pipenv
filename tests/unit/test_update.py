"""Unit tests for pipenv.routines.update helpers."""

import json
import tomllib
from unittest.mock import MagicMock, patch

import pytest

from pipenv.routines.context import RoutineContext
from pipenv.routines.update import (
    _clean_unused_dependencies,
    _detect_conflicts,
    _find_additional_categories,
    _prepare_categories,
    _process_package_args,
    _requirement_name,
    _resolve_and_update_lockfile,
    do_update,
    get_reverse_dependencies,
    upgrade,
)
from pipenv.utils.manifest_edits import EditTarget
from pipenv.utils.project_formats import read_manifest


def _make_project(verbose=False):
    """Return a minimal project mock."""
    project = MagicMock()
    project.s.is_verbose.return_value = verbose
    return project


# ---------------------------------------------------------------------------
# _clean_unused_dependencies
# ---------------------------------------------------------------------------


def test_clean_unused_deps_removes_unused_package():
    """Packages absent from full_lock_resolution are removed from the lockfile."""
    project = _make_project()
    lockfile = {
        "default": {
            "django": {"version": "==4.2.7"},
            "sqlparse": {"version": "==0.4.4"},
            "pytz": {"version": "==2023.3"},  # no longer needed by django 4.2.7
        }
    }
    original_lockfile = {
        "default": {
            "django": {"version": "==3.2.10"},
            "sqlparse": {"version": "==0.4.4"},
            "pytz": {"version": "==2023.3"},
        }
    }
    full_lock_resolution = {
        "django": {"version": "==4.2.7"},
        "sqlparse": {"version": "==0.4.4"},
        # pytz is NOT here – it's no longer a transitive dep
    }

    _clean_unused_dependencies(
        project, lockfile, "default", full_lock_resolution, original_lockfile
    )

    assert "pytz" not in lockfile["default"]
    assert "django" in lockfile["default"]
    assert "sqlparse" in lockfile["default"]


def test_clean_unused_deps_keeps_packages_still_needed():
    """Packages present in full_lock_resolution are NOT removed."""
    project = _make_project()
    lockfile = {
        "default": {
            "requests": {"version": "==2.31.0"},
            "urllib3": {"version": "==2.0.0"},
        }
    }
    original_lockfile = {
        "default": {
            "requests": {"version": "==2.28.0"},
            "urllib3": {"version": "==1.26.0"},
        }
    }
    full_lock_resolution = {
        "requests": {"version": "==2.31.0"},
        "urllib3": {"version": "==2.0.0"},
    }

    _clean_unused_dependencies(
        project, lockfile, "default", full_lock_resolution, original_lockfile
    )

    assert "requests" in lockfile["default"]
    assert "urllib3" in lockfile["default"]


def test_clean_unused_deps_noop_when_category_missing_from_lockfile():
    """Returns immediately when category is not present in current lockfile."""
    project = _make_project()
    lockfile = {}  # no "default" key
    original_lockfile = {"default": {"pytz": {"version": "==2023.3"}}}
    full_lock_resolution = {}

    # Should not raise; lockfile is unchanged
    _clean_unused_dependencies(
        project, lockfile, "default", full_lock_resolution, original_lockfile
    )

    assert lockfile == {}


def test_clean_unused_deps_noop_when_category_missing_from_original():
    """Returns immediately when category is not present in original_lockfile."""
    project = _make_project()
    lockfile = {"default": {"django": {"version": "==4.2.7"}}}
    original_lockfile = {}  # no "default" key
    full_lock_resolution = {"django": {"version": "==4.2.7"}}

    _clean_unused_dependencies(
        project, lockfile, "default", full_lock_resolution, original_lockfile
    )

    # lockfile is unchanged
    assert "django" in lockfile["default"]


def test_clean_unused_deps_noop_when_full_resolution_is_empty():
    """Returns immediately when full_lock_resolution is empty (resolution failure guard).

    Without this guard an empty resolution would cause all packages to be
    incorrectly treated as unused and deleted.
    """
    project = _make_project()
    lockfile = {
        "default": {
            "django": {"version": "==4.2.7"},
            "sqlparse": {"version": "==0.4.4"},
        }
    }
    original_lockfile = {
        "default": {
            "django": {"version": "==3.2.10"},
            "sqlparse": {"version": "==0.4.4"},
        }
    }
    full_lock_resolution = {}  # empty – simulates a failed resolution

    _clean_unused_dependencies(
        project, lockfile, "default", full_lock_resolution, original_lockfile
    )

    # Nothing should have been removed
    assert "django" in lockfile["default"]
    assert "sqlparse" in lockfile["default"]


# ---------------------------------------------------------------------------
# _clean_unused_dependencies – reverse_deps integration (issue #6575)
# ---------------------------------------------------------------------------


def test_clean_unused_deps_preserves_dep_of_pinned_package():
    """Regression test for #6575.

    When a requiring package (e.g. google-auth) was NOT upgraded its version
    in the lockfile is identical to the original.  full_lock_resolution was
    computed against the *latest* versions so it may resolve google-auth to a
    newer release that no longer needs cachetools/rsa.  Those transitive deps
    must be kept because the lockfile still pins the old google-auth that
    needs them.
    """
    project = _make_project()
    # google-auth stays at 2.43.0 – it was not part of this upgrade
    lockfile = {
        "default": {
            "google-auth": {"version": "==2.43.0"},
            "cachetools": {"version": "==6.2.2"},
            "rsa": {"version": "==4.9.1"},
            # requests was the target of the upgrade and is already updated
            "requests": {"version": "==2.31.0"},
        }
    }
    original_lockfile = {
        "default": {
            "google-auth": {"version": "==2.43.0"},
            "cachetools": {"version": "==6.2.2"},
            "rsa": {"version": "==4.9.1"},
            "requests": {"version": "==2.28.0"},
        }
    }
    # full_lock_resolution resolved google-auth to 2.49.1 which no longer
    # needs cachetools or rsa – so they are absent from this dict.
    full_lock_resolution = {
        "google-auth": {"version": "==2.49.1"},
        "requests": {"version": "==2.31.0"},
    }
    # Reverse map: cachetools and rsa are required by google-auth
    reverse_deps = {
        "cachetools": {("google-auth", ">=2.0.0,<3.0.0")},
        "rsa": {("google-auth", ">=4.0.0")},
    }

    _clean_unused_dependencies(
        project,
        lockfile,
        "default",
        full_lock_resolution,
        original_lockfile,
        reverse_deps,
    )

    # google-auth is still at 2.43.0 in the lockfile (unchanged), so its
    # transitive deps must be preserved.
    assert "cachetools" in lockfile["default"], "cachetools should not be removed"
    assert "rsa" in lockfile["default"], "rsa should not be removed"
    assert "requests" in lockfile["default"]
    assert "google-auth" in lockfile["default"]


def test_clean_unused_deps_removes_dep_when_requiring_package_was_upgraded():
    """Transitive dep IS removable once its requiring package was upgraded.

    When google-auth is updated from 2.43.0 → 2.49.1 (version changed in the
    lockfile), the old transitive deps cachetools/rsa are genuinely unused and
    should be cleaned up.
    """
    project = _make_project()
    # google-auth was upgraded to 2.49.1 in this upgrade cycle
    lockfile = {
        "default": {
            "google-auth": {"version": "==2.49.1"},
            "cachetools": {"version": "==6.2.2"},
            "rsa": {"version": "==4.9.1"},
        }
    }
    original_lockfile = {
        "default": {
            "google-auth": {"version": "==2.43.0"},
            "cachetools": {"version": "==6.2.2"},
            "rsa": {"version": "==4.9.1"},
        }
    }
    # latest resolution also has google-auth 2.49.1 without cachetools/rsa
    full_lock_resolution = {
        "google-auth": {"version": "==2.49.1"},
    }
    reverse_deps = {
        "cachetools": {("google-auth", ">=2.0.0,<3.0.0")},
        "rsa": {("google-auth", ">=4.0.0")},
    }

    _clean_unused_dependencies(
        project,
        lockfile,
        "default",
        full_lock_resolution,
        original_lockfile,
        reverse_deps,
    )

    # google-auth version changed → its old deps should be removed
    assert "cachetools" not in lockfile["default"], "cachetools should be removed"
    assert "rsa" not in lockfile["default"], "rsa should be removed"
    assert "google-auth" in lockfile["default"]


def test_clean_unused_deps_without_reverse_deps_behaves_as_before():
    """Omitting reverse_deps (None) falls back to the original behaviour."""
    project = _make_project()
    lockfile = {
        "default": {
            "google-auth": {"version": "==2.43.0"},
            "cachetools": {"version": "==6.2.2"},
        }
    }
    original_lockfile = {
        "default": {
            "google-auth": {"version": "==2.43.0"},
            "cachetools": {"version": "==6.2.2"},
        }
    }
    full_lock_resolution = {
        "google-auth": {"version": "==2.49.1"},
        # cachetools absent → was removed in latest resolution
    }

    # No reverse_deps → original logic, cachetools gets removed
    _clean_unused_dependencies(
        project,
        lockfile,
        "default",
        full_lock_resolution,
        original_lockfile,
        # reverse_deps omitted (defaults to None)
    )

    assert "cachetools" not in lockfile["default"]
    assert "google-auth" in lockfile["default"]


def test_clean_unused_deps_verbose_prints_removed_package(capsys):
    """In verbose mode a message is printed for each removed package."""
    project = _make_project(verbose=True)
    lockfile = {
        "default": {
            "pytz": {"version": "==2023.3"},
        }
    }
    original_lockfile = {
        "default": {
            "pytz": {"version": "==2023.3"},
        }
    }
    # Use a non-empty resolution to actually trigger a removal
    full_lock_resolution_with_removal = {"other-pkg": {"version": "==1.0"}}
    _clean_unused_dependencies(
        project,
        lockfile,
        "default",
        full_lock_resolution_with_removal,
        original_lockfile,
    )

    assert "pytz" not in lockfile["default"]
    # project.s.is_verbose() was called and err.print was invoked through the mock
    project.s.is_verbose.assert_called()


# ---------------------------------------------------------------------------
# _process_package_args – cross-category contamination guard (issue #5914)
# ---------------------------------------------------------------------------


def _make_project_with_pipfile(packages_section=None, dev_packages_section=None):
    """Return a project mock pre-configured with fake Pipfile sections."""
    project = MagicMock()
    project.s.is_verbose.return_value = False

    # Map from (package_name, category) -> entry (or None if not present)
    pipfile = {}
    if packages_section:
        for name, entry in packages_section.items():
            pipfile[(name, "packages")] = entry
    if dev_packages_section:
        for name, entry in dev_packages_section.items():
            pipfile[(name, "dev-packages")] = entry

    def fake_get_pipfile_entry(pkg_name, category):
        return pipfile.get((pkg_name, category))

    project.pipfile.get_entry.side_effect = fake_get_pipfile_entry
    project.pipfile.get_package_categories.return_value = ["packages", "dev-packages"]
    project.settings = {}
    return project


def test_process_package_args_does_not_cross_contaminate_categories():
    """Running `upgrade mypy==1.5.1` (no --dev) must not add mypy to [packages]
    when mypy already lives in [dev-packages]. (issue #5914)
    """
    # mypy lives only in [dev-packages]
    project = _make_project_with_pipfile(
        packages_section={},
        dev_packages_section={"mypy": "==1.4.1"},
    )
    project.pipfile.generate_entry.return_value = ("mypy", "mypy", "==1.5.1")

    requested_packages = {"packages": {}}
    explicitly_requested = {"mypy": ["default"]}  # user said no --dev

    with patch("pipenv.routines.update.expansive_install_req_from_line") as mock_irl:
        mock_install_req = MagicMock()
        mock_irl.return_value = (mock_install_req, "mypy==1.5.1")

        _process_package_args(
            project,
            RoutineContext.from_cli(lock_only=False),
            package_args=["mypy==1.5.1"],
            pipfile_category="packages",  # default – no --dev
            index_name=None,
            reverse_deps={},
            explicitly_requested=explicitly_requested,
            category="default",
            has_package_args=True,
            requested_packages=requested_packages,
        )

    # The lockfile resolution dict should be populated…
    assert "mypy" in requested_packages["packages"]
    # …but the Pipfile should NOT have been written to [packages]
    project.pipfile.add_entry.assert_not_called()


def test_process_package_args_writes_to_pipfile_when_package_in_correct_category():
    """When upgrading a package that already lives in [packages], the Pipfile
    entry IS updated. (normal upgrade path)
    """
    project = _make_project_with_pipfile(
        packages_section={"requests": "==2.28.0"},
        dev_packages_section={},
    )
    project.pipfile.generate_entry.return_value = (
        "requests",
        "requests",
        "==2.31.0",
    )

    requested_packages = {"packages": {}}
    explicitly_requested = {"requests": ["default"]}

    with patch("pipenv.routines.update.expansive_install_req_from_line") as mock_irl:
        mock_install_req = MagicMock()
        mock_irl.return_value = (mock_install_req, "requests==2.31.0")

        _process_package_args(
            project,
            RoutineContext.from_cli(lock_only=False),
            package_args=["requests==2.31.0"],
            pipfile_category="packages",
            index_name=None,
            reverse_deps={},
            explicitly_requested=explicitly_requested,
            category="default",
            has_package_args=True,
            requested_packages=requested_packages,
        )

    assert "requests" in requested_packages["packages"]
    project.pipfile.add_entry.assert_called_once_with(
        "requests", "requests", "==2.31.0", category="packages"
    )


@pytest.mark.parametrize("lock_only", [False, True])
@pytest.mark.parametrize(
    "entry",
    [
        "<2.32",
        {"version": "<2.32", "extras": ["socks"]},
        {"version": "*", "index": "private"},
        {"version": "*", "markers": "sys_platform == 'win32'"},
        {"git": "https://github.com/psf/requests.git", "ref": "v2.31.0"},
    ],
)
@pytest.mark.parametrize("package", ["requests", "Requests"])
def test_process_package_args_keeps_pipfile_entry_for_bare_name(
    package, entry, lock_only
):
    """`pipenv upgrade requests` names no version, so the Pipfile entry is used as is."""
    project = _make_project_with_pipfile(packages_section={"requests": entry})
    project.pipfile.generate_entry.return_value = ("requests", "requests", "*")
    requested_packages = {"packages": {}}

    _process_package_args(
        project,
        RoutineContext.from_cli(lock_only=lock_only),
        package_args=[package],
        pipfile_category="packages",
        index_name=None,
        reverse_deps={},
        explicitly_requested={"requests": ["default"]},
        category="default",
        has_package_args=True,
        requested_packages=requested_packages,
    )

    assert requested_packages["packages"] == {"requests": entry}
    project.pipfile.add_entry.assert_not_called()


@pytest.mark.parametrize(
    ("package", "index_name", "entry"),
    [
        ("requests>=2.32", None, ">=2.32"),
        ("requests[socks]", None, {"version": "*", "extras": ["socks"]}),
        ("requests", "private", {"version": "*", "index": "private"}),
    ],
)
def test_process_package_args_writes_an_explicit_request(package, index_name, entry):
    """A specifier, extras or an index in the command replaces the Pipfile entry."""
    project = _make_project_with_pipfile(packages_section={"requests": "<2.32"})
    project.pipfile.generate_entry.return_value = ("requests", "requests", entry)
    requested_packages = {"packages": {}}

    _process_package_args(
        project,
        RoutineContext.from_cli(lock_only=False),
        package_args=[package],
        pipfile_category="packages",
        index_name=index_name,
        reverse_deps={},
        explicitly_requested={"requests": ["default"]},
        category="default",
        has_package_args=True,
        requested_packages=requested_packages,
    )

    assert requested_packages["packages"] == {"requests": entry}
    project.pipfile.add_entry.assert_called_once_with(
        "requests", "requests", entry, category="packages"
    )


@pytest.mark.parametrize("lock_only", [False, True])
@pytest.mark.parametrize(
    ("package", "entry"),
    [
        ("requests[socks]>=2.32", {"version": ">=2.32", "extras": ["socks"]}),
        ("requests @ https://example.org/r.zip", {"file": "https://example.org/r.zip"}),
        (
            "requests @ git+https://github.com/psf/requests@v2.32.5",
            {"git": "https://github.com/psf/requests", "ref": "v2.32.5"},
        ),
    ],
)
def test_process_package_args_pyproject_resolves_the_whole_request(
    tmp_path, package, entry, lock_only
):
    """Without the extras or the URL, other dependencies would be locked."""
    manifest = tmp_path / "pyproject.toml"
    manifest.write_text('[project]\nname = "demo"\ndependencies = []\n')
    project = MagicMock()
    project.pipfile.get_entry.side_effect = lambda name, category: read_manifest(
        tomllib.loads(manifest.read_text())
    )[category].get(name)
    requested_packages = {"packages": {}}

    _process_package_args(
        project,
        RoutineContext.from_cli(lock_only=lock_only),
        package_args=[package],
        pipfile_category="packages",
        index_name=None,
        reverse_deps={},
        explicitly_requested={"requests": ["default"]},
        category="default",
        has_package_args=True,
        requested_packages=requested_packages,
        pyproject_targets=[EditTarget("project")],
        manifest_path=manifest,
    )

    assert requested_packages["packages"] == {"requests": entry}


# ---------------------------------------------------------------------------
# do_update routing – `pipenv update` (no args) must do lock + sync (issue #6672)
# ---------------------------------------------------------------------------


def _do_update_project_mock():
    """Project mock for exercising do_update routing decisions."""
    project = MagicMock()
    project.s.PIPENV_USE_SYSTEM = False
    project.any_lockfile_exists = True
    return project


def test_do_update_no_args_goes_through_do_lock():
    """Regression for gh-6672.

    `pipenv update` with no package arguments must re-resolve every package
    against the Pipfile (documented behavior: ``lock + sync``). The partial
    ``upgrade()`` path only re-resolves Pipfile entries whose locked version
    no longer satisfies the spec, which silently skips picking up newer
    allowed releases (e.g. relaxing ``urllib3 = "<2.7.0"`` to
    ``urllib3 = "*"`` would not bump the locked 2.6.3).
    """
    project = _do_update_project_mock()
    with (
        patch("pipenv.routines.update.do_lock") as mock_lock,
        patch("pipenv.routines.update.upgrade") as mock_upgrade,
        patch("pipenv.routines.update.do_sync") as mock_sync,
        patch("pipenv.routines.update.ensure_project"),
    ):
        do_update(project, RoutineContext.from_cli())

    mock_lock.assert_called_once()
    mock_upgrade.assert_not_called()
    # Lock runs once, then a single sync to install what was locked.
    assert mock_sync.call_count == 1


def test_do_update_with_packages_uses_upgrade_path():
    """`pipenv update <pkg>` keeps the targeted ``upgrade()`` flow."""
    project = _do_update_project_mock()
    with (
        patch("pipenv.routines.update.do_lock") as mock_lock,
        patch("pipenv.routines.update.upgrade") as mock_upgrade,
        patch("pipenv.routines.update.do_sync") as mock_sync,
        patch("pipenv.routines.update.ensure_project"),
    ):
        do_update(project, RoutineContext.from_cli(packages=["requests"]))

    mock_lock.assert_not_called()
    mock_upgrade.assert_called_once()
    # Pre-sync (lockfile already exists) + post-sync.
    assert mock_sync.call_count == 2


def test_do_update_no_args_with_dev_locks_default_and_develop():
    """`pipenv update --dev` (no args) must lock both default and develop."""
    project = _do_update_project_mock()
    with (
        patch("pipenv.routines.update.do_lock") as mock_lock,
        patch("pipenv.routines.update.upgrade"),
        patch("pipenv.routines.update.do_sync"),
        patch("pipenv.routines.update.ensure_project"),
    ):
        do_update(project, RoutineContext.from_cli(dev=True))

    (_, lock_ctx), _ = mock_lock.call_args
    assert list(lock_ctx.package_selection.categories) == ["default", "develop"]


def test_do_update_no_args_default_locks_default_only():
    """`pipenv update` (no args, no --dev) locks the default category only."""
    project = _do_update_project_mock()
    with (
        patch("pipenv.routines.update.do_lock") as mock_lock,
        patch("pipenv.routines.update.upgrade"),
        patch("pipenv.routines.update.do_sync"),
        patch("pipenv.routines.update.ensure_project"),
    ):
        do_update(project, RoutineContext.from_cli())

    (_, lock_ctx), _ = mock_lock.call_args
    assert list(lock_ctx.package_selection.categories) == ["default"]


def test_do_update_outdated_skips_both_lock_and_upgrade():
    """`pipenv update --outdated` routes to do_outdated, not lock/upgrade."""
    project = _do_update_project_mock()
    with (
        patch("pipenv.routines.update.do_lock") as mock_lock,
        patch("pipenv.routines.update.upgrade") as mock_upgrade,
        patch("pipenv.routines.update.do_outdated") as mock_outdated,
        patch("pipenv.routines.update.do_sync"),
        patch("pipenv.routines.update.ensure_project"),
    ):
        do_update(project, RoutineContext.from_cli(dry_run=True))

    mock_lock.assert_not_called()
    mock_upgrade.assert_not_called()
    mock_outdated.assert_called_once()


# ---------------------------------------------------------------------------
# _detect_conflicts / _find_additional_categories / _requirement_name
# ---------------------------------------------------------------------------


def test_detect_conflicts_flags_a_pinned_package_with_extras(capsys):
    """`requests[socks]==2.0` is checked against `requests`, not `requests[socks]`."""
    reverse_deps = {"requests": {("dependent", ">=3")}}

    assert _detect_conflicts(["requests[socks]==2.0"], reverse_deps, {}) is True
    warning = capsys.readouterr().err
    assert "Warning" in warning
    assert "dependent" in warning
    assert "resolver" in warning


def test_detect_conflicts_flags_a_legacy_single_equals_pin():
    reverse_deps = {"requests": {("dependent", ">=3")}}

    assert _detect_conflicts(["requests=2.0"], reverse_deps, {}) is True


def test_detect_conflicts_normalizes_the_package_name():
    reverse_deps = {"my-package": {("dependent", ">=3")}}

    assert _detect_conflicts(["My_Package==2.0"], reverse_deps, {}) is True


@pytest.mark.parametrize("name", ["Foo.Bar", "foo_bar", "foo--bar", "FOO-._Bar"])
def test_conflicts_use_canonical_graph_names(name, capsys):
    reverse_deps = {"foo-bar": {("parent", "<3")}}
    assert _detect_conflicts([f"{name}==2"], reverse_deps, {}) is False
    assert not capsys.readouterr().err
    assert _detect_conflicts([f"{name}==4"], reverse_deps, {}) is True
    assert "parent" in capsys.readouterr().err


def test_detect_conflicts_leaves_ranges_to_the_resolver():
    """A range is not a pinned version: `pkg~=2.1` must not be checked as version 2.1."""
    reverse_deps = {"pkg": {("dependent", ">=2.3")}}

    assert (
        _detect_conflicts(
            ["pkg~=2.1", "pkg>=2", "pkg<=2.0", "pkg!=1.0"], reverse_deps, {}
        )
        is False
    )


def test_find_additional_categories_matches_a_package_with_a_specifier():
    lockfile = {"default": {"requests": {}}, "develop": {"requests": {}}}

    assert _find_additional_categories(["requests>=2"], lockfile, ["default"]) == [
        "develop"
    ]
    assert _find_additional_categories(
        ["requests[socks]~=2.1"], lockfile, ["default"]
    ) == ["develop"]


def test_requirement_name_falls_back_for_non_requirement_arguments():
    assert (
        _requirement_name("git+https://example.com/repo.git#egg=pkg")
        == "git+https://example.com/repo.git#egg=pkg"
    )
    assert _requirement_name("Flask_Login==1.0") == "flask-login"


@pytest.mark.parametrize(
    "arg",
    [
        "git+https://example.org/My_Repo.git#egg=Foo.Bar",
        "-e git+https://example.org/My_Repo.git#egg=Foo.Bar",
        "https://example.org/My_Dist.whl?token=abc==",
    ],
)
def test_update_leaves_direct_arguments_unchanged(arg):
    assert _requirement_name(arg) == arg
    assert not _detect_conflicts([arg], {"foo-bar": {("parent", "<3")}}, {})


def test_update_matches_equivalent_names_in_other_categories():
    lockfile = {"default": {}, "develop": {"foo.bar": {}}}
    assert _requirement_name("Foo.Bar[extra]>=2") == "foo-bar"
    assert _find_additional_categories(["Foo--Bar"], lockfile, ["default"]) == ["develop"]


# ---------------------------------------------------------------------------
# _prepare_categories - every name must become a lockfile section
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "categories, sections",
    [
        (["packages"], ["default"]),
        (["dev-packages"], ["develop"]),
        (["packages", "dev-packages"], ["default", "develop"]),
        (["dev-packages", "packages"], ["default", "develop"]),
        (["packages", "dev-packages", "docs"], ["default", "develop", "docs"]),
        (["docs", "packages"], ["default", "docs"]),
        (["docs", "tests"], ["docs", "tests"]),
        (["default", "packages", "develop"], ["default", "develop"]),
    ],
)
def test_prepare_categories_returns_lockfile_sections(categories, sections):
    requested = list(categories)

    assert _prepare_categories(categories, dev=False, packages=[]) == sections
    assert categories == requested


def test_upgrade_of_all_categories_updates_each_lock_section():
    """``upgrade --all`` passes both built-in Pipfile names.

    ``packages`` used to be left as is, so the lock kept the old default pins
    under the hash of the new Pipfile.
    """
    project = MagicMock()
    project.settings.get.side_effect = lambda key, default=None: default
    project.pipfile.parsed = {
        "packages": {"six": "==1.16.0"},
        "dev-packages": {"iniconfig": "==2.0.0"},
    }
    project.pipfile.get_section.side_effect = project.pipfile.parsed.__getitem__
    project.lockfile.as_dict.side_effect = lambda: {
        "_meta": {},
        "default": {"six": {"version": "==1.15.0"}},
        "develop": {"iniconfig": {"version": "==1.1.1"}},
    }

    def resolve(packages, **kwargs):
        return {name: {"version": version} for name, version in packages.items()}

    with (
        patch("pipenv.routines.update.get_reverse_dependencies", return_value={}),
        patch("pipenv.routines.update.venv_resolve_deps", side_effect=resolve) as solver,
    ):
        upgrade(project, categories=["packages", "dev-packages"])

    (written,), _ = project.lockfile.write.call_args
    del written["_meta"]
    assert written == {
        "default": {"six": {"version": "==1.16.0"}},
        "develop": {"iniconfig": {"version": "==2.0.0"}},
    }
    # The dev packages are resolved against the new default pins.
    dev_calls = [
        c.kwargs
        for c in solver.call_args_list
        if c.kwargs["pipfile_category"] == "dev-packages"
    ]
    assert dev_calls
    for kwargs in dev_calls:
        assert kwargs["resolved_default_deps"] == written["default"]


# ---------------------------------------------------------------------------
# get_modified_pipfile_entries
# ---------------------------------------------------------------------------


def test_get_modified_pipfile_entries_matches_non_normalized_pipfile_names():
    """Pipfile keys that differ from the lockfile only by PEP 503 normalization
    (case, ``_`` vs ``-``) must not be reported as new packages."""
    from pipenv.routines.update import get_modified_pipfile_entries

    project = MagicMock()
    project.pipfile.parsed = {
        "packages": {
            "Django": "==4.2.1",
            "typing_extensions": "*",
            "Foo.Bar": "*",
            "requests": "==2.31.0",
        }
    }
    project.pipfile.get_section.side_effect = lambda name: project.pipfile.parsed[name]
    project.lockfile.as_dict.return_value = {
        "default": {
            "django": {"version": "==4.2.1"},
            "typing-extensions": {"version": "==4.8.0"},
            "foo-bar": {"version": "==2"},
            "requests": {"version": "==2.31.0"},
        }
    }

    modified = get_modified_pipfile_entries(project, ["packages"])

    assert modified["default"] == {}


_GIT = {"git": "https://example.org/pkg.git", "ref": "abc"}


@pytest.mark.parametrize(
    "entry, locked, is_modified",
    [
        # Another source than the locked one.
        ("*", _GIT, True),
        ({"version": "*"}, {"path": "./pkg", "editable": True}, True),
        ("*", {"file": "https://example.org/pkg-1.0.zip"}, True),
        ({"path": "./new"}, {"path": "./old"}, True),
        ({"path": "./pkg"}, _GIT, True),
        ({"path": "./pkg"}, {"version": "==1.0", "index": "pypi"}, True),
        ({"file": "./b.whl"}, {"file": "./a.whl"}, True),
        (
            {"version": "*", "index": "private"},
            {"version": "==1.0", "index": "pypi"},
            True,
        ),
        # The same source.
        (_GIT, _GIT, False),
        ({"path": "./pkg", "editable": True}, {"path": "./pkg", "editable": True}, False),
        ({"file": "./a.whl"}, {"file": "./a.whl"}, False),
        (
            {"version": "*", "index": "private"},
            {"version": "==1.0", "index": "private"},
            False,
        ),
        ("*", {"version": "==1.0", "index": "pypi"}, False),
        ({"version": "*", "index": "pypi"}, {"version": "==1.0"}, False),
        ({"version": "*", "index": "private"}, {"version": "==1.0"}, True),
        # Without an index in the Pipfile, the first source is used.
        ("*", {"version": "==1.0", "index": "private"}, True),
        ({"version": "*"}, {"version": "==1.0", "index": "private"}, True),
        ({"version": "*"}, {"version": "==1.0", "index": "pypi"}, False),
        ({"version": "*"}, {"version": "==1.0"}, False),
        # Another package requires this one from the repository.
        ("*", {**_GIT, "index": "pypi"}, False),
    ],
)
def test_get_modified_pipfile_entries_compares_the_source(entry, locked, is_modified):
    from pipenv.routines.update import get_modified_pipfile_entries

    project = MagicMock()
    project.sources.get_default_index.return_value = {"name": "pypi"}
    project.pipfile.parsed = {"packages": {"pkg": entry}}
    project.pipfile.get_section.side_effect = project.pipfile.parsed.__getitem__
    project.lockfile.as_dict.return_value = {"default": {"pkg": locked}}

    modified = get_modified_pipfile_entries(project, ["packages"])

    assert ("pkg" in modified["default"]) is is_modified


_PRIVATE = {"version": "*", "index": "private"}


@pytest.mark.parametrize(
    "default, dev, locked_default, locked_dev, use_default_constraints, is_modified",
    [
        # The index of the dev entry was removed.
        (None, "*", None, "private", True, True),
        ("*", "*", "pypi", "private", False, True),
        # The lock replaced the dev pin with the one from default.
        ("*", _PRIVATE, "pypi", "pypi", True, False),
        ("*", _PRIVATE, "pypi", "pypi", False, True),
        # The dev entry uses the index that packages names.
        (_PRIVATE, {"version": "*"}, "private", "private", False, False),
        (_PRIVATE, "*", "private", "pypi", False, False),
    ],
)
def test_get_modified_pipfile_entries_compares_the_index_of_dev_packages(
    default, dev, locked_default, locked_dev, use_default_constraints, is_modified
):
    from pipenv.routines.update import get_modified_pipfile_entries

    project = MagicMock()
    project.settings = {"use_default_constraints": use_default_constraints}
    project.sources.get_default_index.return_value = {"name": "pypi"}
    project.pipfile.get_package_categories.return_value = ["packages", "dev-packages"]
    project.pipfile.parsed = {
        "packages": {"Pkg": default} if default else {},
        "dev-packages": {"pkg": dev},
    }
    project.pipfile.get_section.side_effect = project.pipfile.parsed.__getitem__
    project.lockfile.as_dict.return_value = {
        "default": {"pkg": {"version": "==1.0", "index": locked_default}}
        if locked_default
        else {},
        "develop": {"pkg": {"version": "==1.0", "index": locked_dev}},
    }

    modified = get_modified_pipfile_entries(project, ["dev-packages"])

    assert ("pkg" in modified["develop"]) is is_modified


# ---------------------------------------------------------------------------
# get_reverse_dependencies
# ---------------------------------------------------------------------------


def test_get_reverse_dependencies_normalizes_package_names():
    """Installed metadata names must match normalized lockfile names."""
    from pipenv.utils.dependency_tree import PackageDAG

    django = MagicMock(metadata={"Name": "Django"}, requires=[], version="4.2.0")
    cors = MagicMock(
        metadata={"Name": "Django_Cors_Headers"},
        requires=["Django>=4.2"],
        version="4.3.0",
    )
    tree = PackageDAG.from_pkgs([django, cors]).dependents()
    project = _make_project()
    result = MagicMock(returncode=0, stdout=json.dumps(tree))
    with patch("pipenv.routines.update.run_command", return_value=result):
        reverse_deps = get_reverse_dependencies(project)

    assert reverse_deps["django"] == {("django-cors-headers", ">=4.2")}
    assert _detect_conflicts(["Django==4.1"], reverse_deps, {}) is True


def test_update_dotted_name_includes_installed_dependents():
    project = _make_project_with_pipfile(packages_section={"parent": "*"})
    project.pipfile.generate_entry.return_value = ("Foo.Bar", "foo.bar", "==4")
    requested = {"packages": {}}
    _process_package_args(
        project,
        RoutineContext.from_cli(lock_only=True),
        package_args=["Foo.Bar==4"],
        pipfile_category="packages",
        index_name=None,
        reverse_deps={"foo-bar": {("parent", "<3")}},
        explicitly_requested={"foo-bar": ["default"]},
        category="default",
        has_package_args=True,
        requested_packages=requested,
    )
    assert requested["packages"]["parent"] == "*"


def test_update_keeps_dotted_dep_of_unchanged_parent():
    original = {
        "default": {"foo.bar": {"version": "==2"}, "parent.pkg": {"version": "==1"}}
    }
    lockfile = {"default": original["default"].copy()}
    _clean_unused_dependencies(
        _make_project(),
        lockfile,
        "default",
        {"parent.pkg": {"version": "==2"}},
        original,
        {"foo-bar": {("parent-pkg", "<3")}},
    )
    assert lockfile == original


# ---------------------------------------------------------------------------
# _resolve_and_update_lockfile: packages that do not accept a new version
# ---------------------------------------------------------------------------


def _upgrade_new_package(names, closures, reverse_deps, locked, installed=None):
    """Add "new" to a lock of version 1. The full resolution has version 2 of ``names``."""
    resolution = {name: {"version": "==2", "hashes": ["sha256:2"]} for name in names}
    project = _make_project()
    installed = {
        **dict.fromkeys((*locked, "manual"), "1.0"),
        "broken": None,
        **(installed or {}),
    }
    complete = project.pipfile.get_section.return_value = {"new": "*", "parent": "*"}
    lockfile = {"default": {name: {"version": "==1"} for name in locked}}

    def resolve(packages, **kwargs):
        if packages is complete:
            return resolution
        return {
            name: {"version": "==3"}
            for name in set().union(*(closures[name] for name in packages))
        }

    with patch(
        "pipenv.routines.update.venv_resolve_deps", side_effect=resolve
    ) as resolver:
        _resolve_and_update_lockfile(
            project,
            RoutineContext.from_cli(),
            requested_packages={"packages": {"new": "*"}},
            pipfile_category="packages",
            category="default",
            package_args=["new"],
            lockfile=lockfile,
            reverse_deps=reverse_deps,
            installed=installed,
        )
    versions = {name: pin["version"] for name, pin in lockfile["default"].items()}
    return versions, [call.args[0] for call in resolver.call_args_list]


CLOSURES = {
    "new": ["new", "shared"],
    "shared": ["shared"],
    "middle": ["middle", "shared"],
    "parent": ["parent", "added"],
    "added": ["added", "nested"],
    "nested": ["nested"],
    "manual": ["manual"],
}


def test_new_package_leaves_compatible_packages_locked():
    versions, resolved = _upgrade_new_package(
        ["new", "shared", "parent", "added", "nested"],
        CLOSURES,
        {"shared": {("parent", "<3")}},
        ["shared", "parent"],
    )
    assert versions == {"new": "==2", "shared": "==2", "parent": "==1"}
    assert len(resolved) == 2  # No extra resolution.


@pytest.mark.parametrize("dependent", ["parent", "middle"])
def test_requirements_of_another_installed_version_are_ignored(dependent):
    versions, resolved = _upgrade_new_package(
        ["new", "shared", "parent", "added", "nested"],
        CLOSURES,
        {"shared": {(dependent, "<2")}, "middle": {("parent", "Any")}},
        ["shared", "middle", "parent"],
        installed={dependent: "0.9"},
    )
    assert versions["parent"] == "==1"
    assert len(resolved) == 2


def test_new_package_locks_incompatible_packages_again(capsys):
    versions, resolved = _upgrade_new_package(
        ["new", "shared", "middle", "parent", "added", "nested", "other"],
        CLOSURES,
        {
            "shared": {("middle", "<2"), ("parent", "Any")},
            "middle": {("parent", "==1")},
        },
        ["shared", "middle", "parent", "other"],
    )
    updated = ("new", "shared", "middle", "parent", "added", "nested")
    assert versions == {**dict.fromkeys(updated, "==2"), "other": "==1"}
    assert resolved[-1] == {name: {"version": "==2"} for name in updated}
    stderr = capsys.readouterr().err
    assert "Also locking middle again" in stderr
    assert "Also locking parent again" in stderr


def test_incompatible_package_that_is_no_longer_needed():
    versions, _ = _upgrade_new_package(
        ["new", "shared", "parent", "added", "nested", "manual"],
        CLOSURES,
        {
            "shared": {("middle", "<2")},
            "middle": {("parent", "Any"), ("manual", "Any")},
        },
        ["shared", "middle", "parent"],
    )
    assert versions["parent"] == "==2"
    assert "manual" not in versions


def test_incompatible_package_outside_the_lock_is_ignored():
    _, resolved = _upgrade_new_package(
        ["new", "shared", "manual"],
        CLOSURES,
        {"shared": {("manual", "<2")}},
        ["shared"],
    )
    assert len(resolved) == 2


def test_cleanup_keeps_the_chain_reachable_from_an_unchanged_pin():
    original = {
        "default": {
            name: {"version": "==1"} for name in ("root", "middle", "leaf", "a", "b")
        }
    }
    lockfile = {"default": original["default"].copy()}
    _clean_unused_dependencies(
        _make_project(),
        lockfile,
        "default",
        {"root": {"version": "==2"}},
        original,
        {
            "middle": {("root", "Any")},
            "leaf": {("middle", "Any")},
            "a": {("b", "Any")},
            "b": {("a", "Any")},
        },
    )
    assert set(lockfile["default"]) == {"root", "middle", "leaf"}
