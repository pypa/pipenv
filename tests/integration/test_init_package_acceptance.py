"""Acceptance tests for ``pipenv init --package`` on existing projects (T15).

Each scenario runs in its own temporary directory.  The command is invoked
in-process through the same code path as the CLI (``build_parser`` +
``do_package_init``); byte-for-byte assertions use sha256 digests.
"""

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


def _tree_snapshot(root):
    return {
        str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in root.rglob("*")
        if p.is_file()
    }


def test_tool_only_pyproject_gains_project_tool_section_byte_identical(
    tmp_path, monkeypatch, capsys
):
    project = tmp_path / "validpkg"
    project.mkdir()
    monkeypatch.chdir(project)
    tool_black = (
        "# hand-written, odd spacing on purpose\n[tool.black]\nline-length   =   100\n"
    )
    (project / "pyproject.toml").write_text(tool_black, encoding="utf-8")

    code = _run("--non-interactive", "--yes")

    assert code == 0
    content = (project / "pyproject.toml").read_text(encoding="utf-8")
    assert tool_black in content
    assert _section(content, "[tool.black]") == _section(tool_black, "[tool.black]")
    doc = _read_toml(project / "pyproject.toml")
    assert doc["project"]["name"] == "validpkg"
    assert doc["project"]["version"] == "0.1.0"
    assert doc["project"]["requires-python"] == ">=3.11"
    capsys.readouterr()


def test_configured_backend_kept_verbatim(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    original = (
        "[build-system]\n"
        'requires = ["hatchling"]\n'
        'build-backend = "hatchling.build"\n'
        "\n"
        "[tool.hatch.build.targets.wheel]\n"
        'packages = ["src/whatever"]\n'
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
    assert doc["build-system"]["build-backend"] == "hatchling.build"
    assert list(doc["build-system"]["requires"]) == ["hatchling"]
    assert doc["tool"]["hatch"]["build"]["targets"]["wheel"]["packages"] == [
        "src/whatever"
    ]
    assert doc["project"]["name"] == "mypkg"
    capsys.readouterr()


def test_mixed_pipfile_and_pyproject_pipfile_unchanged(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    pipfile = '[packages]\nrequests = "==2.31.0"\n'
    (tmp_path / "Pipfile").write_text(pipfile, encoding="utf-8")
    pipfile_digest = hashlib.sha256(pipfile.encode()).hexdigest()
    (tmp_path / "pyproject.toml").write_text(
        "[tool.black]\nline-length = 88\n", encoding="utf-8"
    )

    code = _run("--name", "mypkg", "--non-interactive")

    assert code == 0
    captured = capsys.readouterr()
    assert "Pipfile" in captured.out
    assert "dependency-edit target" in captured.out
    assert (
        hashlib.sha256((tmp_path / "Pipfile").read_bytes()).hexdigest() == pipfile_digest
    )
    content = (tmp_path / "pyproject.toml").read_text(encoding="utf-8")
    assert "2.31.0" not in content
    doc = _read_toml(tmp_path / "pyproject.toml")
    assert doc["project"]["name"] == "mypkg"
    dependencies = doc["project"].get("dependencies")
    assert dependencies is None or list(dependencies) == []


def test_conflicting_layout_refused_nothing_written(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "src" / "alpha").mkdir(parents=True)
    (tmp_path / "src" / "alpha" / "__init__.py").write_text("", encoding="utf-8")
    (tmp_path / "beta").mkdir()
    (tmp_path / "beta" / "__init__.py").write_text("", encoding="utf-8")
    (tmp_path / "pyproject.toml").write_text(
        "[tool.black]\nline-length = 100\n", encoding="utf-8"
    )
    before_digest = _sha256(tmp_path / "pyproject.toml")
    before_tree = _tree_snapshot(tmp_path)

    code = _run("--name", "mypkg", "--non-interactive")

    assert code == 2
    captured = capsys.readouterr()
    combined = captured.out + captured.err
    assert "alpha" in combined
    assert "beta" in combined
    assert _sha256(tmp_path / "pyproject.toml") == before_digest
    assert _tree_snapshot(tmp_path) == before_tree


def test_repeated_invocation_nothing_to_do_idempotent(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)

    first = _run("--name", "mypkg", "--non-interactive")
    assert first == 0
    capsys.readouterr()
    digest = _sha256(tmp_path / "pyproject.toml")

    second = _run("--name", "mypkg", "--non-interactive")
    assert second == 0
    assert "nothing to do" in capsys.readouterr().out
    second_digest = _sha256(tmp_path / "pyproject.toml")

    third = _run("--name", "mypkg", "--non-interactive")
    assert third == 0
    assert "nothing to do" in capsys.readouterr().out
    assert _sha256(tmp_path / "pyproject.toml") == second_digest
    assert second_digest == digest


def test_existing_project_different_values_refused_without_yes(
    tmp_path, monkeypatch, capsys
):
    monkeypatch.chdir(tmp_path)
    original = (
        '[project]\nname = "mypkg"\nversion = "9.9.9"\n' 'requires-python = ">=3.8"\n'
    )
    (tmp_path / "pyproject.toml").write_text(original, encoding="utf-8")
    before = _sha256(tmp_path / "pyproject.toml")

    code = _run("--name", "mypkg", "--non-interactive")

    assert code == 2
    assert _sha256(tmp_path / "pyproject.toml") == before
    capsys.readouterr()


def test_existing_project_different_values_overwritten_with_yes(
    tmp_path, monkeypatch, capsys
):
    monkeypatch.chdir(tmp_path)
    original = (
        '[project]\nname = "mypkg"\nversion = "9.9.9"\n' 'requires-python = ">=3.8"\n'
    )
    (tmp_path / "pyproject.toml").write_text(original, encoding="utf-8")
    before = _sha256(tmp_path / "pyproject.toml")

    code = _run("--name", "mypkg", "--non-interactive", "--yes")

    assert code == 0
    assert _sha256(tmp_path / "pyproject.toml") != before
    doc = _read_toml(tmp_path / "pyproject.toml")
    assert doc["project"]["name"] == "mypkg"
    assert doc["project"]["version"] == "0.1.0"
    assert doc["project"]["requires-python"] == ">=3.11"
    capsys.readouterr()


def test_write_failure_restores_existing_and_removes_new(tmp_path, monkeypatch, capsys):
    def boom(*args, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr("pipenv.utils.toml_edit.edit_toml", boom)

    existing = tmp_path / "existing"
    existing.mkdir()
    monkeypatch.chdir(existing)
    original = "[tool.black]\nline-length = 100\n"
    pyproject = existing / "pyproject.toml"
    pyproject.write_text(original, encoding="utf-8")
    before = _sha256(pyproject)

    code = _run("--name", "mypkg", "--non-interactive")

    assert code == 1
    assert _sha256(pyproject) == before

    fresh = tmp_path / "fresh"
    fresh.mkdir()
    monkeypatch.chdir(fresh)

    code = _run("--name", "mypkg", "--non-interactive")

    assert code == 1
    assert not (fresh / "pyproject.toml").exists()
    assert _tree_snapshot(fresh) == {}
    capsys.readouterr()


def test_non_interactive_invalid_dir_name_reports_problem(tmp_path, monkeypatch, capsys):
    bad = tmp_path / "!!!"
    bad.mkdir()
    monkeypatch.chdir(bad)

    code = _run("--non-interactive")

    assert code == 2
    captured = capsys.readouterr()
    combined = captured.out + captured.err
    assert "name" in combined
    assert "!!!" in combined
    assert not (bad / "pyproject.toml").exists()


def test_non_interactive_valid_dir_name_succeeds(tmp_path, monkeypatch, capsys):
    good = tmp_path / "plainpkg"
    good.mkdir()
    monkeypatch.chdir(good)

    code = _run("--non-interactive")

    assert code == 0
    doc = _read_toml(good / "pyproject.toml")
    assert doc["project"]["name"] == "plainpkg"
    capsys.readouterr()


def test_dependency_groups_only_manifest_converted(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    groups = '[dependency-groups]\napp = ["requests>=2"]\n'
    (tmp_path / "pyproject.toml").write_text(groups, encoding="utf-8")

    code = _run("--name", "mypkg", "--non-interactive")

    assert code == 0
    content = (tmp_path / "pyproject.toml").read_text(encoding="utf-8")
    assert _section(content, "[dependency-groups]") == groups.rstrip("\n")
    assert "requests>=2" in content
    doc = _read_toml(tmp_path / "pyproject.toml")
    assert doc["dependency-groups"]["app"] == ["requests>=2"]
    assert doc["project"]["name"] == "mypkg"
    dependencies = doc["project"].get("dependencies")
    assert dependencies is None or list(dependencies) == []
    assert "requests>=2" not in "".join(
        str(d) for d in (doc["project"].get("dependencies") or [])
    )
    capsys.readouterr()


def test_hybrid_setuptools_build_system_kept(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    original = (
        "[build-system]\n"
        'requires = ["setuptools>=68"]\n'
        'build-backend = "setuptools.build_meta"\n'
    )
    (tmp_path / "pyproject.toml").write_text(original, encoding="utf-8")

    code = _run("--name", "mypkg", "--non-interactive")

    assert code == 0
    content = (tmp_path / "pyproject.toml").read_text(encoding="utf-8")
    assert _section(content, "[build-system]") == _section(original, "[build-system]")
    doc = _read_toml(tmp_path / "pyproject.toml")
    assert doc["build-system"]["build-backend"] == "setuptools.build_meta"
    assert list(doc["build-system"]["requires"]) == ["setuptools>=68"]
    assert doc["project"]["name"] == "mypkg"
    capsys.readouterr()
