import os
from unittest.mock import MagicMock, patch

import pytest

from pipenv.cmdparse import Script
from pipenv.routines import shell
from pipenv.routines.shell import _run_script_sequence


@pytest.mark.run
@pytest.mark.script
def test_script_sequence_uses_each_steps_path(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    for directory in ("default", "custom"):
        tool = tmp_path / directory / "tool.exe"
        tool.parent.mkdir()
        tool.touch(mode=0o755)

    script = Script.parse(
        ["PATH=custom tool.exe", "tool.exe", "PATH=missing:$PATH tool.exe"]
    )
    with patch("pipenv.routines.shell.subprocess.run") as run:
        run.return_value.returncode = 0
        with pytest.raises(SystemExit) as excinfo:
            _run_script_sequence(script, {"PATH": "default"})

    assert excinfo.value.code == 0
    assert [call.args[0][0] for call in run.call_args_list] == [
        os.path.join("custom", "tool.exe"),
        os.path.join("default", "tool.exe"),
        os.path.join("default", "tool.exe"),
    ]


@pytest.mark.run
@pytest.mark.script
def test_script_path_extends_the_virtualenv_path(monkeypatch, tmp_path):
    monkeypatch.setenv("PATH", "inherited")
    project = MagicMock()
    project.s.is_verbose.return_value = False
    project.venv_locator.location = tmp_path / "env"
    project.pipfile.build_script.return_value = Script.parse(
        f"PATH=custom{os.pathsep}$PATH LABEL=$PATH tool"
    )

    runner = "do_run_nt" if os.name == "nt" else "do_run_posix"
    with patch.object(shell, "ensure_project"), patch.object(shell, runner) as run:
        shell.do_run(project, "check", [])

    env = run.call_args.kwargs["env"]
    scripts = str(shell.virtualenv_scripts_dir(project.venv_locator.location))
    assert env["PATH"] == os.pathsep.join(["custom", scripts, "inherited"])
    assert env["LABEL"] == "$PATH"
    assert os.environ["PATH"] == "inherited"


@pytest.mark.run
@pytest.mark.script
def test_sequence_expands_path_in_child_environment(monkeypatch):
    monkeypatch.setenv("PATH", "outer")
    script = Script.parse([f"PATH=tools{os.pathsep}${{PATH}} task", "task"])
    with (
        patch.object(shell, "system_which", return_value="task"),
        patch("pipenv.routines.shell.subprocess.run") as run,
    ):
        run.return_value.returncode = 0
        with pytest.raises(SystemExit) as excinfo:
            _run_script_sequence(script, {"PATH": "inherited"})

    assert excinfo.value.code == 0
    assert [call.kwargs["env"]["PATH"] for call in run.call_args_list] == [
        os.pathsep.join(["tools", "inherited"]),
        "inherited",
    ]
