"""``Environment.activated`` must leave the process state as it found it."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import sysconfig
from contextlib import contextmanager, nullcontext
from pathlib import Path
from types import SimpleNamespace

import pytest

from pipenv.environment import Environment

OLD_ENVIRON = {
    "PATH": "old-path",
    "PYTHONPATH": "old-pythonpath",
    "VIRTUAL_ENV": "old-venv",
    "PYTHONHOME": "old-pythonhome",
    "PYTHONIOENCODING": "ascii",
    "PYTHONDONTWRITEBYTECODE": "old-flag",
}


class SentinelError(Exception):
    pass


def snapshot():
    return sys.prefix, list(sys.path), dict(os.environ)


@pytest.fixture(autouse=True)
def isolated_state():
    """Put the state back even when a test fails or ``activated`` leaks."""
    prefix, path, environ = snapshot()
    for name in OLD_ENVIRON:
        os.environ.pop(name, None)
    yield
    sys.prefix = prefix
    sys.path = path
    os.environ.clear()
    os.environ.update(environ)


@pytest.fixture
def venv(tmp_path, monkeypatch):
    """A prefix with library directories, and stubs for every interpreter call."""
    prefix = tmp_path / "venv"
    paths = sysconfig.get_paths("venv", vars={"base": prefix, "platbase": prefix})
    for key in ("purelib", "platlib"):
        Path(paths[key]).mkdir(parents=True, exist_ok=True)

    def report_prefix(cmd):
        assert cmd[1:] == ["-c", "import sys; print(sys.prefix)"]
        return subprocess.CompletedProcess(cmd, 0, stdout=f"{prefix}\n", stderr="")

    import_path = [str(prefix / "stdlib"), paths["purelib"]]
    monkeypatch.setattr(Environment, "get_paths", lambda self: dict(paths))
    monkeypatch.setattr("pipenv.environment.subprocess_run", report_prefix)
    monkeypatch.setattr("pipenv.utils.shell.load_path", lambda _: list(import_path))
    return SimpleNamespace(prefix=prefix, paths=paths, import_path=import_path)


@pytest.fixture(params=[False, True], ids=["normal-exit", "exception"])
def activated(request):
    """Enter ``env.activated()``, leave it either way and compare the state."""

    @contextmanager
    def activate(env):
        before = snapshot()
        error = SentinelError()
        expected = pytest.raises(SentinelError) if request.param else nullcontext()
        with expected as caught:
            with env.activated() as active:
                yield active
                if request.param:
                    raise error
        if request.param:
            assert caught.value is error
        assert snapshot() == before

    return activate


@pytest.mark.parametrize("old_environ", [{}, OLD_ENVIRON], ids=["absent", "set"])
def test_virtualenv_is_selected_and_state_restored(venv, activated, old_environ):
    os.environ.update(old_environ)
    env = Environment(prefix=venv.prefix, is_venv=True)

    with activated(env) as active:
        assert active is True
        assert Path(sys.prefix) == venv.prefix
        assert sys.path == venv.import_path
        scripts, prefix, *rest = os.environ["PATH"].split(os.pathsep)
        assert Path(scripts) == Path(venv.paths["scripts"])
        assert Path(prefix).samefile(venv.prefix)
        assert rest == [old_environ.get("PATH", "")]
        assert Path(os.environ["VIRTUAL_ENV"]).samefile(venv.prefix)
        assert venv.paths["purelib"] in os.environ["PYTHONPATH"].split(os.pathsep)
        assert "old-pythonpath" not in os.environ["PYTHONPATH"]
        assert os.environ["PYTHONIOENCODING"] == "utf-8"
        assert os.environ["PYTHONDONTWRITEBYTECODE"] == "1"

        # Changes made by the caller must not outlive the block either.
        sys.path.append("added-in-block")
        os.environ["ADDED_IN_BLOCK"] = "1"


@pytest.mark.parametrize("removed_later", [False, True])
def test_missing_virtualenv_changes_nothing(venv, activated, removed_later):
    if not removed_later:
        shutil.rmtree(venv.prefix)
    env = Environment(prefix=venv.prefix, is_venv=True)
    if removed_later:
        shutil.rmtree(venv.prefix)
    os.environ.update(OLD_ENVIRON)
    before = snapshot()

    with activated(env) as active:
        assert active is False
        assert snapshot() == before


@pytest.mark.parametrize(
    "use_system, active_venv, environ_replaced",
    [(False, False, True), (False, True, False), (True, False, False)],
    ids=["no-active-environment", "active-environment", "system"],
)
def test_current_interpreter(venv, activated, use_system, active_venv, environ_replaced):
    old_environ = dict(OLD_ENVIRON)
    if not active_venv:
        del old_environ["VIRTUAL_ENV"]
    os.environ.update(old_environ)
    project = SimpleNamespace(s=SimpleNamespace(PIPENV_USE_SYSTEM=use_system))
    env = Environment(project=project, sources=["unused"], pipfile={"packages": {}})
    assert env.is_venv is False

    with activated(env) as active:
        assert active is True
        assert os.environ.get("VIRTUAL_ENV") == old_environ.get("VIRTUAL_ENV")
        if environ_replaced:
            entries = os.environ["PYTHONPATH"].split(os.pathsep)
            assert venv.paths["purelib"] in entries
            assert "PYTHONHOME" not in os.environ
        else:
            assert os.environ["PYTHONPATH"] == "old-pythonpath"
            assert os.environ["PYTHONHOME"] == "old-pythonhome"
