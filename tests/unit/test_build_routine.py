"""Unit tests for :mod:`pipenv.routines.build`.

These are intentionally narrow: the full fixture-based acceptance matrix
(setuptools/hatchling/dynamic-version/broken-sdist) lives with the T9
integration tests. Here we stub out the ``build`` subprocess and the
distribution inspection to exercise the routine's control flow:

* selection invalidation at build start
* staging + atomic move into the output directory
* pre-existing-file conflict detection (different bytes abort, identical ok)
* build failure leaves the output directory untouched
* JSON vs human output routing
"""

from __future__ import annotations

import hashlib
import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

import pipenv.routines.build as build_routine
from pipenv.utils import distributions
from pipenv.utils.distributions import DistributionError, DistributionInfo

WHEEL_BYTES = b"wheel bytes"
SDIST_BYTES = b"sdist bytes"
KEEP_BYTES = b"keep me"
DIFFERENT_BYTES = b"completely different bytes"


def _make_info(
    path: Path, name: str = "demo", version: str = "1.0.0"
) -> DistributionInfo:
    data = Path(path).read_bytes()
    return DistributionInfo(
        path=Path(path),
        filename=Path(path).name,
        kind="wheel" if str(path).endswith(".whl") else "sdist",
        name=name,
        normalized_name="demo",
        version=version,
        size=len(data),
        sha256=hashlib.sha256(data).hexdigest(),
    )


def _make_state(project_dir: Path):
    pipfile = SimpleNamespace(project_directory=str(project_dir))
    project = SimpleNamespace(pipfile=pipfile)
    return SimpleNamespace(project=project)


def _make_args(**overrides):
    args = SimpleNamespace(
        wheel_only=False,
        sdist_only=False,
        outdir="dist",
        no_isolation=False,
        json=False,
    )
    for key, value in overrides.items():
        setattr(args, key, value)
    return args


@pytest.fixture
def fake_build(monkeypatch, tmp_path):
    """Stub out the build subprocess, inspection, and selection writing."""
    calls = {}

    def fake_run(cmd, **kwargs):
        calls["cmd"] = cmd
        calls["env"] = kwargs.get("env")
        staging = Path(cmd[cmd.index("--outdir") + 1])
        (staging / "demo-1.0.0-py3-none-any.whl").write_bytes(WHEEL_BYTES)
        (staging / "demo-1.0.0.tar.gz").write_bytes(SDIST_BYTES)
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(subprocess, "run", fake_run)
    monkeypatch.setattr(
        build_routine, "require_tool", lambda *a, **k: ["python", "-m", "build"]
    )
    # validate_selection (real) calls inspect_distribution internally, so patch
    # both the source module and the routine's own reference.
    monkeypatch.setattr(distributions, "inspect_distribution", _make_info)
    monkeypatch.setattr(build_routine, "inspect_distribution", _make_info)

    written = {}

    def fake_write(project_dir, infos, **kwargs):
        written["project_dir"] = project_dir
        written["infos"] = list(infos)

    monkeypatch.setattr(build_routine, "write_selection", fake_write)
    invalidated = []
    monkeypatch.setattr(
        build_routine,
        "invalidate",
        lambda project_dir, **kw: invalidated.append(project_dir),
    )
    return SimpleNamespace(calls=calls, written=written, invalidated=invalidated)


def test_success_moves_artifacts_and_records_selection(fake_build, tmp_path):
    project_dir = tmp_path / "project"
    project_dir.mkdir()
    args = _make_args(outdir="dist")
    state = _make_state(project_dir)

    assert build_routine.do_build(args, state) == 0

    outdir = project_dir / "dist"
    assert (outdir / "demo-1.0.0-py3-none-any.whl").read_bytes() == WHEEL_BYTES
    assert (outdir / "demo-1.0.0.tar.gz").read_bytes() == SDIST_BYTES
    # staging dir was cleaned up
    assert not list(outdir.glob(".pipenv-build-*"))
    assert fake_build.invalidated == [project_dir.resolve()]
    assert fake_build.written["project_dir"] == project_dir.resolve()
    assert [i.filename for i in fake_build.written["infos"]] == [
        "demo-1.0.0-py3-none-any.whl",
        "demo-1.0.0.tar.gz",
    ]
    # normalized name is recorded
    assert all(i.name == "demo" for i in fake_build.written["infos"])


def test_build_flags_and_env_scrubbing(fake_build, tmp_path, monkeypatch):
    monkeypatch.setenv("TWINE_PASSWORD", "secret")
    monkeypatch.setenv("TWINE_USERNAME", "user")
    project_dir = tmp_path / "project"
    project_dir.mkdir()
    args = _make_args(wheel_only=True, no_isolation=True)

    assert build_routine.do_build(args, _make_state(project_dir)) == 0
    cmd = fake_build.calls["cmd"]
    assert "--wheel" in cmd
    assert "--no-isolation" in cmd
    assert "--sdist" not in cmd
    assert not any(k.startswith("TWINE_") for k in fake_build.calls["env"])


def test_sdist_only_flag(fake_build, tmp_path):
    project_dir = tmp_path / "project"
    project_dir.mkdir()
    args = _make_args(sdist_only=True)
    assert build_routine.do_build(args, _make_state(project_dir)) == 0
    assert "--sdist" in fake_build.calls["cmd"]
    assert "--wheel" not in fake_build.calls["cmd"]


def test_wheel_and_sdist_only_are_mutually_exclusive(tmp_path):
    project_dir = tmp_path / "project"
    project_dir.mkdir()
    args = _make_args(wheel_only=True, sdist_only=True)
    assert build_routine.do_build(args, _make_state(project_dir)) == 2


def test_build_failure_leaves_outdir_untouched(tmp_path, monkeypatch):
    project_dir = tmp_path / "project"
    project_dir.mkdir()
    outdir = project_dir / "dist"
    outdir.mkdir()
    sentinel = outdir / "preexisting.txt"
    sentinel.write_bytes(KEEP_BYTES)

    def fake_run(cmd, **kwargs):
        return SimpleNamespace(returncode=3)

    monkeypatch.setattr(subprocess, "run", fake_run)
    monkeypatch.setattr(
        build_routine, "require_tool", lambda *a, **k: ["python", "-m", "build"]
    )
    invalidated = []
    monkeypatch.setattr(
        build_routine,
        "invalidate",
        lambda project_dir, **kw: invalidated.append(project_dir),
    )
    written = []
    monkeypatch.setattr(
        build_routine, "write_selection", lambda *a, **k: written.append(a)
    )

    args = _make_args()
    assert build_routine.do_build(args, _make_state(project_dir)) == 1
    assert sentinel.read_bytes() == KEEP_BYTES
    assert list(outdir.iterdir()) == [sentinel]
    assert invalidated == [project_dir.resolve()]
    assert written == []


def test_conflict_with_different_bytes_aborts_move(fake_build, tmp_path):
    project_dir = tmp_path / "project"
    project_dir.mkdir()
    outdir = project_dir / "dist"
    outdir.mkdir()
    target = outdir / "demo-1.0.0-py3-none-any.whl"
    target.write_bytes(DIFFERENT_BYTES)

    args = _make_args()
    assert build_routine.do_build(args, _make_state(project_dir)) == 1
    # nothing moved: staged files cleaned up, target untouched
    assert target.read_bytes() == DIFFERENT_BYTES
    assert not (outdir / "demo-1.0.0.tar.gz").exists()
    assert fake_build.written == {}


def test_identical_bytes_target_is_replaced(fake_build, tmp_path):
    project_dir = tmp_path / "project"
    project_dir.mkdir()
    outdir = project_dir / "dist"
    outdir.mkdir()
    target = outdir / "demo-1.0.0-py3-none-any.whl"
    target.write_bytes(WHEEL_BYTES)

    args = _make_args()
    assert build_routine.do_build(args, _make_state(project_dir)) == 0
    assert target.read_bytes() == WHEEL_BYTES
    assert fake_build.written["infos"]


def test_json_output_on_stdout(fake_build, tmp_path, capsys):
    project_dir = tmp_path / "project"
    project_dir.mkdir()
    args = _make_args(json=True)
    assert build_routine.do_build(args, _make_state(project_dir)) == 0
    out = capsys.readouterr().out
    payload = json.loads(out)
    assert payload["name"] == "demo"
    assert payload["version"] == "1.0.0"
    assert [f["filename"] for f in payload["files"]] == [
        "demo-1.0.0-py3-none-any.whl",
        "demo-1.0.0.tar.gz",
    ]
    assert all(f["sha256"] for f in payload["files"])


def test_unrelated_preexisting_file_untouched(fake_build, tmp_path):
    project_dir = tmp_path / "project"
    project_dir.mkdir()
    outdir = project_dir / "dist"
    outdir.mkdir()
    other_build = outdir / ".pipenv-build-other"
    other_build.mkdir()
    keep = other_build / "unrelated.txt"
    keep.write_bytes(KEEP_BYTES)

    args = _make_args()
    assert build_routine.do_build(args, _make_state(project_dir)) == 0
    assert keep.read_bytes() == KEEP_BYTES


def test_empty_build_output_fails(tmp_path, monkeypatch):
    project_dir = tmp_path / "project"
    project_dir.mkdir()

    def fake_run(cmd, **kwargs):
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(subprocess, "run", fake_run)
    monkeypatch.setattr(
        build_routine, "require_tool", lambda *a, **k: ["python", "-m", "build"]
    )
    monkeypatch.setattr(build_routine, "invalidate", lambda project_dir, **kw: None)

    def fake_validate(files):
        raise DistributionError("nothing selected: no distribution files were provided")

    monkeypatch.setattr(build_routine, "validate_selection", fake_validate)
    monkeypatch.setattr(
        build_routine,
        "write_selection",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("must not be called")),
    )
    args = _make_args()
    assert build_routine.do_build(args, _make_state(project_dir)) == 1


def test_failed_invalidation_stops_before_build(fake_build, tmp_path, monkeypatch):
    def cannot_discard(project_dir):
        raise PermissionError("read-only cache")

    monkeypatch.setattr(build_routine, "invalidate", cannot_discard)
    assert build_routine.do_build(_make_args(), _make_state(tmp_path)) == 1
    assert not fake_build.calls
