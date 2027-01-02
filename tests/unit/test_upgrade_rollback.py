"""``pipenv upgrade`` and ``pipenv update`` leave the project files in step when they fail."""

import os
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pytest

from pipenv.cli import command
from pipenv.exceptions import PipenvException, ResolutionFailure
from pipenv.project import Project
from pipenv.routines import update
from pipenv.routines.context import RoutineContext
from pipenv.routines.install import do_install
from pipenv.routines.lock import do_lock
from pipenv.routines.update import (
    _get_unlocked_names,
    do_update,
    get_outdated_default_pins,
    upgrade,
)
from pipenv.utils.locking import atomic_open_for_write
from pipenv.utils.pylock import PylockError

PIPFILE = b"""\
# Keep this comment
[packages]
six = "*"
idna = "*"

[docs]
sphinx = "*"
"""
LOCK = b"""\
{
  "_meta": {"hash": {"sha256": "before"}},
  "default": {"six": {"version": "==1.0"}, "idna": {"version": "==1.0"}},
  "develop": {},
  "docs": {"sphinx": {"version": "==1.0"}}
}
"""
INDEX = "https://example.org/simple"


def run_upgrade(
    project, packages=(), editables=(), categories=(), lock_only=False, index=None
):
    installstate = SimpleNamespace(
        all_categories=False,
        groups=[],
        optionals=[],
        extras=[],
        categories=list(categories),
        pre=False,
        packages=list(packages),
        editables=list(editables),
        lock_only=lock_only,
        dev=False,
        extra_pip_args=[],
    )
    state = SimpleNamespace(
        project=project,
        installstate=installstate,
        index=index,
        python=None,
        pypi_mirror=None,
        quiet=False,
        site_packages=None,
        clear=False,
        system=False,
        resolver=None,
    )
    command.cmd_upgrade(SimpleNamespace(), state)


def run_update(project, packages=(), editables=(), **flags):
    ctx = RoutineContext.from_cli(
        packages=tuple(packages), editable_packages=tuple(editables), **flags
    )
    do_update(project, ctx)


both_commands = pytest.mark.parametrize(
    "run", [run_upgrade, run_update], ids=["upgrade", "update"]
)


@pytest.fixture
def setup(monkeypatch):
    setup = mock.Mock()
    monkeypatch.setattr("pipenv.utils.project.ensure_project", setup)
    monkeypatch.setattr("pipenv.routines.update.ensure_project", setup)
    return setup


@pytest.fixture
def sync(monkeypatch):
    sync = mock.Mock()
    monkeypatch.setattr("pipenv.routines.update.do_sync", sync)
    return sync


@pytest.fixture
def project(tmp_path, monkeypatch, setup, sync):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("PIPENV_PIPFILE", raising=False)
    monkeypatch.setenv("PIPENV_NO_INHERIT", "1")
    monkeypatch.setattr(command, "apply_default_categories", mock.Mock())
    monkeypatch.setattr(
        "pipenv.routines.update.get_reverse_dependencies", mock.Mock(return_value={})
    )
    # Nothing is installed here, but the parents above are meant to be complete.
    monkeypatch.setattr(
        "pipenv.routines.update._is_environment_synced", mock.Mock(return_value=True)
    )
    (tmp_path / "Pipfile").write_bytes(PIPFILE)
    (tmp_path / "Pipfile.lock").write_bytes(LOCK)
    return Project(chdir=False)


@pytest.fixture
def resolve(monkeypatch):
    resolve = mock.Mock(
        side_effect=lambda deps, **kwargs: {name: {"version": "==2.0"} for name in deps}
    )
    monkeypatch.setattr("pipenv.routines.update.venv_resolve_deps", resolve)
    return resolve


def lock_every_package(deps, *, pipfile_category, lockfile, **kwargs):
    section = {"packages": "default", "dev-packages": "develop"}.get(
        pipfile_category, pipfile_category
    )
    locked = {name: {"version": "==2.0"} for name in deps}
    lockfile[section] = locked
    return locked


@pytest.fixture(autouse=True)
def lock_all(monkeypatch):
    """Resolve the full lock that a project without one gets first."""
    monkeypatch.setattr("pipenv.utils.resolver.venv_resolve_deps", lock_every_package)


def fail_in(category, failure):
    def resolve(deps, *, pipfile_category, **kwargs):
        if pipfile_category == category:
            raise failure
        return {name: {"version": "==2.0"} for name in deps}

    return resolve


@both_commands
@pytest.mark.parametrize(
    "failure", [RuntimeError("no index"), KeyboardInterrupt(), SystemExit(1)]
)
@pytest.mark.parametrize(
    "flags, failing",
    [
        ({"packages": ["six==2.0"]}, "packages"),
        ({"packages": ["new"]}, "packages"),
        ({"packages": ["six==2.0", "idna==2.0"]}, "packages"),
        ({"packages": ["new"], "categories": ["packages", "docs"]}, "docs"),
        ({"packages": ["six==2.0"], "index": INDEX}, "packages"),
        ({"packages": ["six==2.0"], "index": INDEX, "lock_only": True}, "packages"),
    ],
    ids=["pin", "new", "two-packages", "second-category", "index", "index-lock-only"],
)
def test_failed_resolution_restores_files(
    project, resolve, sync, run, flags, failing, failure
):
    resolve.side_effect = fail_in(failing, failure)

    with pytest.raises(type(failure)) as caught:
        run(project, **flags)

    assert caught.value is failure
    assert Path("Pipfile").read_bytes() == PIPFILE
    assert Path("Pipfile.lock").read_bytes() == LOCK


@both_commands
def test_failure_leaves_no_lock_where_there_was_none(project, resolve, run):
    Path("Pipfile.lock").unlink()
    resolve.side_effect = RuntimeError("no index")

    with pytest.raises(RuntimeError, match="no index"):
        run(project, packages=["six==2.0"])

    assert Path("Pipfile").read_bytes() == PIPFILE
    assert not Path("Pipfile.lock").exists()


@both_commands
def test_failure_removes_the_pipfile_it_created(project, resolve, setup, run):
    Path("Pipfile").unlink()
    Path("Pipfile.lock").unlink()
    setup.side_effect = lambda *args, **kwargs: project.pipfile.write_toml(
        {"packages": {"six": "*"}}
    )
    resolve.side_effect = RuntimeError("no index")

    with pytest.raises(RuntimeError, match="no index"):
        run(project, packages=["six==2.0"])

    assert not Path("Pipfile").exists()
    assert not Path("Pipfile.lock").exists()


def test_unusable_pylock_removes_the_pipfile_it_created(project, setup, sync):
    Path("Pipfile").unlink()
    setup.side_effect = lambda *args, **kwargs: project.pipfile.write_toml(
        {"packages": {"six": "*"}}
    )

    def fail(*args, **kwargs):
        try:
            raise PylockError("Invalid pylock.toml file")
        except PylockError as e:
            raise PipenvException("pylock.toml can't be installed") from e

    sync.side_effect = fail

    with pytest.raises(PipenvException):
        run_update(project, packages=["six==2.0"])

    assert not Path("Pipfile").exists()


@both_commands
def test_failed_pylock_write_keeps_the_new_entry(project, resolve, monkeypatch, run):
    """The error can say to run ``pipenv lock``, which needs the entry."""
    pipfile = b'[pipenv]\nlock_format = "both"\n\n' + PIPFILE
    Path("Pipfile").write_bytes(pipfile)
    monkeypatch.setattr(
        "pipenv.utils.lockfile.PylockFile.from_lockfile",
        mock.Mock(side_effect=PylockError("no files")),
    )

    with pytest.raises(SystemExit) as caught:
        run(project, packages=["six==2.0"])

    assert caught.value.code == 1
    assert project.pipfile.get_section("packages")["six"] == "==2.0"
    assert Path("Pipfile.lock").read_bytes() == LOCK


@both_commands
@pytest.mark.parametrize("lock", [LOCK, None], ids=["lock", "no-lock"])
def test_interrupt_after_the_lock_is_written_restores_both_files(
    project, resolve, monkeypatch, run, lock
):
    if lock is None:
        Path("Pipfile.lock").unlink()
    write = project.lockfile.write

    def write_then_interrupt(content):
        write(content)
        assert Path("Pipfile.lock").read_bytes() != lock
        raise KeyboardInterrupt

    monkeypatch.setattr(project.lockfile, "write", write_then_interrupt)

    with pytest.raises(KeyboardInterrupt):
        run(project, packages=["six==2.0"])

    assert Path("Pipfile").read_bytes() == PIPFILE
    left = Path("Pipfile.lock").read_bytes() if Path("Pipfile.lock").exists() else None
    assert left == lock


def test_failed_sync_after_the_upgrade_keeps_the_new_files(project, resolve, sync):
    sync.side_effect = [None, RuntimeError("no download")]

    with pytest.raises(RuntimeError, match="no download"):
        run_update(project, packages=["six==2.0"])

    assert project.pipfile.get_section("packages")["six"] == "==2.0"
    lock = project.lockfile.load()
    assert lock["default"]["six"] == {"version": "==2.0"}
    assert lock["_meta"]["hash"]["sha256"] == project.pipfile.calculate_hash()


@pytest.mark.parametrize(
    "run, flags",
    [
        (run_upgrade, {"editables": ["./lib"]}),
        (run_update, {"editables": ["./lib"]}),
        (run_upgrade, {"index": INDEX}),
    ],
    ids=["upgrade-editable", "update-editable", "upgrade-index-only"],
)
def test_failure_without_a_named_package_restores_the_pipfile(
    project, monkeypatch, run, flags
):
    def fail(*args, **kwargs):
        project.pipfile.add_entry("new", "new", "*", category="packages")
        raise RuntimeError("no index")

    monkeypatch.setattr("pipenv.routines.update.upgrade", fail)

    with pytest.raises(RuntimeError, match="no index"):
        run(project, **flags)

    assert Path("Pipfile").read_bytes() == PIPFILE


without_new_entry = pytest.mark.parametrize(
    "run, flags",
    [
        (run_upgrade, {"categories": ["packages"]}),
        (run_update, {"categories": ["packages"]}),
        (run_update, {"categories": ["packages"], "index": INDEX}),
        (run_upgrade, {"packages": ["six==3.0"], "lock_only": True}),
        (run_update, {"packages": ["six==3.0"], "lock_only": True}),
    ],
    ids=[
        "upgrade-no-packages",
        "update-no-packages",
        "update-index-only",
        "upgrade-lock-only",
        "update-lock-only",
    ],
)


@without_new_entry
def test_failure_of_a_command_that_does_not_write_the_pipfile(
    project, resolve, monkeypatch, run, flags
):
    """An edit that something else saves meanwhile stays."""
    edited = PIPFILE.replace(b'six = "*"', b'six = "==2.0"')
    Path("Pipfile").write_bytes(edited)

    def fail(*args, **kwargs):
        Path("Pipfile").write_bytes(edited + b"# saved meanwhile\n")
        raise RuntimeError("no index")

    resolve.side_effect = fail
    monkeypatch.setattr("pipenv.routines.update.do_lock", fail)

    with pytest.raises(RuntimeError, match="no index"):
        run(project, **flags)

    assert Path("Pipfile").read_bytes() == edited + b"# saved meanwhile\n"
    assert Path("Pipfile.lock").read_bytes() == LOCK


@without_new_entry
def test_failure_without_a_new_entry_keeps_the_pipfile_it_created(
    project, setup, monkeypatch, run, flags
):
    Path("Pipfile").unlink()
    Path("Pipfile.lock").unlink()
    setup.side_effect = lambda *args, **kwargs: project.pipfile.write_toml(
        {"packages": {"six": "*"}}
    )
    fail = mock.Mock(side_effect=RuntimeError("no index"))
    monkeypatch.setattr("pipenv.routines.update.upgrade", fail)
    monkeypatch.setattr("pipenv.routines.update.do_lock", fail)

    with pytest.raises(RuntimeError, match="no index"):
        run(project, **flags)

    assert project.pipfile.get_section("packages") == {"six": "*"}


@both_commands
@pytest.mark.parametrize("moment", ["setup", "resolution"])
@pytest.mark.parametrize(
    "flags",
    [
        {"packages": ["six==3.0"]},
        {"packages": ["six"]},
        {"packages": ["six==3.0"], "index": INDEX, "lock_only": True},
    ],
    ids=["pin", "name-only", "index-lock-only"],
)
def test_failure_keeps_an_edit_that_something_else_saved(
    project, resolve, setup, caplog, run, flags, moment
):
    edit = b'saved = "meanwhile"'
    Path("Pipfile").write_bytes(PIPFILE.replace(b'six = "*"', b'six = "==2.0"'))

    def save(*args, **kwargs):
        with Path("Pipfile").open("ab") as f:
            f.write(b"\n[scripts]\n" + edit + b"\n")
        # Some file systems give two quick writes the same time.
        os.utime("Pipfile", (1e9, 1e9))

    def fail(*args, **kwargs):
        if moment == "resolution":
            save()
        raise RuntimeError("no index")

    caplog.set_level("WARNING", logger="pipenv")
    if moment == "setup":
        setup.side_effect = save
    resolve.side_effect = fail

    if moment == "setup" and (flags.get("index") or flags["packages"] != ["six"]):
        with pytest.raises(PipenvException, match="Pipfile was edited"):
            run(project, **flags)
        resolve.assert_not_called()
    else:
        with pytest.raises(RuntimeError, match="no index"):
            run(project, **flags)

    assert edit in Path("Pipfile").read_bytes()
    assert Path("Pipfile.lock").read_bytes() == LOCK
    assert "The Pipfile was edited while pipenv was running" in caplog.text


def test_failed_install_keeps_an_edit_saved_while_it_resolves(
    project, resolve, monkeypatch
):
    for name in ("ensure_project", "do_install_validations", "do_init"):
        monkeypatch.setattr(f"pipenv.routines.install.{name}", mock.Mock())

    def fail(*args, **kwargs):
        with Path("Pipfile").open("ab") as f:
            f.write(b"# saved meanwhile\n")
        raise RuntimeError("no index")

    resolve.side_effect = fail

    with pytest.raises(RuntimeError, match="no index"):
        do_install(project, RoutineContext.from_cli(packages=("six==3.0",)))

    assert Path("Pipfile").read_bytes().endswith(b"# saved meanwhile\n")


@both_commands
def test_interrupt_after_an_edit_keeps_the_written_lock(
    project, resolve, monkeypatch, run
):
    write = project.lockfile.write

    def write_then_interrupt(content):
        write(content)
        with Path("Pipfile").open("ab") as f:
            f.write(b"# saved meanwhile\n")
        raise KeyboardInterrupt

    monkeypatch.setattr(project.lockfile, "write", write_then_interrupt)

    with pytest.raises(KeyboardInterrupt):
        run(project, packages=["six==2.0"])

    assert Path("Pipfile").read_bytes().endswith(b"# saved meanwhile\n")
    assert project.lockfile.load()["default"]["six"] == {"version": "==2.0"}


@both_commands
def test_failure_keeps_a_lock_that_something_else_wrote(project, resolve, run):
    new_lock = LOCK.replace(b"1.0", b"3.0")

    def fail(*args, **kwargs):
        Path("Pipfile.lock").write_bytes(new_lock)
        raise RuntimeError("no index")

    resolve.side_effect = fail

    with pytest.raises(RuntimeError, match="no index"):
        run(project, packages=["six==2.0"])

    assert Path("Pipfile").read_bytes() == PIPFILE
    assert Path("Pipfile.lock").read_bytes() == new_lock


@both_commands
def test_failure_does_not_rewrite_an_unchanged_pipfile(project, resolve, run):
    os.utime("Pipfile", (10**9, 10**9))
    resolve.side_effect = RuntimeError("no index")

    with pytest.raises(RuntimeError, match="no index"):
        run(project, packages=["six"])

    assert Path("Pipfile").stat().st_mtime == 10**9


@both_commands
def test_half_written_pipfile_is_restored(project, resolve, monkeypatch, run):
    @contextmanager
    def full_disk(path, mode="r", **kwargs):
        with open(path, mode, **kwargs) as f:

            def write_prefix(data):
                f.write(data[:5])
                raise OSError("No space left on device")

            yield SimpleNamespace(write=write_prefix) if mode == "w" else f

    monkeypatch.setattr("pipenv.utils.pipfile.open", full_disk, raising=False)

    with pytest.raises(OSError, match="No space left"):
        run(project, packages=["six==2.0"])

    assert Path("Pipfile").read_bytes() == PIPFILE
    assert Path("Pipfile.lock").read_bytes() == LOCK


@both_commands
def test_failed_look_at_the_pipfile_does_not_prevent_the_rollback(
    project, resolve, monkeypatch, run
):
    def fail(*args, **kwargs):
        monkeypatch.setattr(
            project.pipfile, "edited_since_snapshot", mock.Mock(side_effect=OSError)
        )
        raise RuntimeError("no index")

    resolve.side_effect = fail

    with pytest.raises(RuntimeError, match="no index"):
        run(project, packages=["six==2.0"])

    assert Path("Pipfile").read_bytes() == PIPFILE
    assert Path("Pipfile.lock").read_bytes() == LOCK


@both_commands
@pytest.mark.parametrize("published", [False, True])
def test_rollback_preserves_concurrent_lock_save(
    project, resolve, run, monkeypatch, published
):
    path = Path("Pipfile.lock")
    external = LOCK.replace(b"1.0", b"3.0")
    method = "write" if published else "_write_json"
    write = getattr(project.lockfile, method)

    def save_then_fail(*args):
        if published:
            write(*args)
        path.write_bytes(external)
        raise OSError("interrupted publication")

    monkeypatch.setattr(project.lockfile, method, save_then_fail)
    with pytest.raises(OSError, match="interrupted publication"):
        run(project, packages=["six==2.0"])

    assert path.read_bytes() == external
    assert Path("Pipfile").read_bytes() == PIPFILE


@both_commands
def test_stale_pipfile_write_aborts(project, resolve, run, monkeypatch):
    path = Path("Pipfile")
    external = PIPFILE + b"# saved before write\n"
    write = project.pipfile.write_toml

    def save_before_write(*args, **kwargs):
        path.write_bytes(external)
        write(*args, **kwargs)

    monkeypatch.setattr(project.pipfile, "write_toml", save_before_write)
    with pytest.raises(PipenvException, match="Pipfile was edited"):
        run(project, packages=["six==2.0"])

    assert path.read_bytes() == external
    assert Path("Pipfile.lock").read_bytes() == LOCK


@both_commands
def test_rollback_preserves_save_on_close(project, resolve, run, monkeypatch):
    path = Path("Pipfile")
    external = PIPFILE + b"# saved after write\n"

    @contextmanager
    def save_after_close(filename, mode="r", **kwargs):
        with open(filename, mode, **kwargs) as f:
            yield f
        if mode == "w":
            path.write_bytes(external)

    monkeypatch.setattr("pipenv.utils.pipfile.open", save_after_close, raising=False)
    resolve.side_effect = RuntimeError("no index")
    with pytest.raises(RuntimeError, match="no index"):
        run(project, packages=["six==2.0"])

    assert path.read_bytes() == external


PYPROJECT = b"""\
# Keep this comment
[project]
name = "demo"
version = "1.0"
dependencies = ["six"]

[project.optional-dependencies]
web = ["idna"]
"""
PYLOCK = b"""\
lock-version = "1.0"
created-by = "pipenv"

[[packages]]
name = "six"
version = "1.0"
"""


@pytest.fixture
def pyproject(project):
    Path("Pipfile").unlink()
    Path("Pipfile.lock").unlink()
    Path("pyproject.toml").write_bytes(PYPROJECT)
    Path("pylock.toml").write_bytes(PYLOCK)
    return Project(chdir=False)


@both_commands
@pytest.mark.parametrize(
    "packages, flags",
    [
        (["six==2.0"], {}),
        (["idna"], {}),
        (["six==2.0", "idna"], {}),
        (["six==2.0"], {"index": INDEX}),
    ],
    ids=["changed", "added", "two-writes", "index"],
)
@pytest.mark.parametrize(
    "content",
    [PYPROJECT, PYPROJECT.replace(b"\n", b"\r\n"), b"\xef\xbb\xbf" + PYPROJECT],
    ids=["lf", "crlf", "bom"],
)
def test_failure_restores_pyproject(pyproject, resolve, run, packages, flags, content):
    path = Path("pyproject.toml")
    path.write_bytes(content)
    resolve.side_effect = ResolutionFailure("no candidates")

    with pytest.raises(ResolutionFailure):
        run(pyproject, packages=packages, **flags)

    assert path.read_bytes() == content
    assert Path("pylock.toml").read_bytes() == PYLOCK


@both_commands
def test_failed_restore_leaves_a_complete_pyproject(pyproject, resolve, run, monkeypatch):
    @contextmanager
    def full_disk(path, binary=False, **kwargs):
        with atomic_open_for_write(path, binary=binary, **kwargs) as f:
            yield f
            raise OSError("No space left on device")

    def fail(*args, **kwargs):
        monkeypatch.setattr("pipenv.utils.locking.atomic_open_for_write", full_disk)
        raise ResolutionFailure("no candidates")

    resolve.side_effect = fail

    with pytest.raises(ResolutionFailure):
        run(pyproject, packages=["six==2.0"])

    upgraded = PYPROJECT.replace(b'"six"', b'"six==2.0"')
    assert Path("pyproject.toml").read_bytes() == upgraded


@both_commands
def test_failure_keeps_a_pyproject_edit_saved_during_the_restore(
    pyproject, resolve, run, monkeypatch, caplog
):
    path = Path("pyproject.toml")
    external = PYPROJECT + b"# saved meanwhile\n"
    restore = pyproject.pipfile.restore

    def save_then_restore(content):
        path.write_bytes(external)
        restore(content)

    monkeypatch.setattr(pyproject.pipfile, "restore", save_then_restore)
    resolve.side_effect = ResolutionFailure("no candidates")

    with pytest.raises(ResolutionFailure):
        run(pyproject, packages=["six==2.0"])

    assert path.read_bytes() == external
    assert pyproject.pipfile.keeps_edit
    assert "was edited before pipenv could write it" in caplog.text


def test_failure_restores_an_optional_dependency(pyproject, monkeypatch):
    lock = mock.Mock(side_effect=ResolutionFailure("no candidates"))
    monkeypatch.setattr("pipenv.routines.update.do_lock", lock)

    with pytest.raises(ResolutionFailure):
        run_update(pyproject, packages=["idna==2.0"], optionals=("web",))

    lock.assert_called_once()
    assert Path("pyproject.toml").read_bytes() == PYPROJECT


@both_commands
def test_failure_keeps_a_pyproject_edit_saved_while_it_resolves(pyproject, resolve, run):
    path = Path("pyproject.toml")

    def fail(*args, **kwargs):
        with path.open("ab") as f:
            f.write(b"# saved meanwhile\n")
        raise ResolutionFailure("no candidates")

    resolve.side_effect = fail

    with pytest.raises(ResolutionFailure):
        run(pyproject, packages=["six==2.0"])

    upgraded = PYPROJECT.replace(b'"six"', b'"six==2.0"')
    assert path.read_bytes() == upgraded + b"# saved meanwhile\n"


@both_commands
def test_save_while_staging_pyproject_prevents_replacement(
    pyproject, resolve, run, monkeypatch
):
    path = Path("pyproject.toml")
    external = PYPROJECT + b"# saved while staging\n"

    @contextmanager
    def save_before_replace(*args, **kwargs):
        with atomic_open_for_write(*args, **kwargs) as stream:
            yield stream
            path.write_bytes(external)

    monkeypatch.setattr(
        "pipenv.utils.toml_edit.atomic_open_for_write", save_before_replace
    )
    with pytest.raises(SystemExit) as exc:
        run(pyproject, packages=["six==2.0"])

    assert exc.value.code == 1
    resolve.assert_not_called()
    assert path.read_bytes() == external
    assert Path("pylock.toml").read_bytes() == PYLOCK
    assert not list(path.parent.glob(".__atomic-write*"))


@both_commands
@pytest.mark.parametrize("moment", ["before", "during", "after"])
def test_failure_keeps_a_pyproject_edit_saved_around_the_write(
    pyproject, resolve, run, monkeypatch, moment
):
    path = Path("pyproject.toml")
    external = PYPROJECT + b"# saved meanwhile\n"
    edit = update.upgrade_requirement

    def edit_and_save(*args, preview, guard, **kwargs):
        @contextmanager
        def save_around(content):
            if moment == "during":
                path.write_bytes(external)
            with guard(content):
                yield
                if moment == "after":
                    path.write_bytes(external)

        if not preview and moment == "before":
            path.write_bytes(external)
        return edit(*args, preview=preview, guard=save_around, **kwargs)

    monkeypatch.setattr(update, "upgrade_requirement", edit_and_save)
    resolve.side_effect = ResolutionFailure("no candidates")

    # pipenv does not write over the edit, and does not undo it.
    with pytest.raises(ResolutionFailure if moment == "after" else SystemExit):
        run(pyproject, packages=["six==2.0"])

    assert path.read_bytes() == external
    assert Path("pylock.toml").read_bytes() == PYLOCK


@pytest.mark.parametrize("lock_format", ["both", "pylock"])
@pytest.mark.parametrize("edited", ["Pipfile.lock", "pylock.ci.toml"])
def test_rollback_checks_each_published_lock(project, lock_format, edited):
    from pipenv.routines.install import restore_files_on_failure

    Path("Pipfile").write_text(
        f'[packages]\n[pipenv]\nlock_format = "{lock_format}"\npylock_name = "ci"\n'
    )
    candidate = {"_meta": project.lockfile.meta(), "default": {}, "develop": {}}
    external = b"external"
    with pytest.raises(KeyboardInterrupt), restore_files_on_failure(project):
        project.lockfile.write(candidate)
        Path(edited).write_bytes(external)
        raise KeyboardInterrupt

    assert Path(edited).read_bytes() == external
    if edited == "Pipfile.lock":
        assert not Path("pylock.ci.toml").exists()
    else:
        assert Path("Pipfile.lock").read_bytes() == LOCK


def test_dev_editable_is_added_to_dev_packages(project, resolve, tmp_path):
    (tmp_path / "lib").mkdir()
    (tmp_path / "lib" / "pyproject.toml").write_text(
        '[project]\nname = "mylib"\nversion = "1.0"\n'
    )
    upgrade(project, editable_packages=["./lib"], dev=True)

    pipfile = Project(chdir=False).pipfile.parsed
    assert "mylib" not in pipfile["packages"]
    assert pipfile["dev-packages"]["mylib"] == {"path": "./lib", "editable": True}
    sections = {call.kwargs["pipfile_category"] for call in resolve.call_args_list}
    assert sections == {"dev-packages"}


@pytest.mark.parametrize(
    "run, packages",
    [(run_upgrade, ["six==2.0"]), (run_upgrade, []), (run_update, ["six==2.0"])],
    ids=["upgrade-named", "upgrade-all", "update-named"],
)
def test_missing_lock_is_created_with_every_package(project, resolve, run, packages):
    Path("Pipfile.lock").unlink()

    run(project, packages=packages)

    lock = Project(chdir=False).lockfile.load()
    assert set(lock["default"]) == {"six", "idna"}
    assert set(lock["docs"]) == {"sphinx"}
    # The Pipfile's own "*" is not a locked entry.
    entries = [*lock["default"].values(), *lock["docs"].values()]
    assert entries == [{"version": "==2.0"}] * 3


@both_commands
def test_missing_lock_ignores_the_entry_being_replaced(
    project, resolve, monkeypatch, run
):
    lock_all = mock.Mock(side_effect=lock_every_package)
    monkeypatch.setattr("pipenv.utils.resolver.venv_resolve_deps", lock_all)
    Path("Pipfile").write_bytes(PIPFILE.replace(b'six = "*"', b"six = 1.11"))
    Path("Pipfile.lock").unlink()

    run(project, packages=["six==2.0"])

    default = [
        call.args[0]
        for call in lock_all.call_args_list
        if call.kwargs["pipfile_category"] == "packages"
    ]
    assert default == [{"six": "==2.0", "idna": "*"}]


def test_missing_lock_constrains_dev_packages_by_default(project, monkeypatch):
    """The upgrade resolves dev-packages alone; the lock must not reuse that result."""
    Path("Pipfile").write_text('[packages]\nidna = "==1.0"\n[dev-packages]\nsix = "*"\n')
    Path("Pipfile.lock").unlink()
    requests = []

    def run_resolver(*, request, **kwargs):
        requests.append(request)
        name = "idna" if request.category == "packages" else "six"
        return [{"name": name, "version": "==1.0"}]

    monkeypatch.setattr(
        "pipenv.utils.resolver.venv_resolve_deps", update.venv_resolve_deps
    )
    monkeypatch.setattr("pipenv.utils.resolver._run_resolver_subprocess", run_resolver)
    monkeypatch.setattr(project.venv_locator, "_which", mock.Mock(return_value="python"))

    upgrade(project, packages=["six"], dev=True)

    assert requests[-1].category == "dev-packages"
    constraints = requests[-1].resolved_default_deps.entries
    assert [entry.name for entry in constraints] == ["idna"]


def default_pins_used_for(resolve, category):
    calls = [call.kwargs for call in resolve.call_args_list]
    return [
        call["resolved_default_deps"]
        for call in calls
        if call["pipfile_category"] == category
    ]


@both_commands
@pytest.mark.parametrize("category", ["dev-packages", "docs"])
def test_other_categories_use_the_locked_default_pins(project, resolve, run, category):
    default = project.lockfile.as_dict()["default"]

    run(project, packages=["new"], categories=[category])

    pins = default_pins_used_for(resolve, category)
    assert pins
    assert all(used == default for used in pins)
    assert not default_pins_used_for(resolve, "packages")


@pytest.mark.parametrize(
    "reason, explained",
    [
        ("The conflict is caused by: new 1.0 depends on idna>=2", True),
        ("No matching distribution found for new", False),
    ],
)
def test_a_conflict_with_the_default_pins_is_explained(
    project, resolve, capsys, reason, explained
):
    resolve.side_effect = ResolutionFailure(reason)

    with pytest.raises(ResolutionFailure):
        run_upgrade(project, packages=["new"], categories=["docs"])

    message = " ".join(capsys.readouterr().err.split())
    hint = "[docs] has to work with the versions locked for [packages]"
    assert (hint in message) is explained
    assert Path("Pipfile").read_bytes() == PIPFILE
    assert Path("Pipfile.lock").read_bytes() == LOCK


def test_partial_lock_conflict_suggests_full_lock(project, monkeypatch, capsys):
    failure = ResolutionFailure("The conflict is caused by: sphinx depends on idna>=2")
    monkeypatch.setattr(
        "pipenv.utils.resolver.venv_resolve_deps", mock.Mock(side_effect=failure)
    )

    with pytest.raises(SystemExit) as exc:
        do_lock(project, RoutineContext.from_cli(categories=("docs",)))

    assert exc.value.code == 1
    assert "run pipenv lock" in capsys.readouterr().err
    assert Path("Pipfile.lock").read_bytes() == LOCK


def test_other_categories_can_ignore_the_default_pins(project, resolve):
    settings = b"[pipenv]\nuse_default_constraints = false\n\n"
    Path("Pipfile").write_bytes(settings + PIPFILE)

    upgrade(project, packages=["new"], dev=True)

    pins = default_pins_used_for(resolve, "dev-packages")
    assert pins
    assert all(used is None for used in pins)


def test_default_pins_for_another_platform_are_not_used(project, resolve):
    lock = project.lockfile.load()
    lock["default"]["six"]["markers"] = "sys_platform == 'win32'"
    project.lockfile.write(lock)
    Path("Pipfile").write_bytes(
        PIPFILE + b'[dev-packages]\nsix = {version = "==2.0", '
        b"markers = \"sys_platform == 'linux'\"}\n"
    )

    upgrade(project, packages=["new"], dev=True)

    pins = default_pins_used_for(resolve, "dev-packages")
    assert pins
    assert all(set(used) == {"idna"} for used in pins)


def test_a_package_also_in_default_is_upgraded_there_first(project, resolve):
    upgrade(project, packages=["six"], dev=True)

    pins = default_pins_used_for(resolve, "dev-packages")
    assert pins
    # The old pin would hold the dev package back.
    assert all(used["six"] == {"version": "==2.0"} for used in pins)


def lock_current_pipfile(project):
    lock = project.lockfile.load()
    lock["_meta"] = project.lockfile.meta()
    project.lockfile.write(lock)


@both_commands
@pytest.mark.parametrize(
    "before, after",
    [
        ('[packages]\nsix = "*"\n', '[packages]\nsix = "*"\nnew = "*"\n'),
        ('[docs]\nsphinx = "*"\n', '[docs]\nsphinx = ">=5"\n'),
        ("[docs]\n", '[dev-packages]\nnew = "*"\n\n[docs]\n'),
    ],
    ids=["new-package", "new-specifier", "new-category"],
)
def test_other_edits_keep_the_lock_out_of_date(
    project, resolve, tmp_path, capsys, run, before, after
):
    lock_current_pipfile(project)
    pipfile = tmp_path / "Pipfile"
    original = pipfile.read_text()
    pipfile.write_text(original.replace(before, after))

    run(Project(chdir=False), packages=["idna"])

    project = Project(chdir=False)
    assert project.lockfile.load()["default"]["idna"] == {"version": "==2.0"}
    assert project.lockfile.hash() != project.pipfile.calculate_hash()
    # The lock has changed, so it must not look current without the edit either.
    pipfile.write_text(original)
    project = Project(chdir=False)
    assert project.lockfile.hash() != project.pipfile.calculate_hash()
    assert "Run pipenv lock" in " ".join(capsys.readouterr().err.split())


@both_commands
def test_upgrading_the_edited_package_updates_the_hash(
    project, resolve, tmp_path, capsys, run
):
    lock_current_pipfile(project)
    pipfile = tmp_path / "Pipfile"
    pipfile.write_text(pipfile.read_text().replace('idna = "*"', 'idna = ">=2"'))

    run(Project(chdir=False), packages=["idna"])

    project = Project(chdir=False)
    assert project.lockfile.hash() == project.pipfile.calculate_hash()
    assert "Run pipenv lock" not in " ".join(capsys.readouterr().err.split())


@both_commands
@pytest.mark.parametrize(
    "pipfile_entry, locked_name, locked",
    [
        (
            '{git = "https://example.org/x.git", ref = "main"}',
            "my-pkg",
            {"ref": "0" * 40},
        ),
        ('"1.0"', "my-pkg", {"version": "==1.0"}),
        ('">=1"', "my-pkg", {"version": "==2.0b1"}),
        (
            """{version = ">=1", markers = "sys_platform == 'none'"}""",
            "my-pkg",
            {"version": ">=1", "markers": "sys_platform == 'none'"},
        ),
        ('{path = "./x", editable = true}', "my-pkg", {"path": "./x"}),
        ('{path = "./x", editable = true}', "real-name", {"path": "./x"}),
    ],
    ids=[
        "branch",
        "bare-version",
        "prerelease",
        "skipped-by-marker",
        "path",
        "other-name",
    ],
)
def test_locked_entries_do_not_keep_the_lock_out_of_date(
    project, resolve, tmp_path, capsys, run, pipfile_entry, locked_name, locked
):
    pipfile = tmp_path / "Pipfile"
    pipfile.write_text(pipfile.read_text() + f"My_Pkg = {pipfile_entry}\n")
    project = Project(chdir=False)
    lock = project.lockfile.load()
    lock["docs"][locked_name] = locked
    project.lockfile.write(lock)
    lock_current_pipfile(project)

    # Like "pipenv install", which adds the package before it upgrades.
    pipfile.write_text(pipfile.read_text().replace("[docs]", 'new = "*"\n\n[docs]'))
    run(Project(chdir=False), packages=["new"])

    project = Project(chdir=False)
    assert project.lockfile.hash() == project.pipfile.calculate_hash()
    assert "Run pipenv lock" not in " ".join(capsys.readouterr().err.split())


@both_commands
def test_dev_entry_replaced_by_default_does_not_keep_the_lock_out_of_date(
    project, resolve, tmp_path, run
):
    pipfile = tmp_path / "Pipfile"
    pipfile.write_text(
        pipfile.read_text()
        + """
[dev-packages]
six = {version = "==9", markers = "sys_platform == 'none'"}
"""
    )
    project = Project(chdir=False)
    lock = project.lockfile.load()
    lock["develop"]["six"] = lock["default"]["six"]
    project.lockfile.write(lock)

    run(Project(chdir=False), packages=["idna"])

    project = Project(chdir=False)
    assert project.lockfile.hash() == project.pipfile.calculate_hash()


@pytest.mark.parametrize(
    "version, marker, pylock_is_primary, environment, names",
    [
        ("*", "python_version < '3.8'", True, None, []),
        ("*", "python_version < '3.8'", False, None, ["other"]),
        ("*", "python_version >= '3.8'", True, None, ["other"]),
        ("==2.6", "python_version >= '3.8'", True, None, ["other"]),
        ("==2.6", "python_version < '3.8'", True, None, ["other"]),
        (">=2.6", "python_version < '3.8'", True, None, []),
        (">=2.6", "python_version >= '3.8'", True, None, ["other"]),
        ("*", "python_version < '3.8'", True, {"python_version": "3.7"}, ["other"]),
        ("*", "python_version >= '3.8'", True, {"python_version": "3.7"}, []),
    ],
    ids=[
        "excluded",
        "excluded-in-pipfile-lock",
        "active",
        "active-pin",
        "excluded-pin",
        "excluded-range",
        "active-range",
        "active-in-virtualenv",
        "excluded-in-virtualenv",
    ],
)
def test_only_excluded_entries_may_be_missing_from_pylock(
    version, marker, pylock_is_primary, environment, names
):
    project = mock.Mock()
    project.pipfile.get_package_categories.return_value = ["packages"]
    project.pipfile.parsed = {
        "packages": {"other": {"version": version, "markers": marker}}
    }
    project.lockfile.pylock_is_primary = pylock_is_primary
    project.lockfile._pylock_marker_environment.return_value = environment

    assert _get_unlocked_names(project, {"default": {}}, {}) == names


GIT = {"git": "https://example.org/six.git", "ref": "main"}
EXCLUDED = {"markers": "sys_platform == 'win32'"}


@pytest.mark.parametrize(
    "entry, pin, is_outdated",
    [
        ("==2.0", {"version": "==1.0"}, True),
        ("2.0", {"version": "==1.0"}, True),
        (">=2", {"version": "==1.0"}, True),
        ({"version": "~=2.0", "extras": ["x"]}, {"version": "==1.0"}, True),
        # All of these can be in a new lock.
        ("*", {"version": "==1.0", "index": "pypi"}, False),
        ("1.0", {"version": "==1.0"}, False),
        ("~=1.0", {"version": "==1.5"}, False),
        ("==2.0rc1", {"version": "==2.0rc1"}, False),
        ({"version": ">=1", **EXCLUDED}, {"version": ">=1", **EXCLUDED}, False),
        # Another package requires these pins.
        ({"version": "==2.0", **EXCLUDED}, {"version": "==1.0"}, False),
        ({"version": "==2.0", **EXCLUDED}, {"version": "==1.0", **EXCLUDED}, False),
        ("==1.0", {"file": "https://example.org/six-1.0.whl"}, False),
        (GIT, {**GIT, "ref": "0123456789abcdef0123456789abcdef01234567"}, False),
        (1.11, {"version": "==1.0"}, False),
    ],
)
def test_outdated_default_pins(entry, pin, is_outdated):
    project = mock.Mock()
    project.pipfile.packages = {"Six": entry, "new": "==1.0"}
    project.lockfile._pylock_marker_environment.return_value = {"sys_platform": "linux"}

    names = get_outdated_default_pins(project, {"default": {"six": pin}})

    assert names == (["Six"] if is_outdated else [])


def test_excluded_default_entry_constrains_with_its_specifier(project, resolve):
    lock = project.lockfile.load()
    lock["default"]["six"]["markers"] = "sys_platform == 'other'"
    project.lockfile.write(lock)
    entry = b'six = {version = "==3.0", markers = "sys_platform == \'other\'"}'
    Path("Pipfile").write_bytes(PIPFILE.replace(b'six = "*"', entry))

    upgrade(project, packages=["new"], dev=True)

    pins = default_pins_used_for(resolve, "dev-packages")
    assert pins
    assert all(used["six"]["version"] == "==3.0" for used in pins)
    assert all(used["idna"] == {"version": "==1.0"} for used in pins)


def test_partial_lock_ignores_outdated_pins_without_default_constraints(
    project, monkeypatch
):
    settings = b"[pipenv]\nuse_default_constraints = false\n\n"
    Path("Pipfile").write_bytes(settings + PIPFILE.replace(b'six = "*"', b'six = "==2"'))
    lock_all = mock.Mock(side_effect=lock_every_package)
    monkeypatch.setattr("pipenv.utils.resolver.venv_resolve_deps", lock_all)

    do_lock(project, RoutineContext.from_cli(categories=("docs",)))

    assert lock_all.call_args.kwargs["resolved_default_deps"] is None
    assert Project(chdir=False).lockfile.load()["docs"] == {
        "sphinx": {"version": "==2.0"}
    }
