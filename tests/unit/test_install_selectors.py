"""Tests for the T12 ``--group`` / ``--optional`` selectors.

Covers ``install`` / ``uninstall`` / ``upgrade`` against pyproject.toml-
backed projects (edits land in ``[dependency-groups]`` /
``[project.optional-dependencies]``), the Pipfile-backed refusal, the
mutual-exclusion rules and the lock-freshness behaviour (the manifest
edit is picked up by ``handle_lockfile``'s hash comparison).

CLI-level tests mock out the network/venv-touching machinery and let
the real manifest-edit path run.
"""

import re
import sys

import pytest

from pipenv.cli import cli
from pipenv.exceptions import DeployException
from pipenv.project import Project
from pipenv.routines.context import RoutineContext
from pipenv.routines.install import handle_lockfile, handle_new_packages
from pipenv.routines.update import upgrade

LIB_MANIFEST = """\
[project]
name = "demo"
version = "0.1.0"
dependencies = [
    "click>=8",
]
"""

LIB_GROUP_MANIFEST = """\
[project]
name = "demo"
version = "0.1.0"
dependencies = [
    "click>=8",
]

[dependency-groups]
test = [
    "pytest>=7",
]
"""

LIB_OPTIONAL_MANIFEST = """\
[project]
name = "demo"
version = "0.1.0"
dependencies = [
    "click>=8",
]
"""

APP_MANIFEST = """\
[dependency-groups]
app = [
    "click>=8",
]
"""

DYNAMIC_MANIFEST = """\
[project]
name = "demo"
version = "0.1.0"
dynamic = ["dependencies"]
"""

PIPFILE = """\
[[source]]
url = "https://pypi.org/simple"
verify_ssl = true
name = "pypi"

[packages]
requests = "*"
"""


def _run_cli(monkeypatch, argv):
    monkeypatch.setattr(sys, "argv", ["pipenv", *argv])
    with pytest.raises(SystemExit) as excinfo:
        cli()
    return excinfo.value.code


def _mock_install_pipeline(monkeypatch):
    """Keep the manifest edit; stub out venv/lock machinery."""
    monkeypatch.setattr("pipenv.routines.install.ensure_project", lambda *a, **k: None)
    monkeypatch.setattr("pipenv.routines.install.do_init", lambda *a, **k: None)
    monkeypatch.setattr(
        "pipenv.routines.install.do_install_dependencies", lambda *a, **k: None
    )


def _mock_uninstall_pipeline(monkeypatch):
    monkeypatch.setattr("pipenv.routines.uninstall.ensure_project", lambda *a, **k: None)
    monkeypatch.setattr(
        "pipenv.routines.uninstall._uninstall_from_environment",
        lambda *a, **k: True,
    )


def _mock_upgrade_pipeline(monkeypatch):
    monkeypatch.setattr(
        "pipenv.routines.update.get_reverse_dependencies", lambda project: {}
    )
    monkeypatch.setattr("pipenv.routines.update.venv_resolve_deps", lambda *a, **k: {})


@pytest.fixture
def pyproject_dir(tmp_path, monkeypatch):
    (tmp_path / "pyproject.toml").write_text(LIB_MANIFEST, encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    return tmp_path


def test_install_group_writes_dependency_group(tmp_path, monkeypatch, capsys):
    (tmp_path / "pyproject.toml").write_text(LIB_GROUP_MANIFEST, encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    _mock_install_pipeline(monkeypatch)

    code = _run_cli(
        monkeypatch,
        ["install", "--group", "test", "pytest>=8", "--skip-lock"],
    )

    assert code == 0
    text = (tmp_path / "pyproject.toml").read_text(encoding="utf-8")
    assert "pytest>=8" in text
    assert "[dependency-groups]" in text
    test_section = text.split("[dependency-groups]", 1)[1]
    assert "test" in test_section
    assert "pytest>=8" in test_section
    # The default dependency table must not gain the requirement.
    project_section = re.search(r"(?ms)^\[project\].*?(?=^\[|\Z)", text).group(0)
    assert "pytest" not in project_section
    # No lock file is created (--skip-lock and everything stubbed).
    assert not (tmp_path / "Pipfile.lock").exists()
    assert not (tmp_path / "pylock.toml").exists()


def test_install_optional_writes_optional_dependencies(pyproject_dir, monkeypatch):
    _mock_install_pipeline(monkeypatch)

    code = _run_cli(
        monkeypatch,
        ["install", "--optional", "postgres", "psycopg>=3", "--skip-lock"],
    )

    assert code == 0
    text = (pyproject_dir / "pyproject.toml").read_text(encoding="utf-8")
    assert "[project.optional-dependencies]" in text
    assert "postgres" in text
    assert "psycopg>=3" in text


def test_install_group_and_optional_together_exits_2(pyproject_dir, monkeypatch, capsys):
    _mock_install_pipeline(monkeypatch)

    code = _run_cli(
        monkeypatch,
        [
            "install",
            "--group",
            "test",
            "--optional",
            "postgres",
            "psycopg",
            "--skip-lock",
        ],
    )

    assert code == 2
    err = capsys.readouterr().err
    assert "--group" in err and "--optional" in err


def test_install_group_and_dev_exits_2(pyproject_dir, monkeypatch, capsys):
    _mock_install_pipeline(monkeypatch)

    code = _run_cli(
        monkeypatch,
        ["install", "--dev", "--group", "test", "pytest", "--skip-lock"],
    )

    assert code == 2
    assert "--dev is a Pipfile-era flag; use --group dev" in capsys.readouterr().err


def test_install_group_opt_without_pipfile_backed_project_exits_2(
    tmp_path, monkeypatch, capsys
):
    (tmp_path / "Pipfile").write_text(PIPFILE, encoding="utf-8")
    monkeypatch.chdir(tmp_path)

    code = _run_cli(monkeypatch, ["install", "--group", "test", "pytest", "--skip-lock"])

    assert code == 2
    assert "pyproject.toml-backed" in capsys.readouterr().err


def test_uninstall_group_removes_requirement(tmp_path, monkeypatch):
    (tmp_path / "pyproject.toml").write_text(LIB_GROUP_MANIFEST, encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    _mock_uninstall_pipeline(monkeypatch)

    code = _run_cli(monkeypatch, ["uninstall", "--group", "test", "pytest"])

    assert code == 0
    text = (tmp_path / "pyproject.toml").read_text(encoding="utf-8")
    assert "pytest" not in text
    assert "click>=8" in text


@pytest.mark.parametrize("options", [[], ["--skip-lock"]])
def test_uninstall_removes_package_override(tmp_path, monkeypatch, options):
    manifest = """\
[project]
name = "demo"
version = "0.1.0"
dependencies = ["Demo_Pkg==1.0", "idna"]

[tool.pipenv.overrides.packages.Demo_Pkg]
no_binary = true

[tool.pipenv.overrides.packages.idna]
no_binary = true

[tool.pipenv.overrides.packages.local]
path = "./local"
"""
    (tmp_path / "pyproject.toml").write_text(manifest, encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    _mock_uninstall_pipeline(monkeypatch)

    assert _run_cli(monkeypatch, ["uninstall", *options, "demo-pkg"]) == 0
    assert Project().pipfile.get_section("packages") == {
        "idna": {"version": "*", "no_binary": True},
        "local": {"path": "./local"},
    }


@pytest.mark.parametrize(
    "options, removed",
    [
        (["--group", "dev"], "dev-packages"),
        (["--group", "docs"], "docs"),
        (["--optional", "docs"], None),
    ],
)
def test_uninstall_scopes_overrides(tmp_path, monkeypatch, options, removed):
    manifest = (
        LIB_MANIFEST
        + """\
[dependency-groups]
dev = ["click"]
docs = ["click"]

[project.optional-dependencies]
docs = ["click"]

[tool.pipenv.overrides]
packages = {click = {no_binary = true}}
dev-packages = {click = {no_binary = true}}
docs = {click = {no_binary = true}}
"""
    )
    (tmp_path / "pyproject.toml").write_text(manifest, encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    _mock_uninstall_pipeline(monkeypatch)

    assert _run_cli(monkeypatch, ["uninstall", *options, "click"]) == 0
    sections = Project().pipfile.parsed
    for category in ("packages", "dev-packages", "docs"):
        if category == removed:
            assert "click" not in sections[category]
        else:
            assert sections[category]["click"]["no_binary"] is True


def test_uninstall_group_and_extras_exits_2(tmp_path, monkeypatch, capsys):
    (tmp_path / "pyproject.toml").write_text(LIB_GROUP_MANIFEST, encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    _mock_uninstall_pipeline(monkeypatch)

    code = _run_cli(
        monkeypatch,
        ["uninstall", "--group", "test", "--extras", "secure", "pytest"],
    )

    assert code == 2
    err = capsys.readouterr().err
    assert "--group" in err and "--extras" in err


def test_uninstall_optional_removes_from_optional_table(tmp_path, monkeypatch):
    (tmp_path / "pyproject.toml").write_text(LIB_GROUP_MANIFEST, encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    _mock_uninstall_pipeline(monkeypatch)

    # psycopg lives in [project.optional-dependencies].postgres, not in the
    # test group, so removing it here reports "not found" but must not error.
    code = _run_cli(monkeypatch, ["uninstall", "--optional", "postgres", "pytest"])
    assert code == 0


def test_upgrade_group_replaces_specifier(tmp_path, monkeypatch):
    (tmp_path / "pyproject.toml").write_text(LIB_GROUP_MANIFEST, encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    _mock_upgrade_pipeline(monkeypatch)

    project = Project(chdir=False)
    monkeypatch.setattr(project.lockfile, "write", lambda data: None)
    upgrade(project, packages=["pytest>=8"], groups=["test"])

    text = (tmp_path / "pyproject.toml").read_text(encoding="utf-8")
    assert "pytest>=8" in text
    assert "pytest>=7" not in text


def test_upgrade_bare_name_keeps_specifier(tmp_path, monkeypatch):
    (tmp_path / "pyproject.toml").write_text(LIB_GROUP_MANIFEST, encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    _mock_upgrade_pipeline(monkeypatch)

    project = Project(chdir=False)
    monkeypatch.setattr(project.lockfile, "write", lambda data: None)
    upgrade(project, packages=["pytest"], groups=["test"])

    text = (tmp_path / "pyproject.toml").read_text(encoding="utf-8")
    assert "pytest>=7" in text


def test_upgrade_group_and_optional_together_exits_2(tmp_path, monkeypatch, capsys):
    (tmp_path / "pyproject.toml").write_text(LIB_GROUP_MANIFEST, encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    _mock_upgrade_pipeline(monkeypatch)

    code = _run_cli(
        monkeypatch,
        ["upgrade", "--group", "test", "--optional", "postgres", "pytest"],
    )

    assert code == 2
    err = capsys.readouterr().err
    assert "--group" in err and "--optional" in err


def test_dynamic_dependencies_refusal_exits_2(tmp_path, monkeypatch, capsys):
    (tmp_path / "pyproject.toml").write_text(DYNAMIC_MANIFEST, encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    _mock_install_pipeline(monkeypatch)

    code = _run_cli(monkeypatch, ["install", "pytest", "--skip-lock"])

    assert code == 2
    assert "dynamic" in capsys.readouterr().err


def test_application_manifest_default_install_goes_to_app_group(tmp_path, monkeypatch):
    (tmp_path / "pyproject.toml").write_text(APP_MANIFEST, encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    _mock_install_pipeline(monkeypatch)

    code = _run_cli(monkeypatch, ["install", "requests>=2", "--skip-lock"])

    assert code == 0
    text = (tmp_path / "pyproject.toml").read_text(encoding="utf-8")
    assert "requests>=2" in text
    assert "[project]" not in text
    app_section = text.split("[dependency-groups]", 1)[1]
    assert "app" in app_section


def test_install_dev_flag_routes_to_dev_group(tmp_path, monkeypatch):
    (tmp_path / "pyproject.toml").write_text(LIB_MANIFEST, encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    _mock_install_pipeline(monkeypatch)

    code = _run_cli(monkeypatch, ["install", "--dev", "pytest>=8", "--skip-lock"])

    assert code == 0
    text = (tmp_path / "pyproject.toml").read_text(encoding="utf-8")
    assert "pytest>=8" in text
    assert "dev" in text


def test_manifest_edit_changes_pylock_hash(tmp_path, monkeypatch):
    """A --group install invalidates the hash recorded in pylock.toml."""
    (tmp_path / "pyproject.toml").write_text(LIB_GROUP_MANIFEST, encoding="utf-8")
    monkeypatch.chdir(tmp_path)

    project = Project(chdir=False)
    old_hash = project.pipfile.calculate_hash()
    (tmp_path / "pylock.toml").write_text(
        "lock-version = '1.0'\n"
        "created-by = 'pipenv'\n\n"
        "[[packages]]\nname = 'click'\nversion = '8.1.0'\n\n"
        "[tool.pipenv]\n"
        "generated_from = 'pyproject.toml'\n"
        f"pipfile_hash = '{old_hash}'\n",
        encoding="utf-8",
    )

    fresh_project = Project(chdir=False)
    assert fresh_project.lockfile.pylock_pipfile_hash == old_hash

    ctx = RoutineContext.from_cli(
        packages=("pytest>=9",), groups=("test",), skip_lock=True
    )
    handle_new_packages(fresh_project, ctx, perform_upgrades=False)

    after = Project(chdir=False)
    assert after.lockfile.pylock_pipfile_hash == old_hash
    assert after.pipfile.calculate_hash() != old_hash

    # The deploy-style check in handle_lockfile now fails.
    deploy_ctx = RoutineContext.from_cli(deploy=True)
    with pytest.raises(DeployException):
        handle_lockfile(after, deploy_ctx)


def test_uninstall_optional_actually_removes_entry(tmp_path, monkeypatch):
    manifest = """\
[project]
name = "demo"
version = "0.1.0"

[project.optional-dependencies]
postgres = [
    "psycopg>=3",
]
"""
    (tmp_path / "pyproject.toml").write_text(manifest, encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    _mock_uninstall_pipeline(monkeypatch)

    code = _run_cli(monkeypatch, ["uninstall", "--optional", "postgres", "psycopg"])

    assert code == 0
    text = (tmp_path / "pyproject.toml").read_text(encoding="utf-8")
    assert "psycopg" not in text


def test_editable_install_refused_cleanly(tmp_path, monkeypatch, capsys):
    (tmp_path / "pyproject.toml").write_text(LIB_MANIFEST, encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    _mock_install_pipeline(monkeypatch)

    code = _run_cli(monkeypatch, ["install", "-e", ".", "--skip-lock"])

    assert code == 2
    assert "pyproject.toml" in capsys.readouterr().err


def test_install_group_does_not_duplicate_into_project_deps(tmp_path, monkeypatch):
    """Full pipeline (no --skip-lock): the follow-up upgrade pass must not
    re-add the requirement to [project] when the edit already landed in the
    group."""
    (tmp_path / "pyproject.toml").write_text(LIB_MANIFEST, encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    _mock_install_pipeline(monkeypatch)
    _mock_upgrade_pipeline(monkeypatch)

    code = _run_cli(monkeypatch, ["install", "--group", "test", "pytest>=8"])

    assert code == 0
    text = (tmp_path / "pyproject.toml").read_text(encoding="utf-8")
    project_section = re.search(r"(?ms)^\[project\].*?(?=^\[|\Z)", text).group(0)
    assert "pytest" not in project_section
    assert text.count("pytest") == 1
    assert "pytest>=8" in text


def test_install_default_target_is_project_dependencies(tmp_path, monkeypatch):
    (tmp_path / "pyproject.toml").write_text(LIB_MANIFEST, encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    _mock_install_pipeline(monkeypatch)
    _mock_upgrade_pipeline(monkeypatch)

    code = _run_cli(monkeypatch, ["install", "requests>=2"])

    assert code == 0
    text = (tmp_path / "pyproject.toml").read_text(encoding="utf-8")
    project_section = re.search(r"(?ms)^\[project\].*?(?=^\[|\Z)", text).group(0)
    assert "requests>=2" in project_section
    assert text.count("requests>=2") == 1


def test_install_group_and_extras_exits_2(pyproject_dir, monkeypatch, capsys):
    _mock_install_pipeline(monkeypatch)

    code = _run_cli(
        monkeypatch,
        [
            "install",
            "--group",
            "test",
            "--extras",
            "postgres",
            "pytest",
            "--skip-lock",
        ],
    )

    assert code == 2
    err = capsys.readouterr().err
    assert "--group" in err and "--extras" in err


def test_uninstall_dev_only_edits_dev_group(tmp_path, monkeypatch):
    path = tmp_path / "pyproject.toml"
    path.write_text(LIB_GROUP_MANIFEST.replace("test =", "dev ="), encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    _mock_uninstall_pipeline(monkeypatch)
    assert _run_cli(monkeypatch, ["uninstall", "--dev", "pytest"]) == 0
    assert "pytest" not in path.read_text()
    assert "click>=8" in path.read_text()


def test_uninstall_missing_group_leaves_environment_alone(tmp_path, monkeypatch):
    path = tmp_path / "pyproject.toml"
    path.write_text(LIB_GROUP_MANIFEST, encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    _mock_uninstall_pipeline(monkeypatch)
    monkeypatch.setattr(
        "pipenv.routines.uninstall._uninstall_from_environment",
        lambda *a, **kw: pytest.fail("uninstalled a package outside the target"),
    )
    assert _run_cli(monkeypatch, ["uninstall", "--group", "missing", "click"]) == 0
    assert path.read_text() == LIB_GROUP_MANIFEST


def test_uninstall_rolls_back_failed_relock(tmp_path, monkeypatch):
    path = tmp_path / "pyproject.toml"
    path.write_bytes(LIB_MANIFEST.encode())
    lock = tmp_path / "pylock.toml"
    original = b'lock-version = "1.0"\n'
    lock.write_bytes(original)
    monkeypatch.chdir(tmp_path)
    _mock_uninstall_pipeline(monkeypatch)

    def fail_lock(project, ctx):
        assert "click" not in path.read_text()
        lock.write_bytes(b"partial")
        raise SystemExit(1)

    monkeypatch.setattr("pipenv.routines.uninstall.do_lock", fail_lock)
    assert _run_cli(monkeypatch, ["uninstall", "click"]) == 1
    assert path.read_bytes() == LIB_MANIFEST.encode()
    assert lock.read_bytes() == original
    assert _run_cli(monkeypatch, ["uninstall", "--skip-lock", "click"]) == 0
    assert "click" not in path.read_text()
    assert lock.read_bytes() == original
