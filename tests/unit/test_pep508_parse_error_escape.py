"""``pipenv check``/``scan`` must print unparseable pep508 output literally."""

from __future__ import annotations

from types import SimpleNamespace
from unittest import mock

import pytest

from pipenv.routines import check, scan


@pytest.mark.parametrize("module", [check, scan])
@pytest.mark.parametrize(
    "stdout, stderr",
    [
        ("bash: [/dev/null]: not found", "Traceback [/bold] list[str]"),
        ("cannot open C:\\temp\\", "status :warning: in C:\\temp\\"),
    ],
    ids=["markup", "backslash-and-emoji"],
)
def test_run_pep508_check_prints_failure_output_literally(
    monkeypatch, capsys, module, stdout, stderr
):
    monkeypatch.setattr(module, "project_python", lambda *a, **kw: "python")
    c = SimpleNamespace(returncode=1, stdout=stdout, stderr=stderr)
    monkeypatch.setattr(module, "run_command", lambda *a, **kw: c)
    project = mock.MagicMock()

    with pytest.raises(SystemExit) as exc:
        module.run_pep508_check(project, system=True, python=None)

    assert exc.value.code == 1
    assert (
        f"Failed parsing pep508 results:\n{stdout}\n{stderr}" in capsys.readouterr().err
    )
