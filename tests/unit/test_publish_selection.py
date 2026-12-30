"""Unit tests for :mod:`pipenv.routines.publish` — selection logic.

Covers :func:`pipenv.routines.publish.select_files`:

* explicit positional paths (happy path, duplicates, mixed releases)
* falling back to the saved build selection
* saved-selection verification failures (tampered digest/size/missing file)
* empty saved selection
* missing saved selection (error message tells the user how to build)
"""

from __future__ import annotations

import argparse
import io
import json
import tarfile
import zipfile
from pathlib import Path

import pytest

from pipenv.routines.publish import (
    PublishUsageError,
    format_summary,
    resolve_repository,
    select_files,
)
from pipenv.utils.build_state import write_selection
from pipenv.utils.distributions import inspect_distribution

WHEEL_METADATA = """\
Metadata-Version: 2.1
Name: demo-pkg
Version: {version}
Summary: demo package

Body text.
"""

SDIST_PKG_INFO = WHEEL_METADATA


def _make_wheel(directory: Path, version="1.0.0", *, name="demo-pkg"):
    filename = f"demo_pkg-{version}-py3-none-any.whl"
    path = directory / filename
    dist_info = f"demo_pkg-{version}.dist-info"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(f"{dist_info}/METADATA", WHEEL_METADATA.format(version=version))
        archive.writestr(f"{dist_info}/RECORD", "")
    return path


def _make_sdist(directory: Path, version="1.0.0"):
    path = directory / f"demo_pkg-{version}.tar.gz"
    meta = SDIST_PKG_INFO.format(version=version).encode()
    with tarfile.open(path, "w:gz") as archive:
        info = tarfile.TarInfo(f"demo_pkg-{version}/PKG-INFO")
        info.size = len(meta)
        archive.addfile(info, io.BytesIO(meta))
    return path


class FakePipfile:
    def __init__(self, project_directory):
        self.project_directory = str(project_directory)


class FakeProject:
    def __init__(self, project_directory):
        self.pipfile = FakePipfile(project_directory)


class FakeState:
    def __init__(self, project_directory):
        self.project = FakeProject(project_directory)


def make_args(**overrides):
    args = argparse.Namespace(
        paths=[],
        repository=None,
        repository_url=None,
        config_file=None,
        dry_run=False,
        skip_existing=False,
        non_interactive=False,
        build=False,
        json=False,
    )
    for key, value in overrides.items():
        setattr(args, key, value)
    return args


@pytest.fixture
def project_dir(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    return project


@pytest.fixture
def cache_dir(tmp_path):
    return tmp_path / "cache"


def _dist_infos(*paths):
    return [inspect_distribution(p) for p in paths]


# ── explicit paths ──────────────────────────────────────────────────────────


def test_explicit_paths_happy_path(tmp_path, project_dir, cache_dir):
    wheel = _make_wheel(tmp_path)
    sdist = _make_sdist(tmp_path)
    args = make_args(paths=[str(wheel), str(sdist)])
    infos = select_files(args, FakeState(project_dir), cache_dir=cache_dir)
    assert [i.filename for i in infos] == [wheel.name, sdist.name]


def test_explicit_paths_resolve_to_absolute(tmp_path, project_dir, cache_dir):
    wheel = _make_wheel(tmp_path)
    args = make_args(paths=[str(wheel)])
    infos = select_files(args, FakeState(project_dir), cache_dir=cache_dir)
    assert infos[0].path.is_absolute()


def test_explicit_paths_duplicate_rejected(tmp_path, project_dir, cache_dir):
    wheel = _make_wheel(tmp_path)
    args = make_args(paths=[str(wheel), str(wheel)])
    with pytest.raises(PublishUsageError, match="duplicate"):
        select_files(args, FakeState(project_dir), cache_dir=cache_dir)


def test_explicit_paths_duplicate_basename_rejected(tmp_path, project_dir, cache_dir):
    dir_a = tmp_path / "a"
    dir_a.mkdir()
    wheel1 = _make_wheel(dir_a)
    dir_b = tmp_path / "b"
    dir_b.mkdir()
    wheel2 = _make_wheel(dir_b)
    args = make_args(paths=[str(wheel1), str(wheel2)])
    with pytest.raises(PublishUsageError, match="duplicate filename"):
        select_files(args, FakeState(project_dir), cache_dir=cache_dir)


def test_explicit_paths_missing_file(tmp_path, project_dir, cache_dir):
    args = make_args(paths=[str(tmp_path / "nope.whl")])
    with pytest.raises(PublishUsageError, match="No such file"):
        select_files(args, FakeState(project_dir), cache_dir=cache_dir)


def test_mixed_version_selection_rejected(tmp_path, project_dir, cache_dir):
    wheel = _make_wheel(tmp_path, version="1.0.0")
    sdist = _make_sdist(tmp_path, version="2.0.0")
    args = make_args(paths=[str(wheel), str(sdist)])
    with pytest.raises(PublishUsageError, match="mixed releases"):
        select_files(args, FakeState(project_dir), cache_dir=cache_dir)


def test_garbage_file_rejected(tmp_path, project_dir, cache_dir):
    bad = tmp_path / "demo-1.0.0-py3-none-any.whl"
    bad.write_bytes(b"not a zip")
    args = make_args(paths=[str(bad)])
    with pytest.raises(PublishUsageError):
        select_files(args, FakeState(project_dir), cache_dir=cache_dir)


# ── saved selection ────────────────────────────────────────────────────────


def test_saved_selection_round_trip(tmp_path, project_dir, cache_dir):
    wheel = _make_wheel(tmp_path)
    sdist = _make_sdist(tmp_path)
    infos = _dist_infos(wheel, sdist)
    write_selection(project_dir, infos, cache_dir=cache_dir)

    args = make_args()
    loaded = select_files(args, FakeState(project_dir), cache_dir=cache_dir)
    assert [i.filename for i in loaded] == [wheel.name, sdist.name]


def test_no_saved_selection_errors_with_guidance(tmp_path, project_dir, cache_dir):
    args = make_args()
    with pytest.raises(PublishUsageError) as excinfo:
        select_files(args, FakeState(project_dir), cache_dir=cache_dir)
    message = str(excinfo.value)
    assert "pipenv build" in message
    assert "pipenv publish" in message
    assert str(cache_dir) in message


def test_saved_selection_tampered_file_rejected(tmp_path, project_dir, cache_dir):
    wheel = _make_wheel(tmp_path)
    write_selection(project_dir, _dist_infos(wheel), cache_dir=cache_dir)
    wheel.write_bytes(wheel.read_bytes() + b"tampered")
    args = make_args()
    with pytest.raises(PublishUsageError) as excinfo:
        select_files(args, FakeState(project_dir), cache_dir=cache_dir)
    message = str(excinfo.value)
    assert "verification" in message
    assert "sha256" in message
    assert wheel.name in message


def test_saved_selection_missing_file_rejected(tmp_path, project_dir, cache_dir):
    wheel = _make_wheel(tmp_path)
    write_selection(project_dir, _dist_infos(wheel), cache_dir=cache_dir)
    wheel.unlink()
    args = make_args()
    with pytest.raises(PublishUsageError) as excinfo:
        select_files(args, FakeState(project_dir), cache_dir=cache_dir)
    assert "missing file" in str(excinfo.value)


def test_saved_selection_size_change_rejected(tmp_path, project_dir, cache_dir):
    wheel = _make_wheel(tmp_path)
    write_selection(project_dir, _dist_infos(wheel), cache_dir=cache_dir)
    with wheel.open("ab") as handle:
        handle.truncate(wheel.stat().st_size + 10)
    args = make_args()
    with pytest.raises(PublishUsageError, match="size changed|sha256"):
        select_files(args, FakeState(project_dir), cache_dir=cache_dir)


def test_empty_saved_selection_rejected(tmp_path, project_dir, cache_dir):
    # write_selection refuses empty selections, so handcraft the state file.
    from pipenv.utils.build_state import selection_path

    target = selection_path(project_dir, cache_dir=cache_dir)
    target.parent.mkdir(parents=True)
    target.write_text(
        json.dumps(
            {
                "schema": 1,
                "project_directory": str(project_dir.resolve()),
                "built_at": "2026-12-25T00:00:00+00:00",
                "name": "demo-pkg",
                "version": "1.0.0",
                "files": [],
            }
        )
    )
    args = make_args()
    with pytest.raises(PublishUsageError, match="no files"):
        select_files(args, FakeState(project_dir), cache_dir=cache_dir)


def test_corrupt_saved_selection_is_treated_as_missing(tmp_path, project_dir, cache_dir):
    from pipenv.utils.build_state import selection_path

    target = selection_path(project_dir, cache_dir=cache_dir)
    target.parent.mkdir(parents=True)
    target.write_bytes(b"not json at all")
    args = make_args()
    with pytest.raises(PublishUsageError, match="pipenv build"):
        select_files(args, FakeState(project_dir), cache_dir=cache_dir)


# ── summary rendering ───────────────────────────────────────────────────────


def test_format_summary_human(tmp_path, project_dir):
    wheel = _make_wheel(tmp_path)
    infos = _dist_infos(wheel)
    repo = resolve_repository(make_args())
    text = format_summary(infos, repo)
    assert "https://upload.pypi.org/legacy/" in text
    assert "demo-pkg 1.0.0" in text
    assert wheel.name in text


def test_format_summary_json(tmp_path, project_dir):
    wheel = _make_wheel(tmp_path)
    infos = _dist_infos(wheel)
    repo = resolve_repository(make_args())
    payload = json.loads(format_summary(infos, repo, json_output=True))
    assert payload["target"] == "https://upload.pypi.org/legacy/"
    assert payload["name"] == "demo-pkg"
    assert payload["version"] == "1.0.0"
    assert payload["source"] == "default"
    assert payload["files"][0]["filename"] == wheel.name
    assert "sha256" in payload["files"][0]
