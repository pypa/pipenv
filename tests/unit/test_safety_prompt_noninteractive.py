"""The safety installer prompt must not crash without a terminal."""

from __future__ import annotations

import io
from unittest import mock

import pytest

from pipenv.routines import check, scan


@pytest.fixture(params=[check, scan], ids=["check", "scan"])
def routine(request):
    return request.param


@pytest.mark.parametrize("stdin_state", ["empty", "missing", "closed"])
@pytest.mark.parametrize("yes", [True, False])
def test_install_safety_when_nobody_can_answer(monkeypatch, routine, stdin_state, yes):
    project = mock.MagicMock()
    project.s.PIPENV_YES = yes
    project.s.is_quiet.return_value = True
    stdin = None if stdin_state == "missing" else io.StringIO()
    if stdin_state == "closed":
        stdin.close()
    monkeypatch.setattr("sys.stdin", stdin)
    monkeypatch.setattr(routine, "project_python", lambda *a, **kw: "python")
    run = mock.Mock(return_value=mock.Mock(returncode=0))
    monkeypatch.setattr(routine, "run_command", run)

    result = (
        routine.install_safety(project, system=False, auto_install=False, quiet=True)
        if routine is check
        else routine.install_safety(project, system=False, auto_install=False)
    )
    assert result is yes
    assert run.called is yes
