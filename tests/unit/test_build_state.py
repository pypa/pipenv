"""Unit tests for :mod:`pipenv.utils.build_state`.

Covers the persisted "last successful build selection" state store:

* round-trip (``write_selection`` → ``load_selection``)
* invalidation (``invalidate``) including the missing-file case
* corrupt / unreadable / wrong-schema state → ``None`` + warning, never a crash
* digest / size mismatch detection via ``verify_selection``
* ``publish/`` directory creation on first write
* state-file key stability across cwd changes
* ``0o600`` permission bits on the state file
"""

from __future__ import annotations

import hashlib
import json
import os
import stat
from pathlib import Path

import pytest

from pipenv.utils.build_state import (
    invalidate,
    load_selection,
    selection_path,
    verify_selection,
    write_selection,
)


def _make_info(
    path: Path,
    name: str = "demo",
    version: str = "1.2.3",
    kind: str = "wheel",
    sha256: str | None = None,
    size: int | None = None,
) -> dict:
    data = path.read_bytes()
    return {
        "path": str(path),
        "filename": path.name,
        "kind": kind,
        "size": len(data) if size is None else size,
        "sha256": hashlib.sha256(data).hexdigest() if sha256 is None else sha256,
        "name": name,
        "version": version,
    }


def _make_dist(tmp_path: Path, name: str = "demo", version: str = "1.2.3"):
    dist = tmp_path / "dist"
    dist.mkdir(exist_ok=True)
    wheel = dist / f"{name}-{version}-py3-none-any.whl"
    wheel.write_bytes(b"fake wheel bytes " + name.encode())
    sdist = dist / f"{name}-{version}.tar.gz"
    sdist.write_bytes(b"fake sdist bytes " + name.encode())
    return wheel, sdist


@pytest.fixture
def project_dir(tmp_path):
    proj = tmp_path / "project"
    proj.mkdir()
    return proj


@pytest.fixture
def cache_dir(tmp_path):
    return tmp_path / "cache"


def test_round_trip(project_dir, cache_dir):
    wheel, sdist = _make_dist(project_dir)
    infos = [_make_info(wheel), _make_info(sdist, kind="sdist")]

    written = write_selection(project_dir, infos, cache_dir=cache_dir)
    assert written.name == "demo"
    assert written.version == "1.2.3"
    assert written.project_directory == str(project_dir.resolve())
    assert len(written.files) == 2

    loaded = load_selection(project_dir, cache_dir=cache_dir)
    assert loaded is not None
    assert loaded == written
    assert loaded.files[0].path == str(wheel.resolve())
    assert loaded.files[1].kind == "sdist"


def test_round_trip_with_object_infos(project_dir, cache_dir):
    class Info:
        def __init__(self, path):
            data = Path(path).read_bytes()
            self.path = str(path)
            self.filename = Path(path).name
            self.kind = "wheel"
            self.size = len(data)
            self.sha256 = hashlib.sha256(data).hexdigest()
            self.name = "demo"
            self.version = "1.2.3"

    wheel, _ = _make_dist(project_dir)
    write_selection(project_dir, [Info(wheel)], cache_dir=cache_dir)
    loaded = load_selection(project_dir, cache_dir=cache_dir)
    assert loaded is not None
    assert loaded.files[0].filename == wheel.name


@pytest.mark.skipif(os.name != "posix", reason="Requires POSIX permission bits")
def test_state_file_written_with_0600(project_dir, cache_dir):
    wheel, _ = _make_dist(project_dir)
    write_selection(project_dir, [_make_info(wheel)], cache_dir=cache_dir)
    path = selection_path(project_dir, cache_dir=cache_dir)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_publish_dir_created_on_first_write(project_dir, cache_dir):
    assert not (cache_dir / "publish").exists()
    wheel, _ = _make_dist(project_dir)
    write_selection(project_dir, [_make_info(wheel)], cache_dir=cache_dir)
    assert (cache_dir / "publish").is_dir()


def test_invalidate_removes_state(project_dir, cache_dir):
    wheel, _ = _make_dist(project_dir)
    write_selection(project_dir, [_make_info(wheel)], cache_dir=cache_dir)
    assert load_selection(project_dir, cache_dir=cache_dir) is not None
    invalidate(project_dir, cache_dir=cache_dir)
    assert load_selection(project_dir, cache_dir=cache_dir) is None
    assert not selection_path(project_dir, cache_dir=cache_dir).exists()


def test_invalidate_missing_file_is_fine(project_dir, cache_dir):
    invalidate(project_dir, cache_dir=cache_dir)  # must not raise


def test_corrupt_json_returns_none_with_warning(project_dir, cache_dir, recwarn):
    path = selection_path(project_dir, cache_dir=cache_dir)
    path.parent.mkdir(parents=True)
    path.write_bytes(b"{not json")
    assert load_selection(project_dir, cache_dir=cache_dir) is None
    assert any(
        "corrupt" in str(w.message).lower() or "unreadable" in str(w.message).lower()
        for w in recwarn.list
    )


def test_unreadable_state_returns_none_with_warning(project_dir, cache_dir, recwarn):
    path = selection_path(project_dir, cache_dir=cache_dir)
    path.parent.mkdir(parents=True)
    path.write_bytes(b"\xff\xfe invalid utf-8 \x80")
    assert load_selection(project_dir, cache_dir=cache_dir) is None
    assert len(recwarn.list) >= 1


def test_wrong_schema_returns_none_with_warning(project_dir, cache_dir, recwarn):
    path = selection_path(project_dir, cache_dir=cache_dir)
    path.parent.mkdir(parents=True)
    path.write_text(
        json.dumps(
            {
                "schema": 999,
                "project_directory": "x",
                "built_at": "2026-01-01T00:00:00+00:00",
                "name": "demo",
                "version": "1.0",
                "files": [],
            }
        )
    )
    assert load_selection(project_dir, cache_dir=cache_dir) is None
    assert len(recwarn.list) >= 1


def test_missing_keys_returns_none_with_warning(project_dir, cache_dir, recwarn):
    path = selection_path(project_dir, cache_dir=cache_dir)
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"schema": 1, "name": "demo"}))
    assert load_selection(project_dir, cache_dir=cache_dir) is None
    assert len(recwarn.list) >= 1


def test_missing_state_returns_none_without_warning(project_dir, cache_dir, recwarn):
    assert load_selection(project_dir, cache_dir=cache_dir) is None
    assert len(recwarn.list) == 0


def test_write_then_verify_ok(project_dir, cache_dir):
    wheel, sdist = _make_dist(project_dir)
    write_selection(
        project_dir,
        [_make_info(wheel), _make_info(sdist, kind="sdist")],
        cache_dir=cache_dir,
    )
    sel = load_selection(project_dir, cache_dir=cache_dir)
    ok, problems = verify_selection(sel)
    assert ok is True
    assert problems == []


def test_verify_detects_digest_mismatch(project_dir, cache_dir):
    wheel, _ = _make_dist(project_dir)
    write_selection(project_dir, [_make_info(wheel)], cache_dir=cache_dir)
    wheel.write_bytes(b"tampered contents, same length!")
    sel = load_selection(project_dir, cache_dir=cache_dir)
    ok, problems = verify_selection(sel)
    assert ok is False
    assert any("sha256" in p for p in problems)


def test_verify_detects_size_change(project_dir, cache_dir):
    wheel, _ = _make_dist(project_dir)
    write_selection(project_dir, [_make_info(wheel)], cache_dir=cache_dir)
    wheel.write_bytes(b"x")
    sel = load_selection(project_dir, cache_dir=cache_dir)
    ok, problems = verify_selection(sel)
    assert ok is False
    assert any("size" in p for p in problems)


def test_verify_detects_missing_file(project_dir, cache_dir):
    wheel, _ = _make_dist(project_dir)
    write_selection(project_dir, [_make_info(wheel)], cache_dir=cache_dir)
    wheel.unlink()
    sel = load_selection(project_dir, cache_dir=cache_dir)
    ok, problems = verify_selection(sel)
    assert ok is False
    assert any("missing" in p for p in problems)


def test_key_stability_across_cwd_changes(project_dir, cache_dir, monkeypatch, tmp_path):
    wheel, _ = _make_dist(project_dir)
    path_a = selection_path(project_dir, cache_dir=cache_dir)
    other = tmp_path / "elsewhere"
    other.mkdir()
    monkeypatch.chdir(other)
    path_b = selection_path(project_dir, cache_dir=cache_dir)
    assert path_a == path_b
    # relative invocation from another cwd resolves to the same project dir
    monkeypatch.chdir(project_dir)
    assert selection_path(Path("."), cache_dir=cache_dir) == path_a


def test_key_is_sha256_of_resolved_path(project_dir, cache_dir):
    expected = hashlib.sha256(str(project_dir.resolve()).encode("utf-8")).hexdigest()
    assert selection_path(project_dir, cache_dir=cache_dir).name == f"{expected}.json"


def test_absolute_paths_stored(project_dir, cache_dir):
    wheel, _ = _make_dist(project_dir)
    write_selection(project_dir, [_make_info(wheel)], cache_dir=cache_dir)
    raw = json.loads(selection_path(project_dir, cache_dir=cache_dir).read_text())
    assert all(Path(f["path"]).is_absolute() for f in raw["files"])
    assert raw["schema"] == 1
    assert raw["project_directory"] == str(project_dir.resolve())
    assert set(raw) == {
        "schema",
        "project_directory",
        "built_at",
        "name",
        "version",
        "files",
    }
    assert set(raw["files"][0]) == {"path", "filename", "kind", "size", "sha256"}


def test_empty_selection_rejected(project_dir, cache_dir):
    with pytest.raises(ValueError, match="empty"):
        write_selection(project_dir, [], cache_dir=cache_dir)


def test_selection_path_uses_env_cache_dir(project_dir, monkeypatch, tmp_path):
    env_cache = tmp_path / "env-cache"
    monkeypatch.setenv("PIPENV_CACHE_DIR", str(env_cache))
    path = selection_path(project_dir)
    assert path.parent == env_cache / "publish"


def test_write_uses_env_cache_dir(project_dir, monkeypatch, tmp_path):
    env_cache = tmp_path / "env-cache"
    monkeypatch.setenv("PIPENV_CACHE_DIR", str(env_cache))
    wheel, _ = _make_dist(project_dir)
    write_selection(project_dir, [_make_info(wheel)])
    assert (env_cache / "publish").is_dir()
    assert load_selection(project_dir) is not None


@pytest.mark.skipif(os.name != "posix", reason="Requires POSIX permission bits")
def test_written_state_file_mode_survives_rewrite(project_dir, cache_dir):
    wheel, _ = _make_dist(project_dir)
    write_selection(project_dir, [_make_info(wheel)], cache_dir=cache_dir)
    os.chmod(selection_path(project_dir, cache_dir=cache_dir), 0o644)
    write_selection(project_dir, [_make_info(wheel)], cache_dir=cache_dir)
    mode = stat.S_IMODE(selection_path(project_dir, cache_dir=cache_dir).stat().st_mode)
    assert mode == 0o600


def test_selection_copied_from_another_project_is_rejected(project_dir, cache_dir):
    wheel, _ = _make_dist(project_dir)
    write_selection(project_dir, [_make_info(wheel)], cache_dir=cache_dir)
    other = project_dir / "other"
    selection_path(other, cache_dir).write_bytes(
        selection_path(project_dir, cache_dir).read_bytes()
    )
    with pytest.warns(UserWarning, match="different project"):
        assert load_selection(other, cache_dir=cache_dir) is None
