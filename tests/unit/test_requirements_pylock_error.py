"""Pylock errors reported by ``pipenv requirements``."""

import sys

import pytest

from pipenv.cli import cli


def _requirements_error(tmp_path, monkeypatch, capsys, pylock):
    """Run ``pipenv requirements`` on a bad lock and return its stderr."""
    monkeypatch.chdir(tmp_path)
    pipfile = tmp_path / "Pipfile"
    pipfile.write_text("[packages]\n[lint]\n")
    monkeypatch.setenv("PIPENV_PIPFILE", str(pipfile))
    monkeypatch.setenv("PIPENV_DONT_LOAD_ENV", "1")
    (tmp_path / "pylock.toml").write_text(pylock)
    monkeypatch.setattr(sys, "argv", ["pipenv", "requirements", "--categories=lint"])

    with pytest.raises(SystemExit) as exc:
        cli()

    output = capsys.readouterr()
    assert exc.value.code == 1
    assert output.out == ""
    assert "Traceback" not in output.err
    return output.err


def test_requirements_reports_duplicate_pylock_entries(tmp_path, monkeypatch, capsys):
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
    pylock = (
        'lock-version = "1.0"\ncreated-by = "test"\ndependency-groups = ["lint"]\n'
        + entries
    )

    error = _requirements_error(tmp_path, monkeypatch, capsys, pylock)

    assert "Package 'demo' has 2 entries that match the environment" in error


def test_requirements_reports_unsupported_pylock_version(tmp_path, monkeypatch, capsys):
    pylock = 'lock-version = "2.0"\ncreated-by = "test"\npackages = []\n'

    error = _requirements_error(tmp_path, monkeypatch, capsys, pylock)

    assert "Unsupported lock-version: 2.0" in error
