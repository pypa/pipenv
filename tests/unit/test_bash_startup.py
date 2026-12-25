import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from pipenv.shells import Bash, Shell


@pytest.mark.skipif(
    os.name != "posix" or not Path("/dev/fd").is_dir() or not shutil.which("bash"),
    reason="requires Bash and /dev/fd",
)
def test_bash_activates_after_bashrc_and_propagates_exit_status(tmp_path):
    venv = tmp_path / "a 'quoted' $venv"
    (venv / "bin").mkdir(parents=True)
    (tmp_path / ".bashrc").write_text("export STARTUP=loaded\n")
    (venv / "bin" / "activate").write_text(
        'export VIRTUAL_ENV="$STARTUP-active"\ndeactivate() { unset VIRTUAL_ENV; }\n'
    )
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import sys; from pipenv.shells import Bash; "
                "Bash('bash').fork_compat(sys.argv[1], '.', [])"
            ),
            str(venv),
        ],
        env={**os.environ, "HOME": str(tmp_path), "PIPENV_ACTIVE": "1"},
        input='echo "$VIRTUAL_ENV"\ndeactivate\necho "after:$PIPENV_ACTIVE:$VIRTUAL_ENV"\nexit 7\n',
        check=False,
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert result.returncode == 7, result.stderr
    assert "loaded-active" in result.stdout
    assert "after::" in result.stdout


def test_bash_with_arguments_keeps_compatibility_launcher(monkeypatch):
    calls = []
    monkeypatch.setattr(Shell, "fork_compat", lambda *a, **kw: calls.append((a, kw)))
    shell = Bash("bash")
    shell.fork_compat("venv", ".", ["pwd"], quiet=True)
    assert calls == [((shell, "venv", ".", ["pwd"]), {"quiet": True})]
