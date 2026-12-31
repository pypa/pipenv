"""Unit tests for :mod:`pipenv.routines.publish` — execution half (T6).

Covers the check/upload flow in :func:`pipenv.routines.publish.do_publish`:

* ``twine check --strict`` failure aborts before any upload (exit 1)
* missing ``twine`` → actionable error, exit 1 (also in ``--dry-run``)
* upload failure mid-batch: the failed file is reported failed, files
  before it uploaded, files after it unattempted
* unparseable twine output → every file failed, exit 1
* redaction of ``TWINE_*`` environment values and URL userinfo/password
  query params from captured output
* ``--skip-existing`` host gating (allowed on PyPI/TestPyPI, rejected
  elsewhere with exit 2; reported as "skipped", never "verified")
* confirmation gate: EOF / non-TTY stdin → exit 2, "n" → exit 2, "y" proceeds
* re-hash before upload: a changed file aborts with exit 1
* ``--dry-run`` performs exactly one external call (``twine check``) and
  touches neither network nor credentials
"""

from __future__ import annotations

import argparse
import io
import json
import subprocess
import tarfile
import zipfile
from pathlib import Path

import pytest

from pipenv.routines.publish import _capture_upload, _classify_uploads, do_publish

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


def _make_sdist_tar(directory: Path, version="1.0.0"):
    path = directory / f"demo_pkg-{version}.tar.gz"
    meta = SDIST_PKG_INFO.format(version=version).encode()
    with tarfile.open(path, "w:gz") as archive:
        info = tarfile.TarInfo(f"demo_pkg-{version}/PKG-INFO")
        info.size = len(meta)
        archive.addfile(info, io.BytesIO(meta))
    return path


def _make_sdist_zip(directory: Path, version="1.0.0"):
    path = directory / f"demo_pkg-{version}.zip"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(
            f"demo_pkg-{version}/PKG-INFO", SDIST_PKG_INFO.format(version=version)
        )
    return path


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


class FakeState:
    def __init__(self, project_directory):
        class Pipfile:
            self.project_directory = str(project_directory)

        class Project:
            pipfile = Pipfile()

        self.project = Project()


@pytest.fixture(autouse=True)
def clean_env(monkeypatch, tmp_path):
    for var in ("TWINE_REPOSITORY", "TWINE_REPOSITORY_URL", "TWINE_CONFIG_FILE"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    yield


@pytest.fixture
def state(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    return FakeState(project)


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


def _ok(cmd):
    return (0, "")


def _upload_output(*names):
    return "\n".join(f"Uploading {name}" for name in names) + "\n"


# ── twine check ───────────────────────────────────────────────────────────


def test_check_failure_aborts_before_upload(monkeypatch, tmp_path, state, capsys):
    wheel = _make_wheel(tmp_path)
    recorder = _install_fake_twine(monkeypatch, lambda cmd: (1, "Checking x: FAILED\n"))
    args = make_args(paths=[str(wheel)])
    assert do_publish(args, state) == 1
    assert len(recorder.calls) == 1
    assert recorder.calls[0][1] == "check"
    assert "--strict" in recorder.calls[0]
    err = capsys.readouterr().err
    assert "twine check failed" in err


def test_missing_twine_is_actionable_error_even_in_dry_run(
    monkeypatch, tmp_path, state, capsys
):
    from pipenv.utils.publish_tools import ToolUnavailableError

    def boom(module, purpose):
        raise ToolUnavailableError(
            "The 'twine' package is required to check and upload distributions, "
            "but it is not installed (or failed to run).\n"
            "Install it with: python -m pip install twine"
        )

    monkeypatch.setattr("pipenv.routines.publish.require_tool", boom)
    wheel = _make_wheel(tmp_path)
    for extra in ({}, {"dry_run": True}):
        args = make_args(paths=[str(wheel)], **extra)
        assert do_publish(args, state) == 1
    err = capsys.readouterr().err
    assert "python -m pip install twine" in err


def test_check_runs_before_anything_else(monkeypatch, tmp_path, state):
    wheel = _make_wheel(tmp_path)

    def handler(cmd):
        if cmd[1] == "check":
            return (0, "Checking demo_pkg-1.0.0-py3-none-any.whl: PASSED\n")
        return (0, _upload_output(wheel.name))

    recorder = _install_fake_twine(monkeypatch, handler)
    args = make_args(paths=[str(wheel)])
    assert do_publish(args, state) == 0
    assert recorder.calls[0][1] == "check"
    assert recorder.calls[1][1] == "upload"


# ── dry run ───────────────────────────────────────────────────────────────


def test_dry_run_makes_no_network_or_upload_calls(monkeypatch, tmp_path, state, capsys):
    wheel = _make_wheel(tmp_path)

    def no_network(*a, **k):
        raise AssertionError("network access attempted during dry run")

    monkeypatch.setattr("socket.socket", no_network)
    recorder = _install_fake_twine(monkeypatch, lambda cmd: (0, "Checking: PASSED\n"))
    args = make_args(paths=[str(wheel)], dry_run=True)
    assert do_publish(args, state) == 0
    assert len(recorder.calls) == 1
    assert recorder.calls[0][1] == "check"
    out = capsys.readouterr().out
    assert "Dry run: 1 file(s) would be uploaded" in out


def test_dry_run_json_keeps_stdout_machine_readable(monkeypatch, tmp_path, state, capsys):
    wheel = _make_wheel(tmp_path)
    _install_fake_twine(monkeypatch, lambda cmd: (0, ""))
    args = make_args(paths=[str(wheel)], dry_run=True, json=True)
    assert do_publish(args, state) == 0
    captured = capsys.readouterr()
    payload = json.loads(captured.out)
    assert payload["name"] == "demo-pkg"
    assert "Dry run" in captured.err


# ── upload argv construction ─────────────────────────────────────────────


def test_upload_uses_repository_url_by_default(monkeypatch, tmp_path, state):
    wheel = _make_wheel(tmp_path)

    def handler(cmd):
        if cmd[1] == "check":
            return (0, "")
        return (0, _upload_output(wheel.name))

    recorder = _install_fake_twine(monkeypatch, handler)
    args = make_args(paths=[str(wheel)])
    assert do_publish(args, state) == 0
    upload = recorder.calls[1]
    assert upload[1] == "upload"
    assert "--repository-url" in upload
    assert (
        upload[upload.index("--repository-url") + 1] == "https://upload.pypi.org/legacy/"
    )
    assert "--repository" not in upload
    assert str(wheel) in upload


def test_upload_uses_named_repository_when_resolved_by_name(monkeypatch, tmp_path, state):
    wheel = _make_wheel(tmp_path)

    def handler(cmd):
        if cmd[1] == "check":
            return (0, "")
        return (0, _upload_output(wheel.name))

    recorder = _install_fake_twine(monkeypatch, handler)
    args = make_args(paths=[str(wheel)], repository="testpypi")
    assert do_publish(args, state) == 0
    upload = recorder.calls[1]
    assert upload[upload.index("--repository") + 1] == "testpypi"
    assert "--repository-url" not in upload


def test_upload_passes_config_file(monkeypatch, tmp_path, state):
    wheel = _make_wheel(tmp_path)

    def handler(cmd):
        if cmd[1] == "check":
            return (0, "")
        return (0, _upload_output(wheel.name))

    recorder = _install_fake_twine(monkeypatch, handler)
    config = tmp_path / "custom.pypirc"
    config.write_text(
        "[distutils]\nindex-servers = testpypi\n[testpypi]\nrepository = https://test.pypi.org/legacy/\n"
    )
    args = make_args(paths=[str(wheel)], repository="testpypi", config_file=str(config))
    assert do_publish(args, state) == 0
    upload = recorder.calls[1]
    assert upload[upload.index("--config-file") + 1] == str(config)


# ── --skip-existing gating ───────────────────────────────────────────────


def test_skip_existing_allowed_on_pypi_hosts(monkeypatch, tmp_path, state):
    wheel = _make_wheel(tmp_path)

    def handler(cmd):
        if cmd[1] == "check":
            return (0, "")
        return (0, f"Uploading {wheel.name}\n")

    recorder = _install_fake_twine(monkeypatch, handler)
    for repo in ("testpypi", "pypi"):
        args = make_args(paths=[str(wheel)], repository=repo, skip_existing=True)
        assert do_publish(args, state) == 0
    for call in recorder.calls:
        if call[1] == "upload":
            assert "--skip-existing" in call


def test_skip_existing_rejected_on_other_hosts(monkeypatch, tmp_path, state, capsys):
    wheel = _make_wheel(tmp_path)
    monkeypatch.setattr(
        "pipenv.routines.publish.require_tool", lambda module, purpose: ["twine"]
    )
    for url in ("https://internal.example.com/legacy/", "http://localhost:8080/"):
        args = make_args(paths=[str(wheel)], repository_url=url, skip_existing=True)
        assert do_publish(args, state) == 2
    err = capsys.readouterr().err
    assert "--skip-existing" in err


def test_skip_existing_never_calls_twine_when_rejected(monkeypatch, tmp_path, state):
    wheel = _make_wheel(tmp_path)
    called = []

    def fake_run(cmd):
        called.append(cmd)
        return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="")

    monkeypatch.setattr("pipenv.routines.publish._run", fake_run)
    args = make_args(
        paths=[str(wheel)],
        repository_url="https://internal.example.com/legacy/",
        skip_existing=True,
    )
    assert do_publish(args, state) == 2
    assert called == []


def test_skip_existing_reports_skipped_not_verified(monkeypatch, tmp_path, state, capsys):
    wheel = _make_wheel(tmp_path)

    def handler(cmd):
        if cmd[1] == "check":
            return (0, "")
        return (
            0,
            f"Uploading {wheel.name}\nSkipping {wheel.name} because it appears to already exist\n",
        )

    _install_fake_twine(monkeypatch, handler)
    args = make_args(paths=[str(wheel)], repository="testpypi", skip_existing=True)
    assert do_publish(args, state) == 0
    out = capsys.readouterr()
    assert "Skipped (1)" in out.out
    assert "Uploaded (0)" in out.out


# ── upload output parsing ─────────────────────────────────────────────────


def test_upload_failure_mid_batch_marks_later_files_unattempted(
    monkeypatch, tmp_path, state, capsys
):
    wheel = _make_wheel(tmp_path)
    sdist_tar = _make_sdist_tar(tmp_path)
    sdist_zip = _make_sdist_zip(tmp_path)

    def handler(cmd):
        if cmd[1] == "check":
            return (0, "")
        return (1, f"Uploading {wheel.name}\nUploading {sdist_tar.name}\n")

    _install_fake_twine(monkeypatch, handler)
    args = make_args(paths=[str(sdist_tar), str(wheel), str(sdist_zip)])
    assert do_publish(args, state) == 1
    out = capsys.readouterr().out
    assert f"Uploaded (1):\n  {wheel.name}" in out
    assert f"Failed (1):\n  {sdist_tar.name}" in out
    assert f"Unattempted (1):\n  {sdist_zip.name}" in out


def test_unparseable_upload_output_fails_everything(monkeypatch, tmp_path, state, capsys):
    wheel = _make_wheel(tmp_path)
    sdist = _make_sdist_tar(tmp_path)

    def handler(cmd):
        if cmd[1] == "check":
            return (0, "")
        return (1, "something went horribly wrong\n")

    _install_fake_twine(monkeypatch, handler)
    args = make_args(paths=[str(wheel), str(sdist)])
    assert do_publish(args, state) == 1
    out = capsys.readouterr().out
    assert f"Failed (2):\n  {wheel.name}\n  {sdist.name}" in out
    assert "Unattempted (0)" in out


def test_wrapped_twine_upload_at_80_columns():
    wheel = "samplepkg" * 9 + "-1.0.0-py3-none-any.whl"
    output = (
        "Uploading distributions to https://example.org/legacy/\n"
        f"Uploading \n{wheel[:80]}\n{wheel[80:]}\n"
        "\x1b[2K100%\n"
    )
    assert _classify_uploads(output, [wheel], 0) == {
        "uploaded": [wheel],
        "skipped": [],
        "failed": [],
        "unattempted": [],
    }


def test_wrapped_skip_overrides_upload():
    wheel = "samplepkg" * 9 + "-1.0.0-py3-none-any.whl"
    output = (
        f"Uploading {wheel}\n"
        f"WARNING  Skipping\n         {wheel[:71]}\n"
        f"         {wheel[71:]} because it appears to already exist\n"
    )
    result = _classify_uploads(output, [wheel], 0)
    assert result["skipped"] == [wheel]
    assert result["uploaded"] == []


def test_incomplete_wrapped_upload_does_not_consume_next_record():
    wheel = "demo-1.0-py3-none-any.whl"
    sdist = "demo-1.0.tar.gz"
    output = f"Uploading demo-1.0-\n\x1b[?25hUploading {sdist}\n"
    result = _classify_uploads(output, [wheel, sdist], 0)
    assert result["failed"] == [wheel]
    assert result["uploaded"] == [sdist]


def test_exit_zero_without_per_file_lines_fails_closed(
    monkeypatch, tmp_path, state, capsys
):
    wheel = _make_wheel(tmp_path)

    def handler(cmd):
        if cmd[1] == "check":
            return (0, "")
        return (0, "Uploading distributions to https://upload.pypi.org/legacy/\n")

    _install_fake_twine(monkeypatch, handler)
    args = make_args(paths=[str(wheel)])
    assert do_publish(args, state) == 1
    out = capsys.readouterr().out
    assert f"Failed (1):\n  {wheel.name}" in out


def test_skipped_files_are_not_counted_as_uploaded(monkeypatch, tmp_path, state, capsys):
    wheel = _make_wheel(tmp_path)
    sdist = _make_sdist_tar(tmp_path)

    def handler(cmd):
        if cmd[1] == "check":
            return (0, "")
        return (
            0,
            f"Uploading {wheel.name}\nSkipping {sdist.name} because it appears to already exist\n",
        )

    _install_fake_twine(monkeypatch, handler)
    args = make_args(
        paths=[str(wheel), str(sdist)], repository="testpypi", skip_existing=True
    )
    assert do_publish(args, state) == 0
    out = capsys.readouterr().out
    assert f"Uploaded (1):\n  {wheel.name}" in out
    assert f"Skipped (1):\n  {sdist.name}" in out


# ── redaction ─────────────────────────────────────────────────────────────


def test_capture_only_displays_credential_prompts_live(capsys):
    prompts = "Enter your username: Enter your password: Enter your API token: "
    log = "Uploading distributions to https://example.org/\n"
    diagnostic = "Error: token=private\nEnter"
    output = _capture_upload(io.StringIO(log + prompts + diagnostic))
    assert output == log + diagnostic
    captured = capsys.readouterr()
    assert captured.err == prompts
    assert captured.out == ""


def test_output_is_redacted(monkeypatch, tmp_path, state, capsys):
    monkeypatch.setenv("TWINE_PASSWORD", "super-secret-value")
    wheel = _make_wheel(tmp_path)

    def handler(cmd):
        if cmd[1] == "check":
            return (0, "")
        return (
            0,
            (
                f"Uploading {wheel.name}\n"
                "credential leaked: super-secret-value\n"
                "url https://alice:bob@internal.example.com/legacy/?password=hunter2&token=tok123\n"
            ),
        )

    _install_fake_twine(monkeypatch, handler)
    args = make_args(
        paths=[str(wheel)], repository_url="https://internal.example.com/legacy/"
    )
    assert do_publish(args, state) == 0
    err = capsys.readouterr().err
    assert "super-secret-value" not in err
    assert "alice:bob" not in err
    assert "hunter2" not in err
    assert "tok123" not in err
    assert "***" in err


def test_twine_env_values_are_redacted_from_check_failure(
    monkeypatch, tmp_path, state, capsys
):
    monkeypatch.setenv("TWINE_USERNAME", "alice-in-wonderland")
    wheel = _make_wheel(tmp_path)
    _install_fake_twine(
        monkeypatch,
        lambda cmd: (1, "error for user alice-in-wonderland\n"),
    )
    args = make_args(paths=[str(wheel)])
    assert do_publish(args, state) == 1
    err = capsys.readouterr().err
    assert "alice-in-wonderland" not in err


# ── confirmation gate ─────────────────────────────────────────────────────


class _TtyStdin:
    def __init__(self, text):
        self._text = text

    def isatty(self):
        return True

    def readline(self):
        return self._text


def test_prompt_eof_aborts_with_exit_2(monkeypatch, tmp_path, state, capsys):
    wheel = _make_wheel(tmp_path)
    _install_fake_twine(monkeypatch, lambda cmd: (0, _upload_output(wheel.name)))
    monkeypatch.setattr("sys.stdin", _TtyStdin(""))
    args = make_args(paths=[str(wheel)], non_interactive=False)
    assert do_publish(args, state) == 2
    assert "aborted" in capsys.readouterr().err


def test_prompt_non_tty_aborts_with_exit_2(monkeypatch, tmp_path, state, capsys):
    wheel = _make_wheel(tmp_path)
    _install_fake_twine(monkeypatch, lambda cmd: (0, ""))
    monkeypatch.setattr("sys.stdin", io.StringIO("y\n"))  # isatty() -> False
    args = make_args(paths=[str(wheel)], non_interactive=False)
    assert do_publish(args, state) == 2
    err = capsys.readouterr().err
    assert "not a TTY" in err


def test_prompt_no_aborts_with_exit_2(monkeypatch, tmp_path, state, capsys):
    wheel = _make_wheel(tmp_path)
    recorder = _install_fake_twine(
        monkeypatch, lambda cmd: (0, _upload_output(wheel.name))
    )
    monkeypatch.setattr("sys.stdin", _TtyStdin("n\n"))
    args = make_args(paths=[str(wheel)], non_interactive=False)
    assert do_publish(args, state) == 2
    assert len(recorder.calls) == 1  # only the twine check ran, no upload
    assert recorder.calls[0][1] == "check"


def test_prompt_yes_proceeds(monkeypatch, tmp_path, state):
    wheel = _make_wheel(tmp_path)

    def handler(cmd):
        if cmd[1] == "check":
            return (0, "")
        return (0, _upload_output(wheel.name))

    recorder = _install_fake_twine(monkeypatch, handler)
    monkeypatch.setattr("sys.stdin", _TtyStdin("y\n"))
    args = make_args(paths=[str(wheel)], non_interactive=False)
    assert do_publish(args, state) == 0
    assert recorder.calls[-1][1] == "upload"


def test_non_interactive_skips_prompt(monkeypatch, tmp_path, state):
    wheel = _make_wheel(tmp_path)

    def handler(cmd):
        if cmd[1] == "check":
            return (0, "")
        return (0, _upload_output(wheel.name))

    recorder = _install_fake_twine(monkeypatch, handler)
    monkeypatch.setattr("sys.stdin", io.StringIO(""))  # would abort if prompted
    args = make_args(paths=[str(wheel)], non_interactive=True)
    assert do_publish(args, state) == 0
    assert "--non-interactive" in recorder.calls[-1]
    assert recorder.calls[-1][1] == "upload"


# ── digest re-verification ────────────────────────────────────────────────


def test_changed_file_aborts_before_upload(monkeypatch, tmp_path, state, capsys):
    wheel = _make_wheel(tmp_path)
    _install_fake_twine(monkeypatch, lambda cmd: (0, "Checking: PASSED\n"))
    monkeypatch.setattr("pipenv.routines.publish.sha256_file", lambda path: "0" * 64)
    args = make_args(paths=[str(wheel)])
    assert do_publish(args, state) == 1
    err = capsys.readouterr().err
    assert "changed" in err
    assert wheel.name in err


# ── summary output ────────────────────────────────────────────────────────


def test_json_summary_on_stdout(monkeypatch, tmp_path, state, capsys):
    wheel = _make_wheel(tmp_path)

    def handler(cmd):
        if cmd[1] == "check":
            return (0, "")
        return (0, _upload_output(wheel.name))

    _install_fake_twine(monkeypatch, handler)
    args = make_args(paths=[str(wheel)], json=True)
    assert do_publish(args, state) == 0
    captured = capsys.readouterr()
    payload = json.loads(captured.out)
    assert payload["target"] == "https://upload.pypi.org/legacy/"
    assert payload["files"][0]["filename"] == wheel.name


def test_report_lists_all_four_groups(monkeypatch, tmp_path, state, capsys):
    wheel = _make_wheel(tmp_path)

    def handler(cmd):
        if cmd[1] == "check":
            return (0, "")
        return (0, _upload_output(wheel.name))

    _install_fake_twine(monkeypatch, handler)
    args = make_args(paths=[str(wheel)])
    assert do_publish(args, state) == 0
    out = capsys.readouterr().out
    for group in ("Uploaded", "Skipped", "Failed", "Unattempted"):
        assert f"{group} (" in out
