"""Pylock format errors reported by ``pipenv requirements``."""

import sys

import pytest

from pipenv.cli import cli


def test_requirements_reports_duplicate_pylock_entries(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    pipfile = tmp_path / "Pipfile"
    pipfile.write_text("[packages]\n[lint]\n")
    monkeypatch.setenv("PIPENV_PIPFILE", str(pipfile))
    monkeypatch.setenv("PIPENV_DONT_LOAD_ENV", "1")
    entries = "".join(
        f"""
[[packages]]
name = "demo"
version = "{version}"
marker = "'lint' in dependency_groups"

[[packages.wheels]]
url = "https://example.invalid/demo-{version}-py3-none-any.whl"
hashes = {{sha256 = "{"0" * 64}"}}
"""
        for version in ("1.0", "2.0")
    )
    (tmp_path / "pylock.toml").write_text(
        'lock-version = "1.0"\ncreated-by = "test"\ndependency-groups = ["lint"]\n'
        + entries
    )
    monkeypatch.setattr(sys, "argv", ["pipenv", "requirements", "--categories=lint"])

    with pytest.raises(SystemExit) as exc:
        cli()

    output = capsys.readouterr()
    assert exc.value.code == 1
    assert output.out == ""
    assert "Package 'demo' has 2 entries that match the environment" in output.err
    assert "Traceback" not in output.err
