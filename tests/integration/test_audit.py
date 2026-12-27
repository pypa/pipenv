"""Exercise the real Pipenv CLI and resolver without a live advisory service."""

import json
from pathlib import Path

import pytest

# The scanner subprocess reads Pipenv's generated file just as pip-audit does.
# Mark six 1.11.0 as affected so we can test fixes against the local index.
SCANNER = """
import json
import sys
from pathlib import Path

args = sys.argv[1:]
if "--version" in args:
    print("pip-audit 2.10.1")
    sys.exit(0)
assert "--fix" not in args
assert "--disable-pip" in args
path = Path(args[args.index("-r") + 1])
lines = path.read_text(encoding="utf-8").splitlines()
if "--require-hashes" in args:
    assert all("--hash=" in line for line in lines)
else:
    assert "--no-deps" in args
    assert all("--hash=" not in line for line in lines)
ignored = {args[i+1] for i, arg in enumerate(args) if arg == "--ignore-vuln"}
deps = []
for line in lines:
    name, version = line.split()[0].split("==")
    vulns = []
    if name == "six" and version == "1.11.0":
        if not ignored.intersection({"PYSEC-1", "CVE-1"}):
            vulns = [{"id": "PYSEC-1", "aliases": ["CVE-1"]}]
    deps.append({"name": name, "version": version, "vulns": vulns})
if Path("fail-candidate").exists() and not any(d["vulns"] for d in deps):
    sys.exit(2)
print(json.dumps({"dependencies": deps, "fixes": []}))
sys.exit(int(any(d["vulns"] for d in deps)))
"""


@pytest.fixture
def audit_project(pipenv_instance_file_pypi):
    with pipenv_instance_file_pypi() as project:
        Path(project.path, "pip_audit.py").write_text(SCANNER, encoding="utf-8")
        yield project


def test_audit_categories_and_ignore_policy(audit_project):
    project = audit_project
    project.pipfile_path.write_text(
        "[packages]\n[docs]\n[pipenv.audit_ignore]\n"
        'CVE-1 = {reason = "temporary", expires = "2099-01-01"}\n'
        'OLD = {reason = "expired", expires = 2000-01-01}\n',
        encoding="utf-8",
    )
    project.lockfile_path.write_text(
        json.dumps(
            {
                "_meta": {"sources": []},
                "default": {"six": {"version": "==1.11.0"}},
                "develop": {"tomli": {"version": "==2.0.1"}},
                "docs": {"attrs": {"version": "==19.3.0"}},
            }
        ),
        encoding="utf-8",
    )
    result = project.pipenv(
        "audit --system --locked -f json --ignore-vuln MISSING --verbose"
    )
    assert result.returncode == 0, result.stderr
    deps = json.loads(result.stdout)["dependencies"]
    assert {dep["name"] for dep in deps} == {"six", "tomli", "attrs"}
    assert "Expired audit exception: OLD" in result.stderr
    assert "Unmatched audit ignore: MISSING" in result.stderr
    assert "Unmatched audit ignore: CVE-1" not in result.stderr

    result = project.pipenv(
        "audit --system --locked --categories docs,dev-packages --no-deps -f json"
    )
    assert result.returncode == 0, result.stderr
    deps = json.loads(result.stdout)["dependencies"]
    assert {dep["name"] for dep in deps} == {"tomli", "attrs"}


def test_bare_dry_run_cannot_report_success(audit_project):
    result = audit_project.pipenv("audit --system --locked --dry-run -f json")
    assert result.returncode == 2
    assert "--dry-run requires --fix" in result.stderr
    assert not result.stdout


def test_audit_pylock_groups(audit_project):
    project = audit_project
    project.pipfile_path.write_text("[packages]\n[docs]\n", encoding="utf-8")
    Path(project.path, "pylock.toml").write_text(
        """lock-version = "1.0"
created-by = "test"
dependency-groups = ["docs"]
default-groups = ["default"]
[[packages]]
name = "six"
version = "1.11.0"
marker = "'docs' in dependency_groups"
wheels = [{name = "six-1.11.0-py3-none-any.whl", hashes = {sha256 = "abc"}}]
""",
        encoding="utf-8",
    )
    result = project.pipenv(
        "audit --system --locked --categories docs --require-hashes -f json"
    )
    assert result.returncode == 1, result.stderr
    assert json.loads(result.stdout)["dependencies"][0]["name"] == "six"

    result = project.pipenv(
        "audit --system --locked --categories docs --no-deps -f json --verbose"
    )
    assert result.returncode == 1, result.stderr
    assert "--no-deps" in result.stderr
    assert "--require-hashes" not in result.stderr
    assert json.loads(result.stdout)["dependencies"][0]["name"] == "six"


@pytest.mark.parametrize(
    "mode", ["apply", "dry-run", "blocked", "failure", "write-error"]
)
def test_locked_fix_only_writes_clean_candidate(audit_project, mode):
    project = audit_project
    constraint = "==1.11.0" if mode == "blocked" else ">=1.11"
    settings = '[pipenv]\nlock_format = "both"\n' if mode == "write-error" else ""
    project.pipfile_path.write_text(
        f'[[source]]\nurl = "{project.index_url}"\nverify_ssl = true\nname = "test"\n'
        f'[packages]\nsix = "{constraint}"\n{settings}',
        encoding="utf-8",
    )
    result = project.pipenv("lock")
    assert result.returncode == 0, result.stderr
    lock = project.lockfile
    lock["default"]["six"] = {"version": "==1.11.0"}
    project.lockfile_path.write_text(json.dumps(lock), encoding="utf-8")
    original = project.lockfile_path.read_bytes()
    manifest = project.pipfile_path.read_bytes()
    if mode == "failure":
        Path(project.path, "fail-candidate").touch()
    if mode == "write-error":
        # Force the second atomic replacement to fail, even when running as root.
        path = Path(project.path, "pylock.toml")
        path.unlink()
        path.mkdir()
    cmd = "audit --system --locked --fix -f json"
    result = project.pipenv(cmd + (" --dry-run" if mode == "dry-run" else ""))
    assert project.pipfile_path.read_bytes() == manifest
    if mode == "apply":
        assert result.returncode == 0, result.stderr
        new_pin = project.lockfile["default"]["six"]
        assert new_pin["version"] != "==1.11.0"
        assert new_pin["hashes"]
        assert (
            "==" + json.loads(result.stdout)["dependencies"][0]["version"]
            == new_pin["version"]
        )
        assert project.pipenv("verify").returncode == 0
    else:
        assert result.returncode != 0
        assert project.lockfile_path.read_bytes() == original
        if mode == "failure":
            assert result.returncode == 2
        elif mode == "write-error":
            assert "Error generating pylock.toml" in result.stderr
        elif mode == "dry-run":
            assert "Dry run" in result.stderr
            assert "six ==1.11.0 -> ==" in result.stderr
        else:
            assert "Candidate audit failed" in result.stderr


def test_audit_does_not_repair_lock(audit_project):
    project = audit_project
    original = b'{"default": {"six": {"version": "==1.17.0"}}}'
    project.lockfile_path.write_bytes(original)
    result = project.pipenv("audit --system --locked -f json")
    assert result.returncode == 0, result.stderr
    assert project.lockfile_path.read_bytes() == original


def test_locked_fix_updates_only_pylock(audit_project):
    from pipenv.utils.pylock import PylockFile

    project = audit_project
    project.pipfile_path.write_text(
        f'[[source]]\nurl = "{project.index_url}"\nverify_ssl = true\nname = "test"\n'
        '[packages]\nsix = "*"\n[pipenv]\nlock_format = "pylock"\n',
        encoding="utf-8",
    )
    result = project.pipenv("lock")
    assert result.returncode == 0, result.stderr
    path = Path(project.path, "pylock.toml")
    lock = PylockFile.from_path(path)
    lock.packages[0]["version"] = "1.11.0"
    lock.write()
    result = project.pipenv("audit --system --locked --fix --output json")
    assert result.returncode == 0, result.stderr
    assert not project.lockfile_path.exists()
    updated = PylockFile.from_path(path)
    assert updated.packages[0]["version"] != "1.11.0"
    assert (
        updated.packages[0]["version"]
        == json.loads(result.stdout)["dependencies"][0]["version"]
    )
    assert project.pipenv("verify").returncode == 0


# ── Explicit --lockfile support (T6) ────────────────────────────────────────
# These tests exercise do_audit with an explicit lock file outside a project.
# pip-audit is faked with a stub module on PYTHONPATH (the real subprocess is
# still spawned), mirroring the SCANNER pattern above.

_FAKE_PIP_AUDIT = """
import json
import os
import sys
from pathlib import Path

args = sys.argv[1:]
if "--version" in args:
    print("pip-audit 2.10.1")
    sys.exit(0)
argv_file = os.environ.get("FAKE_PIP_AUDIT_ARGV")
if argv_file:
    Path(argv_file).write_text("\\n".join(args), encoding="utf-8")
reqs_file = os.environ.get("FAKE_PIP_AUDIT_REQS")
requirements = Path(args[args.index("-r") + 1])
if reqs_file:
    Path(reqs_file).write_text(requirements.read_text(encoding="utf-8"), encoding="utf-8")
dependencies = []
for line in requirements.read_text(encoding="utf-8").splitlines():
    line = line.strip()
    if not line:
        continue
    spec = line.split()[0].split(";")[0]
    name, version = spec.split("==", 1)
    dependencies.append({"name": name, "version": version, "vulns": []})
print(json.dumps({"dependencies": dependencies, "fixes": []}))
sys.exit(0)
"""


def _pylock(sha512, dependency_groups=""):
    wheel = (
        'wheels = [{name = "six-1.11.0-py2.py3-none-any.whl", '
        'url = "https://example.invalid/six.whl", '
        f'hashes = {{sha512 = "{sha512}"}}}}]'
    )
    return (
        'lock-version = "1.0"\n'
        'created-by = "test"\n'
        f"{dependency_groups}"
        "[[packages]]\n"
        'name = "six"\n'
        'version = "1.11.0"\n'
        f"{wheel}\n"
    )


def _fake_pip_audit(tmp_path, monkeypatch):
    fake_dir = tmp_path / "fakebin"
    fake_dir.mkdir()
    (fake_dir / "pip_audit.py").write_text(_FAKE_PIP_AUDIT, encoding="utf-8")
    monkeypatch.setenv("PYTHONPATH", str(fake_dir))
    argv_file = tmp_path / "pip_audit.argv"
    reqs_file = tmp_path / "pip_audit.requirements"
    monkeypatch.setenv("FAKE_PIP_AUDIT_ARGV", str(argv_file))
    monkeypatch.setenv("FAKE_PIP_AUDIT_REQS", str(reqs_file))
    return argv_file, reqs_file


def _sha512_pylock(tmp_path, name="lock.pylock.toml", dependency_groups=""):
    lock = tmp_path / name
    lock.write_text(_pylock("ab" * 64, dependency_groups), encoding="utf-8")
    return lock


def _run_audit(monkeypatch, tmp_path, argv, capsys):
    from pipenv.project import Project
    from pipenv.routines.audit import do_audit

    monkeypatch.chdir(tmp_path)
    project = Project(chdir=False)
    with pytest.raises(SystemExit) as excinfo:
        do_audit(project, **argv)
    return excinfo.value.code, capsys.readouterr()


def test_lockfile_audit_outside_project_success(tmp_path, monkeypatch, capsys):
    _fake_pip_audit(tmp_path, monkeypatch)
    lock = _sha512_pylock(tmp_path)
    code, captured = _run_audit(
        monkeypatch,
        tmp_path,
        {"use_lockfile": True, "lockfile": str(lock), "quiet": True},
        capsys,
    )
    assert code == 0
    argv = (tmp_path / "pip_audit.argv").read_text(encoding="utf-8").splitlines()
    # sha512-only lock keeps hash mode (regression for the T2 hash preservation fix)
    assert "--require-hashes" in argv
    assert "--disable-pip" in argv
    requirements = (tmp_path / "pip_audit.requirements").read_text(encoding="utf-8")
    assert "sha512" in requirements
    assert "six==1.11.0" in requirements


def test_lockfile_audit_missing_file_exits_2(tmp_path, monkeypatch, capsys):
    _fake_pip_audit(tmp_path, monkeypatch)
    code, captured = _run_audit(
        monkeypatch,
        tmp_path,
        {"use_lockfile": True, "lockfile": str(tmp_path / "missing.toml"), "quiet": True},
        capsys,
    )
    assert code == 2
    assert "not found" in captured.err.lower()


def test_lockfile_audit_directory_exits_2(tmp_path, monkeypatch, capsys):
    _fake_pip_audit(tmp_path, monkeypatch)
    directory = tmp_path / "adir"
    directory.mkdir()
    code, captured = _run_audit(
        monkeypatch,
        tmp_path,
        {"use_lockfile": True, "lockfile": str(directory), "quiet": True},
        capsys,
    )
    assert code == 2
    assert "directory" in captured.err.lower()


def test_lockfile_audit_stdin_rejected(tmp_path, monkeypatch, capsys):
    _fake_pip_audit(tmp_path, monkeypatch)
    code, captured = _run_audit(
        monkeypatch,
        tmp_path,
        {"use_lockfile": True, "lockfile": "-", "quiet": True},
        capsys,
    )
    assert code == 2


def test_lockfile_audit_unknown_group_exits_2(tmp_path, monkeypatch, capsys):
    _fake_pip_audit(tmp_path, monkeypatch)
    lock = _sha512_pylock(tmp_path, dependency_groups='dependency-groups = ["docs"]\n')
    code, captured = _run_audit(
        monkeypatch,
        tmp_path,
        {
            "use_lockfile": True,
            "lockfile": str(lock),
            "categories": "bogus",
            "quiet": True,
        },
        capsys,
    )
    assert code == 2
    assert "Select at least one lock category" in captured.err


def test_lockfile_audit_missing_pip_audit_exits_2(tmp_path, monkeypatch, capsys):
    # No fake pip_audit on PYTHONPATH; make sure the interpreter cannot import one.
    monkeypatch.delenv("PYTHONPATH", raising=False)
    lock = _sha512_pylock(tmp_path)
    code, captured = _run_audit(
        monkeypatch,
        tmp_path,
        {"use_lockfile": True, "lockfile": str(lock), "quiet": True},
        capsys,
    )
    assert code == 2
    assert "pip-audit" in captured.err


def test_lockfile_audit_fix_rejected(tmp_path, monkeypatch, capsys):
    _fake_pip_audit(tmp_path, monkeypatch)
    lock = _sha512_pylock(tmp_path)
    code, captured = _run_audit(
        monkeypatch,
        tmp_path,
        {"use_lockfile": True, "lockfile": str(lock), "fix": True, "quiet": True},
        capsys,
    )
    assert code == 2
    assert "--fix" in captured.err
