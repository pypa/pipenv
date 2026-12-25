"""Integration tests for ``pipenv build``.

These tests run ``pipenv build`` as a subprocess against small on-disk
fixture projects (under ``tests/integration/fixtures``) and exercise the
full CLI: build, artifact validation, output directory handling, and the
sibling-Pipfile guarantee.

The build backend isolation is controlled by the ``PIPENV_BUILD_TEST_MODE``
environment variable:

* ``no-isolation`` (default): passes ``--no-isolation`` and relies on the
  setuptools/wheel (and optionally hatchling) installed in the interpreter
  running the tests.
* ``local-index``: runs an isolated build against the offline local PEP 503
  index from ``tests/pypi`` (session-scoped ``local_pypi_index_root``
  fixture). Only setuptools-based fixtures are supported in this mode
  because hatchling is not present in the local index.

Tests that need build/twine/hatchling skip loudly (rather than fail) when
those modules are not importable.
"""

import importlib.util
import json
import os
import shutil
import subprocess
import sys
import venv
from pathlib import Path

import pytest

FIXTURES = Path(__file__).parent / "fixtures"

BUILD_TEST_MODE = os.environ.get("PIPENV_BUILD_TEST_MODE", "no-isolation")
if BUILD_TEST_MODE not in ("no-isolation", "local-index"):
    raise ValueError(
        f"PIPENV_BUILD_TEST_MODE must be 'no-isolation' or 'local-index', "
        f"got {BUILD_TEST_MODE!r}"
    )


def _copy_fixture(name, dest_parent):
    dest = Path(dest_parent) / name
    shutil.copytree(FIXTURES / name, dest)
    return dest


def _pipenv_env(tmp_path, extra_env=None):
    env = os.environ.copy()
    for key in list(env):
        if key.startswith("TWINE_"):
            del env[key]
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    env["HOME"] = str(home)
    env["PIPENV_CACHE_DIR"] = str(tmp_path / "pipenv-cache")
    env["PIPENV_NOSPIN"] = "1"
    env["CI"] = "1"
    env["PIPENV_DONT_USE_PYENV"] = "1"
    env["COLUMNS"] = "200"
    if extra_env:
        env.update(extra_env)
    return env


def _run_pipenv(args, cwd, tmp_path, extra_env=None, timeout=600):
    return subprocess.run(
        [sys.executable, "-m", "pipenv", *args],
        cwd=str(cwd),
        env=_pipenv_env(tmp_path, extra_env),
        capture_output=True,
        text=True,
        check=False,
        timeout=timeout,
    )


def _require_module(module, purpose="running this test"):
    if importlib.util.find_spec(module) is None:
        pytest.skip(f"{module!r} is not installed; install it to {purpose}")


def _build_args():
    if BUILD_TEST_MODE == "no-isolation":
        return ["--no-isolation"]
    return []


def _build(project_dir, tmp_path, local_pypi_index_root, *extra):
    extra_env = {}
    if BUILD_TEST_MODE == "local-index":
        extra_env["PIP_INDEX_URL"] = Path(local_pypi_index_root).as_uri()
        extra_env["PIP_NO_INPUT"] = "1"
    return _run_pipenv(
        ["build", *_build_args(), *extra],
        project_dir,
        tmp_path,
        extra_env=extra_env,
    )


def _dist_files(project_dir):
    dist = project_dir / "dist"
    if not dist.is_dir():
        return []
    return sorted(p for p in dist.iterdir() if p.is_file())


def _assert_artifacts(project_dir, version="1.0.0"):
    files = _dist_files(project_dir)
    names = [p.name for p in files]
    wheel = f"samplepkg-{version}-py3-none-any.whl"
    sdist = f"samplepkg-{version}.tar.gz"
    assert wheel in names, f"missing wheel in {names}"
    assert sdist in names, f"missing sdist in {names}"
    return files


def _assert_wheel_installs(project_dir, tmp_path, package="samplepkg", version="1.0.0"):
    venv_dir = tmp_path / "clean-venv"
    venv.create(venv_dir, with_pip=True)
    python = venv_dir / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    dist_dir = project_dir / "dist"
    subprocess.run(
        [
            str(python),
            "-m",
            "pip",
            "install",
            "--no-deps",
            "--no-index",
            "--find-links",
            str(dist_dir),
            package,
        ],
        check=True,
        capture_output=True,
        text=True,
        timeout=300,
    )
    result = subprocess.run(
        [
            str(python),
            "-c",
            f"import {package}; print({package}.__version__)",
        ],
        capture_output=True,
        text=True,
        cwd=str(tmp_path),
        check=True,
    )
    assert result.stdout.strip() == version


def test_build_setuptools_project(tmp_path, local_pypi_index_root):
    _require_module("build", "run `pipenv build`")
    _require_module("setuptools", "build setuptools-based projects")
    project = _copy_fixture("setuptools_project", tmp_path)
    result = _build(project, tmp_path, local_pypi_index_root)
    assert result.returncode == 0, result.stderr + result.stdout
    _assert_artifacts(project)
    _assert_wheel_installs(project, tmp_path)


def test_build_hatchling_project(tmp_path, local_pypi_index_root):
    _require_module("build", "run `pipenv build`")
    if BUILD_TEST_MODE == "local-index":
        pytest.skip("hatchling is not present in the local test index")
    _require_module(
        "hatchling",
        "build hatchling-based projects (pip install hatchling)",
    )
    project = _copy_fixture("hatchling_project", tmp_path)
    result = _build(project, tmp_path, local_pypi_index_root)
    assert result.returncode == 0, result.stderr + result.stdout
    _assert_artifacts(project)
    _assert_wheel_installs(project, tmp_path)


def test_build_dynamic_version_project(tmp_path, local_pypi_index_root):
    _require_module("build", "run `pipenv build`")
    _require_module("setuptools", "build setuptools-based projects")
    project = _copy_fixture("dynamic_version_project", tmp_path)
    result = _build(project, tmp_path, local_pypi_index_root)
    assert result.returncode == 0, result.stderr + result.stdout
    _assert_artifacts(project)
    _assert_wheel_installs(project, tmp_path)


def test_broken_sdist_project_fails(tmp_path, local_pypi_index_root):
    _require_module("build", "run `pipenv build`")
    _require_module("setuptools", "build setuptools-based projects")
    project = _copy_fixture("broken_sdist_project", tmp_path)
    result = _build(project, tmp_path, local_pypi_index_root)
    assert result.returncode != 0
    assert _dist_files(project) == []


def test_build_outdir_respected(tmp_path, local_pypi_index_root):
    _require_module("build", "run `pipenv build`")
    _require_module("setuptools", "build setuptools-based projects")
    project = _copy_fixture("setuptools_project", tmp_path)
    result = _build(project, tmp_path, local_pypi_index_root, "--outdir", "custom-dist")
    assert result.returncode == 0, result.stderr + result.stdout
    custom = project / "custom-dist"
    assert custom.is_dir()
    names = [p.name for p in custom.iterdir() if p.is_file()]
    assert "samplepkg-1.0.0-py3-none-any.whl" in names
    assert "samplepkg-1.0.0.tar.gz" in names
    assert _dist_files(project) == []


def test_build_sdist_only(tmp_path, local_pypi_index_root):
    _require_module("build", "run `pipenv build`")
    _require_module("setuptools", "build setuptools-based projects")
    project = _copy_fixture("setuptools_project", tmp_path)
    result = _build(project, tmp_path, local_pypi_index_root, "--sdist-only")
    assert result.returncode == 0, result.stderr + result.stdout
    names = [p.name for p in _dist_files(project)]
    assert names == ["samplepkg-1.0.0.tar.gz"]


def test_build_wheel_only(tmp_path, local_pypi_index_root):
    _require_module("build", "run `pipenv build`")
    _require_module("setuptools", "build setuptools-based projects")
    project = _copy_fixture("setuptools_project", tmp_path)
    result = _build(project, tmp_path, local_pypi_index_root, "--wheel-only")
    assert result.returncode == 0, result.stderr + result.stdout
    names = [p.name for p in _dist_files(project)]
    assert names == ["samplepkg-1.0.0-py3-none-any.whl"]


def test_build_does_not_touch_sibling_pipfile(tmp_path):
    _require_module("build", "run `pipenv build`")
    _require_module("setuptools", "build setuptools-based projects")
    project = _copy_fixture("setuptools_project", tmp_path)
    (project / "Pipfile").write_text(
        '[[source]]\nurl = "https://pypi.org/simple"\nverify_ssl = true\n\n'
        "[packages]\n"
    )
    lock = {
        "_meta": {"hash": {"sha256": "deadbeefcafe", "markers": "marker-string"}},
        "default": {},
        "develop": {},
    }
    (project / "Pipfile.lock").write_text(json.dumps(lock, indent=2) + "\n")
    lock_before = (project / "Pipfile.lock").read_bytes()
    pipfile_before = (project / "Pipfile").read_bytes()
    # The build must not need the network at all: any accidental lock or
    # index access would hit these dead addresses and fail the build.
    extra_env = {
        "PIP_INDEX_URL": "http://127.0.0.1:1/dead/",
        "PIP_NO_INPUT": "1",
        "http_proxy": "http://127.0.0.1:1/",
        "https_proxy": "http://127.0.0.1:1/",
        "HTTP_PROXY": "http://127.0.0.1:1/",
        "HTTPS_PROXY": "http://127.0.0.1:1/",
    }
    # --no-isolation is required here so the build does not need to reach
    # an index for its isolated environment at all.
    result = _run_pipenv(["build", "--no-isolation"], project, tmp_path, extra_env)
    assert result.returncode == 0, result.stderr + result.stdout
    assert (project / "Pipfile.lock").read_bytes() == lock_before
    assert (project / "Pipfile").read_bytes() == pipfile_before
