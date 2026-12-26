import sys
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
        (
            "site-packages/pkg/__init__.py.example/nested.py",
            "site-packages/pkg/__init__.py.example/nested.py",
        ),
    ],
)
def test_open_uses_the_module_filename(monkeypatch, tmp_path, module_path, editor_path):
    run = Mock(
        return_value=SimpleNamespace(returncode=0, stdout=f"{tmp_path / module_path}\n")
    )
    editor = Mock()
    monkeypatch.setattr(command, "subprocess_run", run)
    monkeypatch.setattr(command, "_open_editor", editor)
    monkeypatch.setattr("pipenv.utils.project.ensure_project", Mock())
    monkeypatch.setattr(
        "pipenv.utils.virtualenv.inline_activate_virtual_environment", Mock()
    )
    project = SimpleNamespace(
        venv_locator=SimpleNamespace(_which=Mock(return_value="python"))
    )
    state = SimpleNamespace(project=project, python=None, pypi_mirror=None)

    assert command.cmd_open(SimpleNamespace(module="module"), state) == 0
    assert str(editor.call_args.args[0]) == str(tmp_path / editor_path)


@pytest.mark.parametrize(
    "name", ["site packages", 'a"b', "$(echo x)", "`echo x`", "a'b;c"]
)
def test_open_editor_accepts_an_editor_command_with_arguments(
    monkeypatch, tmp_path, name
):
    record = tmp_path / "args.txt"
    editor = tmp_path / "editor.py"
    editor.write_text(
        "import sys\n"
        "from pathlib import Path\n"
        "Path(sys.argv[1]).write_text('\\n'.join(sys.argv[2:]))\n"
    )
    module_dir = tmp_path / name / "pkg"
    monkeypatch.delenv("VISUAL", raising=False)
    monkeypatch.setenv("EDITOR", f'"{sys.executable}" "{editor}" "{record}" --wait')

    command._open_editor(module_dir)

    assert record.read_text().splitlines() == ["--wait", str(module_dir)]


def test_open_editor_accepts_an_unquoted_editor_path_with_a_space(monkeypatch, tmp_path):
    editor = tmp_path / "my editor" / "edit.exe"
    editor.parent.mkdir()
    editor.touch(mode=0o755)
    call = Mock()
    monkeypatch.setattr("subprocess.call", call)
    monkeypatch.setenv("EDITOR", str(editor))

    command._open_editor(tmp_path)

    call.assert_called_once_with([str(editor), str(tmp_path)])
