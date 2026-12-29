import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from pipenv.exceptions import PipenvUsageError, VirtualenvException
from pipenv.utils import pip, ram_venv
from pipenv.utils.venv_locator import VenvLocator
from pipenv.utils.virtualenv import write_venv_redirect


@pytest.mark.parametrize(
    ("mounts", "expected"),
    [
        ("/tmp rw - tmpfs", "/tmp"),
        ("/tmp rw - ext4", None),
        ("/tmp ro - tmpfs", None),
        ("/dev/shm rw,noexec - tmpfs", None),
        ("/tmp rw,noexec - tmpfs\n/dev/shm rw - tmpfs", "/dev/shm"),
        ("/dev/shm rw - tmpfs\n/tmp rw shared:4 - tmpfs", "/tmp"),
    ],
)
def test_mount_selection(monkeypatch, mounts, expected):
    monkeypatch.setattr(ram_venv.sys, "platform", "linux")
    data = "\n".join(f"5 1 0:4 / {row} none rw" for row in mounts.splitlines())
    monkeypatch.setattr(Path, "read_text", lambda *a, **kw: data)
    if expected:
        assert ram_venv._tmpfs_mount() == Path(expected)
    else:
        with pytest.raises(VirtualenvException, match="tmpfs"):
            ram_venv._tmpfs_mount()


@pytest.mark.skipif(os.name != "posix", reason="POSIX directory ownership")
def test_private_root(tmp_path, monkeypatch):
    monkeypatch.setattr(ram_venv, "_tmpfs_mount", lambda: tmp_path)
    path = ram_venv.ram_venv_path("demo")
    assert path.parent.stat().st_mode & 0o077 == 0
    assert ram_venv.ram_venv_path("demo") == path
    path.symlink_to(tmp_path)
    with pytest.raises(VirtualenvException, match="private"):
        ram_venv.ram_venv_path("demo")
    path.unlink()
    path.parent.chmod(0o755)
    with pytest.raises(VirtualenvException, match="private"):
        ram_venv.ram_venv_path("demo")
    path.parent.rmdir()
    path.parent.symlink_to(tmp_path)
    with pytest.raises(VirtualenvException, match="private"):
        ram_venv.ram_venv_path("demo")


@pytest.mark.parametrize("name", ["", ".", "..", "../outside", "/outside", "a/b"])
def test_ram_name_must_be_one_component(name):
    with pytest.raises(VirtualenvException, match="single directory"):
        ram_venv.ram_venv_path(name)


def test_ram_venv_does_not_touch_project_redirect(tmp_path, monkeypatch):
    project = MagicMock()
    project.s.PIPENV_VENV_IN_RAM = True
    project.s.PIPENV_CUSTOM_VENV_NAME = "demo"
    project.s.PIPENV_IGNORE_VIRTUALENVS = True
    project.pipfile.project_directory = str(tmp_path)
    location = tmp_path / "ram" / "demo"
    monkeypatch.setattr(ram_venv, "ram_venv_path", lambda name: location)
    assert VenvLocator(project).location == location
    assert not write_venv_redirect(project, location)
    redirect = tmp_path / ".venv"
    assert not redirect.exists()
    redirect.write_text("./persistent")
    assert VenvLocator(project).location == location
    project.s.PIPENV_VENV_IN_RAM = False
    assert VenvLocator(project).location == tmp_path / "persistent"


@pytest.mark.parametrize(
    ("setting", "override", "args", "expected"),
    [
        (None, None, [], []),
        ("deferred", None, [], ["--no-compile"]),
        ("deferred", "eager", [], ["--compile"]),
        ("eager", "deferred", [], ["--no-compile"]),
        (None, "deferred", ["--compile"], ["--compile"]),
        ("eager", None, ["--no-compile"], ["--no-compile"]),
        ("typo", None, [], None),
    ],
)
def test_bytecode_options(tmp_path, monkeypatch, setting, override, args, expected):
    project = MagicMock()
    project.settings = {"compile_bytecode": setting}
    project.s.PIPENV_CACHE_DIR = str(tmp_path)
    project.s.PIPENV_COMPILE_BYTECODE = override
    project.s.PIP_EXISTS_ACTION = "w"
    project.s.is_verbose.return_value = False
    calls = []

    def capture(cmd, **kwargs):
        calls.append([arg for arg in cmd if arg in ("--compile", "--no-compile")])
        return SimpleNamespace()

    monkeypatch.setattr(pip, "subprocess_run", capture)
    monkeypatch.setattr(pip, "project_python", lambda *a, **kw: "python")

    def install():
        pip.pip_install_deps(
            project,
            ["a --hash=sha256:123", "b"],
            [],
            requirements_dir=tmp_path,
            extra_pip_args=args,
        )

    if expected is None:
        with pytest.raises(PipenvUsageError, match="compile_bytecode"):
            install()
        assert not calls
    else:
        install()
        assert calls == [expected, expected]
