"""``pipenv install -r`` leaves the project files in step when it fails."""

from contextlib import contextmanager
from types import SimpleNamespace
from unittest import mock

import pytest

from pipenv.exceptions import DeployException, PipenvException
from pipenv.project import Project
from pipenv.routines.context import RoutineContext
from pipenv.routines.install import do_install, restore_files_on_failure
from pipenv.utils.locking import atomic_open_for_write
from pipenv.utils.pylock import PylockError

PIPFILE = b"""\
# Keep this comment\r
[packages]\r
six = "*"\r
"""
PYPROJECT = b"""\
[project]\r
name = "demo"\r
version = "1.0"\r
dependencies = ["six"]  # Keep this comment\r
"""
LOCK = b'{"_meta": {"hash": {"sha256": "before"}}, "default": {}, "develop": {}}'
OTHER_LOCK = b'{"written": "by something else"}'
EDIT = b"# saved meanwhile\n"
IMPORTED = b"idna"
URL = "https://example.org/requirements.txt"


def run_install(requirementstxt="reqs.txt", *, project=None, **options):
    ctx = RoutineContext.from_cli(requirementstxt=requirementstxt, **options)
    do_install(project or Project(chdir=False), ctx)


def save_edit(manifest, edit=EDIT):
    with manifest.open("ab") as f:
        f.write(edit)


@pytest.fixture(autouse=True)
def pipeline(monkeypatch):
    """Import and lock for real, without a virtualenv, an index or an install."""
    pipeline = SimpleNamespace(
        setup=mock.Mock(), download=mock.Mock(), resolve=mock.Mock(), install=mock.Mock()
    )

    def resolve(deps, *, pipfile_category, lockfile, **kwargs):
        pipeline.resolve()
        section = "default" if pipfile_category == "packages" else "develop"
        lockfile[section] = {name: {"version": "==2.0"} for name in deps}
        return lockfile[section]

    monkeypatch.setattr("pipenv.utils.resolver.venv_resolve_deps", resolve)
    for name, step in (
        ("ensure_project", pipeline.setup),
        ("download_file", pipeline.download),
        ("do_install_dependencies", pipeline.install),
    ):
        monkeypatch.setattr(f"pipenv.routines.install.{name}", step)
    return pipeline


@pytest.fixture
def directory(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("PIPENV_PIPFILE", raising=False)
    monkeypatch.setenv("PIPENV_NO_INHERIT", "1")
    (tmp_path / "reqs.txt").write_bytes(b"idna\n")
    return tmp_path


@pytest.fixture(params=["Pipfile", "pyproject.toml"])
def manifest(request, directory):
    manifest = directory / request.param
    if manifest.name == "Pipfile":
        manifest.write_bytes(PIPFILE)
        (directory / "Pipfile.lock").write_bytes(LOCK)
    else:
        manifest.write_bytes(PYPROJECT)
    return manifest


def read_files(directory):
    return {path.name: path.read_bytes() for path in directory.iterdir()}


@pytest.mark.parametrize("step", ["resolve", "install"])
@pytest.mark.parametrize("failure", [KeyboardInterrupt(), SystemExit(1)])
@pytest.mark.parametrize("flags", [{}, {"dev": True}])
def test_failure_restores_files(manifest, pipeline, step, failure, flags):
    before = read_files(manifest.parent)

    def fail(*args, **kwargs):
        assert IMPORTED in manifest.read_bytes()
        raise failure

    getattr(pipeline, step).side_effect = fail
    with pytest.raises(type(failure)):
        run_install(**flags)
    assert read_files(manifest.parent) == before


def test_failed_deploy_restores_pipfile(directory):
    (directory / "Pipfile").write_bytes(PIPFILE)
    (directory / "Pipfile.lock").write_bytes(LOCK)
    before = read_files(directory)
    with pytest.raises(DeployException):
        run_install(deploy=True)
    assert read_files(directory) == before


def test_partial_import_is_undone(manifest):
    (manifest.parent / "reqs.txt").write_bytes(
        b"-i https://example.org/simple\nidna\nsix=1.0\n"
    )
    before = read_files(manifest.parent)
    with pytest.raises(SystemExit):
        run_install()
    assert read_files(manifest.parent) == before


def test_failure_removes_the_pipfile_it_created(directory, pipeline):
    before = read_files(directory)
    pipeline.setup.side_effect = lambda project, **kwargs: project.pipfile.write_toml(
        {"packages": {}}
    )
    pipeline.install.side_effect = OSError("failed")
    with pytest.raises(OSError, match="failed"):
        run_install()
    assert read_files(directory) == before


@pytest.mark.parametrize("step", ["download", "resolve", "install"])
def test_failure_keeps_an_edit_that_something_else_saved(
    manifest, pipeline, caplog, step
):
    def fail(*args, **kwargs):
        save_edit(manifest)
        raise OSError("failed")

    caplog.set_level("WARNING", logger="pipenv")
    getattr(pipeline, step).side_effect = fail
    with pytest.raises((OSError, SystemExit)):
        run_install(URL if step == "download" else "reqs.txt")
    assert manifest.read_bytes().endswith(EDIT)
    assert "was edited while pipenv was running" in caplog.text


def test_failure_keeps_an_edit_saved_right_after_the_import(
    directory, monkeypatch, pipeline
):
    manifest = directory / "pyproject.toml"
    manifest.write_bytes(PYPROJECT)

    @contextmanager
    def open_for_write(*args, **kwargs):
        with atomic_open_for_write(*args, **kwargs) as f:
            yield f
        save_edit(manifest)

    monkeypatch.setattr("pipenv.utils.locking.atomic_open_for_write", open_for_write)
    pipeline.install.side_effect = OSError("failed")
    with pytest.raises(OSError, match="failed"):
        run_install(skip_lock=True)
    assert manifest.read_bytes().endswith(EDIT)


@pytest.mark.parametrize("deploy", [False, True])
def test_failure_with_a_named_package_restores_files(
    directory, monkeypatch, pipeline, caplog, deploy
):
    def upgrade(project, ctx):
        with restore_files_on_failure(project):
            project.pipfile.write_toml({"packages": {"attrs": "*"}})
            raise OSError("failed")

    monkeypatch.setattr("pipenv.routines.update.do_update", upgrade)
    (directory / "Pipfile").write_bytes(PIPFILE)
    before = read_files(directory)
    caplog.set_level("WARNING", logger="pipenv")
    pipeline.install.side_effect = OSError("failed")
    with pytest.raises(OSError, match="failed"):
        run_install(packages=("attrs",), deploy=deploy)
    assert read_files(directory) == before
    assert "was edited" not in caplog.text


@pytest.mark.parametrize("step", ["resolve", "install"])
def test_failure_with_the_editable_project_restores_files(directory, pipeline, step):
    (directory / "pyproject.toml").write_bytes(PYPROJECT)
    before = read_files(directory)
    getattr(pipeline, step).side_effect = SystemExit(1)
    with pytest.raises(SystemExit):
        run_install(editable_packages=(".",))
    assert read_files(directory) == before


def test_import_stops_if_the_manifest_was_edited_during_setup(manifest, pipeline):
    pipeline.setup.side_effect = lambda *args, **kwargs: save_edit(manifest)
    original = manifest.read_bytes()
    with pytest.raises(PipenvException, match="edited before pipenv could write it"):
        run_install()
    assert manifest.read_bytes() == original + EDIT


def test_failure_keeps_a_lock_that_something_else_wrote(directory, pipeline):
    (directory / "Pipfile").write_bytes(PIPFILE)
    lock = directory / "Pipfile.lock"
    lock.write_bytes(LOCK)

    def fail(*args, **kwargs):
        lock.write_bytes(OTHER_LOCK)
        raise OSError("failed")

    pipeline.resolve.side_effect = fail
    with pytest.raises(SystemExit):
        run_install()
    assert (directory / "Pipfile").read_bytes() == PIPFILE
    assert lock.read_bytes() == OTHER_LOCK


def test_skip_lock_does_not_read_the_locks(directory, pipeline):
    (directory / "Pipfile").write_bytes(PIPFILE)
    pipeline.install.side_effect = OSError("failed")
    with mock.patch("pipenv.routines.install._read_lock_bytes") as read_lock_bytes:
        with pytest.raises(OSError, match="failed"):
            run_install(skip_lock=True)
    assert (directory / "Pipfile").read_bytes() == PIPFILE
    read_lock_bytes.assert_not_called()


@pytest.mark.parametrize("edit", [b"", EDIT])
def test_failed_pylock_write_keeps_the_import(directory, monkeypatch, pipeline, edit):
    pipfile = directory / "Pipfile"
    pipfile.write_bytes(PIPFILE + b"[pipenv]\r\nuse_pylock = true\r\n")
    pipeline.resolve.side_effect = lambda: save_edit(pipfile, edit)
    project = Project(chdir=False)
    monkeypatch.setattr(
        project.lockfile, "write", mock.Mock(side_effect=PylockError("no pylock"))
    )
    with pytest.raises(SystemExit):
        run_install(project=project)
    assert IMPORTED in pipfile.read_bytes()
    assert pipfile.read_bytes().endswith(edit)


def test_success_keeps_the_import(manifest):
    with pytest.raises(SystemExit) as error:
        run_install()
    assert error.value.code == 0
    assert IMPORTED in manifest.read_bytes()
