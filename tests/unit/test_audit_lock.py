"""Audit input selection, advisory policies and failure behavior."""

import json
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from pipenv.routines import audit
from pipenv.routines.audit_lock import locked_requirements


def _requirements(lock, categories="", **options):
    return locked_requirements(
        lock,
        categories,
        {"python_version": "3.11"},
        skip_editable=options.get("skip_editable", False),
        require_hashes=options.get("require_hashes", False),
        no_deps=options.get("no_deps", False),
    )


def test_marker_selection_deduplicates_and_merges_hashes():
    lock = {
        "_meta": {},
        "default": {"My_Pkg": {"version": "==1.2+local", "hashes": ["sha256:abc"]}},
        "develop": {
            "my-pkg": {"version": "==1.2+local", "hashes": ["sha256:def", "sha256:abc"]}
        },
        "docs": {"my.pkg": {"version": "==2", "markers": "python_version >= '3.12'"}},
    }
    lines, hashed = _requirements(lock)
    assert hashed
    assert lines == ["my-pkg==1.2+local --hash=sha256:abc --hash=sha256:def"]


def test_conflicting_groups_cannot_shadow_each_other():
    lock = {"default": {"demo": "1"}, "develop": {"demo": "2"}}
    with pytest.raises(ValueError, match="Conflicting locked versions"):
        _requirements(lock)
    assert _requirements(lock, "packages")[0] == ["demo==1"]
    assert _requirements(lock, "dev-packages")[0] == ["demo==2"]


@pytest.mark.parametrize("category", ["unknown", "_meta", " , "])
def test_unknown_category_is_not_a_clean_scan(category):
    with pytest.raises(ValueError, match="category"):
        _requirements({"_meta": {}, "default": {}}, category)


def test_explicit_no_deps_sends_only_pins_unless_hashes_required():
    lock = {"default": {"six": {"version": "==1.17.0", "hashes": ["sha256:abc"]}}}
    assert _requirements(lock, no_deps=True) == (["six==1.17.0"], False)
    assert _requirements(lock, no_deps=True, require_hashes=True) == (
        ["six==1.17.0 --hash=sha256:abc"],
        True,
    )
    with pytest.raises(ValueError, match="Missing locked hashes"):
        _requirements({"default": {"six": "1.17.0"}}, no_deps=True, require_hashes=True)


def test_mixed_hash_mode_is_explicit(capsys):
    lock = {"default": {"one": {"version": "==1", "hashes": ["sha256:abc"]}, "two": "2"}}
    with pytest.raises(ValueError, match="Missing locked hashes for two"):
        _requirements(lock, require_hashes=True)
    assert _requirements(lock) == (["one==1", "two==2"], False)
    assert "no hashes" in capsys.readouterr().err


def test_cannot_re_resolve_an_unpinned_dependency():
    lock = {"default": {"dev": {"path": ".", "editable": True}, "six": "1.17.0"}}
    with pytest.raises(ValueError, match="exact locked version"):
        _requirements(lock)
    assert _requirements(lock, skip_editable=True)[0] == ["six==1.17.0"]


@pytest.mark.parametrize("value", ["sha256:abc", ["sha256:abc\nother==1"], [1]])
def test_invalid_hashes_never_reach_requirements(value):
    with pytest.raises(ValueError, match="Invalid locked hashes"):
        _requirements({"default": {"demo": {"version": "==1", "hashes": value}}})


@pytest.mark.parametrize(
    "rule", [{}, {"reason": " "}, {"reason": "why", "expires": "never"}]
)
def test_malformed_policy_fails_closed(rule):
    project = SimpleNamespace(settings={"audit_ignore": {"CVE-1": rule}})
    with pytest.raises(ValueError, match="CVE-1"):
        audit._ignore_ids(project, [])


def test_expired_policy_does_not_suppress_advisory(capsys):
    rules = {
        "OLD": {"reason": "no fix", "expires": "2001-01-01"},
        "ACTIVE": {"reason": "no fix", "expires": "2099-12-31"},
    }
    project = SimpleNamespace(settings={"audit_ignore": rules})
    assert audit._ignore_ids(project, ["CLI", "ACTIVE"]) == ["CLI", "ACTIVE"]
    assert "Expired audit exception: OLD" in capsys.readouterr().err


@pytest.mark.parametrize(
    "kwargs",
    [
        {"no_deps": True},
        {"dry_run": True},
        {"dry_run": True, "use_lockfile": True},
        {"require_hashes": True},
        {"categories": "docs"},
        {"use_lockfile": True, "fix": True, "categories": "docs"},
        {"use_lockfile": True, "fix": True, "skip_editable": True},
        {"use_lockfile": True, "local_only": True},
    ],
)
def test_invalid_combinations_fail_before_setup(kwargs):
    with pytest.raises(SystemExit) as exc:
        audit.do_audit(None, **kwargs)
    assert exc.value.code == 2


def test_installed_fix_still_delegates_to_scanner(monkeypatch):
    project = SimpleNamespace(settings={})
    monkeypatch.setattr(audit, "project_python", lambda *a, **kw: "python")
    monkeypatch.setattr(audit, "is_pip_audit_installed", lambda *a, **kw: True)
    run = Mock(return_value=SimpleNamespace(returncode=1))
    monkeypatch.setattr(audit.subprocess, "run", run)
    with pytest.raises(SystemExit) as exc:
        audit.do_audit(project, system=True, fix=True, dry_run=True, quiet=True)
    assert exc.value.code == 1
    run.assert_called_once_with(
        ["python", "-m", "pip_audit", "--fix", "--dry-run"], check=False
    )


@pytest.mark.parametrize("pylock", [False, True])
def test_locked_system_uses_scanner_markers(tmp_path, monkeypatch, pylock):
    from pipenv.project import Project

    monkeypatch.chdir(tmp_path)
    (tmp_path / "Pipfile").write_text("[packages]\n")
    marker = "python_version >= '3.99'"
    if pylock:
        (tmp_path / "pylock.toml").write_text(f"""lock-version = "1.0"
created-by = "test"
[[packages]]
name = "six"
version = "1.11.0"
marker = "{marker}"
wheels = [{{name = "six-1.11.0-py3-none-any.whl", hashes = {{sha256 = "abc"}}}}]
""")
    else:
        entry = {"version": "==1.11.0", "markers": marker}
        (tmp_path / "Pipfile.lock").write_text(
            json.dumps({"_meta": {"sources": []}, "default": {"six": entry}})
        )
    project = Project(chdir=False)
    monkeypatch.setattr(audit, "project_python", lambda *a, **kw: "target-python")
    monkeypatch.setattr(audit, "is_pip_audit_installed", lambda *a, **kw: True)
    scanned = []

    def run(cmd, **kwargs):
        assert cmd[0] == "target-python"
        if "-r" not in cmd:
            return SimpleNamespace(stdout=json.dumps({"python_version": "3.99"}))
        scanned.extend(Path(cmd[cmd.index("-r") + 1]).read_text().splitlines())
        return SimpleNamespace(returncode=1)

    monkeypatch.setattr(audit.subprocess, "run", run)
    with pytest.raises(SystemExit) as exc:
        audit.do_audit(project, system=True, use_lockfile=True, quiet=True)
    assert exc.value.code == 1
    assert [line.split()[0] for line in scanned] == ["six==1.11.0"]


@pytest.mark.parametrize(
    ("categories", "expected"),
    [
        ("lint", [[]]),
        ("docs", [[]]),
        ("lint,docs", [[f"demo==1.0 --hash=sha256:{'0' * 64}"]]),
        ("lint,unknown", []),
    ],
)
def test_audit_primary_pylock_combined_groups(
    tmp_path, monkeypatch, capsys, categories, expected
):
    code, scanned, error = _audit_pylock(
        tmp_path,
        monkeypatch,
        capsys,
        categories,
        {"1.0": "'lint' in dependency_groups and 'docs' in dependency_groups"},
    )

    assert code == (0 if expected else 2)
    assert scanned == expected
    if not expected:
        assert "Unknown or invalid lock category: unknown" in error


@pytest.mark.parametrize(
    ("categories", "code", "expected", "message"),
    [
        ("lint,docs", 0, [[f"demo==1.0 --hash=sha256:{'0' * 64}"]], ""),
        ("lint", 2, [], "Package 'demo' has 2 entries"),
        ("lint,unknown", 2, [], "Unknown or invalid lock category: unknown"),
    ],
)
def test_audit_primary_pylock_converts_only_the_selection(
    tmp_path, monkeypatch, capsys, categories, code, expected, message
):
    result = _audit_pylock(
        tmp_path,
        monkeypatch,
        capsys,
        categories,
        {
            "1.0": "'lint' in dependency_groups",
            "2.0": "'lint' in dependency_groups and 'docs' not in dependency_groups",
        },
    )

    assert result[:2] == (code, expected)
    assert message in result[2]


def _audit_pylock(tmp_path, monkeypatch, capsys, categories, markers):
    """Audit ``demo`` locked once per marker; return exit code, scans and stderr."""
    from pipenv.cli import cli
    from pipenv.pep508checker import lookup

    monkeypatch.chdir(tmp_path)
    pipfile = tmp_path / "Pipfile"
    pipfile.write_text("[packages]\n[lint]\n[docs]\n[unknown]\n")
    monkeypatch.setenv("PIPENV_PIPFILE", str(pipfile))
    monkeypatch.setenv("PIPENV_DONT_LOAD_ENV", "1")
    entries = "".join(
        f"""
[[packages]]
name = "demo"
version = "{version}"
marker = "{marker}"

[[packages.wheels]]
url = "https://example.invalid/demo-{version}-py3-none-any.whl"
hashes = {{sha256 = "{"0" * 64}"}}
"""
        for version, marker in markers.items()
    )
    (tmp_path / "pylock.toml").write_text(
        'lock-version = "1.0"\ncreated-by = "test"\n'
        'dependency-groups = ["lint", "docs"]\n' + entries
    )
    monkeypatch.setattr(audit, "project_python", lambda *a, **kw: sys.executable)
    monkeypatch.setattr(audit, "is_pip_audit_installed", lambda *a, **kw: True)
    scanned = []

    def run(cmd, **kwargs):
        if "-I" in cmd:
            return SimpleNamespace(stdout=json.dumps(lookup))
        assert cmd[1:3] == ["-m", "pip_audit"]
        scanned.append(Path(cmd[cmd.index("-r") + 1]).read_text().splitlines())
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(audit.subprocess, "run", run)
    args = ["audit", "--system", "--locked", "--categories", categories]
    monkeypatch.setattr(sys, "argv", ["pipenv", *args])
    with pytest.raises(SystemExit) as exc:
        cli()

    return exc.value.code, scanned, capsys.readouterr().err


@pytest.fixture
def audit_pylock_extras(tmp_path, monkeypatch):
    from pipenv.project import Project

    monkeypatch.chdir(tmp_path)
    manifest = tmp_path / "pyproject.toml"
    manifest.write_text("""[project]
name = "demo"
version = "0.1"
dependencies = ["idna==3.10"]

[project.optional-dependencies]
cli = ["six>=1.16"]

[tool.pipenv]
lock_format = "pylock"
""")
    monkeypatch.setenv("PIPENV_PIPFILE", str(manifest))
    project = Project(chdir=False)
    path = tmp_path / "pylock.toml"
    path.write_text(f"""lock-version = "1.0"
created-by = "test"
extras = ["cli"]
default-groups = ["default"]

[tool.pipenv]
pipfile_hash = "{project.pipfile.calculate_hash()}"

[[packages]]
name = "idna"
version = "3.10"

[[packages]]
name = "six"
version = "1.16.0"
marker = "'cli' in extras and python_version >= '3.99'"
""")
    monkeypatch.setattr(audit, "project_python", lambda *a, **kw: sys.executable)
    monkeypatch.setattr(audit, "is_pip_audit_installed", lambda *a, **kw: True)
    return project, path


@pytest.mark.parametrize(
    ("categories", "expected"),
    [("", ["idna==3.10", "six==1.16.0"]), ("packages", ["idna==3.10"])],
)
def test_audit_primary_pylock_extras(
    monkeypatch, audit_pylock_extras, categories, expected
):
    project, _ = audit_pylock_extras
    scanned = []

    def run(cmd, **kwargs):
        if "-I" in cmd:
            return SimpleNamespace(stdout='{"python_version": "3.99"}')
        scanned.extend(Path(cmd[cmd.index("-r") + 1]).read_text().splitlines())
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(audit.subprocess, "run", run)
    with pytest.raises(SystemExit) as exc:
        audit.do_audit(
            project, system=True, use_lockfile=True, categories=categories, quiet=True
        )

    assert exc.value.code == 0
    assert scanned == expected


def test_audit_extra_conflicting_with_a_group(monkeypatch, audit_pylock_extras, capsys):
    project, path = audit_pylock_extras
    with path.open("a") as file:
        file.write("""
[[packages]]
name = "six"
version = "1.15.0"
marker = "'dev' in dependency_groups"
""")
    text = path.read_text()
    path.write_text(
        text.replace('extras = ["cli"]', 'extras = ["cli"]\ndependency-groups = ["dev"]')
    )
    probe = SimpleNamespace(stdout='{"python_version": "3.99"}')
    monkeypatch.setattr(audit.subprocess, "run", lambda *a, **kw: probe)
    with pytest.raises(SystemExit) as exc:
        audit.do_audit(project, system=True, use_lockfile=True, quiet=True)

    assert exc.value.code == 2
    error = " ".join(capsys.readouterr().err.split())
    assert "Conflicting locked versions of six" in error
    assert "That option leaves out extras." in error


@pytest.mark.parametrize("changed_on_disk", [False, True])
def test_audit_fix_scans_candidate_extras(
    monkeypatch, audit_pylock_extras, capsys, changed_on_disk
):
    from pipenv.routines import lock

    project, path = audit_pylock_extras
    original = path.read_text()
    updated = original.replace('version = "1.16.0"', 'version = "1.16.1"')
    candidate_version = "1.17.0" if changed_on_disk else "1.16.0"

    def do_lock(project, ctx):
        project.lockfile.remember_extras_data(
            {"cli": {"six": {"version": f"=={candidate_version}"}}}
        )
        default = {} if changed_on_disk else {"idna": {"version": "==3.10"}}
        return {"default": default, "develop": {}}

    scanned = []

    def run(cmd, **kwargs):
        if "-I" in cmd:
            return SimpleNamespace(stdout='{"python_version": "3.99"}')
        pins = Path(cmd[cmd.index("-r") + 1]).read_text().splitlines()
        scanned.append(pins)
        vulnerable = "six==1.16.0" in pins
        if len(scanned) == 1:
            dependencies = (
                [{"name": "six", "vulns": [{"id": "TEST-1"}]}] if vulnerable else []
            )
            return SimpleNamespace(
                returncode=int(vulnerable),
                stdout=json.dumps({"dependencies": dependencies}),
            )
        if changed_on_disk:
            path.write_text(updated)
        return SimpleNamespace(returncode=int(vulnerable))

    monkeypatch.setattr(lock, "do_lock", do_lock)
    monkeypatch.setattr(audit.subprocess, "run", run)
    with pytest.raises(SystemExit) as exc:
        audit.do_audit(
            project, system=True, use_lockfile=True, fix=True, quiet=True, verbose=True
        )

    candidate_pins = [] if changed_on_disk else ["idna==3.10"]
    assert scanned == [
        ["idna==3.10", "six==1.16.0"],
        [*candidate_pins, f"six=={candidate_version}"],
    ]
    assert exc.value.code == 1
    assert path.read_text() == (updated if changed_on_disk else original)
    stderr = capsys.readouterr().err
    if changed_on_disk:
        assert "six ==1.16.0 -> ==1.17.0" in stderr
        assert "Project changed during the audit" in stderr
    else:
        assert "Candidate audit failed" in stderr
