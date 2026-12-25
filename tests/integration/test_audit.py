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
