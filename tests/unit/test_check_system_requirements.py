"""Tests for the interpreter ``check`` and ``check --scan`` list packages with."""

from __future__ import annotations

import sys
from unittest import mock

import pytest

from pipenv.routines import check, scan


@pytest.fixture(params=[check, scan], ids=["check", "scan"])
def routine(request, monkeypatch):
    monkeypatch.setattr(request.param, "run_command", mock.Mock())
    return request.param


@pytest.fixture
def project():
    """A project without a virtualenv, whose system Python is known."""
    proj = mock.MagicMock()
    proj.s.PIPENV_PYTHON = "/system/python"
    proj.s.is_quiet.return_value = True
    proj.venv_locator._which.side_effect = RuntimeError(
        "location not created nor specified"
    )
    return proj


def _run_until_requirements(routine, project, monkeypatch, **kwargs):
    """Run the routine up to and including its package listing command."""
    monkeypatch.setattr(routine, "run_pep508_check", lambda *a, **kw: {})
    monkeypatch.setattr(routine, "check_pep508_requirements", lambda *a, **kw: None)
    routine.run_command.side_effect = SystemExit(0)
    func = routine.do_scan if routine is scan else routine.do_check
    with pytest.raises(SystemExit):
        func(project, system=True, quiet=True, **kwargs)
    return routine.run_command.call_args.args[0]


def test_system_lists_packages_of_the_system_python(routine, project, monkeypatch):
    cmd = _run_until_requirements(routine, project, monkeypatch, use_installed=True)

    assert cmd == ["/system/python", "-m", "pip", "list", "--format=freeze"]


@pytest.mark.parametrize(
    "categories, extra", [("", []), ("docs", ["--categories", "docs"])]
)
def test_system_reads_the_lock_without_a_virtualenv(
    routine, project, monkeypatch, categories, extra
):
    cmd = _run_until_requirements(routine, project, monkeypatch, categories=categories)

    assert cmd == [sys.executable, "-m", "pipenv", "requirements", *extra]


def test_virtualenv_python_is_used_without_system(routine, project):
    project.venv_locator._which.side_effect = None
    project.venv_locator._which.return_value = "/venv/bin/python"

    routine.get_requirements(project, True, "")

    assert routine.run_command.call_args.args[0][0] == "/venv/bin/python"
