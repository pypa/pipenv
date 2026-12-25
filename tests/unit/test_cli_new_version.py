"""Tests for the T4 CLI scaffolding: ``pipenv new`` / ``pipenv version`` and the
``--group`` / ``--optional`` selectors on install/uninstall/upgrade."""

import sys

import pytest

from pipenv.cli.command import _DISPATCH, _get_subparser, cli
from pipenv.cli.options import build_parser


def test_new_help_renders_app_and_backend():
    parser = build_parser()
    sub = _get_subparser(parser, "new")
    assert sub is not None
    help_text = sub.format_help()
    assert "--app" in help_text
    assert "--backend" in help_text
    assert "Scaffold an application" in help_text


def test_new_unknown_flag_exits_2():
    with pytest.raises(SystemExit) as exc_info:
        build_parser().parse_args(["new", "--nope"])
    assert exc_info.value.code == 2


def test_new_parses_all_flags():
    args = build_parser().parse_args(
        [
            "new",
            "my-library",
            "--app",
            "--backend",
            "hatchling",
            "--import-name",
            "my_library",
            "--requires-python",
            ">=3.9",
            "--yes",
        ]
    )
    assert args.name == "my-library"
    assert args.app is True
    assert args.backend == "hatchling"
    assert args.import_name == "my_library"
    assert args.requires_python == ">=3.9"
    assert args.yes is True


def test_new_backend_defaults_to_setuptools():
    args = build_parser().parse_args(["new", "my-library"])
    assert args.backend == "setuptools"
    assert args.app is False
    assert args.yes is False
    assert args.import_name is None
    assert args.requires_python is None


def test_new_dispatch_returns_stub_code(monkeypatch, capsys, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "argv", ["pipenv", "new", "my-library"])
    with pytest.raises(SystemExit) as exc_info:
        cli()
    assert exc_info.value.code == 1
    captured = capsys.readouterr()
    assert "pipenv new is not available in this installation yet" in captured.err


def test_version_help_renders():
    parser = build_parser()
    sub = _get_subparser(parser, "version")
    assert sub is not None
    help_text = sub.format_help()
    assert "KIND" in help_text
    # The subcommand description shows up in the root parser's help listing.
    assert "Show or set the project version" in parser.format_help()


def test_version_accepts_optional_kind():
    args = build_parser().parse_args(["version"])
    assert args.kind == ""
    for kind in ("patch", "minor", "major", "1.2.3"):
        assert build_parser().parse_args(["version", kind]).kind == kind


def test_version_dispatch_returns_stub_code(monkeypatch, capsys, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "argv", ["pipenv", "version"])
    with pytest.raises(SystemExit) as exc_info:
        cli()
    assert exc_info.value.code == 1
    captured = capsys.readouterr()
    assert "pipenv version is not available in this installation yet" in captured.err


def test_dispatch_table_contains_new_and_version():
    assert callable(_DISPATCH["new"])
    assert callable(_DISPATCH["version"])


def test_init_accepts_new_package_flags():
    args = build_parser().parse_args(
        [
            "init",
            "--package",
            "--name",
            "foo",
            "--import-name",
            "foo",
            "--backend",
            "setuptools",
            "--requires-python",
            ">=3.9",
            "--non-interactive",
        ]
    )
    assert args.package is True
    assert args.name == "foo"
    assert args.import_name == "foo"
    assert args.backend == "setuptools"
    assert args.requires_python == ">=3.9"
    assert args.non_interactive is True


def test_init_new_flag_defaults():
    args = build_parser().parse_args(["init"])
    assert args.package is False
    assert args.name is None
    assert args.import_name is None
    assert args.backend is None
    assert args.requires_python is None
    assert args.non_interactive is False


def test_init_backend_rejects_unknown_choice():
    with pytest.raises(SystemExit) as exc_info:
        build_parser().parse_args(["init", "--package", "--backend", "flit"])
    assert exc_info.value.code == 2


def test_init_package_stub_prints_message_and_exits(monkeypatch, capsys, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "argv", ["pipenv", "init", "--package"])
    with pytest.raises(SystemExit) as exc_info:
        cli()
    assert exc_info.value.code == 1
    captured = capsys.readouterr()
    assert "pipenv init --package is not available in this installation yet" in captured.err


def test_init_existing_flags_still_parse():
    args = build_parser().parse_args(["init", "-y", "--install"])
    assert args.yes is True
    assert args.install is True


@pytest.mark.parametrize("command", [["install"], ["uninstall"], ["upgrade"]])
def test_group_and_optional_are_repeatable(command):
    args = build_parser().parse_args(
        [*command, "--group", "a", "--group", "b", "--optional", "c", "--optional", "d"]
    )
    assert args.groups == ["a", "b"]
    assert args.optionals == ["c", "d"]


@pytest.mark.parametrize("command", [["install"], ["uninstall"], ["upgrade"]])
def test_group_and_optional_default_to_empty_lists(command):
    args = build_parser().parse_args(command)
    assert args.groups == []
    assert args.optionals == []


def test_root_version_flag_exits_zero():
    with pytest.raises(SystemExit) as exc_info:
        build_parser().parse_args(["--version"])
    assert exc_info.value.code == 0


def test_new_help_via_cli_renders(monkeypatch, capsys, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "argv", ["pipenv", "new", "--help"])
    assert cli() == 0
    out = capsys.readouterr().out
    assert "--app" in out
    assert "--backend" in out


def test_version_help_via_cli_renders(monkeypatch, capsys, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "argv", ["pipenv", "version", "--help"])
    assert cli() == 0
    assert "KIND" in capsys.readouterr().out


def test_init_help_via_cli_renders(monkeypatch, capsys, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "argv", ["pipenv", "init", "--help"])
    assert cli() == 0
    assert "--package" in capsys.readouterr().out
