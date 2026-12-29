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
    checkout = tmp_path / "project"
    checkout.mkdir()
    project.pipfile.project_directory = str(checkout)
    location = tmp_path / "ram" / "demo"
    monkeypatch.setattr(ram_venv, "ram_venv_path", lambda name: location)
    assert VenvLocator(project).location == location
    assert not write_venv_redirect(project, location)
    redirect = checkout / ".venv"
    assert not redirect.exists()
    redirect.write_text("./persistent")
    assert VenvLocator(project).location == location
    project.s.PIPENV_VENV_IN_RAM = False
    assert VenvLocator(project).location == checkout / "persistent"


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


@pytest.mark.parametrize("python", ["./python", "../tools/python", "bin/python"])
def test_relative_interpreter_is_one_component_in_ram(python):
    project = MagicMock()
    project.pipfile.name = "demo"
    project.pipfile.location = "/example/Pipfile"
    project.s.PIPENV_CUSTOM_VENV_NAME = None
    project.s.PIPENV_PYTHON = python
    project.s.PIPENV_VENV_IN_RAM = True
    locator = VenvLocator(project)
    assert locator.name == Path(locator.name).name
    assert locator.name.endswith("-python")
    project.s.PIPENV_VENV_IN_RAM = False
    assert locator.name.endswith(f"-{python}")


@pytest.mark.parametrize(
    ("explicit", "dotenv", "expected"),
    [
        ({"PIPENV_VENV_IN_RAM": "1"}, "PIPENV_VENV_IN_RAM=0", True),
        ({"PIPENV_VENV_IN_RAM": "0"}, "PIPENV_VENV_IN_RAM=1", False),
        ({"PIPENV_NO_VENV_IN_RAM": "1"}, "PIPENV_VENV_IN_RAM=1", False),
        ({}, "PIPENV_VENV_IN_RAM=1", True),
    ],
)
def test_dotenv_respects_explicit_ram_selection(
    tmp_path, monkeypatch, explicit, dotenv, expected
):
    from pipenv.utils.environment import load_dot_env

    for name in ("PIPENV_VENV_IN_RAM", "PIPENV_NO_VENV_IN_RAM"):
        monkeypatch.setenv(name, "0")
        monkeypatch.delenv(name)
    for name, value in explicit.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("PIPENV_NOSPIN", "0")
    (tmp_path / ".env").write_text(dotenv + "\nPIPENV_NOSPIN=1\n")
    project = SimpleNamespace(
        s=SimpleNamespace(PIPENV_DONT_LOAD_ENV=False, PIPENV_DOTENV_LOCATION=None),
        pipfile=SimpleNamespace(project_directory=str(tmp_path)),
    )
    load_dot_env(project, quiet=True)
    assert project.s.PIPENV_VENV_IN_RAM is expected
    assert project.s.PIPENV_NOSPIN
    for name, value in explicit.items():
        assert os.environ[name] == value


def test_memory_limits_check_ancestors_and_ignore_unlimited(tmp_path):
    proc = tmp_path / "proc"
    (proc / "self").mkdir(parents=True)
    (proc / "meminfo").write_text("MemAvailable: 524288 kB\n")
    (proc / "self/cgroup").write_text("0::/job/worker\n")
    groups = tmp_path / "groups"
    job = groups / "job"
    worker = job / "worker"
    worker.mkdir(parents=True)
    (worker / "memory.max").write_text("max\n")
    (job / "memory.max").write_text("104857600\n")
    (job / "memory.current").write_text("83886080\n")
    assert list(ram_venv._memory_limits(proc, groups)) == [
        ("host memory", 536870912),
        ("cgroup memory", 20971520),
    ]


def test_missing_memory_counters_are_optional(tmp_path):
    assert not list(ram_venv._memory_limits(tmp_path, tmp_path))


@pytest.mark.parametrize(
    ("free", "memory", "warning"),
    [
        (16, 512, "tmpfs space"),
        (512, 32, "cgroup memory"),
        (512, 512, None),
    ],
)
def test_ram_capacity_warning(tmp_path, monkeypatch, capsys, free, memory, warning):
    monkeypatch.setattr(
        ram_venv, "_memory_limits", lambda *args: [("cgroup memory", memory * 2**20)]
    )
    monkeypatch.setattr(
        ram_venv.shutil, "disk_usage", lambda path: SimpleNamespace(free=free * 2**20)
    )
    ram_venv.warn_if_low_memory(tmp_path)
    stderr = capsys.readouterr().err
    if warning:
        assert warning in stderr
    else:
        assert not stderr
