import tomllib

import pytest

from pipenv.project import Project
from pipenv.utils.dependencies import import_requirements


@pytest.fixture
def import_editable(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    pipfile = tmp_path / "Pipfile"
    pipfile.write_text("[packages]\n", encoding="utf-8")
    monkeypatch.setenv("PIPENV_PIPFILE", str(pipfile))

    def import_line(line):
        requirements = tmp_path / "requirements.txt"
        requirements.write_text(f"{line}\n", encoding="utf-8")
        import_requirements(Project(chdir=False), r=requirements)
        return tomllib.loads(pipfile.read_text(encoding="utf-8"))["packages"]

    return import_line


@pytest.mark.parametrize(
    ("reference", "fields"),
    [
        ("widget[cli,test]", {"extras": ["cli", "test"]}),
        ("widget", {}),
    ],
    ids=["with-extras", "plain-name"],
)
def test_import_editable_vcs_direct_reference(import_editable, reference, fields):
    url = "https://example.invalid/team/widget.git"
    assert import_editable(f'-e "{reference} @ git+{url}@v1#subdirectory=src"') == {
        "widget": {
            **fields,
            "editable": True,
            "git": url,
            "ref": "v1",
            "subdirectory": "src",
        }
    }


def test_import_editable_vcs_direct_reference_marker(import_editable):
    url = "https://example.invalid/team/widget.git"
    marker = "python_version >= '3.8'"
    assert import_editable(f'-e "widget @ git+{url} ; {marker}"') == {
        "widget": {
            "editable": True,
            "git": url,
            "markers": 'python_version >= "3.8"',
        }
    }


@pytest.mark.parametrize(
    ("auth", "expected_auth"),
    [("user:s3cret", "user:****"), ("${TOKEN}", "${TOKEN}")],
    ids=["redacted-password", "unexpanded-token"],
)
def test_import_editable_vcs_direct_reference_auth(
    import_editable, monkeypatch, auth, expected_auth
):
    monkeypatch.delenv("TOKEN", raising=False)
    line = f'-e "widget @ git+https://{auth}@example.invalid/widget.git"'
    assert import_editable(line) == {
        "widget": {
            "editable": True,
            "git": f"https://{expected_auth}@example.invalid/widget.git",
        }
    }


def test_import_editable_svn_ssh_direct_reference(import_editable):
    url = "svn+ssh://example.invalid/team/widget/trunk"
    assert import_editable(f'-e "widget @ {url}"') == {
        "widget": {"editable": True, "svn": url.removeprefix("svn+")}
    }


def test_import_editable_vcs_egg(import_editable):
    url = "ssh://git@example.invalid/team/widget.git"
    assert import_editable(f"-e git+{url}@v1#egg=widget[cli]") == {
        "widget": {"editable": True, "git": url, "ref": "v1", "extras": ["cli"]}
    }


@pytest.mark.parametrize(
    "target", [".", "./pkg[cli]", "file"], ids=["dot", "path", "uri"]
)
def test_import_editable_local(import_editable, tmp_path, target):
    directory = tmp_path if target == "." else tmp_path / "pkg"
    directory.mkdir(exist_ok=True)
    (directory / "pyproject.toml").write_text(
        '[project]\nname = "widget"\n', encoding="utf-8"
    )
    entry = {"editable": True, "file": directory.as_uri()}
    if target == "file":
        target = directory.as_uri()
    elif target == "./pkg[cli]":
        entry["extras"] = ["cli"]

    assert import_editable(f"-e {target}") == {"widget": entry}
