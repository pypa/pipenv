"""Tests for ``pipenv init --package`` (``pipenv.routines.init.do_package_init``)."""

from __future__ import annotations

import hashlib
import re

from pipenv.cli.options import build_parser
from pipenv.routines.init import do_package_init


def _args(*argv):
    return build_parser().parse_args(["init", "--package", *argv])


def _run(*argv):
    return do_package_init(_args(*argv))


def _sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _read_toml(path):
    from pipenv.vendor import tomlkit

    return tomlkit.parse(path.read_text(encoding="utf-8"))


def _section(text, header):
    match = re.search(
        rf"(?ms)^{re.escape(header)}.*?(?=^\[|\Z)",
        text,
    )
    assert match, f"section {header} not found"
    return match.group(0).rstrip("\n")


def test_tool_only_pyproject_gains_project_and_build_system(
    tmp_path, monkeypatch, capsys
):
    monkeypatch.chdir(tmp_path)
    tool_black = "[tool.black]\nline-length = 100\n"
    (tmp_path / "pyproject.toml").write_text(tool_black, encoding="utf-8")

    code = _run("--name", "mypkg", "--non-interactive")

    assert code == 0
    content = (tmp_path / "pyproject.toml").read_text(encoding="utf-8")
    assert _section(content, "[tool.black]") == tool_black.rstrip("\n")
    doc = _read_toml(tmp_path / "pyproject.toml")
    assert doc["project"]["name"] == "mypkg"
    assert doc["project"]["version"] == "0.1.0"
    assert doc["project"]["requires-python"] == ">=3.11"
    assert list(doc["project"]["dependencies"]) == []
    assert doc["build-system"]["build-backend"] == "setuptools.build_meta"


def test_configured_backend_kept_verbatim(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "src" / "mypkg").mkdir(parents=True)
    (tmp_path / "src" / "mypkg" / "__init__.py").write_text("", encoding="utf-8")
    original = (
        "[build-system]\n"
        'requires = ["hatchling"]\n'
        'build-backend = "hatchling.build"\n'
        "\n"
        "[tool.hatch.build.targets.wheel]\n"
        'packages = ["src/mypkg"]\n'
    )
    (tmp_path / "pyproject.toml").write_text(original, encoding="utf-8")

    code = _run("--name", "mypkg", "--non-interactive")

    assert code == 0
    content = (tmp_path / "pyproject.toml").read_text(encoding="utf-8")
    assert _section(content, "[build-system]") == _section(original, "[build-system]")
    assert _section(content, "[tool.hatch.build.targets.wheel]") == _section(
        original, "[tool.hatch.build.targets.wheel]"
    )
    doc = _read_toml(tmp_path / "pyproject.toml")
    assert doc["tool"]["hatch"]["build"]["targets"]["wheel"]["packages"] == ["src/mypkg"]
    assert doc["project"]["name"] == "mypkg"
    assert list(doc["project"]["dependencies"]) == []


def test_mixed_manifest_pipfile_is_dependency_target(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    pipfile = '[packages]\nrequests = "==2.31.0"\n'
    (tmp_path / "Pipfile").write_text(pipfile, encoding="utf-8")
    (tmp_path / "pyproject.toml").write_text(
        "[tool.black]\nline-length = 88\n", encoding="utf-8"
    )

    code = _run("--name", "mypkg", "--non-interactive")

    assert code == 0
    out = capsys.readouterr().out
    assert "Pipfile" in out
    assert "dependency-edit target" in out
    assert (tmp_path / "Pipfile").read_text(encoding="utf-8") == pipfile
    doc = _read_toml(tmp_path / "pyproject.toml")
    assert list(doc["project"]["dependencies"]) == []
    assert "2.31.0" not in (tmp_path / "pyproject.toml").read_text(encoding="utf-8")


def test_existing_project_different_values_refused_non_interactive(
    tmp_path, monkeypatch, capsys
):
    monkeypatch.chdir(tmp_path)
    original = (
        '[project]\nname = "mypkg"\nversion = "9.9.9"\nrequires-python = ">=3.11"\n'
    )
    (tmp_path / "pyproject.toml").write_text(original, encoding="utf-8")
    before = _sha256(tmp_path / "pyproject.toml")

    code = _run("--name", "mypkg", "--non-interactive")

    assert code == 2
    assert _sha256(tmp_path / "pyproject.toml") == before


def test_existing_project_exact_match_is_nothing_to_do(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    original = (
        '[project]\nname = "mypkg"\nversion = "0.1.0"\nrequires-python = ">=3.11"\n'
    )
    (tmp_path / "pyproject.toml").write_text(original, encoding="utf-8")
    before = _sha256(tmp_path / "pyproject.toml")

    code = _run("--name", "mypkg", "--non-interactive")

    assert code == 0
    assert "nothing to do" in capsys.readouterr().out
    assert _sha256(tmp_path / "pyproject.toml") == before


def test_conflicting_layout_refuses_without_import_name(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    for package in ("foo", "bar"):
        package_dir = tmp_path / package
        package_dir.mkdir()
        (package_dir / "__init__.py").write_text("", encoding="utf-8")

    code = _run("--name", "example", "--non-interactive")

    assert code == 2
    captured = capsys.readouterr()
    assert "foo" in captured.err
    assert "bar" in captured.err
    assert not (tmp_path / "pyproject.toml").exists()


def test_non_interactive_lists_all_unresolved_inputs(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)

    code = _run(
        "--non-interactive",
        "--name",
        "class",  # valid distribution name, but its import name is a keyword
        "--requires-python",
        ">>>",
    )

    assert code == 2
    err = capsys.readouterr().err
    assert "import-name" in err
    assert "--requires-python" in err
    assert not (tmp_path / "pyproject.toml").exists()


def test_multiline_requires_python_is_written_on_one_line(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    code = _run(
        "--name", "mypkg", "--non-interactive", "--requires-python", ">=3.9,\r\n<3.13"
    )

    assert code == 0
    doc = _read_toml(tmp_path / "pyproject.toml")
    assert doc["project"]["requires-python"] == ">=3.9, <3.13"


def test_write_failure_restores_existing_file(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    original = "[tool.black]\nline-length = 100\n"
    pyproject = tmp_path / "pyproject.toml"
    pyproject.write_text(original, encoding="utf-8")

    def boom(*args, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr("pipenv.utils.toml_edit.edit_toml", boom)

    code = _run("--name", "mypkg", "--non-interactive")

    assert code == 1
    assert pyproject.read_text(encoding="utf-8") == original


def test_write_failure_removes_created_file(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)

    def boom(*args, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr("pipenv.utils.toml_edit.edit_toml", boom)

    code = _run("--name", "mypkg", "--non-interactive")

    assert code == 1
    assert not (tmp_path / "pyproject.toml").exists()


def test_repeated_invocation_is_idempotent(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)

    first = _run("--name", "mypkg", "--non-interactive")
    assert first == 0
    digest = _sha256(tmp_path / "pyproject.toml")
    capsys.readouterr()

    second = _run("--name", "mypkg", "--non-interactive")

    assert second == 0
    assert "nothing to do" in capsys.readouterr().out
    assert _sha256(tmp_path / "pyproject.toml") == digest


def test_no_pyproject_created_with_project_and_build_system(
    tmp_path, monkeypatch, capsys
):
    monkeypatch.chdir(tmp_path)

    code = _run("--name", "mypkg", "--non-interactive")

    assert code == 0
    pyproject = tmp_path / "pyproject.toml"
    assert pyproject.is_file()
    doc = _read_toml(pyproject)
    assert doc["project"]["name"] == "mypkg"
    assert doc["project"]["version"] == "0.1.0"
    assert doc["project"]["requires-python"] == ">=3.11"
    assert list(doc["project"]["dependencies"]) == []
    assert doc["build-system"]["build-backend"] == "setuptools.build_meta"
    assert list(doc["build-system"]["requires"]) == ["setuptools>=68"]


def test_half_configured_build_system_is_kept(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "pyproject.toml").write_text(
        '[build-system]\nrequires = ["hatchling"]\nbuild-backend = "hatchling.build"\n',
        encoding="utf-8",
    )

    code = _run("--name", "mypkg", "--non-interactive")

    assert code == 0
    doc = _read_toml(tmp_path / "pyproject.toml")
    assert doc["build-system"]["build-backend"] == "hatchling.build"
    assert list(doc["build-system"]["requires"]) == ["hatchling"]
    assert doc["project"]["name"] == "mypkg"


def test_dependency_groups_only_manifest_is_converted(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    groups = '[dependency-groups]\ndev = ["pytest==8.0.0", "ruff>=0.5"]\n'
    (tmp_path / "pyproject.toml").write_text(groups, encoding="utf-8")

    code = _run("--name", "mypkg", "--non-interactive")

    assert code == 0
    content = (tmp_path / "pyproject.toml").read_text(encoding="utf-8")
    assert _section(content, "[dependency-groups]") == groups.rstrip("\n")
    assert "pytest==8.0.0" in content
    doc = _read_toml(tmp_path / "pyproject.toml")
    assert doc["dependency-groups"]["dev"] == ["pytest==8.0.0", "ruff>=0.5"]
    assert list(doc["project"]["dependencies"]) == []


def test_backend_hatchling_added_when_no_build_system(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)

    code = _run("--name", "mypkg", "--backend", "hatchling", "--non-interactive")

    assert code == 0
    doc = _read_toml(tmp_path / "pyproject.toml")
    assert doc["build-system"]["build-backend"] == "hatchling.build"
    assert list(doc["build-system"]["requires"]) == ["hatchling"]


def test_backend_flag_ignored_when_build_system_exists(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "pyproject.toml").write_text(
        '[build-system]\nrequires = ["setuptools>=68"]\n'
        'build-backend = "setuptools.build_meta"\n',
        encoding="utf-8",
    )

    code = _run(
        "--name",
        "mypkg",
        "--backend",
        "hatchling",
        "--non-interactive",
    )

    assert code == 0
    doc = _read_toml(tmp_path / "pyproject.toml")
    assert doc["build-system"]["build-backend"] == "setuptools.build_meta"
    assert "ignored" in capsys.readouterr().out


def test_exact_match_overwrite_confirmed_by_yes_is_noop_content(
    tmp_path, monkeypatch, capsys
):
    monkeypatch.chdir(tmp_path)
    original = (
        '[project]\nname = "mypkg"\nversion = "0.1.0"\nrequires-python = ">=3.11"\n'
    )
    (tmp_path / "pyproject.toml").write_text(original, encoding="utf-8")

    code = _run("--name", "mypkg", "--yes")

    assert code == 0
    doc = _read_toml(tmp_path / "pyproject.toml")
    assert doc["project"]["name"] == "mypkg"
