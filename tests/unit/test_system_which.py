"""Executable lookup must never pass a command name to a shell."""

from unittest import mock

import pytest

from pipenv.utils.shell import system_which


@pytest.mark.utils
def test_system_which_returns_found_command_with_custom_path():
    with mock.patch(
        "pipenv.utils.shell.shutil.which", return_value="/tools/python"
    ) as which:
        assert system_which("python", path="/tools") == "/tools/python"

    which.assert_called_once_with("python", path="/tools")


@pytest.mark.utils
def test_system_which_does_not_execute_unresolved_command():
    command = "missing-command; unexpected-command"
    with (
        mock.patch("pipenv.utils.shell.shutil.which", return_value=None) as which,
        mock.patch("pipenv.utils.shell.subprocess_run") as run,
    ):
        assert system_which(command, path="/tools") is None

    which.assert_called_once_with(command, path="/tools")
    run.assert_not_called()
