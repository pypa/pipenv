"""Tests for the PEP 508 probe used by check and scan."""

from __future__ import annotations

import sys
from pathlib import Path
from subprocess import CompletedProcess
from types import SimpleNamespace
from unittest import mock

import pytest

from pipenv import pep508checker
from pipenv.patched.pip._vendor.rich.console import Console
from pipenv.project import Project
from pipenv.routines import check, pep508, scan
from pipenv.utils import processes


@pytest.fixture(autouse=True)
def plain_err(monkeypatch):
    plain = Console(width=80, stderr=True, color_system=None)
    monkeypatch.setattr(pep508, "err", plain)


@pytest.mark.parametrize("system", [True, False], ids=["system", "virtualenv"])
@pytest.mark.parametrize(
    "stdout, stderr",
    [
        ("bash: [/dev/null]: not found", "Traceback [/bold] list[str]"),
        ("cannot open C:\\temp\\", "status :warning: in C:\\temp\\"),
    ],
    ids=["markup", "backslash-and-emoji"],
)
def test_run_pep508_check_prints_failure_output_literally(
    monkeypatch, capsys, tmp_path, system, stdout, stderr
):
    system_python = Path(sys.executable).as_posix()
    venv_python = (tmp_path / "venv python").as_posix()
    project = SimpleNamespace(
        s=mock.Mock(PIPENV_PYTHON=system_python, **{"is_verbose.return_value": False}),
        venv_locator=mock.Mock(**{"_which.return_value": venv_python}),
    )
    # The probe ran successfully, but its stdout was not JSON.
    run = mock.Mock(return_value=CompletedProcess([], 0, stdout, stderr))
    monkeypatch.setattr(processes.subprocess, "run", run)

    with pytest.raises(SystemExit) as exc:
        pep508.run_pep508_check(project, system=system, python=None)

    interpreter = system_python if system else venv_python
    script = Path(pep508checker.__file__).with_suffix(".py").as_posix()
    assert [call.args[0] for call in run.call_args_list] == [[interpreter, script]]
    assert exc.value.code == 1
    assert capsys.readouterr().err.splitlines() == [
        "Failed parsing pep508 results:",
        stdout,
        stderr,
    ]


@pytest.fixture
def probe_project(monkeypatch, tmp_path):
    pipfile = tmp_path / "Pipfile"
    pipfile.write_text('[requires]\npython_version = "3.11"\n', encoding="utf-8")
    monkeypatch.setenv("PIPENV_PIPFILE", str(pipfile))
    project = Project(chdir=False)
    project.s.PIPENV_PYTHON = sys.executable
    project.s.PIPENV_VERBOSITY = 0
    return project


@pytest.fixture
def probe_result(monkeypatch):
    def run(cmd, **kwargs):
        return CompletedProcess(cmd, 0, '{"python_version": "3.10"}\n', "")

    monkeypatch.setattr(processes.subprocess, "run", run)


@pytest.mark.usefixtures("probe_result")
def test_run_pep508_check_returns_parsed_markers(probe_project):
    assert pep508.run_pep508_check(probe_project, system=True, python=None) == {
        "python_version": "3.10"
    }


@pytest.mark.usefixtures("probe_result")
@pytest.mark.parametrize("routine", [check.do_check, scan.do_scan])
def test_commands_exit_on_pep508_mismatch(probe_project, capsys, routine):
    with pytest.raises(SystemExit) as exc:
        routine(probe_project, system=True, quiet=True, verbose=True)

    assert exc.value.code == 1
    assert (
        "Specifier python_version does not match 3.11 (3.10)."
        in capsys.readouterr().err.splitlines()
    )
