"""Acceptance tests for the ``pipenv`` supply-chain commands.

These tests exercise the CLI end to end (``pipenv sbom``, ``pipenv verify
--artifacts`` and ``pipenv audit --locked``) against hand-built fixtures.
Exit codes follow the single table in the supply-chain plan:

* ``0`` success
* ``1`` a check ran and found violations
* ``2`` usage error or incomplete evaluation

Harness notes
-------------
The tests invoke the CLI as a subprocess (``python -m pipenv``) with
``PYTHONPATH`` pointing at the worktree root. This mirrors the subprocess
idiom used by ``tests/integration/test_pylock.py`` instead of the
in-process ``do_audit`` style of ``test_audit.py``, because acceptance
criteria here are about process exit codes and exact stdout bytes. The
PYTHONPATH override matters because the pipenv installed on this machine
is importable as ``pipenv`` but points at a different checkout; the
environment always prepends the worktree so the tests exercise the code
under review. Every subprocess runs with ``cwd=tmp_path`` and no project,
matching the "outside a project" contract.

No network access is used anywhere. Wheels are built in-process with
``zipfile`` and hashed from the same bytes that are verified later. The
``pip-audit`` executable is replaced by a stub module injected through
``PYTHONPATH`` (same idiom as ``test_audit.py``), so the audit command runs
its real subprocess code path without a real auditor.

The only platform-dependent test is the symlink-escape test, which is
POSIX-only (skipped on non-POSIX hosts).
"""

import hashlib
import json
import os
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

from pipenv.vendor import tomlkit

REPO_ROOT = Path(__file__).resolve().parents[2]
SUBPROCESS_TIMEOUT = 180

SHASUM = "ab" * 32


# ---------------------------------------------------------------------------
# Subprocess harness
# ---------------------------------------------------------------------------


def run_pipenv(args, cwd, *, env_extra=None, timeout=SUBPROCESS_TIMEOUT):
    env = dict(os.environ)
    existing = env.get("PYTHONPATH")
    env["PYTHONPATH"] = (
        str(REPO_ROOT) if not existing else f"{REPO_ROOT}{os.pathsep}{existing}"
    )
    env["PIPENV_NOSPIN"] = "1"
    if env_extra:
        env.update(env_extra)
    return subprocess.run(
        [sys.executable, "-m", "pipenv", *args],
        cwd=str(cwd),
        env=env,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


# ---------------------------------------------------------------------------
# Fixture builders
# ---------------------------------------------------------------------------


def build_wheel(directory, name, version, tag="py3-none-any"):
    """Build a minimal valid wheel and return (path, sha256-of-bytes)."""
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    dist_info_name = f"{name}-{version}"
    filename = f"{dist_info_name}-{tag}.whl"
    path = directory / filename
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(
            f"{name}.py",
            f'VALUE = "{version}"\n',
        )
        archive.writestr(
            f"{dist_info_name}.dist-info/METADATA",
            f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n",
        )
        archive.writestr(
            f"{dist_info_name}.dist-info/WHEEL",
            "Wheel-Version: 1.0\nGenerator: acceptance-test\n"
            "Root-Is-Purelib: true\nTag: " + tag + "\n",
        )
        archive.writestr(f"{dist_info_name}.dist-info/RECORD", "")
    return path, hashlib.sha256(path.read_bytes()).hexdigest()


def wheel_record(name, version, tag, sha256):
    filename = f"{name}-{version}-{tag}.whl"
    return {
        "name": filename,
        "url": f"https://files.example.com/{filename}",
        "hashes": {"sha256": sha256},
    }


def sdist_record(name, version, sha256):
    return {
        "name": f"{name}-{version}.tar.gz",
        "url": f"https://files.example.com/{name}-{version}.tar.gz",
        "hashes": {"sha256": sha256},
    }


def write_pylock(
    path,
    packages,
    *,
    dependency_groups=("default",),
    default_groups=("default",),
    requires_python=None,
):
    doc = tomlkit.document()
    doc["lock-version"] = "1.0"
    doc["created-by"] = "acceptance-test"
    if requires_python is not None:
        doc["requires-python"] = requires_python
    if dependency_groups is not None:
        doc["dependency-groups"] = list(dependency_groups)
    if default_groups is not None:
        doc["default-groups"] = list(default_groups)
    doc["packages"] = packages
    Path(path).write_text(tomlkit.dumps(doc), encoding="utf-8")
    return Path(path)


def write_legacy_pipfile_lock(path, default, develop=None):
    lock = {
        "_meta": {
            "sources": [
                {
                    "url": "https://pypi.org/simple",
                    "verify_ssl": True,
                    "name": "pypi",
                }
            ]
        },
        "default": default,
        "develop": develop or {},
    }
    Path(path).write_text(json.dumps(lock), encoding="utf-8")
    return Path(path)


def demo_package(wheel_records, **overrides):
    package = {
        "name": "demo",
        "version": "1.0",
        "index": "https://pypi.org/simple",
        "wheels": wheel_records,
    }
    package.update(overrides)
    return package


def combined_output(result):
    return result.stdout + result.stderr


def sbom_json(result):
    return json.loads(result.stdout)


# ---------------------------------------------------------------------------
# Outside-project invocations
# ---------------------------------------------------------------------------


def test_sbom_pylock_exits_zero_and_emits_cyclonedx(tmp_path):
    wheel, sha = build_wheel(tmp_path / "build", "demo", "1.0")
    lock = write_pylock(
        tmp_path / "fx.pylock.toml",
        [demo_package([wheel_record("demo", "1.0", "py3-none-any", sha)])],
    )
    result = run_pipenv(["sbom", "--lockfile", str(lock)], cwd=tmp_path)
    assert result.returncode == 0, result.stderr
    document = sbom_json(result)
    assert document["bomFormat"] == "CycloneDX"
    assert document["specVersion"] == "1.6"
    components = document["components"]
    assert [c["purl"] for c in components] == ["pkg:pypi/demo@1.0"]


def test_sbom_legacy_pipfile_lock_exits_zero(tmp_path):
    wheel, sha = build_wheel(tmp_path / "build", "demo", "1.0")
    del wheel
    lock = write_legacy_pipfile_lock(
        tmp_path / "legacy-lock.json",
        {"demo": {"version": "==1.0", "hashes": [f"sha256:{sha}"]}},
    )
    result = run_pipenv(["sbom", "--lockfile", str(lock)], cwd=tmp_path)
    assert result.returncode == 0, result.stderr
    document = sbom_json(result)
    assert document["bomFormat"] == "CycloneDX"
    assert [c["purl"] for c in document["components"]] == ["pkg:pypi/demo@1.0"]


def test_sbom_missing_lock_exits_2(tmp_path):
    result = run_pipenv(
        ["sbom", "--lockfile", str(tmp_path / "missing.pylock.toml")], cwd=tmp_path
    )
    assert result.returncode == 2
    assert "not found" in result.stderr.lower()


def test_sbom_directory_as_lock_exits_2(tmp_path):
    lock_dir = tmp_path / "lockdir"
    lock_dir.mkdir()
    result = run_pipenv(["sbom", "--lockfile", str(lock_dir)], cwd=tmp_path)
    assert result.returncode == 2
    assert "directory" in result.stderr.lower()


def test_sbom_no_project_and_no_lockfile_exits_2(tmp_path):
    result = run_pipenv(["sbom"], cwd=tmp_path)
    assert result.returncode == 2
    assert "No project" in result.stderr


# ---------------------------------------------------------------------------
# CycloneDX output behavior
# ---------------------------------------------------------------------------


def _gap_fixture(tmp_path):
    # An entry whose marker cannot be evaluated is unverifiable evidence.
    package = demo_package(
        [wheel_record("demo", "1.0", "py3-none-any", SHASUM)],
        marker="dependency_groups == 'x'",
    )
    return write_pylock(tmp_path / "gap.pylock.toml", [package])


def test_sbom_output_is_byte_identical_across_runs(tmp_path):
    wheel_sha = hashlib.sha256(
        Path(build_wheel(tmp_path / "build", "demo", "1.0")[0]).read_bytes()
    ).hexdigest()
    lock = write_pylock(
        tmp_path / "fx.pylock.toml",
        [demo_package([wheel_record("demo", "1.0", "py3-none-any", wheel_sha)])],
    )
    outputs = []
    for seed in ("0", "1", "random"):
        result = run_pipenv(
            ["sbom", "--lockfile", str(lock)],
            cwd=tmp_path,
            env_extra={"PYTHONHASHSEED": seed},
        )
        assert result.returncode == 0, result.stderr
        outputs.append(result.stdout)
    assert outputs[0] == outputs[1] == outputs[2]


def test_sbom_strict_gap_exits_2_and_writes_nothing(tmp_path):
    lock = _gap_fixture(tmp_path)
    out = tmp_path / "out.json"
    result = run_pipenv(
        ["sbom", "--strict", "--output-file", str(out), "--lockfile", str(lock)],
        cwd=tmp_path,
    )
    assert result.returncode == 2
    assert result.stdout == ""
    assert not out.exists()

    result = run_pipenv(["sbom", "--strict", "--lockfile", str(lock)], cwd=tmp_path)
    assert result.returncode == 2
    assert result.stdout == ""


def test_sbom_non_strict_gap_writes_file_with_evidence_property(tmp_path):
    lock = _gap_fixture(tmp_path)
    out = tmp_path / "sbom.json"
    result = run_pipenv(
        ["sbom", "--output-file", str(out), "--lockfile", str(lock)],
        cwd=tmp_path,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == ""
    payload = out.read_text(encoding="utf-8")
    assert "pipenv:evidence-gaps" in payload
    document = json.loads(payload)
    properties = document["metadata"]["properties"]
    assert {
        "name": "pipenv:evidence-gaps",
        "value": "1",
    } in properties


def test_sbom_sentinel_credentials_never_appear(tmp_path):
    wheel, sha = build_wheel(tmp_path / "build", "demo", "1.0")
    package = {
        "name": "demo",
        "version": "1.0",
        "index": "https://user:hunter2@files.example.com/simple/?token=hunter2",
        "wheels": [
            {
                "name": "demo-1.0-py3-none-any.whl",
                "url": "https://user:hunter2@files.example.com/demo-1.0-py3-none-any.whl?token=hunter2",
                "hashes": {"sha256": sha},
            }
        ],
    }
    lock = write_pylock(tmp_path / "fx.pylock.toml", [package])
    out = tmp_path / "sbom.json"
    result = run_pipenv(
        ["sbom", "--output-file", str(out), "--lockfile", str(lock)],
        cwd=tmp_path,
    )
    assert result.returncode == 0, result.stderr
    payload = out.read_bytes()
    for needle in (b"hunter2", b"token=", b"user:hunter2"):
        assert needle not in payload
        assert needle not in result.stdout.encode()
        assert needle not in result.stderr.encode()
    assert str(tmp_path).encode() not in payload


# ---------------------------------------------------------------------------
# Wheelhouse verification
# ---------------------------------------------------------------------------


def _make_demo_wheelhouse(tmp_path, *, tag="py3-none-any", name="demo"):
    wheel_dir = tmp_path / "wheelhouse"
    wheel, sha = build_wheel(wheel_dir, name, "1.0", tag)
    return wheel, sha, wheel_dir


def _write_demo_lock(tmp_path, entries, *, name="demo"):
    package = demo_package(entries)
    return write_pylock(tmp_path / "fx.pylock.toml", [package])


def test_verify_perfect_wheelhouse_exits_0(tmp_path):
    wheel, sha, wheelhouse = _make_demo_wheelhouse(tmp_path)
    lock = _write_demo_lock(tmp_path, [wheel_record("demo", "1.0", "py3-none-any", sha)])
    result = run_pipenv(
        ["verify", "--artifacts", str(wheelhouse), "--lockfile", str(lock)],
        cwd=tmp_path,
    )
    assert result.returncode == 0, combined_output(result)
    assert "verified" in combined_output(result)


def test_verify_wrong_bytes_exits_1(tmp_path):
    _, sha, wheelhouse = _make_demo_wheelhouse(tmp_path)
    # Rewrite the wheel with different bytes; the recorded hash no longer matches.
    (wheelhouse / "demo-1.0-py3-none-any.whl").write_bytes(b"corrupted-bytes")
    assert hashlib.sha256(b"corrupted-bytes").hexdigest() != sha
    lock = _write_demo_lock(tmp_path, [wheel_record("demo", "1.0", "py3-none-any", sha)])
    result = run_pipenv(
        ["verify", "--artifacts", str(wheelhouse), "--lockfile", str(lock)],
        cwd=tmp_path,
    )
    assert result.returncode == 1
    assert "mismatch" in combined_output(result)


@pytest.mark.skipif(
    sys.platform.startswith("win"),
    reason="win_amd64 wheels are compatible with Windows",
)
def test_verify_foreign_platform_only_is_accepted(tmp_path):
    _, sha, wheelhouse = _make_demo_wheelhouse(tmp_path, tag="cp312-cp312-win_amd64")
    lock = _write_demo_lock(
        tmp_path,
        [wheel_record("demo", "1.0", "cp312-cp312-win_amd64", sha)],
    )
    result = run_pipenv(
        ["verify", "--artifacts", str(wheelhouse), "--lockfile", str(lock)],
        cwd=tmp_path,
    )
    assert result.returncode == 0, combined_output(result)
    assert "not-applicable" in combined_output(result)


def test_verify_compatible_wheel_missing_exits_1(tmp_path):
    wheelhouse = tmp_path / "wheelhouse"
    wheelhouse.mkdir()
    wheel, sha = build_wheel(tmp_path / "build", "demo", "1.0")
    del wheel
    # The wheelhouse is intentionally empty; the lock still records the wheel.
    lock = _write_demo_lock(tmp_path, [wheel_record("demo", "1.0", "py3-none-any", sha)])
    result = run_pipenv(
        ["verify", "--artifacts", str(wheelhouse), "--lockfile", str(lock)],
        cwd=tmp_path,
    )
    assert result.returncode == 1
    assert "missing" in combined_output(result)


def test_verify_sdist_only_entry_exits_1(tmp_path):
    wheelhouse = tmp_path / "wheelhouse"
    wheelhouse.mkdir()
    lock = write_pylock(
        tmp_path / "fx.pylock.toml",
        [demo_package([], sdist=sdist_record("demo", "1.0", SHASUM))],
    )
    result = run_pipenv(
        ["verify", "--artifacts", str(wheelhouse), "--lockfile", str(lock)],
        cwd=tmp_path,
    )
    assert result.returncode == 1
    assert "sdist" in combined_output(result)


@pytest.mark.parametrize("strict", [False, True])
def test_verify_unrelated_file(tmp_path, strict):
    wheel, sha, wheelhouse = _make_demo_wheelhouse(tmp_path)
    extra, _ = build_wheel(wheelhouse, "unrelated", "1.0")
    del extra
    lock = _write_demo_lock(tmp_path, [wheel_record("demo", "1.0", "py3-none-any", sha)])
    args = ["verify", "--artifacts", str(wheelhouse), "--lockfile", str(lock)]
    if strict:
        args.append("--strict")
    result = run_pipenv(args, cwd=tmp_path)
    assert result.returncode == (1 if strict else 0), combined_output(result)
    assert "unrelated" in combined_output(result)


@pytest.mark.skipif(os.name != "posix", reason="symlink escape test needs POSIX")
def test_verify_symlink_escape_exits_1(tmp_path):
    _, sha, wheelhouse = _make_demo_wheelhouse(tmp_path)
    wheel = wheelhouse / "demo-1.0-py3-none-any.whl"
    outside = tmp_path / "outside.whl"
    outside.write_bytes(wheel.read_bytes())
    wheel.unlink()
    try:
        wheel.symlink_to(outside)
    except OSError as exc:  # pragma: no cover - platform without symlink support
        pytest.skip(f"cannot create symlinks: {exc}")
    lock = _write_demo_lock(tmp_path, [wheel_record("demo", "1.0", "py3-none-any", sha)])
    result = run_pipenv(
        ["verify", "--artifacts", str(wheelhouse), "--lockfile", str(lock)],
        cwd=tmp_path,
    )
    assert result.returncode == 1
    assert "symlink" in combined_output(result).lower()


def test_verify_two_compatible_wheels_both_valid_exit_0(tmp_path):
    wheel_dir = tmp_path / "wheelhouse"
    _, sha1 = build_wheel(wheel_dir, "demo", "1.0", "py3-none-any")
    _, sha2 = build_wheel(wheel_dir, "demo", "1.0", "py2.py3-none-any")
    lock = _write_demo_lock(
        tmp_path,
        [
            wheel_record("demo", "1.0", "py3-none-any", sha1),
            wheel_record("demo", "1.0", "py2.py3-none-any", sha2),
        ],
    )
    result = run_pipenv(
        ["verify", "--artifacts", str(wheel_dir), "--lockfile", str(lock)],
        cwd=tmp_path,
    )
    assert result.returncode == 0, combined_output(result)


def test_verify_one_recorded_wheel_corrupt_exits_1(tmp_path):
    wheel_dir = tmp_path / "wheelhouse"
    _, sha1 = build_wheel(wheel_dir, "demo", "1.0", "py3-none-any")
    wheel2, sha2 = build_wheel(wheel_dir, "demo", "1.0", "py2.py3-none-any")
    wheel2.write_bytes(b"corrupted")
    lock = _write_demo_lock(
        tmp_path,
        [
            wheel_record("demo", "1.0", "py3-none-any", sha1),
            wheel_record("demo", "1.0", "py2.py3-none-any", sha2),
        ],
    )
    result = run_pipenv(
        ["verify", "--artifacts", str(wheel_dir), "--lockfile", str(lock)],
        cwd=tmp_path,
    )
    assert result.returncode == 1
    assert "mismatch" in combined_output(result)


def test_verify_legacy_lock_reports_membership(tmp_path):
    wheel, sha, wheelhouse = _make_demo_wheelhouse(tmp_path)
    lock = write_legacy_pipfile_lock(
        tmp_path / "legacy-lock.json",
        {"demo": {"version": "==1.0", "hashes": [f"sha256:{sha}"]}},
    )
    result = run_pipenv(
        ["verify", "--artifacts", str(wheelhouse), "--lockfile", str(lock)],
        cwd=tmp_path,
    )
    assert result.returncode == 0, combined_output(result)
    assert "package-level digest membership" in combined_output(result)


def test_verify_filename_mismatch_exits_1(tmp_path):
    wheel, sha = build_wheel(tmp_path / "build", "demo", "1.0")
    wheelhouse = tmp_path / "wheelhouse"
    wheelhouse.mkdir()
    # Same bytes, unrecorded filename.
    (wheelhouse / "renamed-1.0-py3-none-any.whl").write_bytes(wheel.read_bytes())
    lock = _write_demo_lock(tmp_path, [wheel_record("demo", "1.0", "py3-none-any", sha)])
    result = run_pipenv(
        ["verify", "--artifacts", str(wheelhouse), "--lockfile", str(lock)],
        cwd=tmp_path,
    )
    assert result.returncode == 1
    assert "filename-mismatch" in combined_output(result)


# ---------------------------------------------------------------------------
# Policy enforcement
# ---------------------------------------------------------------------------


def _evil_index_lock(tmp_path):
    package = {
        "name": "demo",
        "version": "1.0",
        "index": "https://evil.example.com/simple",
        "wheels": [wheel_record("demo", "1.0", "py3-none-any", SHASUM)],
    }
    return write_pylock(tmp_path / "fx.pylock.toml", [package])


def test_policy_allowlist_violation_exits_1(tmp_path):
    lock = _evil_index_lock(tmp_path)
    result = run_pipenv(
        [
            "sbom",
            "--lockfile",
            str(lock),
            "--allow-source",
            "https://pypi.org",
        ],
        cwd=tmp_path,
    )
    assert result.returncode == 1
    assert "source-not-allowed" in combined_output(result)


def test_policy_require_immutable_refs_rejects_branch(tmp_path):
    package = {
        "name": "vcsdemo",
        "version": "1.0",
        "vcs": {
            "type": "git",
            "url": "https://github.com/example/repo.git",
            "commit-id": "main",
        },
    }
    lock = write_pylock(tmp_path / "fx.pylock.toml", [package])
    result = run_pipenv(
        ["sbom", "--lockfile", str(lock), "--require-immutable-refs"],
        cwd=tmp_path,
    )
    assert result.returncode == 1
    assert "mutable-ref" in combined_output(result)


def test_policy_require_hashes_missing_digest_exits_1(tmp_path):
    # An md5-only digest is recorded but no usable (sha256/384/512) digest.
    package = demo_package(
        [
            {
                "name": "demo-1.0-py3-none-any.whl",
                "url": "https://files.example.com/demo.whl",
                "hashes": {"md5": "d41d8cd98f00b204e9800998ecf8427e"},
            }
        ]
    )
    lock = write_pylock(tmp_path / "fx.pylock.toml", [package])
    result = run_pipenv(
        ["sbom", "--lockfile", str(lock), "--require-hashes"], cwd=tmp_path
    )
    assert result.returncode == 1
    assert "missing-digest" in combined_output(result)


def test_policy_config_file_is_honored(tmp_path):
    project = tmp_path / "proj"
    project.mkdir()
    (project / "pyproject.toml").write_text(
        '[tool.pipenv.supply-chain]\nallow-source = ["https://pypi.org"]\n',
        encoding="utf-8",
    )
    lock = _evil_index_lock(project)
    result = run_pipenv(["sbom", "--lockfile", str(lock)], cwd=project)
    assert result.returncode == 1
    assert "source-not-allowed" in combined_output(result)


def test_policy_cli_flag_beats_config(tmp_path):
    project = tmp_path / "proj"
    project.mkdir()
    (project / "pyproject.toml").write_text(
        '[tool.pipenv.supply-chain]\nallow-source = ["https://pypi.org"]\n',
        encoding="utf-8",
    )
    lock = _evil_index_lock(project)
    result = run_pipenv(
        ["sbom", "--lockfile", str(lock), "--allow-source", "https://evil.example.com"],
        cwd=project,
    )
    assert result.returncode == 0, combined_output(result)


def test_policy_unknown_config_key_exits_2(tmp_path):
    project = tmp_path / "proj"
    project.mkdir()
    (project / "pyproject.toml").write_text(
        "[tool.pipenv.supply-chain]\nunknown-key = true\n",
        encoding="utf-8",
    )
    lock = _evil_index_lock(project)
    result = run_pipenv(["sbom", "--lockfile", str(lock)], cwd=project)
    assert result.returncode == 2
    assert "unknown-key" in combined_output(result)


# ---------------------------------------------------------------------------
# audit --locked --lockfile
# ---------------------------------------------------------------------------

_FAKE_PIP_AUDIT = """
import json, os, sys
from pathlib import Path

args = sys.argv[1:]
if "--version" in args:
    print("pip-audit 2.10.1")
    sys.exit(0)
argv_file = os.environ.get("FAKE_PIP_AUDIT_ARGV")
if argv_file:
    Path(argv_file).write_text("\\n".join(args), encoding="utf-8")
reqs = Path(args[args.index("-r") + 1])
reqs_file = os.environ.get("FAKE_PIP_AUDIT_REQS")
if reqs_file:
    Path(reqs_file).write_text(reqs.read_text(encoding="utf-8"), encoding="utf-8")
dependencies = []
for line in reqs.read_text(encoding="utf-8").splitlines():
    line = line.strip()
    if not line:
        continue
    spec = line.split()[0].split(";")[0]
    name, version = spec.split("==", 1)
    dependencies.append({"name": name, "version": version, "vulns": []})
print(json.dumps({"dependencies": dependencies, "fixes": []}))
sys.exit(0)
"""


def fake_pip_audit_env(tmp_path):
    fake_dir = tmp_path / "fakebin"
    fake_dir.mkdir(exist_ok=True)
    (fake_dir / "pip_audit.py").write_text(_FAKE_PIP_AUDIT, encoding="utf-8")
    argv_file = tmp_path / "pip_audit.argv"
    reqs_file = tmp_path / "pip_audit.requirements"
    return fake_dir, argv_file, reqs_file


def _sha512_pylock(tmp_path, name="fx.pylock.toml"):
    package = {
        "name": "six",
        "version": "1.11.0",
        "index": "https://pypi.org/simple",
        "wheels": [
            {
                "name": "six-1.11.0-py3-none-any.whl",
                "url": "https://files.example.com/six-1.11.0-py3-none-any.whl",
                "hashes": {"sha512": "ab" * 64},
            }
        ],
    }
    return write_pylock(tmp_path / name, [package])


def test_audit_locked_lockfile_success(tmp_path):
    fake_dir, argv_file, reqs_file = fake_pip_audit_env(tmp_path)
    lock = _sha512_pylock(tmp_path)
    env_extra = {
        "PYTHONPATH": f"{fake_dir}{os.pathsep}{REPO_ROOT}",
        "FAKE_PIP_AUDIT_ARGV": str(argv_file),
        "FAKE_PIP_AUDIT_REQS": str(reqs_file),
    }
    result = run_pipenv(
        ["audit", "--locked", "--lockfile", str(lock), "-f", "json"],
        cwd=tmp_path,
        env_extra=env_extra,
    )
    assert result.returncode == 0, combined_output(result)
    argv = argv_file.read_text(encoding="utf-8").splitlines()
    # sha512-only lock keeps hash mode (regression for the T2 hash preservation fix)
    assert "--require-hashes" in argv
    requirements = reqs_file.read_text(encoding="utf-8")
    assert "sha512:" in requirements
    assert "six==1.11.0" in requirements


def test_audit_locked_unknown_group_exits_2(tmp_path):
    fake_dir, _, _ = fake_pip_audit_env(tmp_path)
    lock = _sha512_pylock(tmp_path)
    env_extra = {"PYTHONPATH": f"{fake_dir}{os.pathsep}{REPO_ROOT}"}
    result = run_pipenv(
        ["audit", "--locked", "--lockfile", str(lock), "--categories", "bogus"],
        cwd=tmp_path,
        env_extra=env_extra,
    )
    assert result.returncode == 2
    assert "Select at least one lock category" in combined_output(result)


def test_audit_locked_missing_pip_audit_exits_2(tmp_path):
    # No fake pip_audit on PYTHONPATH; the interpreter cannot import it.
    lock = _sha512_pylock(tmp_path)
    result = run_pipenv(
        ["audit", "--locked", "--lockfile", str(lock)],
        cwd=tmp_path,
    )
    assert result.returncode == 2
    assert "pip-audit" in combined_output(result)


def test_audit_locked_missing_lock_exits_2(tmp_path):
    fake_dir, _, _ = fake_pip_audit_env(tmp_path)
    env_extra = {"PYTHONPATH": f"{fake_dir}{os.pathsep}{REPO_ROOT}"}
    result = run_pipenv(
        ["audit", "--locked", "--lockfile", str(tmp_path / "missing.pylock.toml")],
        cwd=tmp_path,
        env_extra=env_extra,
    )
    assert result.returncode == 2


def test_audit_locked_directory_as_lock_exits_2(tmp_path):
    fake_dir, _, _ = fake_pip_audit_env(tmp_path)
    env_extra = {"PYTHONPATH": f"{fake_dir}{os.pathsep}{REPO_ROOT}"}
    result = run_pipenv(
        ["audit", "--locked", "--lockfile", str(tmp_path)],
        cwd=tmp_path,
        env_extra=env_extra,
    )
    assert result.returncode == 2
    assert "directory" in combined_output(result).lower()


# ---------------------------------------------------------------------------
# Marker semantics
# ---------------------------------------------------------------------------


def _group_fixture(tmp_path):
    packages = [
        {
            "name": "alpha",
            "version": "1.0",
            "index": "https://pypi.org/simple",
            "marker": "'default' in dependency_groups",
            "wheels": [
                {
                    "name": "alpha-1.0-py3-none-any.whl",
                    "url": "https://files.example.com/alpha.whl",
                    "hashes": {"sha256": "aa" * 32},
                }
            ],
        },
        {
            "name": "beta",
            "version": "1.0",
            "index": "https://pypi.org/simple",
            "marker": "'dev' in dependency_groups",
            "wheels": [
                {
                    "name": "beta-1.0-py3-none-any.whl",
                    "url": "https://files.example.com/beta.whl",
                    "hashes": {"sha256": "bb" * 32},
                }
            ],
        },
    ]
    return write_pylock(
        tmp_path / "groups.pylock.toml",
        packages,
        dependency_groups=("default", "dev"),
        default_groups=("default",),
    )


def _sbom_component_names(result):
    return [c["name"] for c in json.loads(result.stdout)["components"]]


def test_sbom_categories_default_selects_default_group(tmp_path):
    lock = _group_fixture(tmp_path)
    result = run_pipenv(
        ["sbom", "--lockfile", str(lock), "--categories", "default"], cwd=tmp_path
    )
    assert result.returncode == 0, combined_output(result)
    assert _sbom_component_names(result) == ["alpha"]


def test_sbom_categories_develop_selects_dev_group(tmp_path):
    # pipenv maps the "dev" dependency group to the "develop" category
    # (groups_for_categories); "dev" is not accepted as a category name.
    lock = _group_fixture(tmp_path)
    result = run_pipenv(
        ["sbom", "--lockfile", str(lock), "--categories", "develop"], cwd=tmp_path
    )
    assert result.returncode == 0, combined_output(result)
    assert _sbom_component_names(result) == ["beta"]


def test_sbom_categories_dev_is_rejected(tmp_path):
    lock = _group_fixture(tmp_path)
    result = run_pipenv(
        ["sbom", "--lockfile", str(lock), "--categories", "dev"], cwd=tmp_path
    )
    assert result.returncode == 2
    assert "Select at least one lock category" in combined_output(result)


def test_sbom_requires_python_mismatch_exits_2(tmp_path):
    lock = _group_fixture(tmp_path)
    doc = tomlkit.parse(lock.read_text(encoding="utf-8"))
    doc["requires-python"] = ">=3.99"
    lock.write_text(tomlkit.dumps(doc), encoding="utf-8")
    result = run_pipenv(["sbom", "--lockfile", str(lock)], cwd=tmp_path)
    assert result.returncode == 2
    assert "python" in combined_output(result).lower()


def test_sbom_unevaluatable_marker_reported_not_dropped(tmp_path):
    lock = _gap_fixture(tmp_path)
    result = run_pipenv(["sbom", "--lockfile", str(lock)], cwd=tmp_path)
    assert result.returncode == 0, combined_output(result)
    assert "marker-unevaluatable" in combined_output(result)
    document = json.loads(result.stdout)
    assert [c["name"] for c in document["components"]] == ["demo"]
    properties = document["metadata"]["properties"]
    assert {"name": "pipenv:evidence-gaps", "value": "1"} in properties
    strict = run_pipenv(["sbom", "--strict", "--lockfile", str(lock)], cwd=tmp_path)
    assert strict.returncode == 2


def test_sbom_default_and_all_groups(tmp_path):
    lock = _group_fixture(tmp_path)
    args = ["sbom", "--lockfile", str(lock)]
    result = run_pipenv(args, cwd=tmp_path)
    assert result.returncode == 0, combined_output(result)
    assert _sbom_component_names(result) == ["alpha"]
    result = run_pipenv([*args, "--all-groups"], cwd=tmp_path)
    assert result.returncode == 0, combined_output(result)
    assert _sbom_component_names(result) == ["alpha", "beta"]


@pytest.mark.parametrize("args", [["sbom"], ["verify", "--artifacts", "."]])
def test_missing_target_interpreter_is_not_silently_ignored(tmp_path, args):
    lock = _group_fixture(tmp_path)
    result = run_pipenv(
        [*args, "--lockfile", str(lock), "--target-python", str(tmp_path / "missing")],
        cwd=tmp_path,
    )
    assert result.returncode == 2
    assert "Could not probe" in result.stderr


def test_editable_remote_keeps_vcs_policy_checks(tmp_path):
    entry = {"git": "https://unlisted.example/demo.git", "ref": "main", "editable": True}
    lock = write_legacy_pipfile_lock(tmp_path / "Pipfile.lock", {"demo": entry})
    args = [
        "sbom",
        "--lockfile",
        str(lock),
        "--allow-source",
        "https://pypi.org",
        "--require-immutable-refs",
    ]
    result = run_pipenv(args, cwd=tmp_path)
    assert result.returncode == 1
    assert "source-not-allowed" in result.stderr
    assert "mutable-ref" in result.stderr
    entry.update(git="https://pypi.org/demo.git", ref="a" * 40)
    write_legacy_pipfile_lock(lock, {"demo": entry})
    result = run_pipenv(args, cwd=tmp_path)
    assert result.returncode == 0
    assert "editable" in result.stderr


@pytest.mark.parametrize(
    "digest", ["sha256:abc", "sha384:" + "a" * 64, "sha512:" + "b" * 130]
)
def test_malformed_digest_cannot_satisfy_policy_or_enter_sbom(tmp_path, digest):
    pin = {"version": "==1.0", "hashes": [digest]}
    lock = write_legacy_pipfile_lock(tmp_path / "Pipfile.lock", {"demo": pin})
    args = ["sbom", "--lockfile", str(lock)]
    result = run_pipenv([*args, "--require-hashes", "--strict"], cwd=tmp_path)
    assert result.returncode == 1
    assert "missing-digest" in result.stderr
    result = run_pipenv([*args, "--strict"], cwd=tmp_path)
    assert result.returncode == 2
    assert not result.stdout
    result = run_pipenv(args, cwd=tmp_path)
    assert result.returncode == 0
    assert not json.loads(result.stdout)["components"][0].get("hashes")
