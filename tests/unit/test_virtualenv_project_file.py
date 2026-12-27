"""The ``.project`` file, which ties a virtualenv to its project, is UTF-8."""

import io
from unittest import mock

import pytest

from pipenv.utils import virtualenv


@pytest.mark.utils
@pytest.mark.parametrize("name", ["Jürgen", "Łódź"])
def test_project_file_is_written_as_utf8(tmp_path, monkeypatch, name):
    # On Windows, the default encoding is the locale's code page, e.g. cp1252.
    monkeypatch.setattr(
        io, "text_encoding", lambda encoding, stacklevel=2: encoding or "cp1252"
    )
    result = mock.MagicMock(returncode=0, stdout="")
    monkeypatch.setattr(virtualenv, "subprocess_run", lambda *a, **k: result)
    monkeypatch.setattr(virtualenv, "python_version", lambda path: "3.12.0")
    monkeypatch.setattr(virtualenv, "do_where", lambda *a, **k: None)
    monkeypatch.setattr("pipenv.environment.Environment", mock.MagicMock())
    project = mock.MagicMock()
    project.s.PIPENV_SPINNER = "dots"
    project.venv_locator.location = str(tmp_path)
    project.pipfile.project_directory = f"C:\\Users\\{name}\\project"

    virtualenv.do_create_virtualenv(project)

    data = (tmp_path / ".project").read_bytes()
    assert data.decode("utf-8") == project.pipfile.project_directory
