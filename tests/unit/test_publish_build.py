"""Unit tests for ``pipenv publish --build`` (T7).

Covers the interaction between the build routine (T4) and the publish flow
(T6) in :func:`pipenv.routines.publish.do_publish`:

* ``--build --dry-run`` → exit 2, build never invoked
* ``--build`` + positional paths → exit 2, build never invoked
* ``--build --non-interactive`` → exit 2, build never invoked
* happy path: build runs first, publish proceeds on the *fresh* selection
  written by the build (a stale saved selection is ignored)
* build failure → publish exits with the build's code before any upload,
  and the error mentions the discarded saved selection
* the interactive confirmation prompt lists the files and, under ``--build``,
  states that the build backend executed project-controlled code
* the upload subprocess inherits the process environment (``TWINE_*`` kept);
  the build subprocess environment is scrubbed of ``TWINE_*`` (T4's
  ``_build_env``)
"""

from __future__ import annotations

import argparse
import io
import subprocess
import zipfile
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from pipenv.routines import build as build_routine
from pipenv.routines.publish import do_publish
from pipenv.utils.build_state import write_selection
from pipenv.utils.distributions import inspect_distribution

WHEEL_METADATA = """\
Metadata-Version: 2.1
Name: demo-pkg
Version: {version}
Summary: demo package

Body text.
"""


def _make_wheel(directory: Path, version="1.0.0", *, name="demo-pkg"):
    filename = f"demo_pkg-{version}-py3-none-any.whl"
    path = directory / filename
    dist_info = f"demo_pkg-{version}.dist-info"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(f"{dist_info}/METADATA", WHEEL_METADATA.format(version=version))
        archive.writestr(f"{dist_info}/RECORD", "")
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
        build=True,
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
    monkeypatch.setenv("PIPENV_CACHE_DIR", str(tmp_path / "cache"))
    yield


@pytest.fixture
def state(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    return FakeState(project)


class _TtyStdin:
    def __init__(self, text):
        self._text = text

    def isatty(self):
        return True

    def readline(self):
        return self._text


class RunRecorder:
    def __init__(self, handler):
        self.calls = []
        self.handler = handler

    def __call__(self, cmd):
        self.calls.append(list(cmd))
        result = self.handler(list(cmd))
        return subprocess.CompletedProcess(
            args=cmd, returncode=result[0], stdout=result[1]
        )


def _install_fake_twine(monkeypatch, handler):
    recorder = RunRecorder(handler)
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


def _fake_build_success(monkeypatch, wheel_version="9.9.9"):
    """Install a fake ``do_build`` that writes a real saved selection."""
    calls = []

    def fake_do_build(args, state):
        calls.append((args, state))
        project_dir = Path(state.project.pipfile.project_directory).resolve()
        dist = project_dir / "dist"
        dist.mkdir(parents=True, exist_ok=True)
        wheel = _make_wheel(dist, version=wheel_version)
        infos = [inspect_distribution(wheel)]
        write_selection(project_dir, infos)
        return 0

    monkeypatch.setattr("pipenv.routines.build.do_build", fake_do_build)
    return calls


# ── rejections (before any build runs) ─────────────────────────────────────


def test_build_dry_run_rejected(monkeypatch, state, capsys):
    def fail(args, state):
        raise AssertionError("build must not run when --dry-run is passed")

    monkeypatch.setattr("pipenv.routines.build.do_build", fail)
    args = make_args(dry_run=True)
    assert do_publish(args, state) == 2
    err = capsys.readouterr().err
    assert "--dry-run" in err


def test_build_with_positional_paths_rejected(monkeypatch, state, capsys):
    def fail(args, state):
        raise AssertionError("build must not run when paths are passed")

    monkeypatch.setattr("pipenv.routines.build.do_build", fail)
    wheel = _make_wheel(Path(state.project.pipfile.project_directory))
    args = make_args(paths=[str(wheel)])
    assert do_publish(args, state) == 2
    err = capsys.readouterr().err
    assert "paths" in err


def test_build_non_interactive_rejected(monkeypatch, state, capsys):
    def fail(args, state):
        raise AssertionError("build must not run when --non-interactive is passed")

    monkeypatch.setattr("pipenv.routines.build.do_build", fail)
    args = make_args(non_interactive=True)
    assert do_publish(args, state) == 2
    err = capsys.readouterr().err
    assert "--non-interactive" in err


def test_build_rejections_do_not_touch_twine(monkeypatch, state):
    recorder = _install_fake_twine(monkeypatch, _ok)
    args = make_args(dry_run=True, non_interactive=False)
    assert do_publish(args, state) == 2
    assert recorder.calls == []


# ── happy path ─────────────────────────────────────────────────────────────


def test_build_runs_before_upload_and_publishes_fresh_selection(
    monkeypatch, state, capsys
):
    # A stale selection exists for an older release; the build must replace it.
    project_dir = Path(state.project.pipfile.project_directory).resolve()
    stale_dist = project_dir / "dist"
    stale_dist.mkdir()
    stale = _make_wheel(stale_dist, version="0.1.0")
    write_selection(project_dir, [inspect_distribution(stale)])
    stale_name = stale.name

    build_calls = _fake_build_success(monkeypatch, wheel_version="9.9.9")

    def handler(cmd):
        if cmd[1] == "check":
            return (0, "Checking: PASSED\n")
        return (0, "Uploading demo_pkg-9.9.9-py3-none-any.whl\n")

    recorder = _install_fake_twine(monkeypatch, handler)
    monkeypatch.setattr("sys.stdin", _TtyStdin("y\n"))

    args = make_args()
    assert do_publish(args, state) == 0
    assert len(build_calls) == 1

    upload = recorder.calls[-1]
    assert upload[1] == "upload"
    fresh_name = "demo_pkg-9.9.9-py3-none-any.whl"
    assert any(fresh_name in part for part in upload)
    assert stale_name not in upload


def test_build_receives_publish_state(monkeypatch, state):
    build_calls = _fake_build_success(monkeypatch)

    def handler(cmd):
        if cmd[1] == "check":
            return (0, "")
        return (0, "Uploading demo_pkg-9.9.9-py3-none-any.whl\n")

    _install_fake_twine(monkeypatch, handler)
    monkeypatch.setattr("sys.stdin", _TtyStdin("y\n"))
    args = make_args()
    assert do_publish(args, state) == 0
    assert build_calls[0][1] is state


def test_build_failure_exits_before_upload(monkeypatch, state, capsys):
    monkeypatch.setattr("sys.stdin", _TtyStdin(""))

    def fake_do_build(args, state):
        return 1

    monkeypatch.setattr("pipenv.routines.build.do_build", fake_do_build)
    recorder = _install_fake_twine(monkeypatch, _ok)
    args = make_args()
    assert do_publish(args, state) == 1
    assert recorder.calls == []
    err = capsys.readouterr().err
    assert "discarded" in err


def test_build_failure_exit_code_propagates(monkeypatch, state, capsys):
    monkeypatch.setattr("sys.stdin", _TtyStdin(""))

    def fake_do_build(args, state):
        return 2

    monkeypatch.setattr("pipenv.routines.build.do_build", fake_do_build)
    _install_fake_twine(monkeypatch, _ok)
    args = make_args()
    assert do_publish(args, state) == 2


# ── confirmation prompt wording ────────────────────────────────────────────


def test_build_prompt_lists_files_and_project_controlled_code(monkeypatch, state, capsys):
    _fake_build_success(monkeypatch)

    def handler(cmd):
        if cmd[1] == "check":
            return (0, "")
        return (0, "Uploading demo_pkg-9.9.9-py3-none-any.whl\n")

    _install_fake_twine(monkeypatch, handler)
    monkeypatch.setattr("sys.stdin", _TtyStdin("y\n"))
    args = make_args()
    assert do_publish(args, state) == 0
    err = capsys.readouterr().err
    assert "project-controlled code" in err
    assert "demo_pkg-9.9.9-py3-none-any.whl" in err


def test_non_build_prompt_does_not_mention_project_controlled_code(
    monkeypatch, state, capsys
):
    project_dir = Path(state.project.pipfile.project_directory).resolve()
    wheel = _make_wheel(project_dir, version="1.0.0")
    write_selection(project_dir, [inspect_distribution(wheel)])

    def handler(cmd):
        if cmd[1] == "check":
            return (0, "")
        return (0, "Uploading demo_pkg-1.0.0-py3-none-any.whl\n")

    _install_fake_twine(monkeypatch, handler)
    monkeypatch.setattr("sys.stdin", _TtyStdin("y\n"))
    args = make_args(build=False)
    assert do_publish(args, state) == 0
    err = capsys.readouterr().err
    assert "project-controlled code" not in err


# ── credential separation ──────────────────────────────────────────────────


def test_upload_subprocess_inherits_process_environment(monkeypatch, state):
    monkeypatch.setenv("COLUMNS", "80")
    monkeypatch.setenv("TWINE_PASSWORD", "super-secret-value")
    _fake_build_success(monkeypatch)

    captured = []

    def spy_popen(cmd, **kwargs):
        captured.append((cmd, kwargs))
        output = (
            "Checking: PASSED\n"
            if cmd[1] == "check"
            else "Uploading demo_pkg-9.9.9-py3-none-any.whl\n"
        )
        process = MagicMock()
        process.__enter__.return_value = process
        process.stdout = io.StringIO(output)
        process.wait.return_value = 0
        return process

    monkeypatch.setattr("pipenv.routines.publish.subprocess.Popen", spy_popen)
    monkeypatch.setattr(
        "pipenv.routines.publish.require_tool",
        lambda module, purpose: ["twine"],
    )
    monkeypatch.setattr("sys.stdin", _TtyStdin("y\n"))

    args = make_args()
    assert do_publish(args, state) == 0
    assert [c[0][1] for c in captured] == ["check", "upload"]
    # Only the display width changes. In particular Twine must still see
    # TWINE_PASSWORD, while the build backend must not.
    for _cmd, kwargs in captured:
        assert kwargs["env"]["TWINE_PASSWORD"] == "super-secret-value"
        assert kwargs["env"]["COLUMNS"] == "512"


def test_build_env_scrubs_twine_variables(monkeypatch):
    monkeypatch.setenv("TWINE_USERNAME", "alice")
    monkeypatch.setenv("TWINE_PASSWORD", "secret")
    monkeypatch.setenv("TWINE_NON_INTERACTIVE", "1")
    monkeypatch.setenv("TWINE_REPOSITORY_URL", "https://example.com/")
    monkeypatch.setenv("PATH", "/usr/bin")
    env = build_routine._build_env()
    assert not any(key.startswith("TWINE_") for key in env)
    assert env["PATH"] == "/usr/bin"


# ── ordering ───────────────────────────────────────────────────────────────


def test_build_runs_before_any_twine_call(monkeypatch, state):
    events = []

    def fake_do_build(args, state):
        events.append("build")
        project_dir = Path(state.project.pipfile.project_directory).resolve()
        dist = project_dir / "dist"
        dist.mkdir(parents=True, exist_ok=True)
        wheel = _make_wheel(dist, version="9.9.9")
        write_selection(project_dir, [inspect_distribution(wheel)])
        return 0

    monkeypatch.setattr("pipenv.routines.build.do_build", fake_do_build)

    def recorder(cmd):
        if cmd[1] == "check":
            events.append("check")
            return (0, "")
        events.append("upload")
        return (0, "Uploading demo_pkg-9.9.9-py3-none-any.whl\n")

    _install_fake_twine(monkeypatch, recorder)
    monkeypatch.setattr("sys.stdin", _TtyStdin("y\n"))
    args = make_args()
    assert do_publish(args, state) == 0
    assert events == ["build", "check", "upload"]


def test_build_without_terminal_does_not_execute_backend(monkeypatch, state):
    calls = _fake_build_success(monkeypatch)
    monkeypatch.setattr("sys.stdin", None)
    assert do_publish(make_args(), state) == 2
    assert not calls


def test_publish_build_json_is_one_document(monkeypatch, state, capsys):
    import json

    fake = _fake_build_success(monkeypatch)
    build = build_routine.do_build

    def noisy_build(args, state):
        print("Building distributions")
        return build(args, state)

    monkeypatch.setattr(build_routine, "do_build", noisy_build)
    monkeypatch.setattr("sys.stdin", _TtyStdin("y\n"))
    _install_fake_twine(monkeypatch, lambda cmd: (0, _upload_output(Path(cmd[-1]).name)))
    assert do_publish(make_args(json=True), state) == 0
    assert len(fake) == 1
    captured = capsys.readouterr()
    assert json.loads(captured.out)["version"] == "9.9.9"
    assert "Building distributions" in captured.err
