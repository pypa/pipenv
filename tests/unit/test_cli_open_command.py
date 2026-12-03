from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from pipenv.cli import command


@pytest.mark.parametrize(
    ("module_path", "editor_path"),
    [
        ("site-packages/module.so", "site-packages/module.so"),
        ("site-packages/module.pyd", "site-packages/module.pyd"),
        ("site-packages/module.pyc", "site-packages/module.py"),
        ("site-packages/pkg/__init__.py", "site-packages/pkg"),
        ("site-packages/pkg/__init__.py.example/nested.py", "site-packages/pkg/__init__.py.example/nested.py"),
    ],
)
def test_open_uses_the_module_filename(monkeypatch, tmp_path, module_path, editor_path):
    run = Mock(return_value=SimpleNamespace(returncode=0, stdout=f"{tmp_path / module_path}\n"))
    editor = Mock()
    monkeypatch.setattr(command, "subprocess_run", run)
    monkeypatch.setattr(command, "_open_editor", editor)
    monkeypatch.setattr("pipenv.utils.project.ensure_project", Mock())
    monkeypatch.setattr("pipenv.utils.virtualenv.inline_activate_virtual_environment", Mock())
    project = SimpleNamespace(venv_locator=SimpleNamespace(_which=Mock(return_value="python")))
    state = SimpleNamespace(project=project, python=None, pypi_mirror=None)

    assert command.cmd_open(SimpleNamespace(module="module"), state) == 0
    assert str(editor.call_args.args[0]) == str(tmp_path / editor_path)
