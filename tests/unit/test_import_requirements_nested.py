"""``pipenv install -r`` reads the index options of the files it includes."""

import pytest

from pipenv.exceptions import RequirementsIndexError
from pipenv.patched.pip._internal.exceptions import (
    InstallationError,
    RequirementsFileParseError,
)
from pipenv.project import Project
from pipenv.utils.dependencies import import_requirements

INDEX = "https://private.example/simple"
EXTRA = "https://extra.example/simple"


@pytest.fixture
def project(tmp_path, monkeypatch):
    path = tmp_path / "Pipfile"
    path.write_text(
        '[[source]]\nname = "pypi"\nurl = "https://pypi.org/simple"\n'
        "verify_ssl = true\n\n[packages]\n"
    )
    monkeypatch.setenv("PIPENV_PIPFILE", str(path))
    return Project(chdir=False)


def import_files(project, tmp_path, **files):
    for name, content in files.items():
        path = tmp_path / "requirements" / f"{name}.txt"
        path.parent.mkdir(exist_ok=True)
        path.write_text(content)
    import_requirements(project, r=str(tmp_path / "requirements" / "root.txt"))
    return project.pipfile.parsed


@pytest.mark.parametrize(
    "include",
    [
        "-r base.txt",
        "-rbase.txt",
        "--requirement=base.txt  # shared",
        "-r ${REQUIREMENTS_NAME}.txt",
        "-c base.txt",
        "-r base\\\n.txt",
        "-r \\\n  base.txt",
    ],
)
def test_index_of_included_file_is_imported(project, tmp_path, monkeypatch, include):
    monkeypatch.setenv("REQUIREMENTS_NAME", "base")

    data = import_files(
        project, tmp_path, root=f"{include}\ndelta==1.0\n", base=f"-i {INDEX}\n"
    )

    (name,) = [source["name"] for source in data["source"] if source["url"] == INDEX]
    assert data["packages"]["delta"] == {"version": "==1.0", "index": name}


def test_options_are_read_in_the_order_of_inclusion(project, tmp_path):
    data = import_files(
        project,
        tmp_path,
        root=f"-r base.txt\n-r base.txt\n--extra-index-url {EXTRA}\ndelta==1.0\n",
        base="-r deep.txt\n",
        deep=f"-i {INDEX}\n--trusted-host private.example\n",
    )

    assert [(s["url"], s["verify_ssl"]) for s in data["source"][1:]] == [
        (INDEX, False),
        (EXTRA, True),
    ]


def test_credentials_of_included_index_stay_unexpanded(project, tmp_path, monkeypatch):
    monkeypatch.setenv("INDEX_TOKEN", "s3cret")

    import_files(
        project,
        tmp_path,
        root="-r base.txt\n",
        base="-i https://user:${INDEX_TOKEN}@private.example/simple\ndelta==1.0\n",
    )

    pipfile = (tmp_path / "Pipfile").read_text()
    assert "${INDEX_TOKEN}" in pipfile
    assert "s3cret" not in pipfile


@pytest.mark.parametrize("base", ["delta\n-i\n", "delta\n--index-url \\\n\n"])
def test_malformed_index_names_the_included_file(project, tmp_path, base):
    with pytest.raises(RequirementsIndexError, match=r"base\.txt:2: "):
        import_files(project, tmp_path, root="-r base.txt\n", base=base)


def test_continued_index_is_imported_unexpanded(project, tmp_path, monkeypatch):
    monkeypatch.setenv("INDEX_TOKEN", "s3cret")

    data = import_files(
        project,
        tmp_path,
        root="-r base.txt\n",
        base="-i \\\n  https://user:${INDEX_TOKEN}@private.example/simple\ndelta==1.0\n",
    )

    assert data["source"][1]["url"] == (
        "https://user:${INDEX_TOKEN}@private.example/simple"
    )


@pytest.mark.parametrize("base", ["-r root.txt\n", "-r\n"])
def test_invalid_include_is_reported_by_pip(project, tmp_path, base):
    with pytest.raises(RequirementsFileParseError):
        import_files(project, tmp_path, root="-r base.txt\n", base=base)


@pytest.mark.parametrize("include", ["-r base.txt", "-c base.txt"])
def test_index_on_include_line_is_rejected(project, tmp_path, include):
    with pytest.raises(
        RequirementsIndexError,
        match=r"root\.txt:1: Index arguments must be on their own lines",
    ):
        import_files(
            project, tmp_path, root=f"{include} -i {INDEX}\n", base="delta==1.0\n"
        )


def test_missing_nested_constraint_is_reported_as_constraint(project, tmp_path):
    with pytest.raises(InstallationError, match="Could not open constraint file"):
        import_files(project, tmp_path, root="-r base.txt\n", base="-c missing.txt\n")
