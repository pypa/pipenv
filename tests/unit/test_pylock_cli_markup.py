"""``pipenv pylock`` must print dynamic paths, metadata, and errors literally."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pytest

from pipenv.cli import command
from pipenv.cli.command import cmd_pylock
from pipenv.patched.pip._vendor.rich.console import Console
from pipenv.utils.pylock import PylockFile, PylockFormatError, PylockVersionError


@pytest.fixture(autouse=True)
def fixed_console_width(monkeypatch):
    """Keep terminal wrapping independent of the caller's COLUMNS setting."""
    monkeypatch.setattr(command, "console", Console(width=240, highlight=False))
    monkeypatch.setattr(command, "err", Console(width=240, stderr=True))


def _make_args(**overrides):
    defaults = {
        "dev_groups": "dev",
        "generate": False,
        "from_pyproject": False,
        "validate": False,
        "output": None,
    }
    defaults.update(overrides)
    return SimpleNamespace(**defaults)


def _make_state(tmp_path, pylock_location=None, lockfile_exists=True):
    project = mock.MagicMock()
    project.lockfile.exists = lockfile_exists
    project.lockfile.location = str(tmp_path / "Pipfile.lock")
    project.lockfile.pylock_output_path = tmp_path / "pylock.toml"
    project.lockfile.pylock_location = pylock_location
    project.pipfile.project_directory = str(tmp_path)
    return SimpleNamespace(project=project)


@pytest.mark.parametrize(
    "exc_cls, message",
    [
        (PylockFormatError, "packages[0].name: invalid [/bad] [red]pkg[/red]"),
        (
            PylockFormatError,
            "packages[0].name: [/bad]\n"
            "packages[1].name: [red]hidden[/red]\n"
            r"path: C:\project\[1]\pylock.toml" + "\\",
        ),
        (PylockVersionError, "Unsupported lock-version [/bad] [red]2.0[/red]"),
        (ValueError, "TOML parse error near :smile: [/bad] [red]section[/red]"),
    ],
    ids=["format-single", "format-multi", "version-error", "generic-error"],
)
def test_pylock_validate_errors_print_literally(
    monkeypatch, capsys, tmp_path, exc_cls, message
):
    pylock_path = tmp_path / "pylock.toml"
    pylock_path.write_text('lock-version = "1.0"\n', encoding="utf-8")
    state = _make_state(tmp_path, pylock_location=pylock_path)

    def _raise(*args, **kwargs):
        raise exc_cls(message)

    monkeypatch.setattr(PylockFile, "from_path", classmethod(_raise))

    with pytest.raises(SystemExit) as exc:
        cmd_pylock(_make_args(validate=True), state)

    assert exc.value.code == 1
    stderr = capsys.readouterr().err
    for line in message.splitlines():
        assert line in stderr


def test_pylock_validate_prints_literal_metadata(capsys, tmp_path):
    pylock_path = tmp_path / "pylock.toml"
    pylock_path.write_text(
        'lock-version = "1.0"\ncreated-by = "demo :smile: [red]tool[/red]"\npackages = []\n',
        encoding="utf-8",
    )
    state = _make_state(tmp_path, pylock_location=pylock_path)

    cmd_pylock(_make_args(validate=True), state)

    assert "Created by: demo :smile: [red]tool[/red]" in capsys.readouterr().out


def test_pylock_generate_and_from_pyproject_paths_and_errors(
    monkeypatch, capsys, tmp_path
):
    weird_dir = tmp_path / "[/bad]" / "[red]dir[/red]"
    weird_dir.mkdir(parents=True)
    output_path = weird_dir / "pylock.toml"
    (tmp_path / "pyproject.toml").write_text("[project]\nname = 'x'\n", encoding="utf-8")

    fake_pylock = mock.MagicMock()
    monkeypatch.setattr(
        PylockFile, "from_lockfile", classmethod(lambda cls, **kw: fake_pylock)
    )
    monkeypatch.setattr(
        PylockFile, "from_pyproject", classmethod(lambda cls, **kw: fake_pylock)
    )

    state = _make_state(tmp_path)
    cmd_pylock(_make_args(generate=True, output=str(output_path)), state)
    out = capsys.readouterr().out.replace("\n", "")
    assert str(output_path) in out

    cmd_pylock(_make_args(from_pyproject=True, output=str(output_path)), state)
    out = capsys.readouterr().out.replace("\n", "")
    assert str(output_path) in out

    def _fail(*args, **kwargs):
        raise RuntimeError("boom [/bad] [red]msg[/red]")

    monkeypatch.setattr(PylockFile, "from_lockfile", classmethod(_fail))
    with pytest.raises(SystemExit) as exc:
        cmd_pylock(_make_args(generate=True, output=str(output_path)), state)
    assert exc.value.code == 1
    assert "boom [/bad] [red]msg[/red]" in capsys.readouterr().err


def test_pylock_info_mode_path_and_parse_error(monkeypatch, capsys, tmp_path):
    weird_path = Path(tmp_path / "[/bad]" / "pylock.toml")
    fake_pylock = SimpleNamespace(
        lock_version="1.0",
        created_by="pipenv [/bad]",
        packages=[],
    )
    monkeypatch.setattr(
        PylockFile, "from_path", classmethod(lambda cls, path: fake_pylock)
    )

    state = _make_state(tmp_path, pylock_location=weird_path)
    cmd_pylock(_make_args(), state)
    out = capsys.readouterr().out.replace("\n", "")
    assert str(weird_path) in out
    assert "pipenv [/bad]" in out

    for win_path in (r"C:\project\[1]\pylock.toml", "C:\\temp\\"):
        state = _make_state(tmp_path, pylock_location=win_path)
        cmd_pylock(_make_args(), state)
        out = capsys.readouterr().out.replace("\n", "")
        assert f"pylock.toml: {win_path}" in out

    def _fail(*args, **kwargs):
        raise ValueError("bad toml [/bad] [red]x[/red]")

    monkeypatch.setattr(PylockFile, "from_path", classmethod(_fail))
    cmd_pylock(_make_args(), state)
    err_out = capsys.readouterr().err
    assert "bad toml [/bad] [red]x[/red]" in err_out


@pytest.mark.parametrize("with_pipfile", [False, True])
def test_skeleton_explains_limits_and_preserves_existing_lock(
    tmp_path, capsys, monkeypatch, with_pipfile
):
    from pipenv.project import Project

    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("PIPENV_PIPFILE", raising=False)
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "demo"\ndependencies = ["idna==3.10"]\n', encoding="utf-8"
    )
    if with_pipfile:
        (tmp_path / "Pipfile").write_text("[packages]\n", encoding="utf-8")
    state = SimpleNamespace(project=Project(chdir=False))
    cmd_pylock(_make_args(), state)
    guidance = capsys.readouterr().out
    args = _make_args(from_pyproject=True)
    cmd_pylock(args, state)
    output = capsys.readouterr().out
    assert "cannot be installed" in output
    assert "preview" in guidance
    for message in (guidance, output):
        if with_pipfile:
            assert "reads dependencies from Pipfile" in message
            assert "pipenv pylock --generate" in message
        else:
            assert "pipenv lock" in message
            assert "resolve dependencies from pyproject.toml" in message
            assert "Pipfile" not in message
    lock = tmp_path / "pylock.toml"
    original = b"existing lock"
    lock.write_bytes(original)
    with pytest.raises(SystemExit) as exc:
        cmd_pylock(args, state)
    assert exc.value.code == 1
    assert "--output" in capsys.readouterr().err
    assert lock.read_bytes() == original
