"""Unit tests for the ``pipenv build`` / ``pipenv publish`` CLI wiring (T3)."""

import pytest

from pipenv.cli.command import cli, cmd_build, cmd_publish
from pipenv.cli.options import build_parser
from pipenv.utils.publish_tools import ToolUnavailableError, require_tool


@pytest.mark.cli
def test_build_help_renders(capsys, monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("sys.argv", ["pipenv", "build", "--help"])
    assert cli() == 0
    out = capsys.readouterr().out
    assert "--wheel-only" in out
    assert "--sdist-only" in out
    assert "--outdir" in out
    assert "--no-isolation" in out
    assert "--json" in out


@pytest.mark.cli
def test_publish_help_renders(capsys, monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("sys.argv", ["pipenv", "publish", "--help"])
    assert cli() == 0
    out = capsys.readouterr().out
    assert "--repository" in out
    assert "--repository-url" in out
    assert "--config-file" in out
    assert "--dry-run" in out
    assert "--skip-existing" in out
    assert "--non-interactive" in out
    assert "--build" in out
    assert "--json" in out


@pytest.mark.cli
def test_build_rejects_wheel_only_and_sdist_only(capsys):
    import argparse

    args = argparse.Namespace(wheel_only=True, sdist_only=True)
    with pytest.raises(SystemExit) as excinfo:
        cmd_build(args, None)
    assert excinfo.value.code == 2
    assert "mutually exclusive" in capsys.readouterr().err


@pytest.mark.cli
def test_publish_rejects_repository_and_repository_url(capsys):
    import argparse

    args = argparse.Namespace(repository="pypi", repository_url="https://example.org")
    with pytest.raises(SystemExit) as excinfo:
        cmd_publish(args, None)
    assert excinfo.value.code == 2
    assert "mutually exclusive" in capsys.readouterr().err


@pytest.mark.cli
def test_build_rejects_unknown_flag():
    parser = build_parser()
    with pytest.raises(SystemExit) as excinfo:
        parser.parse_args(["build", "--definitely-not-a-flag"])
    assert excinfo.value.code == 2


@pytest.mark.cli
def test_publish_rejects_unknown_flag():
    parser = build_parser()
    with pytest.raises(SystemExit) as excinfo:
        parser.parse_args(["publish", "--definitely-not-a-flag"])
    assert excinfo.value.code == 2


@pytest.mark.cli
def test_build_parse_defaults():
    parser = build_parser()
    args = parser.parse_args(["build"])
    assert args.outdir == "dist"
    assert args.wheel_only is False
    assert args.sdist_only is False
    assert args.no_isolation is False
    assert args.json is False


@pytest.mark.cli
def test_publish_parse_defaults():
    parser = build_parser()
    args = parser.parse_args(["publish", "a.whl", "b.tar.gz"])
    assert args.paths == ["a.whl", "b.tar.gz"]
    assert args.repository is None
    assert args.repository_url is None
    assert args.dry_run is False
    assert args.build is False


@pytest.mark.cli
def test_require_tool_module_probe_succeeds(monkeypatch):
    class _Result:
        returncode = 0

    monkeypatch.setattr("subprocess.run", lambda *a, **k: _Result())
    cmd = require_tool("build", "build distributions")
    import sys

    assert cmd == [sys.executable, "-I", "-m", "build"]


@pytest.mark.cli
def test_require_tool_entry_point_fallback(monkeypatch):
    def fake_run(cmd, **kwargs):
        returncode = 0 if cmd == ["/usr/bin/twine", "--version"] else 1
        return type("R", (), {"returncode": returncode})()

    monkeypatch.setattr("subprocess.run", fake_run)
    monkeypatch.setattr("shutil.which", lambda name: "/usr/bin/twine")
    assert require_tool("twine", "upload distributions") == ["/usr/bin/twine"]


@pytest.mark.cli
def test_require_tool_missing_raises(monkeypatch):
    class _Result:
        returncode = 1

    monkeypatch.setattr("subprocess.run", lambda *a, **k: _Result())
    monkeypatch.setattr("shutil.which", lambda name: None)
    with pytest.raises(ToolUnavailableError) as excinfo:
        require_tool("build", "build distributions")
    message = str(excinfo.value)
    assert "python -m pip install build" in message
