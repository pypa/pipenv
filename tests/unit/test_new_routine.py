"""Tests for ``pipenv new`` (``pipenv.routines.new.do_new``)."""

import socket
import sys
import tomllib

from pipenv.cli.options import build_parser
from pipenv.routines import new as new_module
from pipenv.routines.new import do_new


def _args(*argv):
    return build_parser().parse_args(["new", *argv])


def _run(tmp_path, monkeypatch, *argv):
    monkeypatch.chdir(tmp_path)
    return do_new(_args(*argv))


def test_default_run_creates_library_setuptools(tmp_path, monkeypatch, capsys):
    code = _run(tmp_path, monkeypatch, "my-library")

    assert code == 0
    root = tmp_path / "my-library"
    assert (root / "pyproject.toml").is_file()
    assert (root / "src" / "my_library" / "__init__.py").is_file()
    assert (root / "tests" / "test_smoke.py").is_file()
    assert (root / "README.md").is_file()
    assert (root / ".gitignore").is_file()
    text = (root / "pyproject.toml").read_text(encoding="utf-8")
    assert "setuptools.build_meta" in text
    assert 'name = "my-library"' in text
    assert 'version = "0.1.0"' in text
    assert 'requires-python = ">=3.11"' in text
    # scaffolding writes no lock and no virtualenv
    assert not (root / "Pipfile.lock").exists()
    assert not (root / ".venv").exists()
    out = capsys.readouterr().out
    assert "my-library → my_library" in out
    assert "Next: cd my-library && pipenv install" in out


def test_app_template_has_no_project_or_build_system(tmp_path, monkeypatch):
    code = _run(tmp_path, monkeypatch, "my-service", "--app")

    assert code == 0
    root = tmp_path / "my-service"
    pyproject = (root / "pyproject.toml").read_text(encoding="utf-8")
    assert "[dependency-groups]" in pyproject
    assert "[project]" not in pyproject
    assert "[build-system]" not in pyproject
    assert (root / "main.py").is_file()
    assert not (root / "src").exists()


def test_app_prints_no_import_mapping(tmp_path, monkeypatch, capsys):
    code = _run(tmp_path, monkeypatch, "my-service", "--app")

    assert code == 0
    out = capsys.readouterr().out
    assert "→" not in out
    assert "requires-python: >=3.11" in out


def test_hatchling_backend(tmp_path, monkeypatch):
    code = _run(tmp_path, monkeypatch, "my-library", "--backend", "hatchling")

    assert code == 0
    text = (tmp_path / "my-library" / "pyproject.toml").read_text(encoding="utf-8")
    assert "hatchling.build" in text


def test_non_empty_target_dir_refused(tmp_path, monkeypatch, capsys):
    target = tmp_path / "my-library"
    target.mkdir()
    sentinel = target / "keepme.txt"
    sentinel.write_text("precious", encoding="utf-8")

    code = _run(tmp_path, monkeypatch, "my-library")

    assert code == 2
    assert sentinel.read_text(encoding="utf-8") == "precious"
    assert not (target / "pyproject.toml").exists()
    assert "not empty" in capsys.readouterr().err


def test_target_with_only_pyproject_is_refused(tmp_path, monkeypatch):
    target = tmp_path / "my-library"
    target.mkdir()
    existing = target / "pyproject.toml"
    existing.write_text("[project]\nname = 'x'\n", encoding="utf-8")

    code = _run(tmp_path, monkeypatch, "my-library")

    assert code == 2
    assert existing.read_text(encoding="utf-8") == "[project]\nname = 'x'\n"


def test_target_existing_as_file_refused(tmp_path, monkeypatch):
    (tmp_path / "my-library").write_text("not a directory", encoding="utf-8")

    code = _run(tmp_path, monkeypatch, "my-library")

    assert code == 2
    assert (tmp_path / "my-library").read_text(encoding="utf-8") == "not a directory"


def test_target_dir_with_only_git_is_refused(tmp_path, monkeypatch):
    target = tmp_path / "my-library"
    (target / ".git").mkdir(parents=True)

    code = _run(tmp_path, monkeypatch, "my-library")

    assert code == 2
    assert (target / ".git").is_dir()


def test_empty_target_dir_is_accepted(tmp_path, monkeypatch):
    target = tmp_path / "my-library"
    target.mkdir()

    code = _run(tmp_path, monkeypatch, "my-library")

    assert code == 0
    assert (target / "pyproject.toml").is_file()


def test_failed_rename_restores_empty_target(tmp_path, monkeypatch):
    target = tmp_path / "my-library"
    target.mkdir()

    def fail_rename(self, destination):
        assert destination == target
        assert not target.exists()
        raise OSError("rename failed")

    monkeypatch.setattr(new_module.Path, "rename", fail_rename)
    assert _run(tmp_path, monkeypatch, "my-library") == 1
    assert list(target.iterdir()) == []
    assert not list(tmp_path.glob(".pipenv-new-*"))


def test_leading_digit_import_name_needs_explicit_flag(tmp_path, monkeypatch, capsys):
    code = _run(tmp_path, monkeypatch, "7zlib")

    assert code == 2
    assert not (tmp_path / "7zlib").exists()
    err = capsys.readouterr().err
    assert "--import-name" in err


def test_leading_digit_fixed_with_import_name(tmp_path, monkeypatch):
    code = _run(tmp_path, monkeypatch, "7zlib", "--import-name", "seven_zlib")

    assert code == 0
    assert (tmp_path / "7zlib" / "src" / "seven_zlib" / "__init__.py").is_file()


def test_keyword_derived_name_needs_explicit_flag(tmp_path, monkeypatch, capsys):
    code = _run(tmp_path, monkeypatch, "class")

    assert code == 2
    assert "--import-name" in capsys.readouterr().err
    assert not (tmp_path / "class").exists()


def test_invalid_import_name_rejected(tmp_path, monkeypatch, capsys):
    code = _run(tmp_path, monkeypatch, "my-library", "--import-name", "not a name")

    assert code == 2
    assert "import-name" in capsys.readouterr().err
    assert not (tmp_path / "my-library").exists()


def test_invalid_requires_python_rejected(tmp_path, monkeypatch, capsys):
    code = _run(tmp_path, monkeypatch, "my-library", "--requires-python", ">>>3")

    assert code == 2
    assert "requires-python" in capsys.readouterr().err
    assert not (tmp_path / "my-library").exists()


def test_valid_requires_python_is_written(tmp_path, monkeypatch):
    code = _run(tmp_path, monkeypatch, "my-library", "--requires-python", ">=3.9,<3.13")

    assert code == 0
    text = (tmp_path / "my-library" / "pyproject.toml").read_text(encoding="utf-8")
    assert 'requires-python = ">=3.9,<3.13"' in text


def test_multiline_requires_python_is_written_on_one_line(tmp_path, monkeypatch):
    code = _run(tmp_path, monkeypatch, "my-library", "--requires-python", ">=3.9,\n<3.13")

    assert code == 0
    with (tmp_path / "my-library" / "pyproject.toml").open("rb") as f:
        assert tomllib.load(f)["project"]["requires-python"] == ">=3.9, <3.13"


def test_missing_name_reports_name(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)

    code = do_new(_args())

    assert code == 2
    assert "name" in capsys.readouterr().err


def test_mid_render_failure_rolls_back(tmp_path, monkeypatch, capsys):
    def broken_render(template, dest_dir, **kwargs):
        partial = dest_dir / "pyproject.toml"
        partial.write_text("partial", encoding="utf-8")
        raise RuntimeError("boom")

    monkeypatch.setattr("pipenv.utils.templates.render_template", broken_render)
    monkeypatch.setattr(new_module, "render_template", broken_render)

    code = _run(tmp_path, monkeypatch, "my-library")

    assert code == 1
    assert not (tmp_path / "my-library").exists()
    assert list(tmp_path.glob(".pipenv-new-*")) == []
    assert "boom" in capsys.readouterr().err


def test_socket_guarded_run_still_works(tmp_path, monkeypatch):
    def no_socket(*args, **kwargs):
        raise RuntimeError("network access not allowed")

    monkeypatch.setattr(socket, "socket", no_socket)

    code = _run(tmp_path, monkeypatch, "my-library")

    assert code == 0
    assert (tmp_path / "my-library").is_dir()


def test_yes_never_prompts(tmp_path, monkeypatch):
    def fail(*args, **kwargs):
        raise AssertionError("prompt was called")

    monkeypatch.setattr(new_module.Prompt, "ask", staticmethod(fail))
    monkeypatch.setattr(new_module.Confirm, "ask", staticmethod(fail))

    code = _run(tmp_path, monkeypatch, "my-library", "--yes")

    assert code == 0
    assert (tmp_path / "my-library" / "pyproject.toml").is_file()


def test_app_with_import_name_is_rejected(tmp_path, monkeypatch, capsys):
    code = _run(tmp_path, monkeypatch, "my-service", "--app", "--import-name", "x")

    assert code == 2
    assert "--import-name" in capsys.readouterr().err
    assert not (tmp_path / "my-service").exists()


def test_unwritable_parent_refused(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr("os.access", lambda path, mode: False)

    code = _run(tmp_path, monkeypatch, "my-library")

    assert code == 2
    err = " ".join(capsys.readouterr().err.split())
    assert "not writable" in err
    assert not (tmp_path / "my-library").exists()


def test_windows_nul_uses_defaults_even_when_isatty_is_true(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(new_module, "_windows_stdin_is_console", lambda: False)

    assert _run(tmp_path, monkeypatch, "my-library") == 0
    assert (tmp_path / "my-library" / "pyproject.toml").is_file()


def test_interactive_defaults_accepted(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(new_module, "_windows_stdin_is_console", lambda: True)
    asked = []

    def fake_prompt(message, **kwargs):
        asked.append(message)
        return kwargs.get("default", "")

    monkeypatch.setattr(new_module.Prompt, "ask", staticmethod(fake_prompt))
    monkeypatch.setattr(new_module.Confirm, "ask", staticmethod(lambda *a, **k: True))

    code = _run(tmp_path, monkeypatch, "my-library")

    assert code == 0
    assert (tmp_path / "my-library" / "pyproject.toml").is_file()
    assert any("requires-python" in str(item) for item in asked)
    assert any("Build backend" in str(item) for item in asked)
    text = (tmp_path / "my-library" / "pyproject.toml").read_text(encoding="utf-8")
    assert 'requires-python = ">=3.11"' in text


def test_interactive_abort_creates_nothing(tmp_path, monkeypatch):
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(new_module, "_windows_stdin_is_console", lambda: True)
    monkeypatch.setattr(
        new_module.Prompt,
        "ask",
        staticmethod(lambda message, **kwargs: kwargs.get("default", "")),
    )
    monkeypatch.setattr(new_module.Confirm, "ask", staticmethod(lambda *a, **k: False))

    code = _run(tmp_path, monkeypatch, "my-library")

    assert code == 2
    assert not (tmp_path / "my-library").exists()
