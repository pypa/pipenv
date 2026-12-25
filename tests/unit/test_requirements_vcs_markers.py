"""``pipenv requirements --no-lock`` keeps markers on VCS entries (as the lockfile path does)."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

from pipenv.patched.pip._internal.req.constructors import install_req_from_line
from pipenv.utils.dependencies import (
    requirement_from_lockfile,
    requirement_from_pipfile,
)

URL = "https://github.com/example/pkg.git"


@pytest.mark.parametrize("vcs", ["git", "hg"])
def test_vcs_marker_kept_without_lock(vcs):
    spec = {vcs: URL, "ref": "abc123", "markers": "sys_platform == 'linux'"}
    line = requirement_from_pipfile("pkg", spec)
    assert line == f"pkg @ {vcs}+{URL}@abc123 ; sys_platform == 'linux'"
    assert line == requirement_from_lockfile(
        "pkg", spec, include_hashes=False, include_markers=True
    )


def test_vcs_marker_omitted_when_markers_excluded():
    spec = {"git": URL, "ref": "abc123", "markers": "sys_platform == 'linux'"}
    assert (
        requirement_from_pipfile("pkg", spec, include_markers=False)
        == f"pkg @ git+{URL}@abc123"
    )


def test_vcs_without_markers_unchanged():
    assert (
        requirement_from_pipfile("pkg", {"git": URL, "ref": "abc123"})
        == f"pkg @ git+{URL}@abc123"
    )


@pytest.mark.parametrize("inline_ref", ["", "@release", "@release-candidate"])
@pytest.mark.parametrize("export", [requirement_from_pipfile, requirement_from_lockfile])
def test_vcs_ref_not_confused_with_ssh_host(inline_ref, export):
    url = "ssh://git@release.example.test/owner/pkg.git"
    spec = {"git": url + inline_ref, "ref": "release"}
    expected = f"pkg @ git+{url}@release"
    assert export("pkg", spec) == expected


@pytest.mark.parametrize("export", [requirement_from_pipfile, requirement_from_lockfile])
def test_requirements_preserves_query_and_fragment_with_ref(export):
    spec = {"git": f"{URL}@older?key=value#subdirectory=src", "ref": "release"}
    assert export("pkg", spec) == f"pkg @ git+{URL}@release?key=value#subdirectory=src"


@pytest.mark.parametrize("export", [requirement_from_pipfile, requirement_from_lockfile])
def test_requirements_vcs_ref_goes_before_egg_fragment(export):
    spec = {"git": f"{URL}#egg=pkg", "ref": "abc123"}
    assert export("pkg", spec) == f"pkg @ git+{URL}@abc123#egg=pkg"


def test_requirements_lockfile_keeps_inline_ref_before_fragment():
    spec = {"git": f"{URL}@abc123#egg=pkg"}
    assert requirement_from_lockfile("pkg", spec) == f"pkg @ git+{URL}@abc123#egg=pkg"


@pytest.mark.parametrize("export", [requirement_from_pipfile, requirement_from_lockfile])
@pytest.mark.parametrize(
    ("spec", "expected"),
    [
        ({"git": URL}, f"pkg @ git+{URL}#subdirectory=src"),
        ({"git": f"{URL}#egg=pkg"}, f"pkg @ git+{URL}#egg=pkg&subdirectory=src"),
        (
            {"git": f"{URL}#egg=pkg", "ref": "abc123"},
            f"pkg @ git+{URL}@abc123#egg=pkg&subdirectory=src",
        ),
        (
            {"git": f"{URL}#egg=pkg", "extras": ["dev"]},
            f"pkg[dev] @ git+{URL}#egg=pkg&subdirectory=src",
        ),
    ],
)
def test_requirements_subdirectory_joins_an_existing_fragment(export, spec, expected):
    assert export("pkg", {**spec, "subdirectory": "src"}) == expected


def test_requirements_subdirectory_with_egg_fragment_is_parsed_by_pip():
    """pip must read both fragment values back out of the exported line."""
    line = requirement_from_lockfile(
        "pkg", {"git": f"{URL}#egg=pkg", "ref": "abc123", "subdirectory": "src"}
    )
    ireq = install_req_from_line(line)
    assert ireq.link.egg_fragment == "pkg"
    assert ireq.link.subdirectory_fragment == "src"


@pytest.mark.parametrize(
    ("editable", "expected"),
    [
        ("false", f"pkg @ git+{URL}@abc123"),
        ("true", f"-e git+{URL}@abc123#egg=pkg"),
    ],
)
def test_requirements_no_lock_preserves_existing_vcs_prefix(tmp_path, editable, expected):
    pipfile = tmp_path / "Pipfile"
    pipfile.write_text(
        f'[packages]\npkg = {{git = "git+{URL}", ref = "abc123", editable = {editable}}}\n',
        encoding="utf-8",
    )
    env = os.environ.copy()
    env.update(
        PYTHONPATH=str(Path(__file__).resolve().parents[2]),
        PIPENV_PIPFILE=str(pipfile),
        PIPENV_IGNORE_VIRTUALENVS="1",
        PIPENV_DONT_LOAD_ENV="1",
    )
    result = subprocess.run(
        [sys.executable, "-m", "pipenv", "requirements", "--no-lock", "--exclude-index"],
        cwd=tmp_path,
        check=False,
        env=env,
        text=True,
        capture_output=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [expected]


@pytest.mark.parametrize("key", ["path", "file"])
def test_path_sys_platform_kept_without_lock(key):
    spec = {key: "./w", "sys_platform": "== 'win32'"}
    assert requirement_from_pipfile("w", spec) == "./w ; sys_platform == 'win32'"


def test_path_markers_and_sys_platform_combined():
    spec = {
        "path": "./w",
        "markers": "python_version >= '3.9'",
        "sys_platform": "== 'win32'",
    }
    assert (
        requirement_from_pipfile("w", spec)
        == "./w ; python_version >= '3.9' and sys_platform == 'win32'"
    )


def test_path_marker_omitted_when_markers_excluded():
    spec = {"path": "./w", "sys_platform": "== 'win32'"}
    assert requirement_from_pipfile("w", spec, include_markers=False) == "./w"
