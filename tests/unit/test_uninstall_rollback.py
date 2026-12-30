"""``pipenv uninstall`` leaves the project files in step when it fails."""

import json
import sys
from contextlib import nullcontext
from pathlib import Path
from unittest import mock

import pytest

from pipenv.cli import cli
from pipenv.exceptions import PipenvCmdError, PipenvException, PipfileNotFound
from pipenv.project import Project
from pipenv.routines.context import RoutineContext
from pipenv.routines.uninstall import do_uninstall
from pipenv.utils.exceptions import LockfileCorruptException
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


@pytest.fixture(autouse=True)
def graph(monkeypatch):
    """The installed packages, as ``pipenv graph --json`` reads them."""
    graph = mock.Mock(return_value=mock.Mock(stdout="[]"))
    monkeypatch.setattr("pipenv.routines.uninstall.run_command", graph)
    monkeypatch.setattr(
        "pipenv.routines.uninstall.project_python", lambda *_, **__: sys.executable
    )
    return graph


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
    lock = project.lockfile.load()
    lock["_meta"] = project.lockfile.meta()
    project.lockfile.write(lock)

    with pytest.raises(SystemExit) as caught:
        do_uninstall(project, RoutineContext.from_cli(packages=("six", "idna")))

    assert caught.value.code == 0
    assert project.pipfile.get_section("packages") == {}
    lock = project.lockfile.load()
    assert lock["default"] == {}
    assert lock["_meta"]["hash"]["sha256"] == project.pipfile.calculate_hash()


def test_failed_resolution_removes_the_lock_it_created(
    project, resolve, pip_uninstall, monkeypatch
):
    Path("Pipfile.lock").unlink()
    monkeypatch.setattr(
        "pipenv.routines.uninstall.ensure_project",
        lambda *args, **kwargs: Path("Pipfile.lock").write_bytes(LOCK),
    )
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


@pytest.mark.parametrize(
    "section, pipfile_name, lock_name",
    [
        ("default", "click", "click"),
        ("docs", "sphinx", "sphinx"),
        ("default", "Foo.Bar", "foo-bar"),
    ],
    ids=["default-dependency", "custom-category", "canonical-name"],
)
def test_all_dev_keeps_packages_locked_in_other_sections(
    project, pip_uninstall, capsys, section, pipfile_name, lock_name
):
    Path("Pipfile").write_bytes(
        PIPFILE.replace(b'pytest = "*"', f'pytest = "*"\n"{pipfile_name}" = "*"'.encode())
    )
    lock = project.lockfile.load()
    lock[section][lock_name] = {"version": "==1.0"}
    lock["develop"][lock_name] = {"version": "==1.0"}
    lock["_meta"] = project.lockfile.meta()
    project.lockfile.write(lock)

    with pytest.raises(SystemExit) as caught:
        do_uninstall(project, RoutineContext.from_cli(all_dev=True))

    assert caught.value.code == 0
    pip_uninstall.assert_called_once_with(project, "pytest", system=False)
    assert (
        f"Keeping {pipfile_name}: another section of the lock needs it."
        in capsys.readouterr().out.splitlines()
    )
    assert project.pipfile.get_section("dev-packages") == {}
    updated_lock = project.lockfile.load()
    assert updated_lock["develop"] == {}
    assert updated_lock["default"] == lock["default"]
    assert updated_lock[section] == lock[section]


@pytest.mark.parametrize("entries", [None, 1], ids=["null", "number"])
def test_all_dev_ignores_an_invalid_lock_section(project, pip_uninstall, entries):
    lock = project.lockfile.load()
    lock["docs"] = entries
    Path("Pipfile.lock").write_text(json.dumps(lock), encoding="utf-8")

    with pytest.raises(SystemExit) as caught:
        do_uninstall(project, RoutineContext.from_cli(all_dev=True))

    assert caught.value.code == 0
    pip_uninstall.assert_called_once_with(project, "pytest", system=False)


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

    lock = project.lockfile.load()
    lock["_meta"] = project.lockfile.meta()
    project.lockfile.write(lock)
    before = Path("Pipfile.lock").read_bytes()

    with pytest.raises(SystemExit) as caught:
        do_uninstall(project, RoutineContext.from_cli(packages=("six",)))

    assert caught.value.code == code
    assert set(project.pipfile.get_section("packages")) == {"idna"}
    assert Path("Pipfile.lock").read_bytes() != before
    resolve.assert_called_once()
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


# Two packages with an old pin of idna, and no Pipfile hash.
OTHER_PYLOCK = """\
lock-version = "1.0"
created-by = "other"

[[packages]]
name = "six"
version = "1.0"

[[packages]]
name = "idna"
version = "0.9"
"""
OLD_PYLOCK = OTHER_PYLOCK + '\n[tool.pipenv]\npipfile_hash = "old"\n'


@pytest.mark.parametrize(
    "selection, section, removed",
    [
        ({"packages": ("six",)}, "packages", "six"),
        (
            {"editable_packages": ("git+https://example.org/six.git#egg=six",)},
            "packages",
            "six",
        ),
        ({"all_dev": True}, "dev-packages", "pytest"),
    ],
    ids=["named", "editable", "all-dev"],
)
def test_skip_lock_preserves_both_locks(
    project, resolve, pip_uninstall, capsys, selection, section, removed
):
    pipfile = PIPFILE
    if "editable_packages" in selection:
        pipfile = pipfile.replace(
            b'six = "*"', b'six = {git = "https://example.org/six.git", editable = true}'
        )
    Path("Pipfile").write_bytes(b'[pipenv]\nlock_format = "both"\n\n' + pipfile)
    Path("pylock.toml").write_bytes(OLD_PYLOCK.encode("utf-8"))

    with pytest.raises(SystemExit) as caught:
        do_uninstall(project, RoutineContext.from_cli(skip_lock=True, **selection))

    assert caught.value.code == 0
    assert Path("Pipfile.lock").read_bytes() == LOCK
    assert Path("pylock.toml").read_bytes() == OLD_PYLOCK.encode("utf-8")
    assert removed not in project.pipfile.get_section(section)
    assert "Lockfile is out of date" not in capsys.readouterr().err
    resolve.assert_not_called()
    pip_uninstall.assert_called_once_with(project, removed, system=False)


@pytest.mark.parametrize("lock_requested", [False, True], ids=["skip-only", "with-lock"])
def test_skip_lock_creates_no_locks(
    project, resolve, pip_uninstall, monkeypatch, lock_requested
):
    Path("Pipfile.lock").unlink()
    Path("Pipfile").write_bytes(b'[pipenv]\nlock_format = "both"\n\n' + PIPFILE)
    lock = mock.Mock()
    monkeypatch.setattr("pipenv.routines.uninstall.do_lock", lock)

    with pytest.raises(SystemExit) as caught:
        do_uninstall(
            project,
            RoutineContext.from_cli(
                packages=("six",), skip_lock=True, lock=lock_requested
            ),
        )

    assert caught.value.code == 0
    assert not Path("Pipfile.lock").exists()
    assert not Path("pylock.toml").exists()
    assert "six" not in project.pipfile.get_section("packages")
    resolve.assert_not_called()
    lock.assert_not_called()
    pip_uninstall.assert_called_once_with(project, "six", system=False)


def test_skip_lock_rolls_back_pipfile_without_reading_lock(
    project, monkeypatch, pip_uninstall
):
    with monkeypatch.context() as patches:
        read_bytes = Path.read_bytes

        def read(path):
            if path.name == "Pipfile.lock":
                raise PermissionError("cannot read lock")
            return read_bytes(path)

        def remove_then_fail(*args, **kwargs):
            remove(*args, **kwargs)
            raise RuntimeError("cannot complete removal")

        remove = project.pipfile.remove_package
        patches.setattr(Path, "read_bytes", read)
        patches.setattr(project.pipfile, "remove_package", remove_then_fail)

        with pytest.raises(RuntimeError, match="cannot complete removal"):
            do_uninstall(
                project, RoutineContext.from_cli(packages=("six",), skip_lock=True)
            )

    assert Path("Pipfile").read_bytes() == PIPFILE
    assert Path("Pipfile.lock").read_bytes() == LOCK
    pip_uninstall.assert_not_called()


@pytest.mark.parametrize(
    "selection, section, removed",
    [
        ({"packages": ("six",)}, "packages", "six"),
        ({"all_dev": True}, "dev-packages", "pytest"),
    ],
    ids=["named", "all-dev"],
)
def test_skip_lock_preserves_incomplete_lock(
    project, monkeypatch, selection, section, removed
):
    incomplete_lock = b'{"default":{"idna":{"version":"==3.10"}}}\n'
    Path("Pipfile.lock").write_bytes(incomplete_lock)
    # Keep the real environment and source lookup; stub activation and pip.
    monkeypatch.setattr(
        "pipenv.environment.Environment.activated", lambda self: nullcontext(True)
    )
    monkeypatch.setattr(
        "pipenv.routines.uninstall.project_python", lambda *a, **k: sys.executable
    )
    run = mock.Mock(return_value=mock.Mock(returncode=0, stdout=""))
    monkeypatch.setattr("pipenv.routines.uninstall.run_command", run)

    with pytest.raises(SystemExit) as caught:
        do_uninstall(project, RoutineContext.from_cli(skip_lock=True, **selection))

    assert caught.value.code == 0
    assert Path("Pipfile.lock").read_bytes() == incomplete_lock
    assert removed not in project.pipfile.get_section(section)
    run.assert_called_once()


def test_skip_lock_keeps_the_pipfile_if_the_environment_cannot_load(
    project, resolve, pip_uninstall
):
    broken_lock = b"{"
    Path("Pipfile.lock").write_bytes(broken_lock)

    with pytest.raises(LockfileCorruptException):
        do_uninstall(project, RoutineContext.from_cli(packages=("six",), skip_lock=True))

    assert Path("Pipfile").read_bytes() == PIPFILE
    assert Path("Pipfile.lock").read_bytes() == broken_lock
    pip_uninstall.assert_not_called()


@pytest.mark.parametrize("via_env", [False, True], ids=["flag", "environment"])
def test_cli_passes_skip_lock(project, monkeypatch, via_env):
    args = ["pipenv", "uninstall", "six"]
    if via_env:
        monkeypatch.setenv("PIPENV_SKIP_LOCK", "1")
    else:
        monkeypatch.delenv("PIPENV_SKIP_LOCK", raising=False)
        args.append("--skip-lock")
    monkeypatch.setattr(sys, "argv", args)
    uninstall = mock.Mock(return_value=0)
    monkeypatch.setattr("pipenv.routines.uninstall.do_uninstall", uninstall)

    assert cli() == 0

    uninstall.assert_called_once()
    assert uninstall.call_args.args[1].install_policy.skip_lock is True


@pytest.mark.parametrize("lock_format", ["pipfile", "pylock", "both"])
@pytest.mark.parametrize("flags", [{"packages": ("six",)}, {"all": True}])
def test_uninstall_without_a_lock_creates_none(
    project, resolve, pip_uninstall, monkeypatch, lock_format, flags
):
    monkeypatch.setattr("pipenv.routines.uninstall.do_purge", mock.Mock())
    monkeypatch.setattr("pipenv.routines.uninstall.sys.exit", mock.Mock())
    settings = f'[pipenv]\nlock_format = "{lock_format}"\n\n'.encode()
    Path("Pipfile").write_bytes(settings + PIPFILE)
    Path("Pipfile.lock").unlink()

    do_uninstall(project, RoutineContext.from_cli(**flags))

    assert ("six" in project.pipfile.get_section("packages")) == ("all" in flags)
    # An empty lock with the hash of this Pipfile would install nothing.
    assert not Path("Pipfile.lock").exists()
    assert not Path("pylock.toml").exists()


@pytest.mark.parametrize("pylock", [OTHER_PYLOCK, OLD_PYLOCK], ids=["other", "old"])
def test_uninstall_uses_primary_lock_with_unrelated_pylock(
    project, resolve, pip_uninstall, pylock
):
    Path("pylock.toml").write_text(pylock)

    with pytest.raises(SystemExit) as caught:
        do_uninstall(project, RoutineContext.from_cli(packages=("six",)))

    assert caught.value.code == 0
    lock = project.lockfile.load()
    assert lock["default"] == {"idna": {"version": "==1.0"}}
    assert set(lock["develop"]) == {"pytest"}
    assert set(lock["docs"]) == {"sphinx"}
    assert Path("pylock.toml").read_text() == pylock


def test_uninstall_with_an_unreadable_pylock_changes_nothing(project, pip_uninstall):
    Path("Pipfile.lock").unlink()
    Path("pylock.toml").write_text("not a lock")

    with pytest.raises(PipenvException, match="pylock.toml"):
        do_uninstall(project, RoutineContext.from_cli(packages=("six",)))

    assert Path("Pipfile").read_bytes() == PIPFILE
    assert Path("pylock.toml").read_text() == "not a lock"
    assert not Path("Pipfile.lock").exists()
    pip_uninstall.assert_not_called()


@pytest.mark.parametrize("edited", [False, True])
def test_uninstall_does_not_certify_unresolved_changes(
    project, resolve, pip_uninstall, capsys, edited
):
    lock = project.lockfile.load()
    lock["_meta"] = project.lockfile.meta()
    project.lockfile.write(lock)
    if edited:
        project.pipfile.write_toml(
            {"packages": {"six": "*", "idna": "*", "new-package": "*"}}
        )

    with pytest.raises(SystemExit) as caught:
        do_uninstall(project, RoutineContext.from_cli(packages=("six",)))

    assert caught.value.code == 0
    assert set(project.lockfile.load()["default"]) == {"idna"}
    assert (project.lockfile.hash() != project.pipfile.calculate_hash()) == edited
    assert ("Lockfile is out of date" in capsys.readouterr().err) == edited


@pytest.mark.parametrize(
    "flags, section, left",
    [
        ({"packages": ("six",)}, "default", {"idna"}),
        ({"all_dev": True}, "develop", set()),
    ],
    ids=["package", "all-dev"],
)
def test_uninstall_does_not_certify_after_the_edits_are_undone(
    project, resolve, pip_uninstall, flags, section, left
):
    lock = project.lockfile.load()
    lock["_meta"] = project.lockfile.meta()
    project.lockfile.write(lock)
    Path("Pipfile").write_bytes(PIPFILE.replace(b"idna", b'new-package = "*"\nidna'))
    project = Project(chdir=False)

    with pytest.raises(SystemExit) as caught:
        do_uninstall(project, RoutineContext.from_cli(**flags))

    assert caught.value.code == 0
    assert set(project.lockfile.load()[section]) == left
    Path("Pipfile").write_bytes(PIPFILE)
    # The lock has lost a package that this Pipfile asks for.
    assert project.lockfile.hash() == "stale"


def test_uninstall_of_an_unlocked_package_leaves_the_lock_current(
    project, resolve, pip_uninstall
):
    lock = project.lockfile.load()
    lock["_meta"] = project.lockfile.meta()
    project.lockfile.write(lock)
    Path("Pipfile").write_bytes(PIPFILE.replace(b"idna", b'new-package = "*"\nidna'))
    project = Project(chdir=False)

    with pytest.raises(SystemExit) as caught:
        do_uninstall(project, RoutineContext.from_cli(packages=("new-package",)))

    assert caught.value.code == 0
    assert set(project.lockfile.load()["default"]) == {"six", "idna"}
    assert project.lockfile.hash() == project.pipfile.calculate_hash()


@pytest.mark.parametrize("lock_format", ["pipfile", "pylock"])
def test_uninstall_does_not_certify_a_pylock_without_a_hash(
    project, resolve, pip_uninstall, lock_format
):
    settings = f'[pipenv]\nlock_format = "{lock_format}"\n\n'.encode()
    Path("Pipfile").write_bytes(settings + PIPFILE)
    Path("Pipfile.lock").unlink()
    Path("pylock.toml").write_text(OTHER_PYLOCK)

    with pytest.raises(SystemExit) as caught:
        do_uninstall(project, RoutineContext.from_cli(packages=("six",)))

    assert caught.value.code == 0
    written = {"pipfile": project.lockfile.load, "pylock": project.lockfile.load_pylock}
    assert Path("Pipfile.lock").exists() == (lock_format == "pipfile")
    left = written[lock_format]()["default"]
    assert {name: entry["version"] for name, entry in left.items()} == {"idna": "==0.9"}
    assert project.lockfile.hash() == ""


def test_uninstall_does_not_certify_an_empty_lock(project, resolve, pip_uninstall):
    Path("Pipfile.lock").write_text("{}")

    with pytest.raises(SystemExit) as caught:
        do_uninstall(project, RoutineContext.from_cli(packages=("six",)))

    assert caught.value.code == 0
    assert project.lockfile.hash() == ""


@pytest.mark.parametrize("all_dev", [False, True])
@pytest.mark.parametrize("meta", [{}, {"_meta": None}, {"_meta": {"hash": None}}])
def test_uninstall_does_not_certify_an_unverified_lock(
    project, resolve, pip_uninstall, all_dev, meta
):
    Path("Pipfile").write_bytes(NO_DEV_PIPFILE)
    lock = {"default": {"six": {"version": "==1.0"}, "idna": {"version": "==1.0"}}}
    project.lockfile.write({**lock, **meta})

    with pytest.raises(SystemExit) as caught:
        do_uninstall(project, RoutineContext.from_cli(packages=("six",), all_dev=all_dev))

    assert caught.value.code == 0
    assert set(project.lockfile.load()["default"]) == {"idna"}
    assert project.lockfile.hash() != project.pipfile.calculate_hash()


@pytest.mark.parametrize("recorded", ["before", ""])
def test_uninstall_does_not_certify_the_lock_of_a_missing_pipfile(
    project, resolve, pip_uninstall, monkeypatch, recorded
):
    monkeypatch.setenv("PIPENV_NO_INHERIT", "1")
    Path("Pipfile").unlink()
    Path("Pipfile.lock").write_bytes(LOCK.replace(b"before", recorded.encode()))
    monkeypatch.setattr(
        "pipenv.routines.uninstall.ensure_project",
        lambda *args, **kwargs: Path("Pipfile").write_bytes(PIPFILE),
    )
    project = Project(chdir=False)

    with pytest.raises(SystemExit) as caught:
        do_uninstall(project, RoutineContext.from_cli(packages=("six",)))

    assert caught.value.code == 0
    assert set(project.lockfile.load()["default"]) == {"idna"}
    assert project.lockfile.hash() == ("stale" if recorded else "")


def test_uninstall_all_ignores_an_unreadable_pylock(project, monkeypatch):
    purge = mock.Mock()
    monkeypatch.setattr("pipenv.routines.uninstall.do_purge", purge)
    Path("Pipfile.lock").unlink()
    Path("pylock.toml").write_text("not a lock")

    do_uninstall(project, RoutineContext.from_cli(all=True, packages=("six",)))

    purge.assert_called_once()


@pytest.mark.parametrize("current", [False, True])
def test_uninstall_keeps_newer_pins_of_pylock_with_both_formats(
    project, resolve, pip_uninstall, current
):
    Path("Pipfile").write_bytes(b'[pipenv]\nlock_format = "both"\n\n' + PIPFILE)
    lock = project.lockfile.load()
    if current:
        lock["_meta"] = project.lockfile.meta()
        project.lockfile.write(lock)
    old = Path("Pipfile.lock").read_bytes()
    lock["_meta"] = project.lockfile.meta()
    lock["default"]["idna"]["version"] = "==2.0"
    project.lockfile.write(lock)
    Path("Pipfile.lock").write_bytes(old)

    with pytest.raises(SystemExit) as caught:
        do_uninstall(project, RoutineContext.from_cli(packages=("six",)))

    assert caught.value.code == 0
    for lock in (project.lockfile.load(), project.lockfile.load_pylock()):
        assert set(lock["default"]) == {"idna"}
        assert lock["default"]["idna"]["version"] == "==2.0"
    assert project.lockfile.hash() == project.pipfile.calculate_hash()


@pytest.mark.parametrize("pipfile_lock", [LOCK, b"{"], ids=["old", "unreadable"])
def test_uninstall_reads_pylock_if_pipfile_lock_is_not_better(
    project, resolve, pip_uninstall, pipfile_lock
):
    Path("Pipfile").write_bytes(b'[pipenv]\nlock_format = "both"\n\n' + PIPFILE)
    Path("Pipfile.lock").write_bytes(pipfile_lock)
    Path("pylock.toml").write_text(OLD_PYLOCK)

    with pytest.raises(SystemExit) as caught:
        do_uninstall(project, RoutineContext.from_cli(packages=("six",)))

    assert caught.value.code == 0
    for lock in (project.lockfile.load(), project.lockfile.load_pylock()):
        assert set(lock["default"]) == {"idna"}
        assert lock["default"]["idna"]["version"] == "==0.9"
    assert project.lockfile.hash() == project.lockfile.pylock_pipfile_hash == "stale"


@pytest.mark.parametrize(
    "pylock, warned",
    [
        (OTHER_PYLOCK, False),
        (OLD_PYLOCK, False),
        ("not a lock", True),
        (OLD_PYLOCK.replace('"0.9"', "9"), True),
    ],
    ids=["other", "old", "unreadable", "malformed"],
)
def test_uninstall_keeps_the_pins_of_pipfile_lock_with_both_formats(
    project, resolve, pip_uninstall, capsys, pylock, warned
):
    Path("Pipfile").write_bytes(b'[pipenv]\nlock_format = "both"\n\n' + PIPFILE)
    lock = project.lockfile.load()
    lock["_meta"] = project.lockfile.meta()
    project.lockfile.write(lock)
    Path("pylock.toml").write_text(pylock)

    with pytest.raises(SystemExit) as caught:
        do_uninstall(project, RoutineContext.from_cli(packages=("six",)))

    assert caught.value.code == 0
    for lock in (project.lockfile.load(), project.lockfile.load_pylock()):
        assert lock["default"]["idna"]["version"] == "==1.0"
        assert set(lock["default"]) == {"idna"}
        assert set(lock["develop"]) == {"pytest"}
        assert set(lock["docs"]) == {"sphinx"}
    assert project.lockfile.hash() == project.pipfile.calculate_hash()
    # A file that cannot be read is written again, so the user must hear of it.
    assert ("will be written again" in capsys.readouterr().err) == warned


def installed(name, *requires, version="1.0", extras=()):
    return {
        "package": {"key": name, "package_name": name, "installed_version": version},
        "dependencies": [{"key": dep} for dep in requires]
        + [{"key": dep, "extra": "extra"} for dep in extras],
    }


def lock_packages(project, *names):
    lock = project.lockfile.load()
    lock["default"] = {name: {"version": "==1.0"} for name in names}
    project.lockfile.write(lock)


def test_uninstall_keeps_the_dependencies_of_pinned_packages(
    project, resolve, pip_uninstall, graph
):
    """A newer release can drop a dependency that the locked release still needs."""
    lock_packages(project, "six", "idna", "direct", "nested", "only-six", "nested-six")
    graph.return_value.stdout = json.dumps(
        [
            installed("idna", "direct"),
            installed("direct", "nested"),
            installed("nested", "direct"),
            installed("six", "only-six"),
            installed("only-six", "nested-six"),
        ]
    )

    with pytest.raises(SystemExit) as caught:
        do_uninstall(project, RoutineContext.from_cli(packages=("six",)))

    assert caught.value.code == 0
    assert set(project.lockfile.load()["default"]) == {"idna", "direct", "nested"}


@pytest.mark.parametrize(
    "parent",
    [
        # six may have been the only package that asked for the extra.
        installed("idna", extras=("leftover",)),
        installed("idna", "leftover", version="2.0"),
        installed("unlocked", "leftover"),
    ],
    ids=["extra", "other-version", "not-locked"],
)
def test_uninstall_removes_what_the_pinned_packages_do_not_need(
    project, resolve, pip_uninstall, graph, parent
):
    lock_packages(project, "six", "idna", "leftover")
    graph.return_value.stdout = json.dumps([parent])

    with pytest.raises(SystemExit) as caught:
        do_uninstall(project, RoutineContext.from_cli(packages=("six",)))

    assert caught.value.code == 0
    assert set(project.lockfile.load()["default"]) == {"idna"}


@pytest.mark.parametrize(
    "result",
    [PipenvCmdError("graph"), RuntimeError("no location"), [mock.Mock(stdout="oops")]],
    ids=["failed", "no-virtualenv", "not-json"],
)
def test_uninstall_works_when_the_installed_packages_cannot_be_read(
    project, resolve, pip_uninstall, graph, capsys, result
):
    graph.side_effect = result

    with pytest.raises(SystemExit) as caught:
        do_uninstall(project, RoutineContext.from_cli(packages=("six",)))

    assert caught.value.code == 0
    assert set(project.lockfile.load()["default"]) == {"idna"}
    assert "Cannot read the installed packages" in capsys.readouterr().err


@pytest.mark.parametrize(
    "direct,current,installed_parent,keep",
    [
        (True, True, True, True),
        (False, True, True, False),
        (True, False, True, False),
        (True, True, False, False),
        (True, True, None, False),
    ],
    ids=["required", "not-direct", "stale", "not-installed", "invalid-entry"],
)
def test_uninstall_named_dependency(
    project, resolve, pip_uninstall, graph, direct, current, installed_parent, keep
):
    if not direct:
        project.pipfile.remove_package("six", category="packages")
    if current:
        lock = project.lockfile.load()
        if installed_parent is None:
            lock["default"]["idna"] = None
        lock["_meta"] = project.lockfile.meta()
        project.lockfile.write(lock)
    resolve.side_effect = None
    resolve.return_value = {"idna": {}, "six": {}}
    if installed_parent:
        graph.return_value.stdout = json.dumps([installed("idna", "six")])

    with pytest.raises(SystemExit) as caught:
        do_uninstall(project, RoutineContext.from_cli(packages=("Six",)))

    assert caught.value.code == 0
    assert "six" not in project.pipfile.get_section("packages")
    assert "six" in project.lockfile.load()["default"]
    if keep:
        pip_uninstall.assert_not_called()
    else:
        pip_uninstall.assert_called_once_with(project, "six", system=False)


def test_uninstall_keeps_the_dependencies_of_a_kept_package(
    project, resolve, pip_uninstall, graph
):
    lock = project.lockfile.load()
    lock["docs"].update(lock["default"])
    lock["_meta"] = project.lockfile.meta()
    project.lockfile.write(lock)
    graph.return_value.stdout = json.dumps(
        [installed("sphinx", "idna"), installed("idna", "six")]
    )

    with pytest.raises(SystemExit) as caught:
        do_uninstall(project, RoutineContext.from_cli(packages=("six", "idna")))

    assert caught.value.code == 0
    pip_uninstall.assert_not_called()
