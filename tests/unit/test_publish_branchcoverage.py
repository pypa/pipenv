"""Branch-coverage tests for the ``pipenv publish`` / build implementation.

Consolidated gap coverage on top of the T6/T7 suites (``test_publish_exec.py``
and ``test_publish_build.py``). Nothing here duplicates their cases; every
test below targets a branch that was previously unexercised:

* saved selection whose files verify clean but fail inspection, duplicate
  entries, or mix releases (all surface as exit-code-2 usage errors)
* saved-selection error message carries the state-file path resolved from
  ``PIPENV_CACHE_DIR`` (in ``do_publish``, which never sees a ``cache_dir``)
* ``--skip-existing`` host gate: accepted on upload.pypi.org / test.pypi.org
  (including via env config), rejected on example.com and loopback hosts
* exit-code taxonomy through :func:`do_publish`: conflicting flags, twine
  OSError on the check and on the upload, refusal paths
* ``--json`` stdout/stderr separation for the post-upload report
* ``twine check`` output is echoed to stderr even on success
* ``_changed_files``: digest match + size mismatch, and unreadable file
* URL handling: query/fragment handling, IPv6 userinfo stripping, display
  format, config-file-is-a-directory rejection, empty config fallback
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import subprocess
import tarfile
import zipfile
from pathlib import Path

import pytest

import pipenv.routines.publish as publish_mod
from pipenv.routines.publish import do_publish, resolve_repository, select_files
from pipenv.utils.build_state import selection_path, write_selection

WHEEL_METADATA = """\
Metadata-Version: 2.1
Name: demo-pkg
Version: {version}
Summary: demo package

Body text.
"""

SDIST_PKG_INFO = WHEEL_METADATA


def _make_wheel(directory: Path, version="1.0.0"):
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
        non_interactive=True,
        build=False,
        json=False,
    )
    for key, value in overrides.items():
        setattr(args, key, value)
    return args


@pytest.fixture(autouse=True)
def clean_env(monkeypatch, tmp_path):
    for var in ("TWINE_REPOSITORY", "TWINE_REPOSITORY_URL", "TWINE_CONFIG_FILE"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    yield


@pytest.fixture
def project_dir(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    return project


@pytest.fixture
def state(project_dir):
    return FakeState(project_dir)


class RunRecorder:
    """Fake for ``pipenv.routines.publish._run``."""

    def __init__(self):
        self.calls = []
        self.handler = None

    def __call__(self, cmd):
        self.calls.append(list(cmd))
        result = self.handler(list(cmd))
        return subprocess.CompletedProcess(
            args=cmd, returncode=result[0], stdout=result[1]
        )


def _install_fake_twine(monkeypatch, handler):
    recorder = RunRecorder()
    recorder.handler = handler
    monkeypatch.setattr("pipenv.routines.publish._run", recorder)
    monkeypatch.setattr(
        "pipenv.routines.publish.require_tool",
        lambda module, purpose: ["twine"],
    )
    return recorder


def _selection_info(path: Path, *, kind, version="1.0.0", name="demo-pkg"):
    data = path.read_bytes()
    return {
        "path": str(path),
        "filename": path.name,
        "kind": kind,
        "size": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
        "name": name,
        "version": version,
    }


# ── saved selection: contents pass verification but fail later stages ───────


def test_saved_selection_file_fails_inspection_despite_matching_digest(
    tmp_path, project_dir
):
    # Handcraft a state file whose recorded size/sha match a corrupt wheel:
    # verification passes, then inspect_distribution must reject it.
    bogus = tmp_path / "demo_pkg-1.0.0-py3-none-any.whl"
    bogus.write_bytes(b"definitely not a zip archive")
    write_selection(
        project_dir, [_selection_info(bogus, kind="wheel")], cache_dir=tmp_path / "cache"
    )
    args = make_args()
    from pipenv.routines.publish import PublishUsageError

    with pytest.raises(PublishUsageError, match="not a readable wheel"):
        select_files(args, FakeState(project_dir), cache_dir=tmp_path / "cache")


def test_saved_selection_duplicate_entries_rejected(tmp_path, project_dir):
    dir_a = tmp_path / "a"
    dir_b = tmp_path / "b"
    dir_a.mkdir()
    dir_b.mkdir()
    wheel_a = _make_wheel(dir_a)
    wheel_b = _make_wheel(dir_b)
    infos = [
        _selection_info(wheel_a, kind="wheel"),
        _selection_info(wheel_b, kind="wheel"),
    ]
    write_selection(project_dir, infos, cache_dir=tmp_path / "cache")
    from pipenv.routines.publish import PublishUsageError

    with pytest.raises(PublishUsageError, match="duplicate filename"):
        select_files(make_args(), FakeState(project_dir), cache_dir=tmp_path / "cache")


def test_saved_selection_mixed_release_rejected(tmp_path, project_dir):
    wheel = _make_wheel(tmp_path, version="1.0.0")
    sdist = _make_sdist(tmp_path, version="2.0.0")
    write_selection(
        project_dir,
        [
            _selection_info(wheel, kind="wheel", version="1.0.0"),
            _selection_info(sdist, kind="sdist", version="2.0.0"),
        ],
        cache_dir=tmp_path / "cache",
    )
    from pipenv.routines.publish import PublishUsageError

    with pytest.raises(PublishUsageError, match="mixed releases"):
        select_files(make_args(), FakeState(project_dir), cache_dir=tmp_path / "cache")


# ── saved selection: error message carries the state-file path ──────────────


def test_missing_saved_selection_error_includes_state_path_from_env_cache(
    monkeypatch, tmp_path, capsys
):
    env_cache = tmp_path / "env-cache"
    monkeypatch.setenv("PIPENV_CACHE_DIR", str(env_cache))
    project = tmp_path / "project"
    project.mkdir()
    state = FakeState(project)
    args = make_args()
    assert do_publish(args, state) == 2
    err = capsys.readouterr().err
    compact = "".join(err.split())  # console wraps long paths across lines
    expected = selection_path(project)  # cache_dir=None -> PIPENV_CACHE_DIR
    assert str(expected) in compact
    assert str(env_cache) in compact


def test_corrupt_saved_selection_via_env_cache_dir_is_exit_2(
    monkeypatch, tmp_path, capsys
):
    env_cache = tmp_path / "env-cache"
    monkeypatch.setenv("PIPENV_CACHE_DIR", str(env_cache))
    project = tmp_path / "project"
    project.mkdir()
    state_file = selection_path(project)
    state_file.parent.mkdir(parents=True)
    state_file.write_bytes(b"{not valid json")
    state = FakeState(project)
    # pipenv/__init__.py filters out UserWarning, so capture explicitly.
    import warnings

    with warnings.catch_warnings(record=True) as recorded:
        warnings.simplefilter("always")
        assert do_publish(make_args(), state) == 2
    assert any(
        "corrupt" in str(w.message) for w in recorded
    ), f"expected a corrupt-selection warning, got: {[str(w.message) for w in recorded]}"
    err = capsys.readouterr().err
    compact = "".join(err.split())
    assert str(state_file) in compact


# ── destination resolution: remaining branches ─────────────────────────────


def test_url_with_query_and_fragment(tmp_path):
    repo = resolve_repository(
        make_args(repository_url="https://example.com/legacy/?token=abc&dist=x#frag")
    )
    assert "token=abc" in repo.url
    assert "frag" not in repo.url
    # display is credential- and query-free: scheme://host/path only
    assert repo.display == "https://example.com/legacy/"


def test_userinfo_stripped_for_ipv6_loopback(capsys):
    repo = resolve_repository(make_args(repository_url="http://u:p@[::1]:8080/x/"))
    assert repo.url == "http://[::1]:8080/x/"
    assert repo.display == "http://[::1]:8080/x/"
    assert "u:p@" not in repo.url
    assert "credentials" in capsys.readouterr().err.lower()


def test_config_file_pointing_at_directory_rejected(tmp_path):
    from pipenv.routines.publish import PublishUsageError

    with pytest.raises(PublishUsageError, match="not a regular file"):
        resolve_repository(make_args(repository="pypi", config_file=str(tmp_path)))


def test_empty_config_file_falls_back_to_builtin(tmp_path):
    config = tmp_path / ".pypirc"
    config.write_text("", encoding="utf-8")
    repo = resolve_repository(make_args(repository="pypi", config_file=str(config)))
    assert repo.url == "https://upload.pypi.org/legacy/"
    assert repo.source == "builtin"


def test_empty_config_file_default_fallback(tmp_path):
    config = tmp_path / ".pypirc"
    config.write_text("", encoding="utf-8")
    repo = resolve_repository(make_args(config_file=str(config)))
    assert repo.source == "default"


def test_pypi_host_display_has_no_query_or_fragment(tmp_path):
    repo = resolve_repository(make_args(repository_url="https://upload.pypi.org/legacy/"))
    assert repo.display == "https://upload.pypi.org/legacy/"
    assert repo.source == "flag"


# ── --skip-existing host gate (via do_publish) ─────────────────────────────


def _handler_upload_ok(cmd):
    if cmd[1] == "check":
        return (0, "")
    return (0, "Uploading demo_pkg-1.0.0-py3-none-any.whl\n")


def test_skip_existing_rejected_on_example_com(tmp_path, state, capsys, monkeypatch):
    wheel = _make_wheel(tmp_path)
    recorder = _install_fake_twine(monkeypatch, _handler_upload_ok)
    args = make_args(
        paths=[str(wheel)],
        repository_url="https://example.com/legacy/",
        skip_existing=True,
    )
    assert do_publish(args, state) == 2
    assert recorder.calls == []
    assert "--skip-existing" in capsys.readouterr().err


def test_skip_existing_rejected_on_loopback(tmp_path, state, capsys, monkeypatch):
    wheel = _make_wheel(tmp_path)
    recorder = _install_fake_twine(monkeypatch, _handler_upload_ok)
    args = make_args(
        paths=[str(wheel)],
        repository_url="http://127.0.0.1:8080/",
        skip_existing=True,
    )
    assert do_publish(args, state) == 2
    assert recorder.calls == []
    assert "--skip-existing" in capsys.readouterr().err


def test_skip_existing_accepted_on_pypi_devpi_url_flag(
    tmp_path, state, monkeypatch, capsys
):
    wheel = _make_wheel(tmp_path)
    recorder = _install_fake_twine(monkeypatch, _handler_upload_ok)
    args = make_args(
        paths=[str(wheel)],
        repository_url="https://upload.pypi.org/legacy/",
        skip_existing=True,
    )
    assert do_publish(args, state) == 0
    upload = recorder.calls[-1]
    assert "--skip-existing" in upload


def test_skip_existing_accepted_on_testpypi_url_flag(tmp_path, state, monkeypatch):
    wheel = _make_wheel(tmp_path)
    recorder = _install_fake_twine(monkeypatch, _handler_upload_ok)
    args = make_args(
        paths=[str(wheel)],
        repository_url="https://test.pypi.org/legacy/",
        skip_existing=True,
    )
    assert do_publish(args, state) == 0
    assert "--skip-existing" in recorder.calls[-1]


def test_skip_existing_accepted_via_env_repository_name(tmp_path, state, monkeypatch):
    wheel = _make_wheel(tmp_path)
    monkeypatch.setenv("TWINE_REPOSITORY", "testpypi")
    recorder = _install_fake_twine(monkeypatch, _handler_upload_ok)
    args = make_args(paths=[str(wheel)], skip_existing=True)
    assert do_publish(args, state) == 0
    assert "--skip-existing" in recorder.calls[-1]
    assert recorder.calls[-1][recorder.calls[-1].index("--repository") + 1] == "testpypi"


# ── exit-code taxonomy / process failures ───────────────────────────────────


def test_conflicting_flags_exit_2_without_invoking_twine(tmp_path, state, monkeypatch):
    wheel = _make_wheel(tmp_path)
    recorder = _install_fake_twine(monkeypatch, _handler_upload_ok)
    args = make_args(
        paths=[str(wheel)],
        repository="pypi",
        repository_url="https://pypi.example.com/",
    )
    assert do_publish(args, state) == 2
    assert recorder.calls == []


def test_twine_check_oserror_exits_1(tmp_path, state, monkeypatch, capsys):
    wheel = _make_wheel(tmp_path)

    def boom(cmd):
        raise OSError("no such file or directory: twine")

    monkeypatch.setattr("pipenv.routines.publish._run", boom)
    monkeypatch.setattr(
        "pipenv.routines.publish.require_tool", lambda module, purpose: ["twine"]
    )
    args = make_args(paths=[str(wheel)])
    assert do_publish(args, state) == 1
    assert "Failed to run twine" in capsys.readouterr().err


def test_twine_upload_oserror_exits_1(tmp_path, state, monkeypatch, capsys):
    wheel = _make_wheel(tmp_path)
    calls = []

    def boom(cmd):
        calls.append(cmd)
        if cmd[1] == "check":
            return subprocess.CompletedProcess(cmd, 0, stdout="")
        raise OSError("exec failed")

    monkeypatch.setattr("pipenv.routines.publish._run", boom)
    monkeypatch.setattr(
        "pipenv.routines.publish.require_tool", lambda module, purpose: ["twine"]
    )
    args = make_args(paths=[str(wheel)])
    assert do_publish(args, state) == 1
    assert "Failed to run twine" in capsys.readouterr().err
    assert calls[0][1] == "check"


def test_check_output_echoed_to_stderr_on_success(tmp_path, state, monkeypatch, capsys):
    wheel = _make_wheel(tmp_path)

    def handler(cmd):
        if cmd[1] == "check":
            return (0, "Checking demo_pkg-1.0.0-py3-none-any.whl: PASSED\n")
        return (0, "Uploading demo_pkg-1.0.0-py3-none-any.whl\n")

    _install_fake_twine(monkeypatch, handler)
    args = make_args(paths=[str(wheel)])
    assert do_publish(args, state) == 0
    err = capsys.readouterr().err
    assert "PASSED" in err


# ── --json: stdout/stderr separation ────────────────────────────────────────


def test_json_report_goes_to_stderr_on_success(tmp_path, state, monkeypatch, capsys):
    wheel = _make_wheel(tmp_path)
    _install_fake_twine(monkeypatch, _handler_upload_ok)
    args = make_args(paths=[str(wheel)], json=True)
    assert do_publish(args, state) == 0
    captured = capsys.readouterr()
    payload = json.loads(captured.out)  # stdout must stay machine-readable
    assert payload["files"][0]["filename"] == wheel.name
    assert "Uploaded (1)" in captured.err
    assert "Uploaded" not in captured.out


def test_json_report_goes_to_stderr_on_failure(tmp_path, state, monkeypatch, capsys):
    wheel = _make_wheel(tmp_path)

    def handler(cmd):
        if cmd[1] == "check":
            return (0, "")
        return (1, f"Uploading {wheel.name}\n")

    _install_fake_twine(monkeypatch, handler)
    args = make_args(paths=[str(wheel)], json=True)
    assert do_publish(args, state) == 1
    captured = capsys.readouterr()
    payload = json.loads(captured.out)  # stdout still valid JSON
    assert payload["files"][0]["filename"] == wheel.name
    assert "Failed (1)" in captured.err


def test_check_failure_with_json_keeps_stdout_free(tmp_path, state, monkeypatch, capsys):
    wheel = _make_wheel(tmp_path)
    _install_fake_twine(monkeypatch, lambda cmd: (1, "Checking: FAILED\n"))
    args = make_args(paths=[str(wheel)], json=True)
    assert do_publish(args, state) == 1
    captured = capsys.readouterr()
    payload = json.loads(captured.out)  # stdout holds the summary JSON
    assert payload["files"][0]["filename"] == wheel.name
    assert "Checking: FAILED" in captured.err
    assert "FAILED" not in captured.out


# ── --build rejection matrix: combined flags ───────────────────────────────


def test_build_dry_run_and_paths_both_rejected(tmp_path, state, monkeypatch, capsys):
    build_calls = []

    def fail(args, state):
        build_calls.append(args)
        return 0

    monkeypatch.setattr("pipenv.routines.build.do_build", fail)
    wheel = _make_wheel(tmp_path)
    args = make_args(build=True, dry_run=True, paths=[str(wheel)])
    assert do_publish(args, state) == 2
    assert build_calls == []
    err = capsys.readouterr().err
    assert "--dry-run" in err


# ── _changed_files: size-only drift and unreadable file ─────────────────────


def test_changed_files_reports_size_drift(tmp_path):
    from pipenv.utils.distributions import DistributionInfo

    wheel = _make_wheel(tmp_path)
    real_sha = hashlib.sha256(wheel.read_bytes()).hexdigest()
    info = DistributionInfo(
        path=wheel,
        filename=wheel.name,
        kind="wheel",
        name="demo-pkg",
        normalized_name="demo-pkg",
        version="1.0.0",
        size=wheel.stat().st_size - 1,  # wrong on purpose; sha still matches
        sha256=real_sha,
    )
    problems = publish_mod._changed_files([info])
    assert problems == [f"{wheel.name}: size changed since selection"]

    info2 = DistributionInfo(
        path=wheel,
        filename=wheel.name,
        kind="wheel",
        name="demo-pkg",
        normalized_name="demo-pkg",
        version="1.0.0",
        size=wheel.stat().st_size,
        sha256="0" * 64,
    )
    problems = publish_mod._changed_files([info2])
    assert problems == [f"{wheel.name}: sha256 changed since selection"]


def test_unreadable_file_detected_before_upload(tmp_path, state, monkeypatch, capsys):
    wheel = _make_wheel(tmp_path)

    def boom(path):
        raise OSError("permission denied")

    monkeypatch.setattr("pipenv.routines.publish.sha256_file", boom)
    recorder = _install_fake_twine(monkeypatch, lambda cmd: (0, ""))
    args = make_args(paths=[str(wheel)])
    assert do_publish(args, state) == 1
    err = capsys.readouterr().err
    assert "unreadable" in err
    # upload never ran: only the check call happened
    assert [cmd[1] for cmd in recorder.calls] == ["check"]
