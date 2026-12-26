"""Acceptance tests for `pipenv new` template scaffolding (Milestone 1).

Matrix covered here:
  * library x {setuptools, hatchling}: build with ``python -m build
    --no-isolation``, install the wheel into a *fresh* venv outside the
    source tree, ``import <import_name>`` and check ``__version__``.
    The sdist is verified the same way (built into a wheel via
    ``pip wheel --no-build-isolation`` from the sdist, then installed
    into a second fresh venv).
  * hyphenated project names -> normalised import names.
  * application template: no [project]/[build-system], ``python main.py`` works.
  * offline scaffolding (socket guard) succeeds.
  * refusal matrix: nonempty target, existing file, unwritable parent,
    unknown --backend (argparse exit 2).
  * --requires-python honored; defaults to >=3.11 when not passed.
  * --yes non-interactive run with stdin from /dev/null.

Requires-python note: scaffolding itself performs no network access. The
builds run with ``--no-isolation`` against the backends installed in the
current environment; if ``build`` or a backend is missing the tests skip
loudly rather than pass silently.

Note on backends: fresh venvs do NOT have hatchling available, so the sdist
is verified by building a wheel *from the sdist* in this environment (via
``pip wheel --no-build-isolation``) and installing that wheel into the fresh
venv. This proves the sdist is complete without hitting any index.
"""

import argparse
import importlib.util
import os
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]


def _env():
    env = os.environ.copy()
    env["PIPENV_NOSPIN"] = "1"
    env["CI"] = "1"
    env["PIP_DISABLE_PIP_VERSION_CHECK"] = "1"
    return env


def _run_pipenv(*args, cwd, stdin=subprocess.DEVNULL):
    return subprocess.run(
        [sys.executable, "-m", "pipenv", *args],
        cwd=cwd,
        stdin=stdin,
        check=False,
        capture_output=True,
        text=True,
        env=_env(),
    )


def _fresh_venv(path):
    subprocess.run(
        [sys.executable, "-m", "venv", str(path)],
        check=True,
        capture_output=True,
        text=True,
    )
    if os.name == "nt":
        return path / "Scripts" / "python.exe"
    return path / "bin" / "python"


def _pip_install_wheel(venv_python, wheel):
    return subprocess.run(
        [str(venv_python), "-m", "pip", "install", "--no-deps", str(wheel)],
        check=False,
        capture_output=True,
        text=True,
        env=_env(),
    )


def _assert_importable(venv_python, import_name, expected_version="0.1.0"):
    result = subprocess.run(
        [
            str(venv_python),
            "-c",
            f"import {import_name}; print({import_name}.__version__)",
        ],
        check=False,
        capture_output=True,
        text=True,
        env=_env(),
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == expected_version


def _require_backend(backend):
    module = {"setuptools": "setuptools", "hatchling": "hatchling"}[backend]
    if importlib.util.find_spec("build") is None:
        pytest.skip("loud skip: 'build' is not importable in the test environment")
    if importlib.util.find_spec(module) is None:
        pytest.skip(
            f"loud skip: the {backend!r} build backend is not importable in "
            f"{sys.executable}; cannot build the scaffolded project"
        )


def _build_project(project_dir):
    result = subprocess.run(
        [sys.executable, "-m", "build", "--no-isolation"],
        cwd=project_dir,
        check=False,
        capture_output=True,
        text=True,
        env=_env(),
    )
    assert result.returncode == 0, (
        f"python -m build failed:\n{result.stdout}\n{result.stderr}"
    )
    dist = project_dir / "dist"
    wheels = list(dist.glob("*.whl"))
    sdists = list(dist.glob("*.tar.gz"))
    assert len(wheels) == 1, f"expected one wheel in {dist}, got {wheels}"
    assert len(sdists) == 1, f"expected one sdist in {dist}, got {sdists}"
    return wheels[0], sdists[0]


def _build_wheel_from_sdist(sdist, wheelhouse):
    wheelhouse.mkdir()
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "pip",
            "wheel",
            "--no-deps",
            "--no-build-isolation",
            "-w",
            str(wheelhouse),
            str(sdist),
        ],
        check=False,
        capture_output=True,
        text=True,
        env=_env(),
    )
    assert result.returncode == 0, (
        f"pip wheel from sdist failed:\n{result.stdout}\n{result.stderr}"
    )
    wheels = list(wheelhouse.glob("*.whl"))
    assert len(wheels) == 1
    return wheels[0]


def _check_wheel_and_sdist(tmp_path, project_dir, import_name):
    wheel, sdist = _build_project(project_dir)

    wheel_venv = _fresh_venv(tmp_path / "venv-wheel")
    install = _pip_install_wheel(wheel_venv, wheel)
    assert install.returncode == 0, install.stderr
    _assert_importable(wheel_venv, import_name)

    sdist_wheel = _build_wheel_from_sdist(sdist, tmp_path / "wheelhouse")
    sdist_venv = _fresh_venv(tmp_path / "venv-sdist")
    install = _pip_install_wheel(sdist_venv, sdist_wheel)
    assert install.returncode == 0, install.stderr
    _assert_importable(sdist_venv, import_name)


def _scaffold(tmp_path, *args):
    result = _run_pipenv("new", *args, cwd=tmp_path)
    return result


def test_library_setuptools(tmp_path):
    _require_backend("setuptools")
    result = _scaffold(tmp_path, "my-library")
    assert result.returncode == 0, result.stderr
    project = tmp_path / "my-library"

    assert (project / "src" / "my_library" / "__init__.py").is_file()
    assert (project / "tests" / "test_smoke.py").is_file()
    assert (project / "pyproject.toml").is_file()
    assert (project / "README.md").is_file()

    with open(project / "pyproject.toml", "rb") as f:
        pyproject = tomllib.load(f)
    assert pyproject["build-system"]["build-backend"] == "setuptools.build_meta"
    assert pyproject["project"]["name"] == "my-library"

    _check_wheel_and_sdist(tmp_path, project, "my_library")


def test_library_hatchling(tmp_path):
    _require_backend("hatchling")
    result = _scaffold(tmp_path, "my-hatch-library", "--backend", "hatchling")
    assert result.returncode == 0, result.stderr
    project = tmp_path / "my-hatch-library"

    assert (project / "src" / "my_hatch_library" / "__init__.py").is_file()
    assert (project / "tests" / "test_smoke.py").is_file()
    assert (project / "pyproject.toml").is_file()
    assert (project / "README.md").is_file()

    with open(project / "pyproject.toml", "rb") as f:
        pyproject = tomllib.load(f)
    assert pyproject["build-system"]["build-backend"] == "hatchling.build"
    assert pyproject["project"]["name"] == "my-hatch-library"

    _check_wheel_and_sdist(tmp_path, project, "my_hatch_library")


def test_hyphenated_name_is_normalised(tmp_path):
    _require_backend("setuptools")
    result = _scaffold(tmp_path, "my-cool-lib")
    assert result.returncode == 0, result.stderr
    project = tmp_path / "my-cool-lib"
    assert (project / "src" / "my_cool_lib" / "__init__.py").is_file()
    _check_wheel_and_sdist(tmp_path, project, "my_cool_lib")


def test_application_template(tmp_path):
    result = _scaffold(tmp_path, "my-service", "--app")
    assert result.returncode == 0, result.stderr
    project = tmp_path / "my-service"

    assert (project / "main.py").is_file()
    assert (project / "README.md").is_file()
    assert (project / "pyproject.toml").is_file()

    with open(project / "pyproject.toml", "rb") as f:
        pyproject = tomllib.load(f)
    assert "project" not in pyproject
    assert "build-system" not in pyproject
    assert "dependency-groups" in pyproject

    result = subprocess.run(
        [sys.executable, "main.py"],
        cwd=project,
        check=False,
        capture_output=True,
        text=True,
        env=_env(),
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "my-service is running."
    assert not (project / "dist").exists()


def test_offline_scaffold(tmp_path, monkeypatch):
    import socket

    def _blocked_socket(*args, **kwargs):
        raise OSError("network access is forbidden during scaffolding")

    monkeypatch.setattr(socket, "socket", _blocked_socket)
    monkeypatch.chdir(tmp_path)

    from pipenv.routines.new import do_new

    args = argparse.Namespace(
        name="offline-lib",
        app=False,
        backend=None,
        import_name=None,
        requires_python=None,
        yes=True,
    )
    rc = do_new(args, None)
    assert rc == 0
    project = tmp_path / "offline-lib"
    assert (project / "src" / "offline_lib" / "__init__.py").is_file()
    assert (project / "pyproject.toml").is_file()


def test_refusal_nonempty_target(tmp_path):
    target = tmp_path / "my-lib"
    target.mkdir()
    keep = target / "keep.txt"
    keep.write_text("do not touch")

    result = _scaffold(tmp_path, "my-lib")
    assert result.returncode != 0
    assert keep.read_text() == "do not touch"
    assert not list(tmp_path.glob(".pipenv-new-*"))


def test_refusal_existing_file_at_target(tmp_path):
    target = tmp_path / "my-lib"
    target.write_text("pre-existing file")

    result = _scaffold(tmp_path, "my-lib")
    assert result.returncode != 0
    assert target.read_text() == "pre-existing file"
    assert not list(tmp_path.glob(".pipenv-new-*"))


@pytest.mark.skipif(
    os.name != "posix" or os.geteuid() == 0,
    reason="requires POSIX directory permissions and a non-root user",
)
def test_refusal_unwritable_parent(tmp_path):
    parent = tmp_path / "readonly"
    parent.mkdir()
    parent.chmod(0o500)
    try:
        result = _scaffold(parent, "my-lib")
        assert result.returncode != 0
        assert not (parent / "my-lib").exists()
        assert not list(parent.glob(".pipenv-new-*"))
    finally:
        parent.chmod(0o755)


def test_refusal_unknown_backend(tmp_path):
    result = _scaffold(tmp_path, "my-lib", "--backend", "flit")
    assert result.returncode == 2
    assert not (tmp_path / "my-lib").exists()


def test_requires_python_flag_and_default(tmp_path):
    result = _scaffold(tmp_path, "with-flag", "--requires-python", ">=3.9")
    assert result.returncode == 0, result.stderr
    with open(tmp_path / "with-flag" / "pyproject.toml", "rb") as f:
        assert tomllib.load(f)["project"]["requires-python"] == ">=3.9"

    result = _scaffold(tmp_path, "with-default")
    assert result.returncode == 0, result.stderr
    with open(tmp_path / "with-default" / "pyproject.toml", "rb") as f:
        assert tomllib.load(f)["project"]["requires-python"] == ">=3.11"


def test_yes_non_interactive(tmp_path):
    result = _scaffold(tmp_path, "yes-lib", "--yes")
    assert result.returncode == 0, result.stderr
    assert (tmp_path / "yes-lib" / "src" / "yes_lib" / "__init__.py").is_file()


def test_smoke_check_via_import_and_version(tmp_path):
    # The library smoke test (tests/test_smoke.py) asserts the same thing;
    # fresh venvs have no pytest, so assert import + __version__ directly.
    # Covered end-to-end by test_library_setuptools / test_library_hatchling;
    # this test just documents that approach for the scaffolded layout.
    _require_backend("setuptools")
    result = _scaffold(tmp_path, "smoke-lib")
    assert result.returncode == 0, result.stderr
    project = tmp_path / "smoke-lib"
    smoke = (project / "tests" / "test_smoke.py").read_text()
    assert "__version__" in smoke
    assert "0.1.0" in smoke
