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
