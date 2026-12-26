"""``--help`` must show the text of argparse without losing or wrapping anything."""

import argparse
import sys

import pytest

from pipenv.cli import cli
from pipenv.cli.options import build_parser
from pipenv.patched.pip._vendor.rich.text import Text

ROOT = build_parser()
COMMANDS = next(
    action.choices
    for action in ROOT._actions
    if isinstance(action, argparse._SubParsersAction)
)


@pytest.mark.cli
@pytest.mark.help
@pytest.mark.parametrize("command", [None, *COMMANDS])
def test_help_is_complete(command, monkeypatch, capsys):
    # argparse leaves some lines longer than this, Rich would wrap them.
    monkeypatch.setenv("COLUMNS", "80")
    monkeypatch.setattr(
        sys, "argv", ["pipenv", *([command] if command else []), "--help"]
    )

    try:
        exit_code = cli()
    except SystemExit as e:
        exit_code = e.code

    # Rich adds colors if stdout was a terminal when pipenv was imported, which
    # is also true for NUL, where the workers of pytest-xdist write on Windows.
    output = Text.from_ansi(capsys.readouterr().out).plain
    parser = COMMANDS[command] if command else ROOT
    assert not exit_code
    assert output.rstrip("\n") == parser.format_help().rstrip("\n")
