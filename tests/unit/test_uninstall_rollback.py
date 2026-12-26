"""``pipenv uninstall`` leaves the project files in step when it fails."""

from pathlib import Path
from unittest import mock

import pytest

from pipenv.exceptions import PipenvException, PipfileNotFound
from pipenv.project import Project
from pipenv.routines.context import RoutineContext
from pipenv.routines.uninstall import do_uninstall
from pipenv.utils.pylock import PylockError

PIPFILE = b"""\
# Keep this comment
[packages]
six = "*"
idna = "*"

[dev-packages]
pytest = "*"

[docs]
sphinx = "*"
"""
LOCK = b"""\
{
  "_meta": {"hash": {"sha256": "before"}},
  "default": {"six": {"version": "==1.0"}, "idna": {"version": "==1.0"}},
  "develop": {"pytest": {"version": "==1.0"}},
  "docs": {"sphinx": {"version": "==1.0"}}
}
"""


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("PIPENV_PIPFILE", raising=False)
    (tmp_path / "Pipfile").write_bytes(PIPFILE)
    (tmp_path / "Pipfile.lock").write_bytes(LOCK)
    monkeypatch.setattr("pipenv.routines.uninstall.ensure_project", mock.Mock())
    return Project(chdir=False)


@pytest.fixture
def pip_uninstall(monkeypatch):
    pip_uninstall = mock.Mock(return_value=True)
    monkeypatch.setattr(
        "pipenv.routines.uninstall._uninstall_from_environment", pip_uninstall
    )
    return pip_uninstall


@pytest.fixture
def resolve(monkeypatch):
    resolve = mock.Mock(side_effect=lambda deps, **kwargs: dict(deps))
    monkeypatch.setattr("pipenv.routines.uninstall.venv_resolve_deps", resolve)
    return resolve


@pytest.mark.parametrize("failure", [RuntimeError("no index"), KeyboardInterrupt()])
@pytest.mark.parametrize(
    "flags, results",
    [
        ({"packages": ("six",)}, []),
        ({"packages": ("six", "idna")}, []),
        ({"packages": ("six",), "categories": ("packages", "docs")}, [{"idna": {}}]),
    ],
    ids=["one", "two-packages", "second-category"],
)
def test_failed_resolution_restores_files(
    project, resolve, pip_uninstall, flags, results, failure
):
    resolve.side_effect = [*results, failure]

    with pytest.raises(type(failure)) as caught:
        do_uninstall(project, RoutineContext.from_cli(**flags))

    assert caught.value is failure
    assert Path("Pipfile").read_bytes() == PIPFILE
    assert Path("Pipfile.lock").read_bytes() == LOCK
    pip_uninstall.assert_not_called()


def test_packages_that_do_not_resolve_are_removed_together(
    project, resolve, pip_uninstall
):
    def fail_on_either(deps, **kwargs):
        if {"six", "idna"} & set(deps):
            raise RuntimeError("no index")
        return dict(deps)

    resolve.side_effect = fail_on_either

    with pytest.raises(SystemExit) as caught:
        do_uninstall(project, RoutineContext.from_cli(packages=("six", "idna")))

    assert caught.value.code == 0
    assert project.pipfile.get_section("packages") == {}
    lock = project.lockfile.load()
    assert lock["default"] == {}
    assert lock["_meta"]["hash"]["sha256"] == project.pipfile.calculate_hash()


def test_failed_resolution_removes_the_lock_it_created(project, resolve, pip_uninstall):
    Path("Pipfile.lock").unlink()
    resolve.side_effect = RuntimeError("no index")

    with pytest.raises(RuntimeError, match="no index"):
        do_uninstall(project, RoutineContext.from_cli(packages=("six",)))

    assert Path("Pipfile").read_bytes() == PIPFILE
    assert not Path("Pipfile.lock").exists()


def test_failed_diagnostic_read_does_not_prevent_rollback(
    project, resolve, pip_uninstall, monkeypatch
):
    Path("Pipfile.lock").unlink()
    failure = RuntimeError("no index")
    resolve.side_effect = failure
    monkeypatch.setattr(
        project.pipfile,
        "snapshot",
        mock.Mock(side_effect=[PIPFILE, OSError("cannot read Pipfile")]),
    )

    with pytest.raises(RuntimeError) as caught:
        do_uninstall(project, RoutineContext.from_cli(packages=("six",)))

    assert caught.value is failure
    assert Path("Pipfile").read_bytes() == PIPFILE
    assert not Path("Pipfile.lock").exists()
    pip_uninstall.assert_not_called()


@pytest.mark.parametrize("error", [SystemExit(1), KeyboardInterrupt()])
def test_failed_diagnostic_message_does_not_prevent_rollback(
    project, resolve, pip_uninstall, monkeypatch, error
):
    Path("Pipfile.lock").unlink()
    failure = RuntimeError("no index")
    resolve.side_effect = failure
    # Rich raises SystemExit(1) when stderr is a closed pipe.
    err = mock.Mock()
    err.print.side_effect = error
    monkeypatch.setattr("pipenv.routines.uninstall.err", err)

    # KeyboardInterrupt is named so that a failure here cannot stop the test session.
    with pytest.raises((RuntimeError, SystemExit, KeyboardInterrupt)) as caught:
        do_uninstall(project, RoutineContext.from_cli(packages=("six",)))

    assert Path("Pipfile").read_bytes() == PIPFILE
    assert not Path("Pipfile.lock").exists()
    assert caught.value is failure


def test_failed_resolution_removes_the_pipfile_it_created(
    project, resolve, pip_uninstall, monkeypatch
):
    Path("Pipfile").unlink()
    Path("Pipfile.lock").unlink()
    monkeypatch.setattr(
        "pipenv.routines.uninstall.ensure_project",
        lambda *args, **kwargs: Path("Pipfile").write_bytes(PIPFILE),
    )
    resolve.side_effect = RuntimeError("no index")

    with pytest.raises(RuntimeError, match="no index"):
        do_uninstall(project, RoutineContext.from_cli(packages=("six",)))

    assert not Path("Pipfile").exists()
    assert not Path("Pipfile.lock").exists()


def test_failed_package_keeps_finished_all_dev(project, resolve, pip_uninstall):
    lock = project.lockfile.load()
    lock["_meta"] = project.lockfile.meta()
    project.lockfile.write(lock)
    resolve.side_effect = RuntimeError("no index")

    with pytest.raises(RuntimeError, match="no index"):
        do_uninstall(project, RoutineContext.from_cli(packages=("six",), all_dev=True))

    # pip already removed the dev packages, so the files must not list them.
    assert [call.args[1] for call in pip_uninstall.call_args_list] == ["pytest"]
    assert project.pipfile.get_section("dev-packages") == {}
    assert set(project.pipfile.get_section("packages")) == {"six", "idna"}
    lock = project.lockfile.load()
    assert lock["develop"] == {}
    assert set(lock["default"]) == {"six", "idna"}
    assert lock["_meta"]["hash"]["sha256"] == project.pipfile.calculate_hash()


def test_failed_read_after_all_dev_keeps_it(project, pip_uninstall, monkeypatch):
    lock = project.lockfile.load()
    lock["_meta"] = project.lockfile.meta()
    project.lockfile.write(lock)
    before = {Path(project.lockfile.location): Path("Pipfile.lock").read_bytes()}
    monkeypatch.setattr(
        "pipenv.routines.uninstall.snapshot_locks",
        mock.Mock(side_effect=[before, OSError("cannot read the lock")]),
    )

    with pytest.raises(OSError, match="cannot read the lock"):
        do_uninstall(project, RoutineContext.from_cli(all_dev=True))

    assert project.pipfile.get_section("dev-packages") == {}
    lock = project.lockfile.load()
    assert lock["develop"] == {}
    assert lock["_meta"]["hash"]["sha256"] == project.pipfile.calculate_hash()


@pytest.mark.parametrize("flags", [{"packages": ("six",)}, {"all_dev": True}])
def test_failed_lock_write_restores_files(
    project, resolve, pip_uninstall, monkeypatch, flags
):
    monkeypatch.setattr(
        "pipenv.utils.lockfile.atomic_open_for_write",
        mock.Mock(side_effect=OSError("disk full")),
    )

    with pytest.raises(OSError, match="disk full"):
        do_uninstall(project, RoutineContext.from_cli(**flags))

    assert Path("Pipfile").read_bytes() == PIPFILE
    assert Path("Pipfile.lock").read_bytes() == LOCK


def test_failed_pylock_write_restores_both_files(
    project, resolve, pip_uninstall, monkeypatch
):
    pipfile = b'[pipenv]\nlock_format = "both"\n\n' + PIPFILE
    Path("Pipfile").write_bytes(pipfile)
    monkeypatch.setattr(
        "pipenv.utils.lockfile.PylockFile.from_lockfile",
        mock.Mock(side_effect=PylockError("no files")),
    )

    with pytest.raises(SystemExit) as caught:
        do_uninstall(project, RoutineContext.from_cli(packages=("six",)))

    assert caught.value.code == 1
    assert Path("Pipfile").read_bytes() == pipfile
    assert Path("Pipfile.lock").read_bytes() == LOCK
    assert not Path("pylock.toml").exists()


@pytest.mark.parametrize("removed, code", [(True, 0), (False, 1)])
def test_files_stay_updated_once_the_lock_is_written(
    project, resolve, pip_uninstall, removed, code
):
    pip_uninstall.return_value = removed

    with pytest.raises(SystemExit) as caught:
        do_uninstall(project, RoutineContext.from_cli(packages=("six",)))

    assert caught.value.code == code
    assert set(project.pipfile.get_section("packages")) == {"idna"}
    lock = project.lockfile.load()
    assert set(lock["default"]) == {"idna"}
    assert lock["_meta"]["hash"]["sha256"] == project.pipfile.calculate_hash()


NO_DEV_PIPFILE = PIPFILE.replace(b'[dev-packages]\npytest = "*"\n\n', b"")
EMPTY_DEV_PIPFILE = PIPFILE.replace(b'pytest = "*"\n', b"")
NO_DEV_LOCK = LOCK.replace(
    b'"develop": {"pytest": {"version": "==1.0"}}', b'"develop": {}'
)
INCOMPLETE_LOCK = b'{"default": {"six": {"version": "==1.0"}}}'


@pytest.mark.parametrize(
    "lock",
    [NO_DEV_LOCK, INCOMPLETE_LOCK, None],
    ids=["lock", "incomplete-lock", "no-lock"],
)
@pytest.mark.parametrize(
    "pipfile", [NO_DEV_PIPFILE, EMPTY_DEV_PIPFILE], ids=["missing", "empty"]
)
def test_all_dev_without_dev_packages_changes_nothing(
    project, pip_uninstall, capsys, lock, pipfile
):
    Path("Pipfile").write_bytes(pipfile)
    Path("Pipfile.lock").unlink()
    if lock:
        Path("Pipfile.lock").write_bytes(lock)

    do_uninstall(project, RoutineContext.from_cli(all_dev=True))

    assert "No [dev-packages] to uninstall." in capsys.readouterr().out
    assert Path("Pipfile").read_bytes() == pipfile
    left = Path("Pipfile.lock").read_bytes() if Path("Pipfile.lock").exists() else None
    assert left == lock
    pip_uninstall.assert_not_called()


@pytest.mark.parametrize(
    "pipfile",
    [NO_DEV_PIPFILE, EMPTY_DEV_PIPFILE],
    ids=["no-section", "empty-section"],
)
def test_all_dev_updates_the_lock_of_a_pipfile_without_dev_packages(
    project, pip_uninstall, pipfile
):
    Path("Pipfile").write_bytes(pipfile)

    with pytest.raises(SystemExit) as caught:
        do_uninstall(project, RoutineContext.from_cli(all_dev=True))

    assert caught.value.code == 0
    lock = project.lockfile.load()
    assert lock["develop"] == {}
    assert set(lock["default"]) == {"six", "idna"}
    assert lock["_meta"]["hash"]["sha256"] != project.pipfile.calculate_hash()
    assert Path("Pipfile").read_bytes() == pipfile
    pip_uninstall.assert_not_called()


@pytest.mark.parametrize(
    "selection",
    [
        {"packages": ("six",)},
        {"editable_packages": ("git+https://example.org/six.git#egg=six",)},
    ],
    ids=["package", "editable"],
)
def test_all_dev_without_dev_packages_still_removes_a_package(
    project, resolve, pip_uninstall, selection
):
    Path("Pipfile").write_bytes(NO_DEV_PIPFILE)
    Path("Pipfile.lock").write_bytes(NO_DEV_LOCK)

    with pytest.raises(SystemExit) as caught:
        do_uninstall(project, RoutineContext.from_cli(all_dev=True, **selection))

    assert caught.value.code == 0
    assert set(project.pipfile.get_section("packages")) == {"idna"}
    assert set(project.lockfile.load()["default"]) == {"idna"}
    assert [call.args[1] for call in pip_uninstall.call_args_list] == ["six"]


def test_all_dev_without_dev_packages_still_purges_all(project, monkeypatch):
    Path("Pipfile").write_bytes(NO_DEV_PIPFILE)
    Path("Pipfile.lock").write_bytes(NO_DEV_LOCK)
    purge = mock.Mock()
    monkeypatch.setattr("pipenv.routines.uninstall.do_purge", purge)

    do_uninstall(project, RoutineContext.from_cli(all=True, all_dev=True))

    purge.assert_called_once()
    assert Path("Pipfile.lock").read_bytes() == NO_DEV_LOCK


def test_all_dev_with_an_unreadable_pylock_creates_no_lock(project, pip_uninstall):
    Path("Pipfile").write_bytes(NO_DEV_PIPFILE)
    Path("Pipfile.lock").unlink()
    Path("pylock.toml").write_text("not a lock")

    with pytest.raises(PipenvException, match="pylock.toml"):
        do_uninstall(project, RoutineContext.from_cli(all_dev=True))

    assert Path("Pipfile").read_bytes() == NO_DEV_PIPFILE
    assert not Path("Pipfile.lock").exists()
    pip_uninstall.assert_not_called()


def test_all_dev_without_a_pipfile_says_so(project, monkeypatch):
    monkeypatch.setenv("PIPENV_NO_INHERIT", "1")
    Path("Pipfile").unlink()

    with pytest.raises(PipfileNotFound):
        do_uninstall(Project(chdir=False), RoutineContext.from_cli(all_dev=True))


@pytest.mark.parametrize("named", [False, True])
def test_all_dev_uses_primary_lock_with_unrelated_pylock(
    project, resolve, pip_uninstall, named
):
    Path("Pipfile").write_bytes(NO_DEV_PIPFILE)
    foreign = b'lock-version = "1.0"\ncreated-by = "other"\npackages = []\n'
    Path("pylock.toml").write_bytes(foreign)

    with pytest.raises(SystemExit) as caught:
        do_uninstall(
            project,
            RoutineContext.from_cli(all_dev=True, packages=("six",) if named else ()),
        )

    assert caught.value.code == 0
    lock = project.lockfile.load()
    assert set(lock["default"]) == ({"idna"} if named else {"six", "idna"})
    assert set(lock["docs"]) == {"sphinx"}
    assert lock["develop"] == {}
    assert Path("pylock.toml").read_bytes() == foreign


def test_all_dev_does_not_certify_unresolved_changes(project, pip_uninstall):
    lock = project.lockfile.load()
    lock["_meta"] = project.lockfile.meta()
    project.lockfile.write(lock)
    project.pipfile.write_toml({"packages": {"new-package": "*"}})

    with pytest.raises(SystemExit) as caught:
        do_uninstall(project, RoutineContext.from_cli(all_dev=True))

    assert caught.value.code == 0
    assert project.lockfile.load()["develop"] == {}
    assert project.lockfile.hash() != project.pipfile.calculate_hash()
    pip_uninstall.assert_not_called()
