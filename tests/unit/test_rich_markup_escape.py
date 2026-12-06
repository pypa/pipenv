from types import SimpleNamespace
from unittest import mock

from pipenv.routines import uninstall
from pipenv.utils import processes

BRACKETED = "removed /tmp/[/x]/lib and requests[socks]"


def test_run_command_verbose_does_not_interpret_rich_markup(capsys):
    from pipenv.cmdparse import Script

    completed = SimpleNamespace(returncode=0, stdout=BRACKETED, stderr="")
    with mock.patch.object(processes, "subprocess_run", return_value=completed):
        processes.run_command(Script("echo", "ab"), is_verbose=True)

    captured = capsys.readouterr()
    assert BRACKETED in captured.err
    assert "Running command" in captured.out


def test_do_purge_does_not_interpret_rich_markup_in_pip_output(capsys):
    project = mock.Mock()
    project.s.is_verbose.return_value = False
    project.environment.get_installed_packages.return_value = [SimpleNamespace(_normalized_name="requests")]
    completed = SimpleNamespace(returncode=0, stdout=BRACKETED, stderr="")
    with (
        mock.patch.object(uninstall, "subprocess_run", return_value=completed),
        mock.patch.object(uninstall, "project_python", return_value="python"),
    ):
        uninstall.do_purge(project)

    assert BRACKETED in capsys.readouterr().out
