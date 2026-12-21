"""``[pipenv] lock_format`` (GH-6910): which lock files ``pipenv lock`` writes."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from pipenv.exceptions import PipenvUsageError
from pipenv.patched.pip._vendor.rich.console import Console
from pipenv.project import Project
from pipenv.utils import lockfile as lockfile_module
from pipenv.utils.pylock import PylockFile, PylockGenerationError

PIPFILE = """\
[[source]]
url = "https://pypi.org/simple"
verify_ssl = true
name = "pypi"

[packages]
six = "==1.17.0"

[dev-packages]
{pipenv}"""


def _project(tmp_path, monkeypatch, pipenv_section=""):
    (tmp_path / "Pipfile").write_text(PIPFILE.format(pipenv=pipenv_section))
    monkeypatch.chdir(tmp_path)
    # No hashes in the lock data, so writing pylock.toml needs no index.
    monkeypatch.setattr(
        "pipenv.utils.internet.get_requests_session",
        lambda *a, **k: pytest.fail("pylock.toml lookup hit the network"),
    )
    return Project(chdir=False)


def _lock_data(project):
    return {
        "_meta": project.lockfile.meta(),
        "default": {"six": {"version": "==1.17.0", "index": "pypi"}},
        "develop": {},
    }


@pytest.mark.parametrize(
    "section, lock_format, use_pylock",
    [
        ("", "pipfile", False),
        ("[pipenv]\nuse_pylock = true\n", "both", True),
        ("[pipenv]\nuse_pylock = false\n", "pipfile", False),
        ('[pipenv]\nlock_format = "pylock"\n', "pylock", True),
        ('[pipenv]\nlock_format = "both"\n', "both", True),
        ('[pipenv]\nlock_format = " Pipfile "\n', "pipfile", False),
        # lock_format wins over the legacy flag.
        ('[pipenv]\nlock_format = "pipfile"\nuse_pylock = true\n', "pipfile", False),
        ('[pipenv]\nlock_format = "pylock"\nuse_pylock = false\n', "pylock", True),
    ],
)
def test_lock_format_setting(tmp_path, monkeypatch, section, lock_format, use_pylock):
    settings = _project(tmp_path, monkeypatch, section).settings
    assert settings.lock_format == lock_format
    assert settings.use_pylock is use_pylock
    assert settings.pylock_only is (lock_format == "pylock")


def test_an_unknown_lock_format_is_an_error(tmp_path, monkeypatch):
    project = _project(tmp_path, monkeypatch, '[pipenv]\nlock_format = "poetry"\n')
    with pytest.raises(PipenvUsageError, match="lock_format"):
        project.settings.lock_format


def test_pylock_only_writes_no_pipfile_lock(tmp_path, monkeypatch):
    project = _project(tmp_path, monkeypatch, '[pipenv]\nlock_format = "pylock"\n')
    project.lockfile.write(_lock_data(project))

    assert not Path(project.lockfile.location).exists()
    pylock = PylockFile.from_path(tmp_path / "pylock.toml")
    assert [(p["name"], p["version"]) for p in pylock.packages] == [("six", "1.17.0")]
    # Readers of the whole lock see pylock.toml.
    assert project.lockfile.pylock_is_primary
    assert project.lockfile.hash() == project.pipfile.calculate_hash()
    assert project.lockfile.as_dict()["default"]["six"]["version"] == "==1.17.0"


@pytest.mark.parametrize(
    "dirname",
    [
        "proj[dev]",
        "proj[/]",
        pytest.param(
            ":smile:",
            marks=pytest.mark.skipif(
                sys.platform == "win32",
                reason="colons are not valid in Windows paths",
            ),
        ),
    ],
)
def test_pylock_write_prints_bracketed_output_path_literally(
    tmp_path, monkeypatch, capsys, dirname
):
    monkeypatch.setattr(lockfile_module, "err", Console(width=240, stderr=True))
    directory = tmp_path.joinpath(*dirname.split("/"))
    directory.mkdir(parents=True)
    project = _project(directory, monkeypatch, '[pipenv]\nlock_format = "pylock"\n')

    project.lockfile.write(_lock_data(project))

    assert Path(project.lockfile.pylock_output_path).exists()
    assert str(project.lockfile.pylock_output_path) in capsys.readouterr().err


def test_pylock_write_error_prints_bracketed_message_and_reraises(
    tmp_path, monkeypatch, capsys
):
    monkeypatch.setattr(lockfile_module, "err", Console(width=240, stderr=True))
    project = _project(tmp_path, monkeypatch, '[pipenv]\nlock_format = "pylock"\n')

    def broken(*args, **kwargs):
        raise ValueError("cannot convert [/] [red]bad[/red] :smile:")

    monkeypatch.setattr(PylockFile, "from_lockfile", broken)
    with pytest.raises(PylockGenerationError, match="cannot convert"):
        project.lockfile.write(_lock_data(project))
    assert "cannot convert [/] [red]bad[/red] :smile:" in capsys.readouterr().err


def test_pylock_only_ignores_a_stale_pipfile_lock(tmp_path, monkeypatch):
    project = _project(tmp_path, monkeypatch, '[pipenv]\nlock_format = "pylock"\n')
    stale = _lock_data(project)
    stale["_meta"]["hash"]["sha256"] = "stale"
    stale["default"]["six"]["version"] = "==1.16.0"
    Path(project.lockfile.location).write_text(json.dumps(stale))

    project.lockfile.write(_lock_data(project))

    assert json.loads(Path(project.lockfile.location).read_text()) == stale
    assert project.lockfile.hash() == project.pipfile.calculate_hash()
    assert project.lockfile.as_dict()["default"]["six"]["version"] == "==1.17.0"


@pytest.mark.parametrize("lock_format", ["pylock", "both"])
def test_a_failed_pylock_write_fails_when_pylock_is_requested(
    tmp_path, monkeypatch, lock_format
):
    project = _project(
        tmp_path, monkeypatch, f'[pipenv]\nlock_format = "{lock_format}"\n'
    )

    def broken(*args, **kwargs):
        raise ValueError("cannot convert")

    monkeypatch.setattr(PylockFile, "from_lockfile", broken)
    with pytest.raises(PylockGenerationError, match="cannot convert") as exc:
        project.lockfile.write(_lock_data(project))
    assert isinstance(exc.value.__cause__, ValueError)
    assert Path(project.lockfile.location).exists() == (lock_format == "both")
    assert not (tmp_path / "pylock.toml").exists()


def test_both_writes_the_same_pylock_as_converting_pipfile_lock(tmp_path, monkeypatch):
    project = _project(tmp_path, monkeypatch, "[pipenv]\nuse_pylock = true\n")
    project.lockfile.write(_lock_data(project))

    def data(path):
        pylock = PylockFile.from_path(path).data
        del pylock["tool"]["pipenv"]["generation_date"]
        return pylock

    PylockFile.from_lockfile(
        project.lockfile.location, pylock_path=tmp_path / "converted.toml"
    ).write()
    assert data(tmp_path / "pylock.toml") == data(tmp_path / "converted.toml")
    assert json.loads(Path(project.lockfile.location).read_text())["default"] == {
        "six": {"version": "==1.17.0", "index": "pypi"}
    }


def test_reading_a_missing_lock_writes_nothing_in_pylock_mode(tmp_path, monkeypatch):
    project = _project(tmp_path, monkeypatch, '[pipenv]\nlock_format = "pylock"\n')
    assert project.lockfile.load()["default"] == {}
    assert not (tmp_path / "pylock.toml").exists()
    assert not Path(project.lockfile.location).exists()


def test_load_primary_keeps_index_credentials_as_templates(tmp_path, monkeypatch):
    project = _project(tmp_path, monkeypatch, '[pipenv]\nlock_format = "pylock"\n')
    pipfile = tmp_path / "Pipfile"
    pipfile.write_text(
        pipfile.read_text().replace(
            "https://pypi.org/simple", "https://${PIPENV_TEST_TOKEN}@pypi.org/simple"
        )
    )
    monkeypatch.setenv("PIPENV_TEST_TOKEN", "s3cret")
    project = Project(chdir=False)
    project.lockfile.write(_lock_data(project))

    lock = project.lockfile.load_primary()
    assert lock["default"]["six"]["version"] == "==1.17.0"
    urls = [source["url"] for source in lock["_meta"]["sources"]]
    assert urls == ["https://${PIPENV_TEST_TOKEN}@pypi.org/simple"]
    assert "s3cret" not in json.dumps(lock)
