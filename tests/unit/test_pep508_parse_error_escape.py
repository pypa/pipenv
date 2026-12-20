"""``pipenv check``/``scan`` must print unparseable pep508 output literally."""

from __future__ import annotations

from types import SimpleNamespace
from unittest import mock

import pytest

from pipenv.routines import check, scan


@pytest.mark.parametrize("module", [check, scan])
def test_run_pep508_check_escapes_rich_markup_in_failure_output(
    monkeypatch, capsys, module
):
    monkeypatch.setattr(module, "project_python", lambda *a, **kw: "python")
    c = SimpleNamespace(
        returncode=1,
        stdout="bash: [/dev/null]: not found",
        stderr="Traceback [/bold] oops",
    )
    monkeypatch.setattr(module, "run_command", lambda *a, **kw: c)
    project = mock.MagicMock()

    with pytest.raises(SystemExit) as exc:
        module.run_pep508_check(project, system=True, python=None)

    assert exc.value.code == 1
    out = capsys.readouterr()
    text = out.out + out.err
    assert "Failed parsing pep508 results" in text
    assert "[/dev/null]" in text
    assert "[/bold]" in text
