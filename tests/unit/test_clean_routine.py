"""Tests for ``pipenv.routines.clean.remove_extraneous_packages``."""

from __future__ import annotations

from unittest import mock

import pytest


@pytest.fixture
def clean_project():
    proj = mock.MagicMock()
    proj.s.is_verbose.return_value = False
    proj.installed_package_names = ["six", "requests", "sphinx", "stale"]
    # A lockfile-only section ("docs") that the Pipfile does not declare.
    proj.lockfile.uses_pylock = False
    proj.lockfile.load.return_value = {
        "_meta": {"hash": {"sha256": "abc"}},
        "default": {"requests": {"version": "==2.32.0"}},
        "develop": {"six": {"version": "==1.16.0"}},
        "docs": {"Sphinx": {"version": "==8.0.0"}},
    }
    proj.pipfile.get_package_categories.return_value = ["default", "develop"]
    return proj


@pytest.fixture
def run_command(monkeypatch):
    m = mock.MagicMock()
    m.return_value.returncode = 0
    monkeypatch.setattr("pipenv.routines.clean.run_command", m)
    monkeypatch.setattr("pipenv.routines.clean.project_python", lambda *a, **k: "py")
    monkeypatch.setattr("pipenv.routines.clean.get_runnable_pip", lambda: "pip")
    return m


def _uninstalled(run_command):
    return [c.args[0][3] for c in run_command.call_args_list]


def test_keeps_every_lockfile_section(clean_project, run_command):
    from pipenv.routines.clean import remove_extraneous_packages

    assert remove_extraneous_packages(clean_project) is False
    assert _uninstalled(run_command) == ["stale"]


@pytest.mark.parametrize("bare", [False, True])
def test_dry_run_never_uninstalls(clean_project, run_command, bare):
    from pipenv.routines.clean import remove_extraneous_packages

    remove_extraneous_packages(clean_project, dry_run=True, bare=bare)
    run_command.assert_not_called()


def test_reports_uninstall_failure(clean_project, run_command):
    from pipenv.routines.clean import remove_extraneous_packages

    run_command.return_value.returncode = 1
    assert remove_extraneous_packages(clean_project) is True


@pytest.mark.parametrize("bare", [False, True])
def test_failed_uninstall_reports_stderr_and_continues(
    clean_project, monkeypatch, capsys, bare
):
    from pipenv.routines.clean import remove_extraneous_packages

    clean_project.installed_package_names = ["stale-a", "stale-b"]
    clean_project.lockfile.load.return_value = {"default": {}, "develop": {}}
    attempted = []

    def fake_subprocess_run(command, *args, **kwargs):
        attempted.append(command[3])
        if command[3] == "stale-a":
            return mock.MagicMock(
                returncode=1, stdout="", stderr="Permission denied: [red]"
            )
        return mock.MagicMock(returncode=0, stdout="", stderr="Successful uninstall")

    monkeypatch.setattr("pipenv.utils.processes.subprocess_run", fake_subprocess_run)
    monkeypatch.setattr("pipenv.routines.clean.project_python", lambda *a, **k: "py")
    monkeypatch.setattr("pipenv.routines.clean.get_runnable_pip", lambda: "pip")

    assert remove_extraneous_packages(clean_project, bare=bare) is True
    assert attempted == ["stale-a", "stale-b"]
    captured = capsys.readouterr()
    assert captured.err == "Permission denied: [red]\n"
    if bare:
        assert captured.out == ""


def _project(tmp_path, monkeypatch, pipfile, pylock=None, lockfile=None):
    from pipenv.project import Project

    (tmp_path / "Pipfile").write_text(pipfile)
    if pylock is not None:
        pylock.write()
    if lockfile is not None:
        (tmp_path / "Pipfile.lock").write_text(lockfile)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PIPENV_PIPFILE", str(tmp_path / "Pipfile"))
    return Project(chdir=False)


@pytest.mark.parametrize(
    "settings, removed",
    [("", "jdcal"), ('[pipenv]\nlock_format = "both"', "six")],
)
def test_clean_uses_the_same_lock_as_sync(
    tmp_path, monkeypatch, run_command, settings, removed
):
    from pipenv.routines.clean import remove_extraneous_packages
    from pipenv.utils.pylock import PylockFile

    project = _project(
        tmp_path,
        monkeypatch,
        f'[packages]\nsix = "*"\n{settings}\n',
        lockfile='{"_meta": {"sources": []}, "default": {"six": {}}, "develop": {}}',
        pylock=PylockFile(
            tmp_path / "pylock.toml",
            {
                "lock-version": "1.0",
                "created-by": "test",
                "packages": [{"name": "jdcal", "version": "1.4"}],
            },
        ),
    )
    monkeypatch.setattr(
        type(project), "installed_package_names", property(lambda self: ["six", "jdcal"])
    )

    remove_extraneous_packages(project)
    assert _uninstalled(run_command) == [removed]


def test_clean_stops_on_unreadable_pylock(tmp_path, monkeypatch, run_command):
    from pipenv.exceptions import PipenvException
    from pipenv.routines.clean import remove_extraneous_packages

    project = _project(tmp_path, monkeypatch, '[packages]\nsix = "*"\n')
    (tmp_path / "pylock.toml").write_text("lock-version = [")

    with pytest.raises(PipenvException, match="pylock.toml"):
        remove_extraneous_packages(project)
    run_command.assert_not_called()
    assert not (tmp_path / "Pipfile.lock").exists()


def test_clean_rejects_a_pylock_without_packages(tmp_path, monkeypatch, run_command):
    from pipenv.exceptions import PipenvException
    from pipenv.routines.clean import remove_extraneous_packages

    project = _project(tmp_path, monkeypatch, '[packages]\nsix = "*"\n')
    # parseable, but the packages array is gone: cleanup would read it as a lock
    # that holds nothing and uninstall every package in the environment
    (tmp_path / "pylock.toml").write_text('lock-version = "1.0"\ncreated-by = "test"\n')
    monkeypatch.setattr(
        type(project), "installed_package_names", property(lambda self: ["six"])
    )

    with pytest.raises(PipenvException, match="packages"):
        remove_extraneous_packages(project)
    run_command.assert_not_called()
    assert not (tmp_path / "Pipfile.lock").exists()


def test_clean_keeps_the_behavior_of_an_explicitly_empty_packages(
    tmp_path, monkeypatch, run_command
):
    from pipenv.routines.clean import remove_extraneous_packages
    from pipenv.utils.pylock import PylockFile

    project = _project(
        tmp_path,
        monkeypatch,
        '[packages]\nsix = "*"\n',
        pylock=PylockFile(
            tmp_path / "pylock.toml",
            {
                "lock-version": "1.0",
                "created-by": "test",
                "packages": [],
            },
        ),
    )
    monkeypatch.setattr(
        type(project), "installed_package_names", property(lambda self: ["six"])
    )

    remove_extraneous_packages(project)
    assert _uninstalled(run_command) == ["six"]


def test_ensure_lockfile_keeps_existing_pylock(tmp_path, monkeypatch):
    """clean must not resolve when the only lockfile is pylock.toml.

    Resolving would rewrite the pinned versions before uninstalling.
    """
    from pipenv.routines.clean import ensure_lockfile
    from pipenv.utils.pylock import PylockFile

    pylock = PylockFile(
        tmp_path / "pylock.toml",
        {
            "lock-version": "1.0",
            "created-by": "test",
            "requires-python": ">=3.11",
            "dependency-groups": ["dev"],
            "default-groups": ["default"],
            "packages": [{"name": "requests", "version": "2.32.3"}],
        },
    )
    project = _project(
        tmp_path,
        monkeypatch,
        '[packages]\nrequests = "==2.32.3"\n\n[pipenv]\nuse_pylock = true\n',
        pylock=pylock,
    )
    original = (tmp_path / "pylock.toml").read_bytes()

    def fail_lock(*_args, **_kwargs):
        raise AssertionError("clean must not lock when pylock.toml already exists")

    monkeypatch.setattr("pipenv.routines.clean.do_lock", fail_lock)

    ensure_lockfile(project)

    assert project.lockfile.exists is False
    assert project.lockfile.pylock_exists is True
    assert (tmp_path / "pylock.toml").read_bytes() == original
    assert not (tmp_path / "Pipfile.lock").exists()
    loaded = project.lockfile.content["default"]["requests"]
    assert loaded["version"] == "==2.32.3"


def test_ensure_lockfile_locks_when_nothing_is_locked(tmp_path, monkeypatch):
    from pipenv.routines.clean import ensure_lockfile

    project = _project(tmp_path, monkeypatch, '[packages]\nrequests = "*"\n')
    locked = mock.Mock()
    monkeypatch.setattr("pipenv.routines.clean.do_lock", locked)

    ensure_lockfile(project, pypi_mirror="https://example.invalid/simple")

    locked.assert_called_once()
    assert locked.call_args.args[0] is project
    assert locked.call_args.args[1].target_env.pypi_mirror == (
        "https://example.invalid/simple"
    )


def _group_marker_project(tmp_path, monkeypatch, installed):
    from pipenv.utils.pylock import PylockFile

    pylock = PylockFile(
        tmp_path / "pylock.toml",
        {
            "lock-version": "1.0",
            "created-by": "test",
            "dependency-groups": ["lint", "docs"],
            "default-groups": ["default"],
            "packages": [
                {
                    "name": "six",
                    "version": "1.16.0",
                    "marker": (
                        "'lint' in dependency_groups and 'docs' in dependency_groups"
                    ),
                },
                {
                    "name": "negpkg",
                    "version": "1.0",
                    "marker": (
                        "'lint' in dependency_groups "
                        "and 'docs' not in dependency_groups"
                    ),
                },
                {
                    "name": "sphinx",
                    "version": "8.0.0",
                    "marker": "'docs' in dependency_groups",
                },
                {
                    "name": "badpkg",
                    "version": "1.0",
                    "marker": (
                        "'lint' in dependency_groups "
                        "and 'lint' not in dependency_groups"
                    ),
                },
            ],
        },
    )
    project = _project(tmp_path, monkeypatch, "[packages]\n", pylock=pylock)
    monkeypatch.setattr(
        type(project),
        "installed_package_names",
        property(lambda self: list(installed)),
    )
    return project


def test_clean_protects_conjunctive_group_marker_package(
    tmp_path, monkeypatch, run_command
):
    from pipenv.routines.clean import remove_extraneous_packages

    project = _group_marker_project(tmp_path, monkeypatch, ["six"])
    # ``sync --categories="lint,docs"`` selects six by evaluating the
    # marker against both groups together; a later standalone clean has
    # no selected categories but must still protect it.
    selected = project.lockfile.load_pylock(categories=["lint", "docs"])
    assert "six" in {
        pkg
        for section, packages in selected.items()
        if section != "_meta" and isinstance(packages, dict)
        for pkg in packages
    }

    remove_extraneous_packages(project)
    run_command.assert_not_called()


def test_clean_protects_negative_group_marker_package(tmp_path, monkeypatch, run_command):
    from pipenv.routines.clean import remove_extraneous_packages

    # ``lint and not docs`` is satisfiable by the {lint} subset. It was
    # already protected before the fix via the single-group lint
    # partition; this guards the satisfiability check against treating
    # every marker mentioning docs as requiring docs.
    project = _group_marker_project(tmp_path, monkeypatch, ["negpkg"])

    remove_extraneous_packages(project)
    run_command.assert_not_called()


def test_clean_protects_lock_only_group_package(tmp_path, monkeypatch, run_command):
    from pipenv.routines.clean import remove_extraneous_packages

    # A docs-only package stays protected even though no category
    # selection covers it: standalone clean has no selected groups.
    project = _group_marker_project(tmp_path, monkeypatch, ["sphinx"])

    remove_extraneous_packages(project)
    run_command.assert_not_called()


def test_clean_still_removes_truly_extraneous_package(tmp_path, monkeypatch, run_command):
    from pipenv.routines.clean import remove_extraneous_packages

    project = _group_marker_project(tmp_path, monkeypatch, ["six", "stale"])

    remove_extraneous_packages(project)
    assert _uninstalled(run_command) == ["stale"]


def test_clean_removes_unsatisfiable_group_marker_package(
    tmp_path, monkeypatch, run_command
):
    from pipenv.routines.clean import remove_extraneous_packages

    # ``lint and not lint`` is satisfied by no group subset, so the
    # package is not selectable from the lock and remains extraneous.
    project = _group_marker_project(tmp_path, monkeypatch, ["badpkg"])

    remove_extraneous_packages(project)
    assert _uninstalled(run_command) == ["badpkg"]


def _many_group_marker(groups, extra=""):
    marker = " and ".join(f"'{group}' in dependency_groups" for group in groups)
    return f"{marker} and {extra}" if extra else marker


def test_clean_protects_package_with_many_group_conjunction(
    tmp_path, monkeypatch, run_command
):
    from pipenv.routines.clean import remove_extraneous_packages
    from pipenv.utils.pylock import PylockFile

    # A 25-group conjunction has 33 million group subsets; deciding
    # selectability must not enumerate them. The all-groups selection
    # satisfies the marker, so the package is protected.
    groups = [f"g{index}" for index in range(25)]
    pylock = PylockFile(
        tmp_path / "pylock.toml",
        {
            "lock-version": "1.0",
            "created-by": "test",
            "dependency-groups": groups,
            "default-groups": ["default"],
            "packages": [
                {
                    "name": "manypkg",
                    "version": "1.0",
                    "marker": _many_group_marker(groups),
                }
            ],
        },
    )
    assert pylock.group_selectable_package_names() == {"manypkg"}

    project = _project(tmp_path, monkeypatch, "[packages]\n", pylock=pylock)
    monkeypatch.setattr(
        type(project),
        "installed_package_names",
        property(lambda self: ["manypkg"]),
    )
    remove_extraneous_packages(project)
    run_command.assert_not_called()


def test_clean_removes_package_with_many_group_unsatisfiable_marker(
    tmp_path, monkeypatch, run_command
):
    from pipenv.routines.clean import remove_extraneous_packages
    from pipenv.utils.pylock import PylockFile

    # The same 25-group conjunction plus a negation of one member is
    # satisfied by no selection, so the package remains extraneous.
    groups = [f"g{index}" for index in range(25)]
    pylock = PylockFile(
        tmp_path / "pylock.toml",
        {
            "lock-version": "1.0",
            "created-by": "test",
            "dependency-groups": groups,
            "default-groups": ["default"],
            "packages": [
                {
                    "name": "manypkg",
                    "version": "1.0",
                    "marker": _many_group_marker(
                        groups, extra="'g0' not in dependency_groups"
                    ),
                }
            ],
        },
    )
    assert pylock.group_selectable_package_names() == set()

    project = _project(tmp_path, monkeypatch, "[packages]\n", pylock=pylock)
    monkeypatch.setattr(
        type(project),
        "installed_package_names",
        property(lambda self: ["manypkg"]),
    )
    remove_extraneous_packages(project)
    assert _uninstalled(run_command) == ["manypkg"]


def test_group_selectable_budget_exceeded_protects_package(tmp_path, monkeypatch):
    from pipenv.utils.pylock import PylockFile

    # When the satisfiability budget runs out, the package is treated
    # as selectable: cleanup must not remove it on a guess.
    monkeypatch.setattr("pipenv.utils.pylock._GROUP_SATISFIABILITY_BUDGET", 1)
    pylock = PylockFile(
        tmp_path / "pylock.toml",
        {
            "lock-version": "1.0",
            "created-by": "test",
            "dependency-groups": ["lint", "docs"],
            "default-groups": ["default"],
            "packages": [
                {
                    "name": "badpkg",
                    "version": "1.0",
                    "marker": (
                        "'lint' in dependency_groups "
                        "and 'lint' not in dependency_groups"
                    ),
                }
            ],
        },
    )
    assert pylock.group_selectable_package_names() == {"badpkg"}


def test_ensure_lockfile_does_not_relock_pipfile_lock(tmp_path, monkeypatch):
    from pipenv.routines.clean import ensure_lockfile

    project = _project(
        tmp_path,
        monkeypatch,
        '[packages]\nrequests = "==2.32.3"\n',
        lockfile='{"_meta": {"hash": {"sha256": "stale"}}, "default": {}, "develop": {}}',
    )
    locked = mock.Mock()
    monkeypatch.setattr("pipenv.routines.clean.do_lock", locked)

    ensure_lockfile(project)

    locked.assert_not_called()
