"""Integration tests for ``pipenv publish``.

These tests run ``pipenv publish`` as a subprocess against a recording
HTTP repository fixture (see ``recording_upload_repository`` in
``conftest.py``) and small on-disk fixture projects. The recording server
never leaves the loopback interface; no test in this module performs any
real network access.
"""

import importlib.util
import json
import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

FIXTURES = Path(__file__).parent / "fixtures"

BUILD_TEST_MODE = os.environ.get("PIPENV_BUILD_TEST_MODE", "no-isolation")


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


def _run_pipenv(args, cwd, tmp_path, extra_env=None, timeout=300):
    return subprocess.run(
        [sys.executable, "-m", "pipenv", *args],
        cwd=str(cwd),
        env=_pipenv_env(tmp_path, extra_env),
        capture_output=True,
        text=True,
        check=False,
        timeout=timeout,
    )


def _output(result):
    return result.stdout + result.stderr


def _require_module(module, purpose="running this test"):
    if importlib.util.find_spec(module) is None:
        pytest.skip(f"{module!r} is not installed; install it to {purpose}")


def _build_fixture(tmp_path, local_pypi_index_root, name="setuptools_project"):
    _require_module("build", "run `pipenv build`")
    _require_module("setuptools", "build setuptools-based fixtures")
    project = _copy_fixture(name, tmp_path)
    args = ["build"]
    extra_env = None
    if BUILD_TEST_MODE == "no-isolation":
        args.append("--no-isolation")
    else:
        extra_env = {
            "PIP_INDEX_URL": Path(local_pypi_index_root).as_uri(),
            "PIP_NO_INPUT": "1",
        }
    result = _run_pipenv(args, project, tmp_path, extra_env=extra_env)
    assert result.returncode == 0, _output(result)
    return project


def _dist_files(project):
    dist = project / "dist"
    return sorted(p for p in dist.iterdir() if p.is_file())


def _write_fake_wheel(path, version="0.9.0"):
    """Write a syntactically valid but metadata-broken wheel."""
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(
            f"samplepkg-{version}.dist-info/METADATA",
            "Name: samplepkg\n",  # no Version: invalid metadata
        )


# ── preview (dry-run) ──────────────────────────────────────────────────────


def test_publish_dry_run_selects_only_new_files(tmp_path, local_pypi_index_root):
    project = _copy_fixture("setuptools_project", tmp_path)
    dist = project / "dist"
    dist.mkdir()
    # Seed dist/ with an older, fake release before the first build.
    (dist / "samplepkg-0.9.0-py3-none-any.whl").write_bytes(b"old wheel bytes")
    (dist / "samplepkg-0.9.0.tar.gz").write_bytes(b"old sdist bytes")
    _require_module("build", "run `pipenv build`")
    _require_module("setuptools", "build setuptools-based fixtures")
    args = ["build"]
    extra_env = None
    if BUILD_TEST_MODE == "no-isolation":
        args.append("--no-isolation")
    else:
        extra_env = {
            "PIP_INDEX_URL": Path(local_pypi_index_root).as_uri(),
            "PIP_NO_INPUT": "1",
        }
    result = _run_pipenv(args, project, tmp_path, extra_env=extra_env)
    assert result.returncode == 0, _output(result)

    result = _run_pipenv(
        ["publish", "--dry-run", "--json", "--repository", "testpypi"],
        project,
        tmp_path,
        extra_env={
            # Dry runs must not touch the network; poison every proxy so a
            # stray connection attempt fails fast.
            "http_proxy": "http://127.0.0.1:1/",
            "https_proxy": "http://127.0.0.1:1/",
            "HTTP_PROXY": "http://127.0.0.1:1/",
            "HTTPS_PROXY": "http://127.0.0.1:1/",
        },
    )
    assert result.returncode == 0, _output(result)
    summary = json.loads(result.stdout)
    assert summary["target"] == "https://test.pypi.org/legacy/"
    assert sorted(item["filename"] for item in summary["files"]) == [
        "samplepkg-1.0.0-py3-none-any.whl",
        "samplepkg-1.0.0.tar.gz",
    ]


def test_publish_dry_run_with_network_and_keyring_unavailable(
    tmp_path, local_pypi_index_root
):
    project = _build_fixture(tmp_path, local_pypi_index_root)
    env = {
        "http_proxy": "http://127.0.0.1:1/",
        "https_proxy": "http://127.0.0.1:1/",
        "HTTP_PROXY": "http://127.0.0.1:1/",
        "HTTPS_PROXY": "http://127.0.0.1:1/",
        # No TWINE_* credentials and no keyring available: a dry run must not
        # need any of them.
    }
    result = _run_pipenv(
        ["publish", "--dry-run", "--repository", "pypi"], project, tmp_path, env
    )
    output = _output(result)
    assert result.returncode == 0, output
    assert "Dry run" in output


def test_publish_byte_flip_aborts_before_upload(
    tmp_path, recording_upload_repository, local_pypi_index_root
):
    project = _build_fixture(tmp_path, local_pypi_index_root)
    wheel = next((project / "dist").glob("*.whl"))
    data = bytearray(wheel.read_bytes())
    data[len(data) // 2] ^= 0x01
    wheel.write_bytes(bytes(data))
    result = _run_pipenv(
        [
            "publish",
            "--non-interactive",
            "--repository-url",
            recording_upload_repository.url,
        ],
        project,
        tmp_path,
    )
    output = _output(result)
    # The saved selection fails verification before any upload is attempted.
    # Selection-verification failures are usage/selection errors, so the CLI
    # exits 2 (plan: exit 2 for "selection verification failure"); no request
    # must reach the server.
    assert result.returncode == 2
    assert wheel.name in output
    assert recording_upload_repository.count == 0


def _write_version_bumped_copy(src, dest, version):
    shutil.copytree(src, dest)
    pyproject = dest / "pyproject.toml"
    pyproject.write_text(
        pyproject.read_text().replace('version = "1.0.0"', f'version = "{version}"')
    )
    init = dest / "src" / "samplepkg" / "__init__.py"
    init.write_text(init.read_text().replace('"1.0.0"', f'"{version}"'))


def test_publish_mixed_version_selection_rejected(tmp_path, local_pypi_index_root):
    first = _build_fixture(tmp_path, local_pypi_index_root)
    second_src = tmp_path / "second"
    _write_version_bumped_copy(FIXTURES / "setuptools_project", second_src, "2.0.0")
    _require_module("build", "run `pipenv build`")
    args = ["build"]
    extra_env = None
    if BUILD_TEST_MODE == "no-isolation":
        args.append("--no-isolation")
    else:
        extra_env = {
            "PIP_INDEX_URL": Path(local_pypi_index_root).as_uri(),
            "PIP_NO_INPUT": "1",
        }
    result = _run_pipenv(args, second_src, tmp_path, extra_env=extra_env)
    assert result.returncode == 0, _output(result)

    wheel_v1 = next((first / "dist").glob("*.whl"))
    sdist_v2 = next((second_src / "dist").glob("*.tar.gz"))
    result = _run_pipenv(
        ["publish", "--dry-run", str(wheel_v1), str(sdist_v2)],
        first,
        tmp_path,
    )
    output = _output(result)
    assert result.returncode == 2
    assert "mixed" in output.lower()


def test_publish_invalid_metadata_artifact_rejected(tmp_path):
    project = tmp_path / "proj"
    project.mkdir()
    bad_wheel = project / "samplepkg-1.0.0-py3-none-any.whl"
    _write_fake_wheel(bad_wheel)
    result = _run_pipenv(["publish", "--dry-run", str(bad_wheel)], project, tmp_path)
    output = _output(result)
    assert result.returncode == 2
    assert bad_wheel.name in output


def test_publish_empty_cwd(tmp_path, recording_upload_repository, local_pypi_index_root):
    project_root = tmp_path / "proj"
    project_root.mkdir()
    project = _build_fixture(project_root, local_pypi_index_root)
    wheel = next((project / "dist").glob("*.whl"))
    empty = tmp_path / "empty"
    empty.mkdir()
    result = _run_pipenv(["publish", "--dry-run", str(wheel)], empty, tmp_path)
    output = _output(result)
    assert result.returncode == 0, output
    assert "Target:" in output
    assert "samplepkg-1.0.0-py3-none-any.whl" in output


# ── upload ────────────────────────────────────────────────────────────────


def _twine_env():
    return {"TWINE_USERNAME": "testuser", "TWINE_PASSWORD": "supersecret"}


def test_publish_upload_records_bytes_and_auth(
    tmp_path, recording_upload_repository, local_pypi_index_root
):
    _require_module("twine", "run `pipenv publish`")
    project = _build_fixture(tmp_path, local_pypi_index_root)
    files = _dist_files(project)
    result = _run_pipenv(
        [
            "publish",
            "--non-interactive",
            "--repository-url",
            recording_upload_repository.url,
            *[str(f) for f in files],
        ],
        project,
        tmp_path,
        extra_env=_twine_env(),
    )
    output = _output(result)
    assert result.returncode == 0, output
    assert "supersecret" not in output
    assert recording_upload_repository.count == len(files)
    seen = {record["filename"] for record in recording_upload_repository.records}
    assert seen == {f.name for f in files}
    for record in recording_upload_repository.records:
        assert record["path"] == "/legacy/"
        assert record["authorization"], "missing Authorization header"
        source = next(f for f in files if f.name == record["filename"])
        assert record["file_bytes"] == source.read_bytes()
    assert "Uploaded (2)" in output


def test_publish_upload_401_stops_without_leaking_token(
    tmp_path, recording_upload_repository, local_pypi_index_root
):
    _require_module("twine", "run `pipenv publish`")
    project = _build_fixture(tmp_path, local_pypi_index_root)
    files = _dist_files(project)
    for f in files:
        recording_upload_repository.set_status(f.name, 401)
    result = _run_pipenv(
        [
            "publish",
            "--non-interactive",
            "--repository-url",
            recording_upload_repository.url,
            *[str(f) for f in files],
        ],
        project,
        tmp_path,
        extra_env=_twine_env(),
    )
    output = _output(result)
    assert result.returncode == 1, output
    assert "supersecret" not in output
    # twine aborts the batch at the first failure; no retries, no redirects,
    # only the attempted file(s) hit the server.
    assert recording_upload_repository.count == 1
    assert recording_upload_repository.records[0]["status"] == 401
    assert recording_upload_repository.records[0]["filename"] == files[0].name


def test_publish_second_file_failure(
    tmp_path, recording_upload_repository, local_pypi_index_root
):
    _require_module("twine", "run `pipenv publish`")
    project = _build_fixture(tmp_path, local_pypi_index_root)
    files = _dist_files(project)
    wheel = next(f for f in files if f.name.endswith(".whl"))
    sdist = next(f for f in files if f.name.endswith(".tar.gz"))
    # 403 is not in twine's retry list (5xx only), so the attempt is exactly once.
    recording_upload_repository.set_status(wheel.name, 200)
    recording_upload_repository.set_status(sdist.name, 403)
    result = _run_pipenv(
        [
            "publish",
            "--non-interactive",
            "--repository-url",
            recording_upload_repository.url,
            str(wheel),
            str(sdist),
        ],
        project,
        tmp_path,
        extra_env=_twine_env(),
    )
    output = _output(result)
    assert result.returncode == 1, output
    # One request per file, no retries.
    assert recording_upload_repository.count == 2
    assert "Uploaded (1)" in output
    assert "Failed (1)" in output
    assert wheel.name in output
    assert sdist.name in output


def test_publish_duplicate_upload_409(
    tmp_path, recording_upload_repository, local_pypi_index_root
):
    _require_module("twine", "run `pipenv publish`")
    project = _build_fixture(tmp_path, local_pypi_index_root)
    files = _dist_files(project)
    url = recording_upload_repository.url
    first = _run_pipenv(
        ["publish", "--non-interactive", "--repository-url", url],
        project,
        tmp_path,
        extra_env=_twine_env(),
    )
    assert first.returncode == 0, _output(first)
    assert recording_upload_repository.count == len(files)

    for f in files:
        recording_upload_repository.set_status(f.name, 409)
    second = _run_pipenv(
        ["publish", "--non-interactive", "--repository-url", url],
        project,
        tmp_path,
        extra_env=_twine_env(),
    )
    output = _output(second)
    assert second.returncode == 1, output
    assert "byte-identical" not in output.lower()
    assert "Failed (1)" in output
    # No retries: one request per file in the second run only.
    # Second run: twine aborts the batch on the first failure (409), so only
    # one additional upload hits the server (no retries, no second file).
    assert recording_upload_repository.count == len(files) + 1


def test_publish_skip_existing_rejected_on_loopback(
    tmp_path, recording_upload_repository, local_pypi_index_root
):
    _require_module("twine", "run `pipenv publish`")
    project = _build_fixture(tmp_path, local_pypi_index_root)
    result = _run_pipenv(
        [
            "publish",
            "--non-interactive",
            "--skip-existing",
            "--repository-url",
            recording_upload_repository.url,
        ],
        project,
        tmp_path,
        extra_env=_twine_env(),
    )
    output = _output(result)
    assert result.returncode == 2, output
    assert "skip-existing" in output
    assert recording_upload_repository.count == 0


def test_publish_uses_config_from_environment(
    tmp_path, recording_upload_repository, local_pypi_index_root
):
    _require_module("twine", "run `pipenv publish`")
    (tmp_path / "Pipfile").write_text("[packages]\n")
    project = _build_fixture(tmp_path, local_pypi_index_root)
    config = tmp_path / "release.ini"
    config.write_text(
        "[distutils]\nindex-servers = staging\n[staging]\n"
        f"repository = {recording_upload_repository.url}\n"
        "username = testuser\npassword = supersecret\n"
    )
    (project / ".env").write_text("TWINE_REPOSITORY_URL=http://localhost:1/\n")
    result = _run_pipenv(
        ["publish", "--repository", "staging", "--non-interactive"],
        project,
        tmp_path,
        extra_env={"TWINE_CONFIG_FILE": str(config)},
    )
    assert result.returncode == 0, _output(result)
    assert "supersecret" not in _output(result)
    assert recording_upload_repository.count == 2
    assert all(r["authorization"] for r in recording_upload_repository.records)


@pytest.mark.parametrize("name", ["samplepkg" * 9, "distributions"])
def test_wheel_upload_report_at_normal_terminal_width(
    tmp_path, recording_upload_repository, name
):
    _require_module("twine")
    _require_module("build")
    project = _copy_fixture("setuptools_project", tmp_path)
    manifest = project / "pyproject.toml"
    manifest.write_text(manifest.read_text().replace("samplepkg", name))
    result = _run_pipenv(["build", "--no-isolation", "--wheel-only"], project, tmp_path)
    assert result.returncode == 0, _output(result)
    [wheel] = _dist_files(project)
    assert wheel.name.startswith(f"{name}-")
    if name != "distributions":
        assert len(wheel.name) > 80
    result = _run_pipenv(
        [
            "publish",
            "--non-interactive",
            "--repository-url",
            recording_upload_repository.url,
            str(wheel),
        ],
        project,
        tmp_path,
        extra_env={**_twine_env(), "COLUMNS": "80"},
    )
    assert recording_upload_repository.filenames() == [wheel.name]
    assert result.returncode == 0, _output(result)
    assert "Uploaded (1)" in _output(result)


def test_empty_destination_stops_before_twine(tmp_path):
    project = _copy_fixture("setuptools_project", tmp_path)
    _require_module("build")
    result = _run_pipenv(["build", "--no-isolation", "--wheel-only"], project, tmp_path)
    assert result.returncode == 0, _output(result)
    result = _run_pipenv(
        ["publish", "--dry-run"],
        project,
        tmp_path,
        extra_env={"TWINE_REPOSITORY_URL": ""},
    )
    assert result.returncode == 2, _output(result)
    assert "TWINE_REPOSITORY_URL" in result.stderr
    assert "upload.pypi.org" not in _output(result)


@pytest.mark.skipif(os.name == "nt", reason="requires a POSIX pseudo-terminal")
def test_publish_prompts_before_reading_username(
    tmp_path, recording_upload_repository, local_pypi_index_root
):
    from pipenv.vendor import pexpect

    _require_module("twine")
    project = _build_fixture(tmp_path, local_pypi_index_root)
    env = _pipenv_env(
        tmp_path,
        {
            "PYTHON_KEYRING_BACKEND": "keyring.backends.null.Keyring",
            "TWINE_PASSWORD": "supersecret",
            "NO_COLOR": "1",
        },
    )
    with pexpect.spawn(
        sys.executable,
        ["-m", "pipenv", "publish", "--repository-url", recording_upload_repository.url],
        cwd=str(project),
        env=env,
        encoding="utf-8",
        timeout=15,
    ) as child:
        child.expect_exact("[y/N] ")
        child.sendline("y")
        child.expect_exact("Enter your username: ")
        assert recording_upload_repository.count == 0
        child.sendline("testuser")
        child.expect(pexpect.EOF)
        assert "Enter your username:" not in child.before
        assert "supersecret" not in child.before
        assert "Uploaded (2)" in child.before
    assert child.exitstatus == 0
    assert recording_upload_repository.count == 2
