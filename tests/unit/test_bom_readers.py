"""Files saved as UTF-8 with a byte order mark (BOM) must load like any other.

Editors such as Windows Notepad add a BOM when saving as UTF-8. Reading with
``encoding="utf-8"`` keeps it as a leading ``\\ufeff`` that the TOML and JSON
parsers reject, so each reader decodes with ``utf-8-sig``.
"""

import argparse
import json
import tomllib

import pytest

from pipenv.cli.options import build_parser
from pipenv.project import Project
from pipenv.routines.init import do_package_init
from pipenv.routines.version import do_version
from pipenv.utils import pipfile_models
from pipenv.utils.manifest_edits import (
    EditTarget,
    add_requirement,
    remove_requirement,
)
from pipenv.utils.pipfile import ProjectFile
from pipenv.utils.policy import load_policy
from pipenv.utils.project_formats import is_application_manifest
from pipenv.utils.pylock import PylockFile

PIPFILE = """\
[[source]]
url = "https://pypi.org/simple"
verify_ssl = true
name = "pypi"

[packages]
requests = "*"

[dev-packages]
"""

PYLOCK = """\
lock-version = '1.0'
created-by = 'test-tool'

[[packages]]
name = 'requests'
version = '2.28.1'
"""

PYPROJECT = """\
[project]
name = "my-project"
version = "1.0.0"
requires-python = ">=3.9"
dependencies = ["requests>=2.28.0"]
"""

LOCKFILE = {
    "_meta": {
        "hash": {"sha256": "abc123"},
        "pipfile-spec": 6,
        "requires": {},
        "sources": [
            {"name": "pypi", "url": "https://pypi.org/simple", "verify_ssl": True}
        ],
    },
    "default": {"requests": {"version": "==2.28.1"}},
    "develop": {},
}


def write_bom(path, text):
    path.write_text(text, encoding="utf-8-sig")
    assert path.read_bytes().startswith(b"\xef\xbb\xbf")
    return path


@pytest.mark.utils
def test_project_file_reads_pipfile_with_bom(tmp_path):
    path = write_bom(tmp_path / "Pipfile", PIPFILE)
    project_file = ProjectFile.read(path, pipfile_models.Pipfile)
    assert "requests" in project_file.model.packages


@pytest.mark.utils
def test_project_pipfile_parses_pipfile_with_bom(tmp_path, monkeypatch):
    write_bom(tmp_path / "Pipfile", PIPFILE)
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("PIPENV_PIPFILE", raising=False)
    project = Project(chdir=False)
    assert "requests" in project.pipfile.parsed["packages"]


@pytest.mark.utils
def test_pylock_from_path_reads_file_with_bom(tmp_path):
    path = write_bom(tmp_path / "pylock.toml", PYLOCK)
    pylock = PylockFile.from_path(path)
    assert [p["name"] for p in pylock.packages] == ["requests"]


@pytest.mark.utils
def test_pylock_from_pyproject_reads_file_with_bom(tmp_path):
    path = write_bom(tmp_path / "pyproject.toml", PYPROJECT)
    pylock = PylockFile.from_pyproject(path)
    assert pylock.requires_python == ">=3.9"


@pytest.mark.utils
def test_pylock_from_lockfile_reads_pipfile_lock_with_bom(tmp_path):
    path = write_bom(tmp_path / "Pipfile.lock", json.dumps(LOCKFILE))
    pylock = PylockFile.from_lockfile(path, tmp_path / "pylock.toml")
    assert [p["name"] for p in pylock.packages] == ["requests"]


@pytest.mark.utils
def test_lockfile_load_reads_pipfile_lock_with_bom(tmp_path, monkeypatch):
    (tmp_path / "Pipfile").write_text(PIPFILE)
    write_bom(tmp_path / "Pipfile.lock", json.dumps(LOCKFILE))
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("PIPENV_PIPFILE", raising=False)
    project = Project(chdir=False)
    loaded = project.lockfile.load(expand_env_vars=False)
    assert loaded["_meta"]["hash"]["sha256"] == "abc123"


@pytest.fixture
def bom_project(tmp_path, monkeypatch):
    """A project whose only manifest is a ``pyproject.toml`` with a BOM."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("PIPENV_PIPFILE", raising=False)

    def make(extra=""):
        path = write_bom(tmp_path / "pyproject.toml", PYPROJECT + extra)
        return path, Project(chdir=False)

    return make


@pytest.mark.utils
def test_attestation_setting_defaults_to_false_with_bom(bom_project):
    """Every ``pipenv lock`` that writes a pylock.toml reads this setting."""
    _, project = bom_project()
    assert project.settings.record_attestation_identities is False


@pytest.mark.utils
def test_attestation_setting_reads_pyproject_with_bom_next_to_pipfile(
    bom_project, tmp_path
):
    (tmp_path / "Pipfile").write_text(PIPFILE)
    _, project = bom_project("\n[tool.pipenv]\nrecord_attestation_identities = true\n")
    assert project.settings.record_attestation_identities is True


@pytest.mark.utils
def test_supply_chain_policy_reads_pyproject_with_bom(bom_project):
    _, project = bom_project("\n[tool.pipenv.supply-chain]\nrequire-hashes = true\n")
    assert load_policy(project).require_hashes is True


@pytest.mark.utils
def test_application_manifest_with_bom_is_recognized(tmp_path):
    path = write_bom(
        tmp_path / "pyproject.toml", '[dependency-groups]\ndefault = ["requests"]\n'
    )
    assert is_application_manifest(path)


@pytest.mark.utils
def test_requirement_edits_accept_pyproject_with_bom(tmp_path):
    path = write_bom(tmp_path / "pyproject.toml", PYPROJECT)
    target = EditTarget("project")

    assert add_requirement(path, "six", target).changed
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    assert data["project"]["dependencies"] == ["requests>=2.28.0", "six"]

    write_bom(path, path.read_text(encoding="utf-8"))
    assert remove_requirement(path, "six", target).changed
    # The BOM is dropped on write, as for the Pipfile.
    assert path.read_text(encoding="utf-8") == PYPROJECT


@pytest.mark.utils
def test_version_command_accepts_pyproject_with_bom(bom_project):
    path, _ = bom_project()
    assert do_version(argparse.Namespace(kind="patch"), None) == 0
    assert 'version = "1.0.1"' in path.read_text(encoding="utf-8")


@pytest.mark.utils
def test_init_package_accepts_pyproject_with_bom(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    path = write_bom(tmp_path / "pyproject.toml", "[tool.black]\nline-length = 90\n")
    args = build_parser().parse_args(
        ["init", "--package", "--name", "demo", "--non-interactive"]
    )
    assert do_package_init(args) == 0
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    assert data["project"]["name"] == "demo"
    assert data["tool"]["black"] == {"line-length": 90}


@pytest.mark.utils
def test_pypirc_with_bom_is_refused(tmp_path):
    """Twine gets the same file for the upload, and cannot read the mark."""
    from pipenv.utils.pypirc import PypircError, load_pypirc

    path = write_bom(
        tmp_path / ".pypirc",
        "[distutils]\nindex-servers =\n    internal\n\n"
        "[internal]\nrepository = https://example.com/legacy/\n",
    )
    with pytest.raises(PypircError, match="byte order mark") as error:
        load_pypirc(path)
    assert str(path) in str(error.value)


@pytest.mark.utils
def test_resolver_reads_netrc_with_bom(tmp_path, monkeypatch):
    from pipenv.resolver.auth import lookup_netrc_auth

    # An unmatched host falls back to NETRC and then the user's home directory.
    monkeypatch.delenv("NETRC", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    path = write_bom(
        tmp_path / "netrc",
        "machine example.com\n  login alice\n  password secret\n",
    )
    assert lookup_netrc_auth("example.com", str(path)) == ("alice", "secret")
    assert lookup_netrc_auth("other.example.com", str(path)) is None


@pytest.mark.utils
def test_existing_netrc_with_bom_is_preserved(tmp_path, monkeypatch):
    import netrc

    from pipenv.utils.internet import write_credentials_netrc

    write_bom(
        tmp_path / ".netrc",
        "machine example.com\n  login alice\n  password secret\n",
    )
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.delenv("NETRC", raising=False)
    netrc_path = write_credentials_netrc(
        [{"url": "https://token@pypi.org/simple"}], tmp_path
    )
    parsed = netrc.netrc(netrc_path)
    assert parsed.authenticators("example.com") == ("alice", "", "secret")
    assert parsed.authenticators("pypi.org") == ("token", "", "")
