import os

import pytest

from pipenv import shells


@pytest.mark.parametrize(
    ("config", "expected"),
    [
        (None, "project_env"),
        (b"home = /usr/bin\n", "project_env"),
        (b"home = /caf\xe9\n", "project_env"),
        (b"prompt = ''\n", "project_env"),
        (b"prompt = 'my project-3.12'\n", "my project-3.12"),
        ('prompt = "café"\n'.encode(), "café"),
        (b"prompt = $HOME\\u`name`%n!\n", "_HOME_u_name__n_"),
    ],
)
def test_fork_prompt(tmp_path, monkeypatch, config, expected):
    venv = tmp_path / "project$env"
    venv.mkdir()
    if config is not None:
        (venv / "pyvenv.cfg").write_bytes(config)

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("VIRTUAL_ENV", "")
    monkeypatch.setenv("PS1", r"\u$ ")
    monkeypatch.setenv("PROMPT", "$P$G")
    monkeypatch.setattr(shells, "_handover", lambda cmd, args: None)

    shells.Shell("test").fork(venv, tmp_path, [])
    assert os.environ["PS1"] == rf"({expected}) \u$ "
    assert os.environ["PROMPT"] == f"({expected}) $P$G"
    assert os.environ["VIRTUAL_ENV"] == str(venv)


@pytest.mark.skipif(os.name != "posix", reason="POSIX process detection")
@pytest.mark.parametrize(
    ("argv", "expected"),
    [
        (["-bash"], ("bash", "/bin/bash")),
        (["/usr/bin/qemu-aarch64", "/bin/sh"], ("sh", "/bin/sh")),
        (["rosetta", "/bin/zsh"], ("zsh", "/bin/zsh")),
        (["/usr/bin/python3.11", "/opt/bin/xonsh"], ("xonsh", "/opt/bin/xonsh")),
    ],
)
def test_running_shell(monkeypatch, argv, expected):
    monkeypatch.setenv("SHELL", "/bin/bash")
    monkeypatch.setattr(shells.os, "getppid", lambda: 123)
    monkeypatch.setattr(shells, "_parent_command", lambda pid: (1, argv))
    monkeypatch.setattr(shells.os.path, "isfile", lambda path: path == "/opt/bin/xonsh")
    assert shells._running_shell() == expected


def test_parent_command_proc(monkeypatch):
    files = {
        "stat": b"123 (wrapped) shell) S 42 123 0",
        "cmdline": b"/opt/my shells/bash\0-i\0",
    }
    monkeypatch.setattr(shells.sys, "platform", "linux")
    monkeypatch.setattr(shells.Path, "read_bytes", lambda path: files[path.name])
    assert shells._parent_command(123) == (42, ["/opt/my shells/bash", "-i"])


def test_parent_command_ps(monkeypatch):
    def ps(command, **kwargs):
        assert command[command.index("-p") + 1] == "123"
        return b"  42 /usr/local/bin/fish -i\n"

    monkeypatch.setattr(shells.sys, "platform", "darwin")
    monkeypatch.setattr(shells.subprocess, "check_output", ps)
    assert shells._parent_command(123) == (42, ["/usr/local/bin/fish", "-i"])


def test_windows_shell_without_comspec(monkeypatch):
    import ctypes
    from unittest.mock import Mock

    kernel = Mock()
    monkeypatch.setattr(ctypes, "WinDLL", lambda *a, **kw: kernel, raising=False)
    monkeypatch.setattr(shells.os, "getppid", lambda: 123)
    kernel.CreateToolhelp32Snapshot.return_value = 11
    processes = iter([(123, 42, "pipenv.exe"), (42, 1, "pwsh.exe")])

    def next_process(handle, pointer):
        entry = pointer._obj
        try:
            entry.pid, entry.parent, entry.exe = next(processes)
        except StopIteration:
            return False
        return True

    path = r"C:\Program Files\PowerShell\7\pwsh.exe"

    def image_name(handle, flags, buffer, size):
        buffer.value = path
        return True

    kernel.Process32FirstW.side_effect = next_process
    kernel.Process32NextW.side_effect = next_process
    kernel.OpenProcess.return_value = 22
    kernel.QueryFullProcessImageNameW.side_effect = image_name
    assert shells._windows_shell() == ("pwsh", path)
    assert [call.args[0].value for call in kernel.CloseHandle.call_args_list] == [11, 22]
