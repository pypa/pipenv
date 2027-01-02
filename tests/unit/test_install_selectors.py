"""Tests for the T12 ``--group`` / ``--optional`` selectors.

Covers ``install`` / ``uninstall`` / ``upgrade`` against pyproject.toml-
backed projects (edits land in ``[dependency-groups]`` /
``[project.optional-dependencies]``), the Pipfile-backed refusal, the
mutual-exclusion rules and the lock-freshness behaviour (the manifest
edit is picked up by ``handle_lockfile``'s hash comparison).

CLI-level tests mock out the network/venv-touching machinery and let
the real manifest-edit path run.
"""

import contextlib
import json
import re
import sys
import tomllib
from types import SimpleNamespace

import pytest

from pipenv.cli import cli
from pipenv.exceptions import DeployException, InstallError, PipenvUsageError
from pipenv.patched.pip._internal.commands import create_command
from pipenv.patched.pip._internal.exceptions import InstallationError
from pipenv.patched.pip._vendor.rich.console import Console
from pipenv.project import Project
from pipenv.routines.context import RoutineContext
from pipenv.routines.install import handle_lockfile, handle_new_packages
from pipenv.routines.update import upgrade
from pipenv.utils.pip import get_pip_args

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
    monkeypatch.setattr("pipenv.routines.update.do_lock", lambda *a, **k: None)
    monkeypatch.setattr("pipenv.routines.update.do_sync", lambda *a, **k: None)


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


@pytest.mark.parametrize("editables", [[], ["-e", "."]], ids=["package", "mixed"])
def test_install_optional_writes_optional_dependencies(
    pyproject_dir, monkeypatch, editables
):
    _mock_install_pipeline(monkeypatch)
    installed = []
    monkeypatch.setattr(
        "pipenv.routines.install.batch_install_iteration",
        lambda project, ctx, deps, *args, editable_project: installed.append(
            editable_project
        ),
    )

    code = _run_cli(
        monkeypatch,
        ["install", "--optional", "postgres", "psycopg>=3", *editables, "--skip-lock"],
    )

    assert code == 0
    text = (pyproject_dir / "pyproject.toml").read_text(encoding="utf-8")
    assert "[project.optional-dependencies]" in text
    assert "postgres" in text
    assert "psycopg>=3" in text
    assert installed == ([pyproject_dir.resolve().as_uri()] if editables else [])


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


@pytest.mark.parametrize("command", ["install", "upgrade"])
@pytest.mark.parametrize(("index", "expected"), [("private", 2), ("pypi", 0)])
def test_index_of_an_optional_dependency(
    tmp_path, monkeypatch, capsys, command, index, expected
):
    """Overrides do not support optional dependencies, so don't ignore the index."""
    manifest = tmp_path / "pyproject.toml"
    text = LIB_MANIFEST + "".join(
        f'\n[[tool.pipenv.source]]\nname = "{name}"\n'
        f'url = "https://{name}.example.org/simple"\nverify_ssl = true\n'
        for name in ("pypi", "private")
    )
    manifest.write_text(text, encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    _mock_install_pipeline(monkeypatch)
    _mock_upgrade_pipeline(monkeypatch)

    argv = [command, "--optional", "web", "six", "--index", index]
    if command == "install":
        argv.append("--skip-lock")
    if expected:
        assert _run_cli(monkeypatch, argv) == expected
        assert "optional dependencies" in capsys.readouterr().err.replace("\n", " ")
        assert manifest.read_text(encoding="utf-8") == text
    else:
        monkeypatch.setattr(sys, "argv", ["pipenv", *argv])
        # Only some commands exit explicitly after success.
        with contextlib.suppress(SystemExit):
            cli()
        assert "six" in manifest.read_text(encoding="utf-8")
        assert "overrides" not in manifest.read_text(encoding="utf-8")


@pytest.mark.parametrize("command", ["install", "upgrade"])
def test_default_index_replaces_a_recorded_one(tmp_path, monkeypatch, command):
    manifest = tmp_path / "pyproject.toml"
    text = LIB_GROUP_MANIFEST + "".join(
        f'\n[[tool.pipenv.source]]\nname = "{name}"\n'
        f'url = "https://{name}.example.org/simple"\nverify_ssl = true\n'
        for name in ("pypi", "private")
    )
    overrides = '\n[tool.pipenv.overrides.test]\npytest = {index = "private"}\n'
    manifest.write_text(text + overrides, encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    _mock_install_pipeline(monkeypatch)
    _mock_upgrade_pipeline(monkeypatch)

    argv = ["pipenv", command, "--group", "test", "pytest", "--index", "pypi"]
    if command == "install":
        argv.append("--skip-lock")
    monkeypatch.setattr(sys, "argv", argv)
    with contextlib.suppress(SystemExit):
        cli()
    assert 'pytest = {index = "pypi"}' in manifest.read_text(encoding="utf-8")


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


@pytest.mark.parametrize("path", [".", "./", "absolute"])
def test_install_editable_project(pyproject_dir, monkeypatch, path):
    _mock_install_pipeline(monkeypatch)
    installed = []

    def install(
        project, ctx, deps, sources, procs, requirements_dir, *, editable_project
    ):
        assert ctx.execution_options.no_deps
        assert not ctx.package_selection.package_args
        assert not deps
        installed.append(editable_project)

    monkeypatch.setattr("pipenv.routines.install.batch_install_iteration", install)
    if path == "absolute":
        path = str(pyproject_dir)
    assert _run_cli(monkeypatch, ["install", "-e", path, "--skip-lock"]) == 0
    assert installed == [pyproject_dir.resolve().as_uri()]
    assert (pyproject_dir / "pyproject.toml").read_text(encoding="utf-8") == LIB_MANIFEST


@pytest.mark.parametrize(
    "extra_pip_args",
    [
        ["--no-binary", "idna", "--no-binary", "toml"],
        ["--config-settings", "mode=first", "--config-settings", "mode=second"],
        ["--find-links", "example.org", "--trusted-host", "example.org"],
    ],
    ids=["no-binary", "config-settings", "repeated-value"],
)
def test_get_pip_args_preserves_extra_pip_args(extra_pip_args):
    project = SimpleNamespace(settings={})
    expected = ["--no-input", *extra_pip_args]

    assert get_pip_args(project, extra_pip_args=extra_pip_args) == expected


def test_get_pip_args_repeated_no_binary_has_no_positional_args():
    project = SimpleNamespace(settings={})
    extra_pip_args = ["--no-binary", "idna", "--no-binary", "toml"]
    pip_args = get_pip_args(project, extra_pip_args=extra_pip_args)

    options, args = create_command("install", isolated=True).parse_args(pip_args)

    assert args == []
    assert {"idna", "toml"} <= options.format_control.no_binary


def test_editable_project_installs_default_and_group_with_build_settings(
    pyproject_dir, monkeypatch
):
    (pyproject_dir / "pyproject.toml").write_text(LIB_GROUP_MANIFEST, encoding="utf-8")
    _mock_install_pipeline(monkeypatch)
    categories = []
    pip_args = []

    monkeypatch.setattr(
        "pipenv.routines.install.do_install_dependencies",
        lambda project, ctx, requirements_dir: categories.extend(
            ctx.package_selection.categories
        ),
    )

    def install(project, *, extra_pip_args, **kwargs):
        pip_args.extend(get_pip_args(project, extra_pip_args=extra_pip_args))
        return []

    monkeypatch.setattr("pipenv.routines.install.pip_install_deps", install)
    assert (
        _run_cli(
            monkeypatch,
            [
                "install",
                "-e",
                ".",
                "--group",
                "test",
                "--skip-lock",
                "--config-settings",
                "a=1",
                "--config-settings",
                "b=2",
            ],
        )
        == 0
    )
    assert categories == ["packages", "test"]
    assert [arg for arg in pip_args if arg.startswith("--config-settings")] == [
        "--config-settings=a=1",
        "--config-settings=b=2",
    ]


@pytest.mark.parametrize(
    "via_extra_pip_args", [False, True], ids=["direct", "passthrough"]
)
def test_editable_backend_receives_config_settings(
    pyproject_dir, monkeypatch, capsys, via_extra_pip_args
):
    _mock_install_pipeline(monkeypatch)
    monkeypatch.setenv("PIPENV_PYTHON", sys.executable)
    monkeypatch.setenv("PIPENV_TEST_SETTING", "expanded")
    (pyproject_dir / "pyproject.toml").write_text(
        LIB_MANIFEST
        + """
[build-system]
requires = []
build-backend = "backend"
backend-path = ["."]
""",
        encoding="utf-8",
    )
    (pyproject_dir / "backend.py").write_text(
        r"""
import json
from pathlib import Path
from zipfile import ZipFile

def build_editable(wheel_directory, config_settings=None, metadata_directory=None):
    Path(__file__).with_name("settings.json").write_text(
        json.dumps(config_settings), encoding="utf-8"
    )
    name = "demo-0.1.0-py3-none-any.whl"
    with ZipFile(Path(wheel_directory) / name, "w") as wheel:
        wheel.writestr("demo-0.1.0.dist-info/METADATA",
                       "Metadata-Version: 2.1\nName: demo\nVersion: 0.1.0\n")
        wheel.writestr("demo-0.1.0.dist-info/WHEEL",
                       "Wheel-Version: 1.0\nTag: py3-none-any\n")
        wheel.writestr("demo-0.1.0.dist-info/RECORD", "")
    return name
""",
        encoding="utf-8",
    )
    passthrough = ["--no-index", "--no-build-isolation", "--target", "installed"]
    if via_extra_pip_args:
        literal = "value"
        passthrough += ["--config-settings", "mode=first"]
        passthrough += [f"--config-settings=literal={literal}"]
        passthrough += ["--config-settings", "mode=second"]
        passthrough += ["--config-settings=mode=first"]
        settings = []
    else:
        # pip would read " #" and "${...}" in a requirements file differently.
        literal = r"""two words 'single' "double" \ # ${PIPENV_TEST_SETTING}"""
        settings = ["--config-settings", "mode=first"]
        settings += [f"--config-settings=literal={literal}"]
        settings += ["--config-settings", "mode=second"]
        settings += ["--config-settings=mode=first"]

    args = ["install", "-e", ".", "--skip-lock", "--system", "--verbose"]
    args += [f"--extra-pip-args={' '.join(passthrough)}", *settings]
    assert _run_cli(monkeypatch, args) == 0
    assert json.loads((pyproject_dir / "settings.json").read_text(encoding="utf-8")) == {
        "mode": ["first", "second", "first"],
        "literal": literal,
    }
    assert "Install Phase: Editable Requirements" in capsys.readouterr().err


def test_editable_project_alone_refuses_optional_before_setup(pyproject_dir, monkeypatch):
    monkeypatch.setattr(
        "pipenv.routines.install.ensure_project",
        lambda *args, **kwargs: pytest.fail("set up the project before refusing"),
    )
    with pytest.raises(PipenvUsageError, match=r"Use --extras postgres"):
        _run_cli(monkeypatch, ["install", "-e", ".", "--optional", "postgres"])


@pytest.mark.parametrize(
    "explicit_manifest", [False, True], ids=["discovered", "override"]
)
def test_editable_project_reports_invalid_manifest(
    pyproject_dir, monkeypatch, explicit_manifest
):
    manifest = pyproject_dir / "pyproject.toml"
    manifest.write_text("[project\n", encoding="utf-8")
    if explicit_manifest:
        monkeypatch.setenv("PIPENV_PIPFILE", str(manifest))

    with pytest.raises(PipenvUsageError, match=r"Invalid .*pyproject\.toml:"):
        _run_cli(monkeypatch, ["install", "-e", "."])


@pytest.mark.parametrize(
    ("path", "displayed"), [("./other", "./other"), (".[extra]", ".")]
)
def test_other_editable_paths_refused_cleanly(
    pyproject_dir, monkeypatch, capsys, path, displayed
):
    _mock_install_pipeline(monkeypatch)
    plain = Console(width=80, stderr=True, color_system=None)
    monkeypatch.setattr("pipenv.routines.install.err", plain)
    # Inside a virtualenv, pipenv prints a notice before the error.
    monkeypatch.setenv("PIPENV_IGNORE_VIRTUALENVS", "1")
    (pyproject_dir / "other").mkdir()

    code = _run_cli(monkeypatch, ["install", "-e", path, "--skip-lock"])
    assert code == 2
    output = " ".join(capsys.readouterr().err.split())
    assert output == (
        f"Cannot record '-e {displayed}' in pyproject.toml: "
        f"Expected package name at the start of dependency specifier {displayed} ^. "
        "Pass a PEP 508 requirement such as 'name>=1.0' or "
        "'name @ https://...'."
    )


def test_unrelated_invalid_requirement_refused(pyproject_dir, monkeypatch):
    _mock_install_pipeline(monkeypatch)
    with pytest.raises(InstallationError) as exc:
        _run_cli(monkeypatch, ["install", "???", "-e", ".", "--skip-lock"])
    assert str(exc.value).splitlines()[0] == (
        "Invalid requirement: '???': Expected package name at the start of dependency specifier"
    )


def test_mixed_editable_project_install_rolls_back_on_pip_failure(
    pyproject_dir, monkeypatch, capsys
):
    _mock_install_pipeline(monkeypatch)
    manifest = pyproject_dir / "pyproject.toml"
    index_url = "https://example.invalid/simple"

    def install(command, **kwargs):
        assert "six" in manifest.read_text(encoding="utf-8")
        assert "--no-deps" in command
        assert "--no-build-isolation" in command
        assert command[command.index("-i") + 1] == index_url
        assert kwargs["env"]["PIP_INDEX_URL"] == index_url
        return SimpleNamespace(returncode=1, stdout="", stderr="editable build failed")

    monkeypatch.setattr("pipenv.utils.pip.project_python", lambda *a, **k: sys.executable)
    monkeypatch.setattr("pipenv.utils.pip.subprocess_run", install)
    with pytest.raises(InstallError) as exc:
        _run_cli(
            monkeypatch,
            [
                "install",
                "six",
                "-e",
                ".",
                "--skip-lock",
                "--index",
                index_url,
                "--extra-pip-args=--no-build-isolation",
            ],
        )
    exc.value.show()
    output = capsys.readouterr().err
    assert "editable build failed" in output
    assert f"-e {pyproject_dir.resolve().as_uri()}" in str(exc.value)
    assert manifest.read_text(encoding="utf-8") == LIB_MANIFEST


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


@pytest.mark.parametrize(
    ("command", "category_args", "group", "env_category"),
    [
        ("install", ["--categories", "docs"], "docs", None),
        ("upgrade", ["--categories", "docs"], "docs", None),
        ("update", ["--categories", "docs"], "docs", None),
        ("uninstall", ["--categories", "docs"], "docs", None),
        ("install", ["--categories", "dev-packages"], "dev", None),
        ("install", ["--categories", "develop"], "dev", None),
        ("update", ["--categories", "dev"], "dev", None),
        ("install", ["--categories", "packages"], None, None),
        ("install", ["--categories", "packages docs"], None, None),
        ("install", ["--all"], None, None),
        ("install", ["--dev", "--categories", "docs"], "dev", None),
        ("install", ["--extras", "web", "--categories", "docs"], "docs", None),
        ("update", [], "docs", "docs"),
    ],
)
def test_named_category_edit(
    pyproject_dir, monkeypatch, command, category_args, group, env_category
):
    path = pyproject_dir / "pyproject.toml"
    removing = command == "uninstall"
    docs = '["six>=1"]' if removing else "[]"
    path.write_text(
        LIB_MANIFEST + "\n[project.optional-dependencies]\nweb = []\n"
        f"\n[dependency-groups]\ndocs = {docs}\ndev = []\n"
    )
    _mock_install_pipeline(monkeypatch)
    _mock_upgrade_pipeline(monkeypatch)
    _mock_uninstall_pipeline(monkeypatch)
    monkeypatch.setattr("pipenv.utils.project.ensure_project", lambda *a, **k: None)
    monkeypatch.setattr("pipenv.routines.update.ensure_project", lambda *a, **k: None)
    if env_category:
        monkeypatch.setenv("PIPENV_DEFAULT_CATEGORIES", env_category)
    resolved = []
    installed = []
    monkeypatch.setattr(
        "pipenv.routines.update.venv_resolve_deps",
        lambda *a, pipfile_category, **k: resolved.append(pipfile_category) or {},
    )

    def record_install(project, ctx, *args):
        installed.append(tuple(ctx.package_selection.categories))

    monkeypatch.setattr("pipenv.routines.update.do_sync", record_install)
    monkeypatch.setattr("pipenv.routines.install.do_install_dependencies", record_install)

    package = "six" if removing else "six>=1"
    argv = [command, *category_args, package]
    if command in ("upgrade", "update"):
        monkeypatch.setattr(sys, "argv", ["pipenv", *argv])
        assert cli() == 0
    else:
        assert _run_cli(monkeypatch, argv) == 0
    data = tomllib.loads(path.read_text())
    assert data["project"]["dependencies"] == (
        ["click>=8", "six>=1"] if group is None else ["click>=8"]
    )
    assert data["dependency-groups"] == {
        name: ["six>=1"] if group == name and not removing else []
        for name in ("docs", "dev")
    }
    if group and not removing and "--dev" not in category_args:
        category = "dev-packages" if group == "dev" else group
        assert resolved == [category]
        assert all(selection == (category,) for selection in installed)
        assert bool(installed) == (command != "upgrade")


@pytest.mark.parametrize("command", ["install", "upgrade", "update", "uninstall"])
def test_reserved_category_refused_before_edit(
    pyproject_dir, monkeypatch, command, capsys
):
    monkeypatch.setattr("pipenv.utils.project.ensure_project", lambda *a, **k: None)

    assert _run_cli(monkeypatch, [command, "--categories", "scripts", "click"]) == 2
    assert "Reserved dependency group name: scripts" in capsys.readouterr().err
    assert (pyproject_dir / "pyproject.toml").read_text() == LIB_MANIFEST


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
