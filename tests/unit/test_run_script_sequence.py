import os
from unittest.mock import patch

import pytest

from pipenv.cmdparse import Script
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
