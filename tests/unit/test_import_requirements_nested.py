"""``pipenv install -r`` reads the files that a requirements file includes."""

import pytest

from pipenv.exceptions import RequirementsConflictError, RequirementsIndexError
from pipenv.patched.pip._internal.exceptions import (
    InstallationError,
    RequirementsFileParseError,
)
from pipenv.project import Project
from pipenv.routines import install
from pipenv.routines.context import RoutineContext
from pipenv.utils.dependencies import import_requirements
from pipenv.utils.pipfile import ensure_pipfile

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


@pytest.mark.parametrize(
    ("package", "constraint", "expected"),
    [
        ("delta", "delta==1.0", "==1.0"),
        ("Delta_Pkg", "delta-pkg==1.0", "==1.0"),
        ("delta>=0.5", "delta<2", "<2,>=0.5"),
        ("delta", "delta>=1\ndelta<2", "<2,>=1"),
        ("delta[cli]", "delta==1.0", {"extras": ["cli"], "version": "==1.0"}),
        (
            "delta ; python_version > '3'",
            "delta==1.0",
            {"version": "==1.0", "markers": 'python_version > "3"'},
        ),
        ("delta", "delta==1.0 ; python_version > '3'", "==1.0"),
        ("delta", "delta==1.0 ; python_version < '3'", "*"),
        (
            "delta",
            "delta @ https://files.example/delta-1.0-py3-none-any.whl",
            {"file": "https://files.example/delta-1.0-py3-none-any.whl"},
        ),
        (
            "delta @ https://files.example/delta-1.0-py3-none-any.whl",
            "delta==1.0",
            {"file": "https://files.example/delta-1.0-py3-none-any.whl"},
        ),
    ],
)
@pytest.mark.parametrize("root", ["-c limits.txt\n{}\n", "{}\n-c limits.txt\n"])
def test_constraint_limits_requested_package(
    project, tmp_path, root, package, constraint, expected
):
    data = import_files(
        project, tmp_path, root=root.format(package), limits=f"{constraint}\n"
    )

    assert list(data["packages"].values()) == [expected]


WHEEL = "https://files.example/delta-1.0-py3-none-any.whl"


@pytest.mark.parametrize(
    ("package", "constraint", "message"),
    [
        ("delta>=2", f"delta @ {WHEEL}", "delta>=2 conflicts with version 1.0"),
        (f"delta @ {WHEEL}", "delta>=2", "delta>=2 conflicts with version 1.0"),
        ("delta", f"delta>=2\ndelta @ {WHEEL}", "delta>=2 conflicts with version 1.0"),
        (
            "delta>=2",
            "delta @ https://files.example/delta-1.0.tar.gz",
            "delta>=2 conflicts with version 1.0",
        ),
        (
            f"delta @ {WHEEL}",
            "delta @ https://files.example/delta-2.0-py3-none-any.whl",
            "two different URLs",
        ),
    ],
)
@pytest.mark.parametrize("root", ["-c limits.txt\n{}\n", "{}\n-c limits.txt\n"])
def test_conflicting_url_constraint_is_rejected(
    project, tmp_path, root, package, constraint, message
):
    pipfile = tmp_path / "Pipfile"
    before = pipfile.read_text()

    with pytest.raises(RequirementsConflictError, match=message):
        import_files(
            project,
            tmp_path,
            root=f"-i {INDEX}\n" + root.format(package),
            limits=f"{constraint}\n",
        )

    assert pipfile.read_text() == before


@pytest.mark.parametrize(
    ("package", "url", "warns"),
    [
        ("delta>=0.5", WHEEL, False),
        ("delta>=2", "https://files.example/archive/main.zip", True),
        ("delta>=2 ; python_version < '3'", WHEEL, True),
        # The project in the subdirectory can have another version.
        ("delta>=2", "https://files.example/delta-1.0.tar.gz#subdirectory=py", True),
    ],
)
def test_version_limit_with_url_constraint(
    project, tmp_path, capsys, package, url, warns
):
    data = import_files(
        project,
        tmp_path,
        root=f"{package}\n-c limits.txt\n",
        limits=f"delta @ {url}\n",
    )

    assert data["packages"]["delta"]["file"] == url
    printed = " ".join(capsys.readouterr().err.split())
    assert ("The limit delta>=2 was not imported" in printed) is warns


def test_version_limit_with_requested_subdirectory(project, tmp_path, capsys):
    data = import_files(
        project,
        tmp_path,
        root="delta @ file:///tmp/delta-1.0.tar.gz#subdirectory=python\n-c limits.txt\n",
        limits="delta>=2\n",
    )

    assert list(data["packages"]) == ["delta"]
    printed = " ".join(capsys.readouterr().err.split())
    assert "The limit delta>=2 was not imported" in printed


def test_wheel_version_is_checked_despite_subdirectory(project, tmp_path):
    with pytest.raises(RequirementsConflictError, match="conflicts with version 1.0"):
        import_files(
            project,
            tmp_path,
            root="delta>=2\n-c limits.txt\n",
            limits=f"delta @ {WHEEL}#subdirectory=py\n",
        )


def test_conflict_message_hides_secrets(project, tmp_path):
    with pytest.raises(RequirementsConflictError) as exc_info:
        import_files(
            project,
            tmp_path,
            root="delta>=2\n-c limits.txt\n",
            limits="delta @ https://u:hunter2@files.example/delta-1.0.zip?token=hunter2\n",
        )

    assert "files.example/delta-1.0.zip" in str(exc_info.value)
    assert "hunter2" not in str(exc_info.value)


def test_limit_on_unnamed_requirement_is_reported(project, tmp_path, capsys):
    local = tmp_path / "local"
    local.mkdir()
    (local / "pyproject.toml").write_text('[project]\nname = "delta"\nversion = "1"\n')

    import_files(
        project,
        tmp_path,
        root=f"{local.as_posix()}\n-c limits.txt\n",
        limits="delta>=2\n",
    )

    printed = "".join(capsys.readouterr().err.split())
    assert "Constraintscan'tlimitrequirementswithoutapackagename:file:" in printed


@pytest.mark.parametrize("existing", [None, ""])
@pytest.mark.parametrize(
    ("requirements", "error"),
    [
        ("delta>=2\n-c limits.txt\n", RequirementsConflictError),
        ("-i\ndelta\n", RequirementsIndexError),
    ],
)
def test_failed_conversion_leaves_no_new_pipfile(
    tmp_path, monkeypatch, existing, requirements, error
):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("PIPENV_PIPFILE", raising=False)
    pipfile = tmp_path / "Pipfile"
    if existing is not None:
        pipfile.write_text(existing)
    (tmp_path / "requirements.txt").write_text(requirements)
    (tmp_path / "limits.txt").write_text(f"delta @ {WHEEL}\n")

    with pytest.raises(error):
        ensure_pipfile(Project(chdir=False))

    assert (pipfile.read_text() if pipfile.exists() else None) == existing


@pytest.mark.parametrize(
    ("filename", "existing"),
    [
        ("reqs.txt", None),
        ("reqs.txt", ""),
        ("reqs.txt", "[packages]\n"),
        # Converted without "-r".
        ("requirements.txt", None),
        ("requirements.txt", ""),
    ],
)
@pytest.mark.parametrize(
    ("requirements", "error"),
    [
        ("delta>=2\n-c limits.txt\n", RequirementsConflictError),
        ("-i\ndelta\n", RequirementsIndexError),
    ],
)
def test_failed_install_leaves_no_new_pipfile(
    tmp_path, monkeypatch, filename, existing, requirements, error
):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("PIPENV_PIPFILE", raising=False)
    monkeypatch.setattr(
        install,
        "ensure_project",
        lambda project, **kwargs: ensure_pipfile(project, validate=False),
    )
    pipfile = tmp_path / "Pipfile"
    if existing is not None:
        pipfile.write_text(existing)
    (tmp_path / filename).write_text(requirements)
    (tmp_path / "limits.txt").write_text(f"delta @ {WHEEL}\n")
    before = {path.name for path in tmp_path.iterdir()}

    with pytest.raises(error):
        install.do_install(
            Project(chdir=False),
            RoutineContext.from_cli(
                requirementstxt=filename if filename == "reqs.txt" else None
            ),
        )

    assert {path.name for path in tmp_path.iterdir()} == before
    assert (pipfile.read_text() if pipfile.exists() else None) == existing


def test_constraint_limits_every_line_of_a_package(project, tmp_path):
    data = import_files(
        project,
        tmp_path,
        root="delta ; python_version < '3'\ndelta\n-c limits.txt\n",
        limits="delta==1.0\n",
    )

    assert data["packages"] == {"delta": "==1.0"}


@pytest.mark.parametrize("root", ["-c limits.txt\ndelta\n", "delta\n-c limits.txt\n"])
def test_constraint_does_not_add_a_package(project, tmp_path, capsys, root):
    data = import_files(
        project,
        tmp_path,
        root=root,
        limits="gamma==1.0\nhttps://files.example/unnamed.zip\n-r more.txt\n",
        more="beta\n",
    )

    # pip reads "-r" in a constraints file as requirements.
    assert data["packages"] == {"delta": "*", "beta": "*"}
    assert "no named requirement were not imported: 1" in capsys.readouterr().err


def test_constraint_does_not_affect_a_later_import(project, tmp_path):
    import_files(project, tmp_path, root="delta\n-c limits.txt\n", limits="delta==1.0\n")

    data = import_files(project, tmp_path, root="delta\n")

    assert data["packages"] == {"delta": "*"}
