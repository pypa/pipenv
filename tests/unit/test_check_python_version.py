"""``check`` and ``check --scan`` compare the required Python with the one in use."""

import pytest

from pipenv.patched.pip._vendor.rich.console import Console
from pipenv.project import Project
from pipenv.routines import pep508

RESULTS = {"python_version": "3.11", "python_full_version": "3.11.4"}


@pytest.fixture
def run(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("PIPENV_PIPFILE", raising=False)
    for name, stderr in (("console", False), ("err", True)):
        plain = Console(width=80, stderr=stderr, color_system=None)
        monkeypatch.setattr(pep508, name, plain)

    def run(filename, content, results=RESULTS):
        (tmp_path / filename).write_text(content)
        project = Project(chdir=False)
        project.s.PIPENV_VERBOSITY = 0
        try:
            pep508.check_pep508_requirements(project, results, quiet=False)
        except SystemExit as exc:
            assert exc.code == 1
        out, err = capsys.readouterr()
        return (out + err).splitlines()

    return run


@pytest.mark.utils
@pytest.mark.parametrize("required", ["3", "3.11", "3.11.4", ">=3.10", ">=3.11.2", "*"])
def test_pipfile_python_version_matches(run, required):
    content = f'[packages]\n\n[requires]\npython_version = "{required}"\n'
    assert run("Pipfile", content) == ["Passed!"]


@pytest.mark.utils
@pytest.mark.parametrize("full_version", ["3.11.4+", "3.11.0a3+"])
@pytest.mark.parametrize(
    "filename, content",
    [
        ("Pipfile", '[packages]\n\n[requires]\npython_version = "3.11"\n'),
        ("Pipfile", '[packages]\n\n[requires]\npython_version = ">=3.10"\n'),
        (
            "pyproject.toml",
            '[project]\nname = "demo"\nversion = "1.0"\nrequires-python = ">=3.10"\n',
        ),
    ],
)
def test_python_built_from_a_checkout_matches(run, filename, content, full_version):
    results = {"python_version": "3.11", "python_full_version": full_version}
    assert run(filename, content, results) == ["Passed!"]


@pytest.mark.utils
@pytest.mark.parametrize("required", ["3.1", "3.12", ">=3.11.5", "<3.11"])
def test_pipfile_python_version_does_not_match(run, required):
    content = f'[packages]\n\n[requires]\npython_version = "{required}"\n'
    assert run("Pipfile", content) == [
        f"Specifier python_version does not match {required} (3.11.4).",
        "Failed!",
    ]


@pytest.mark.utils
@pytest.mark.parametrize("required, last", [("3.11.4", "Passed!"), ("3.11.5", "Failed!")])
def test_pipfile_python_full_version_is_exact(run, required, last):
    content = f'[packages]\n\n[requires]\npython_full_version = "{required}"\n'
    assert run("Pipfile", content)[-1] == last


@pytest.mark.utils
@pytest.mark.parametrize(
    "required, expected",
    [
        (">=3.10", ["Passed!"]),
        (
            ">=3.12",
            ["Specifier python_version does not match >=3.12 (3.11.4).", "Failed!"],
        ),
    ],
)
def test_pyproject_requires_python(run, required, expected):
    # [dependency-groups] and other tools' tables are not Pipfile sections.
    content = f"""\
[project]
name = "demo"
version = "1.0"
requires-python = "{required}"
dependencies = ["six"]

[dependency-groups]
dev = ["iniconfig"]

[tool.other]
x = 1
"""
    assert run("pyproject.toml", content) == expected
