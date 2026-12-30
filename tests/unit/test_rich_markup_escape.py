import contextlib
import io
import re
from types import SimpleNamespace
from unittest import mock

import pytest

from pipenv.routines import uninstall
from pipenv.routines.context import RoutineContext
from pipenv.utils import processes

BRACKETED = "removed /tmp/[/x]/lib and requests[socks]"


def _plain(text):
    """Drop ANSI styling, which splits strings when Rich emits color."""
    return re.sub(r"\x1b\[[0-9;]*m", "", text)


def test_run_command_verbose_does_not_interpret_rich_markup(capsys):
    from pipenv.cmdparse import Script

    completed = SimpleNamespace(returncode=0, stdout=BRACKETED, stderr="")
    with mock.patch.object(processes, "subprocess_run", return_value=completed):
        processes.run_command(Script("echo", "ab"), is_verbose=True)

    captured = capsys.readouterr()
    assert BRACKETED in captured.err
    assert "Running command" in captured.out


def test_do_purge_does_not_interpret_rich_markup_in_pip_output(capsys):
    project = mock.Mock()
    project.s.is_verbose.return_value = False
    project.environment.get_installed_packages.return_value = [
        SimpleNamespace(_normalized_name="requests")
    ]
    completed = SimpleNamespace(returncode=0, stdout=BRACKETED, stderr="")
    with (
        mock.patch.object(uninstall, "subprocess_run", return_value=completed),
        mock.patch.object(uninstall, "project_python", return_value="python"),
    ):
        uninstall.do_purge(project)

    assert BRACKETED in capsys.readouterr().out


def test_do_lock_shows_category_in_brackets(capsys, monkeypatch):
    from pipenv.routines.lock import do_lock

    project = mock.MagicMock()
    project.settings.get.return_value = None
    project.pipfile.get_package_categories.return_value = ["packages"]
    project.pipfile.parsed = {"packages": {}}
    project.lockfile.as_dict.return_value = {"default": {}, "_meta": {}}
    monkeypatch.setattr(
        "pipenv.routines.install.install_build_system_packages", mock.Mock()
    )
    monkeypatch.setattr("pipenv.utils.resolver.venv_resolve_deps", mock.Mock())

    do_lock(project, RoutineContext.from_cli(write=True))

    assert "Locking [packages] dependencies..." in _plain(capsys.readouterr().err)


def test_do_install_dependencies_shows_category_in_brackets(capsys):
    from pipenv.routines import install

    project = mock.MagicMock()
    project.s.is_quiet.return_value = False
    project.lockfile.pylock_exists = False
    project.lockfile.uses_pylock = False
    lockfile = mock.MagicMock()
    lockfile.__getitem__.side_effect = {
        "_meta": {"hash": {"sha256": "0123456789abcdef"}},
        "default": {},
    }.get
    lockfile.get_requirements.return_value = []
    project.get_or_create_lockfile.return_value = lockfile
    with (
        mock.patch.object(install, "install_build_system_packages"),
        mock.patch.object(install, "batch_install"),
    ):
        install.do_install_dependencies(project, RoutineContext.from_cli(), "reqs")

    assert "Installing dependencies from Pipfile.lock [default](abcdef)..." in _plain(
        capsys.readouterr().out
    )


def test_build_system_install_shows_section_in_brackets(capsys):
    from pipenv.routines import install

    project = mock.MagicMock()
    project.pipfile.build_requires = ["setuptools"]
    project.s.is_quiet.return_value = False
    with (
        mock.patch.object(install, "get_source_list"),
        mock.patch.object(install, "pip_install_deps", return_value=[]),
    ):
        install.install_build_system_packages(project, requirements_dir="reqs")

    assert "Installing [build-system] dependencies..." in _plain(capsys.readouterr().err)


def test_upgrade_shows_category_in_brackets(capsys):
    from pipenv.routines import update

    with mock.patch.object(update, "venv_resolve_deps", return_value=None):
        update._resolve_and_update_lockfile(
            mock.MagicMock(),
            RoutineContext.from_cli(),
            requested_packages={"dev-packages": {"pytest": "*"}},
            pipfile_category="dev-packages",
            category="develop",
            package_args=["pytest"],
            lockfile={},
        )

    assert "Upgrading pytest in [develop] dependencies." in _plain(
        capsys.readouterr().err
    )


def test_uninstall_all_dev_shows_section_in_brackets(capsys):
    project = mock.MagicMock()
    project.pipfile.get_section.return_value = {"pytest": "*"}
    project.pipfile.reset_category.return_value = True
    project.lockfile.content = {"develop": {"pytest": {}}}
    with (
        mock.patch.object(uninstall, "_uninstall_from_environment", return_value=True),
        mock.patch.object(uninstall.sys, "exit"),
    ):
        uninstall.do_uninstall(project, RoutineContext.from_cli(all_dev=True))

    out = _plain(capsys.readouterr().out)
    assert "Un-installing all [dev-packages]..." in out
    assert "Removed [dev-packages] from Pipfile." in out


def test_unknown_index_hint_shows_source_section(monkeypatch):
    from pipenv.exceptions import PipenvUsageError
    from pipenv.utils.sources import SourceNotFound, Sources

    project = mock.MagicMock()
    project.pipfile.parsed = {
        "source": [{"url": "https://pypi.org/simple", "name": "pypi"}]
    }
    monkeypatch.setattr(Sources, "all", [{"name": "pypi"}])
    monkeypatch.setattr(Sources, "get_source", mock.Mock(side_effect=SourceNotFound))

    with pytest.raises(PipenvUsageError) as exc_info:
        Sources(project).add_index_to_pipfile("notasource")
    out = io.StringIO()
    exc_info.value.show(file=out)

    assert "Pipfile [[source]] section." in _plain(out.getvalue())


def test_source_without_url_error_shows_source_section():
    from pipenv.exceptions import PipenvUsageError
    from pipenv.utils.indexes import prepare_pip_source_args

    with pytest.raises(PipenvUsageError) as exc_info:
        prepare_pip_source_args([{"name": "x"}])
    out = io.StringIO()
    exc_info.value.show(file=out)

    assert "[[source]] section does not contain a URL." in _plain(out.getvalue())


@pytest.mark.parametrize("in_process", [False, True])
def test_unknown_resolver_backend_hint_shows_pipenv_section(capsys, in_process):
    from pipenv.resolver.core import resolve_for_pipenv
    from pipenv.resolver.schema import (
        SCHEMA_VERSION,
        PackageSpecs,
        ResolverOptions,
        ResolverRequest,
    )
    from pipenv.utils import resolver

    request = ResolverRequest(
        schema_version=SCHEMA_VERSION,
        category="default",
        packages=PackageSpecs(specs={}),
        options=ResolverOptions(backend="nope"),
        sources=(),
    )
    st = SimpleNamespace(console=mock.MagicMock())
    with pytest.raises(RuntimeError):
        if in_process:
            resolver._resolve_in_process(request, st)
        else:
            resolver._dispatch_resolver_response(resolve_for_pipenv(request), st)

    assert "[pipenv]" in _plain(capsys.readouterr().err)


def test_installing_line_and_warning_preserve_brackets(capsys):
    from pipenv.routines import install

    project = mock.MagicMock()
    ctx = RoutineContext.from_cli(packages=["requests[socks]"])
    with mock.patch.object(
        install,
        "expansive_install_req_from_line",
        side_effect=ValueError("bad [/tmp] requirement"),
    ):
        with pytest.raises(SystemExit):
            install.handle_new_packages(project, ctx)

    captured = capsys.readouterr()
    assert "Installing requests[socks]..." in _plain(captured.out)
    assert "[/tmp]" in _plain(captured.err)


def test_install_traceback_preserves_brackets(capsys):
    from pipenv.routines import install

    project = mock.MagicMock()
    project.pipfile.add_package.side_effect = ValueError("boom [/tmp/build]")
    ctx = RoutineContext.from_cli(packages=["requests[socks]"])
    requirement = SimpleNamespace(name="requests")
    with mock.patch.object(
        install, "expansive_install_req_from_line", return_value=(requirement, None)
    ):
        install.handle_new_packages(project, ctx, perform_upgrades=False)

    assert "[/tmp/build]" in _plain(capsys.readouterr().err)


def test_run_script_parse_error_preserves_brackets(capsys):
    from pipenv.cmdparse import ScriptParseError
    from pipenv.routines import shell

    project = mock.MagicMock()
    project.venv_locator.location = None
    project.pipfile.project_directory = "/tmp"
    project.pipfile.build_script.side_effect = ScriptParseError("bad [/x] script")
    with mock.patch.object(shell, "ensure_project"):
        with pytest.raises(SystemExit):
            shell.do_run(project, "myscript", [])

    assert "[/x]" in _plain(capsys.readouterr().err)


def test_invalid_requirement_message_preserves_brackets(capsys):
    from pipenv.environment import Environment
    from pipenv.patched.pip._vendor.packaging.requirements import InvalidRequirement

    environment = Environment.__new__(Environment)
    environment.get_installed_packages = list
    with mock.patch(
        "pipenv.environment.PackageDAG.from_pkgs",
        side_effect=InvalidRequirement("bad [/x] requirement"),
    ):
        environment.get_package_requirements()

    assert "[/x]" in _plain(capsys.readouterr().out)


def test_cmd_remove_preserves_brackets_in_virtualenv_path(capsys):
    from pipenv.cli import command

    state = mock.Mock()
    state.project.s.PIPENV_USE_SYSTEM = False
    state.project.venv_locator.exists = True
    state.project.venv_locator.location = "/tmp/[/x]/venv"
    with (
        mock.patch.object(command.environments, "is_in_virtualenv", return_value=False),
        mock.patch("pipenv.utils.virtualenv.cleanup_virtualenv"),
    ):
        assert command.cmd_remove(mock.Mock(), state) == 0

    assert "/tmp/[/x]/venv" in _plain(capsys.readouterr().out)


def test_uninstall_preserves_brackets_in_package_name(capsys):
    project = mock.MagicMock()
    project.environment.activated.return_value.__enter__.return_value = True
    completed = SimpleNamespace(returncode=0, stdout="", stderr="")
    with (
        mock.patch.object(uninstall, "run_command", return_value=completed),
        mock.patch.object(uninstall, "project_python", return_value="python"),
        mock.patch.object(uninstall, "get_runnable_pip", return_value="pip"),
    ):
        assert uninstall._uninstall_from_environment(project, "requests[socks]")

    assert "Uninstalling requests[socks]..." in _plain(capsys.readouterr().out)


def test_project_init_preserves_brackets_in_pipfile_path(capsys):
    from pipenv.routines import init

    # No separators: Windows normalises "/" to "\", which would change the
    # brackets' position relative to the markup escape and break the match.
    project = mock.Mock()
    project.s.PIPENV_PIPFILE = "pipenv-[x]-pipfile"
    project.pipfile.location = "pipenv-[x]-pipfile"
    project.pipfile.parsed = {"source": [{"url": "https://pypi.org/simple"}]}
    ctx = SimpleNamespace(target_env=SimpleNamespace(python=None))

    init.do_project_init(project, ctx, yes=True, install=False)

    assert "Created pipenv-[x]-pipfile" in _plain(capsys.readouterr().out)


def test_do_py_no_virtualenv_preserves_brackets_in_project_directory(capsys):
    from pipenv.cli import command

    project = mock.Mock()
    project.venv_locator.exists = False
    project.pipfile.project_directory = "pipenv-[x]-project"

    with pytest.raises(SystemExit) as exc:
        command.do_py(project)

    assert exc.value.code == 1
    assert "pipenv-[x]-project" in _plain(capsys.readouterr().err)


def test_discard_pipfile_preserves_brackets_in_path(capsys):
    from pathlib import Path

    from pipenv.routines import init

    init._discard_pipfile(Path("pipenv-[x]-Pipfile"))

    assert "pipenv-[x]-Pipfile" in _plain(capsys.readouterr().err)


BRACKETED_PATH = "/opt/[/x]/python"
BRACKETED_REQUIREMENT = "requests[socks]==2.0"
# ``:100:`` is an emoji code for Rich.
COMPILER_ERROR = "src/foo.c:100:5: error in [/x]"
# ``escape()`` doubles a backslash at the end of the text.
TRAILING_BACKSLASH = "#define CHECK(x) \\"


@pytest.fixture
def python_project():
    project = mock.MagicMock()
    project.s.PIPENV_PYTHON = None
    project.s.PIPENV_USE_SYSTEM = False
    project.s.PIPENV_DONT_USE_PYENV = True
    project.s.PIPENV_DONT_USE_ASDF = True
    project.s.PIPENV_DONT_USE_PYMANAGER = True
    project.s.PIPENV_SPINNER = "dots"
    project.s.is_verbose.return_value = False
    return project


def test_create_virtualenv_preserves_brackets_in_python_path(capsys, python_project):
    from pipenv.utils import virtualenv

    with (
        mock.patch.object(virtualenv, "python_version", return_value="3.12.1"),
        mock.patch.object(virtualenv, "_create_virtualenv_cmd", side_effect=SystemExit),
        pytest.raises(SystemExit),
    ):
        virtualenv.do_create_virtualenv(python_project, python=BRACKETED_PATH)

    assert BRACKETED_PATH in _plain(capsys.readouterr().err)


def test_ensure_python_verbose_preserves_brackets_in_paths(capsys, python_project):
    from pipenv.utils import virtualenv

    python_project.s.is_verbose.return_value = True
    found = "/usr/[/y]/python"
    with mock.patch.object(virtualenv, "find_a_system_python", return_value=found):
        assert virtualenv.ensure_python(python_project, BRACKETED_PATH) == found

    output = _plain(capsys.readouterr().err)
    assert f"Using python: {BRACKETED_PATH}" in output
    assert f"Path to python: {found}" in output


def test_ensure_python_not_found_preserves_brackets(capsys, python_project):
    from pipenv.utils import virtualenv

    with (
        mock.patch.object(virtualenv, "find_a_system_python", return_value=None),
        pytest.raises(SystemExit),
    ):
        virtualenv.ensure_python(python_project, BRACKETED_PATH)

    assert f"Python {BRACKETED_PATH} was not found" in _plain(capsys.readouterr().err)


def test_ensure_python_specifier_match_preserves_brackets(capsys, python_project):
    from pipenv.utils import virtualenv

    python_project.pipfile.required_python_version = ">=3.8"
    with mock.patch.object(
        virtualenv, "_find_python_for_specifier", return_value=BRACKETED_PATH
    ):
        assert virtualenv.ensure_python(python_project) == BRACKETED_PATH

    assert f">=3.8: {BRACKETED_PATH}" in _plain(capsys.readouterr().err)


def test_ensure_python_py_launcher_preserves_brackets(capsys, python_project):
    from pipenv.utils import virtualenv

    python_project.s.is_verbose.return_value = True
    with (
        mock.patch.object(virtualenv, "os", SimpleNamespace(name="nt", sep="\\")),
        mock.patch.object(virtualenv, "find_a_system_python", return_value=None),
        mock.patch.object(
            virtualenv, "find_python_from_py_launcher", return_value=BRACKETED_PATH
        ),
    ):
        assert virtualenv.ensure_python(python_project, "3.12") == BRACKETED_PATH

    assert BRACKETED_PATH in _plain(capsys.readouterr().err)


def test_ensure_python_installer_messages_preserve_brackets(capsys, python_project):
    from pipenv import installers
    from pipenv.utils import virtualenv

    python_project.s.PIPENV_DONT_USE_PYENV = False
    installer = mock.MagicMock(cmd="/opt/[/x]/pyenv")
    failure = SimpleNamespace(stdout="", stderr="failed in /tmp/[/x]/build")
    installer.find_version_to_install.side_effect = [
        "3.12.1",
        installers.InstallerError("failed", failure),
    ]
    with (
        mock.patch.object(installers, "Pyenv", return_value=installer),
        mock.patch.object(virtualenv, "find_a_system_python", return_value=None),
        mock.patch.object(virtualenv, "find_python_from_py_launcher", return_value=None),
        mock.patch.object(virtualenv, "python_version", return_value="3.12.1"),
    ):
        installer.install.return_value = SimpleNamespace(stdout="")
        virtualenv.ensure_python(python_project, "3.12")
        assert "with /opt/[/x]/pyenv" in _plain(capsys.readouterr().out)

        with pytest.raises(SystemExit):
            virtualenv.ensure_python(python_project, "3.12")
        assert "failed in /tmp/[/x]/build" in _plain(capsys.readouterr().err)


@pytest.mark.parametrize("fails", [True, False])
def test_python_installer_output_is_not_changed(capsys, python_project, fails):
    from pipenv import installers
    from pipenv.utils import virtualenv

    python_project.s.PIPENV_DONT_USE_PYENV = False
    text = f"{COMPILER_ERROR}\n{TRAILING_BACKSLASH}"
    installer = mock.MagicMock(cmd="pyenv")
    installer.find_version_to_install.return_value = "3.12.1"
    if fails:
        failure = SimpleNamespace(stdout="", stderr=text)
        installer.install.side_effect = installers.InstallerError("failed", failure)
    else:
        installer.install.return_value = SimpleNamespace(stdout=text)
    with (
        mock.patch.object(installers, "Pyenv", return_value=installer),
        mock.patch.object(virtualenv, "find_a_system_python", return_value=None),
        mock.patch.object(virtualenv, "find_python_from_py_launcher", return_value=None),
        mock.patch.object(virtualenv, "python_version", return_value="3.12.1"),
    ):
        virtualenv.ensure_python(python_project, "3.12")

    assert f"{text}\n" in _plain(capsys.readouterr().err)


def test_wrong_python_warning_preserves_brackets(capsys, python_project, monkeypatch):
    from pipenv.utils import project as project_utils

    monkeypatch.setenv("PIP_PYTHON_PATH", "")
    python_project.pipfile.required_python_version = "3.12"
    python_project.venv_locator._which.return_value = "python[x]"
    python_project.venv_locator.python.return_value = "python"
    with mock.patch.object(project_utils, "python_version", return_value="3.9.0"):
        project_utils.ensure_project(python_project, lockfile_only=True)

    assert "python[x]" in _plain(capsys.readouterr().err)


def test_missing_dotenv_warning_preserves_brackets(capsys, python_project):
    from pipenv.utils.environment import load_dot_env

    python_project.s.PIPENV_DONT_LOAD_ENV = False
    python_project.s.PIPENV_DOTENV_LOCATION = "/tmp/[/x]/.env"
    load_dot_env(python_project)

    assert "/tmp/[/x]/.env" in _plain(capsys.readouterr().err)


def test_requirements_found_message_preserves_brackets(capsys, python_project):
    from pipenv.utils.pipfile import ensure_pipfile

    python_project.pipfile.requirements_location = "proj-[x]-dir/requirements.txt"
    python_project.create_pipfile.side_effect = SystemExit
    with pytest.raises(SystemExit):
        ensure_pipfile(python_project)

    assert "found in proj-[x]-dir" in _plain(capsys.readouterr().out)


def test_pip_install_verbose_preserves_brackets(
    capsys, python_project, monkeypatch, tmp_path
):
    from pipenv.utils import pip

    monkeypatch.setenv("PIP_SRC", "/src/[/x]")
    python_project.s.is_verbose.return_value = True
    python_project.s.PIPENV_CACHE_DIR = str(tmp_path)
    python_project.s.PIPENV_KEYRING_PROVIDER = None
    python_project.s.PIPENV_COMPILE_BYTECODE = None
    python_project.settings = {}
    python_project.s.PIP_EXISTS_ACTION = "[x]"
    pip_output = "Collecting requests[socks]\nIgnoring /tmp/[/x]/lib\n"
    process = SimpleNamespace(stdout=io.StringIO(pip_output))
    with (
        mock.patch.object(pip, "subprocess_run", return_value=process),
        mock.patch.object(pip, "project_python", return_value=BRACKETED_PATH),
        mock.patch.object(pip, "get_runnable_pip", return_value="pip"),
        mock.patch.object(pip, "get_pip_args", return_value=[]),
    ):
        pip.pip_install_deps(
            python_project, [BRACKETED_REQUIREMENT], [], requirements_dir=str(tmp_path)
        )

    output = _plain(capsys.readouterr().err)
    assert output.count(BRACKETED_REQUIREMENT) == 2
    assert "PIP_EXISTS_ACTION='[x]'" in output
    assert "'/src/[/x]'" in output
    assert BRACKETED_PATH in output
    assert "Collecting requests[socks]" in output
    assert "Ignoring /tmp/[/x]/lib" in output


def test_nested_shell_message_preserves_brackets(capsys, monkeypatch):
    from pipenv.cli import command

    monkeypatch.setenv("PIPENV_ACTIVE", "1")
    monkeypatch.setenv("VIRTUAL_ENV", "/tmp/[/x]/venv")
    with pytest.raises(SystemExit):
        command.cmd_shell(SimpleNamespace(anyway=False), mock.Mock())

    assert "/tmp/[/x]/venv" in _plain(capsys.readouterr().err)


def test_upgrade_preserves_extras(capsys):
    from pipenv.routines import update

    with mock.patch.object(update, "venv_resolve_deps", return_value=None):
        update._resolve_and_update_lockfile(
            mock.MagicMock(),
            RoutineContext.from_cli(),
            requested_packages={"packages": {"requests": "*"}},
            pipfile_category="packages",
            category="default",
            package_args=["requests[socks]"],
            lockfile={},
        )

    assert "Upgrading requests[socks] in [default] dependencies." in _plain(
        capsys.readouterr().err
    )


def test_init_rejected_requirement_preserves_brackets(capsys):
    from pipenv.routines import init

    with (
        mock.patch.object(init.Prompt, "ask", return_value=""),
        mock.patch.object(
            init, "parse_package_list", side_effect=[({}, ["./[/x]"]), ({}, [])]
        ),
    ):
        init._ask_packages("Packages?", interactive=True)

    assert "Not a plain requirement: ./[/x]." in _plain(capsys.readouterr().err)


def test_invalid_requirements_file_preserves_brackets(capsys):
    from pipenv.routines import install

    project = mock.MagicMock()
    project.path_to.return_value = "/tmp/[/x]/requirements.txt"
    with (
        mock.patch.object(
            install,
            "import_requirements",
            side_effect=UnicodeDecodeError("utf-8", b"x", 0, 1, "bad byte in [/x]"),
        ),
        pytest.raises(SystemExit),
    ):
        install.do_install_validations(
            project,
            RoutineContext.from_cli(requirementstxt="requirements.txt"),
            requirements_directory=None,
        )

    captured = capsys.readouterr()
    assert "/tmp/[/x]/requirements.txt" in _plain(captured.out)
    assert "bad byte in [/x]" in _plain(captured.err)


def test_missing_remote_requirements_file_preserves_brackets(capsys, tmp_path):
    from pipenv.routines import install

    url = "https://example.com/[/x]/reqs.txt"
    with (
        mock.patch.object(install, "download_file", side_effect=OSError),
        pytest.raises(SystemExit),
    ):
        install.do_install_validations(
            mock.MagicMock(),
            RoutineContext.from_cli(requirementstxt=url),
            requirements_directory=str(tmp_path),
        )

    assert url in _plain(capsys.readouterr().err)


def test_vcs_revision_error_preserves_brackets(capsys):
    from pipenv.utils import dependencies

    with mock.patch.object(
        dependencies, "get_vcs_backend", side_effect=RuntimeError("no /tmp/[/x]/repo")
    ):
        assert dependencies.determine_vcs_revision_hash("pkg", "git", "main") == "main"

    assert "no /tmp/[/x]/repo" in _plain(capsys.readouterr().err)


def test_skipped_requirement_preserves_extras(capsys):
    from pipenv.utils.resolver import Resolver

    req = mock.MagicMock()
    req.__str__.return_value = BRACKETED_REQUIREMENT
    req.markers.evaluate.return_value = False

    assert Resolver.check_if_package_req_skipped(mock.Mock(), req)
    assert BRACKETED_REQUIREMENT in _plain(capsys.readouterr().err)


@pytest.mark.parametrize("in_process", [True, False])
def test_resolver_traceback_preserves_brackets(capsys, in_process):
    from pipenv.resolver import schema
    from pipenv.utils import resolver

    text = "no match for requests[socks] in /tmp/[/x]/lib"
    response = mock.Mock(
        result=schema.InternalError(
            kind="internal_error", message=COMPILER_ERROR, traceback=text
        )
    )
    with (
        mock.patch("pipenv.resolver.core.resolve_for_pipenv", return_value=response),
        pytest.raises(RuntimeError),
    ):
        if in_process:
            resolver._resolve_in_process(mock.Mock(), mock.Mock())
        else:
            resolver._dispatch_resolver_response(response, mock.Mock())

    output = _plain(capsys.readouterr().err)
    assert COMPILER_ERROR in output
    assert text in output


@pytest.mark.parametrize("in_process", [True, False])
@pytest.mark.parametrize("from_exception", [True, False])
def test_resolution_error_shows_no_markup(capsys, in_process, from_exception):
    """The pip backend sends ``str(ResolutionFailure)``, the uv backend raw text."""
    from pipenv.exceptions import ResolutionFailure
    from pipenv.resolver import core, schema
    from pipenv.utils import resolver

    text = f"no match for requests[socks]: {COMPILER_ERROR}"
    if from_exception:
        with mock.patch.object(
            core, "resolve_packages", side_effect=ResolutionFailure(text)
        ):
            response = core.resolve_for_pipenv(
                schema.ResolverRequest(
                    schema_version=schema.SCHEMA_VERSION,
                    category="default",
                    packages=schema.PackageSpecs(specs={}),
                    options=schema.ResolverOptions(backend="pip"),
                    sources=(),
                )
            )
    else:
        response = mock.Mock(
            result=schema.ResolutionError(kind="resolution_error", pip_message=text)
        )
    with (
        mock.patch("pipenv.resolver.core.resolve_for_pipenv", return_value=response),
        pytest.raises(ResolutionFailure) as exc_info,
    ):
        if in_process:
            resolver._resolve_in_process(mock.Mock(), mock.Mock())
        else:
            resolver._dispatch_resolver_response(response, mock.Mock())
    shown = io.StringIO()
    exc_info.value.show(file=shown)

    for output in (capsys.readouterr().err, shown.getvalue()):
        output = " ".join(_plain(output).split())
        assert text in output
        assert "[bold]" not in output
        assert "\\[" not in output


@pytest.mark.parametrize("verbose", [True, False])
def test_failed_pip_install_preserves_brackets(capsys, verbose):
    import queue

    from pipenv.exceptions import InstallError
    from pipenv.routines import install

    project = mock.MagicMock()
    project.s.is_verbose.return_value = verbose
    process = mock.Mock(returncode=1, deps={})
    process.communicate.return_value = ("", f"{COMPILER_ERROR}\n{TRAILING_BACKSLASH}")
    procs = queue.Queue()
    procs.put(process)
    with pytest.raises(InstallError) as exc_info:
        install._cleanup_procs(project, procs)
    shown = io.StringIO()
    exc_info.value.show(file=shown)

    assert (COMPILER_ERROR in _plain(capsys.readouterr().out)) is verbose
    lines = _plain(shown.getvalue()).splitlines()
    assert lines[:2] == [COMPILER_ERROR, TRAILING_BACKSLASH]


def _show(exc):
    shown = io.StringIO()
    exc.show(file=shown)
    return " ".join(_plain(shown.getvalue()).split())


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("PipenvException", f"ERROR: {COMPILER_ERROR}"),
        ("PipenvUsageError", f"ERROR:: {COMPILER_ERROR}"),
        ("PipenvFileError", f"ERROR: {COMPILER_ERROR} not found!"),
        ("PipfileNotFound", f"ERROR: {COMPILER_ERROR} not found! Aborting!"),
        ("LockfileNotFound", f"ERROR: {COMPILER_ERROR} not found! You need to run"),
    ],
)
def test_exception_text_has_no_markup(name, expected):
    """A traceback prints ``str()``; ``show()`` prints the same text with colors."""
    from pipenv import exceptions

    exc = getattr(exceptions, name)(COMPILER_ERROR)

    assert str(exc).startswith(expected)
    assert "[bold" not in str(exc)
    assert _show(exc) == str(exc)


def test_command_output_in_exceptions_is_not_changed():
    from pipenv.exceptions import JSONParseError, PipenvCmdError

    text = f"{COMPILER_ERROR} {TRAILING_BACKSLASH}"
    shown = _show(PipenvCmdError("make", out=text, err=text))
    assert shown.endswith(f"OUTPUT: {text} STDERR: {text}")

    shown = _show(JSONParseError(COMPILER_ERROR, COMPILER_ERROR))
    assert shown.count(COMPILER_ERROR) == 2


def test_missing_index_message_preserves_extras(capsys):
    from pipenv.routines import install

    project = mock.MagicMock()
    project.settings.get.return_value = False
    project.environment.is_satisfied.return_value = False
    dependency = SimpleNamespace(name="requests", markers=None)
    with (
        mock.patch.object(install, "get_source_list", return_value=[{"name": "pypi"}]),
        mock.patch.object(install, "_pip_args_for_dependency", return_value=()),
        pytest.raises(SystemExit),
    ):
        install.batch_install(
            project,
            RoutineContext.from_cli(),
            [(dependency, BRACKETED_REQUIREMENT)],
            {"requests": {"index": "private"}},
            procs=None,
            requirements_dir="reqs",
        )

    assert f"['{BRACKETED_REQUIREMENT}']" in _plain(capsys.readouterr().out)


@pytest.mark.parametrize("error", ["ResolutionFailure", "ValueError"])
def test_lock_traceback_preserves_brackets(capsys, monkeypatch, error):
    from pipenv.exceptions import ResolutionFailure
    from pipenv.routines.lock import do_lock

    exc_type = {"ResolutionFailure": ResolutionFailure, "ValueError": ValueError}[error]
    project = mock.MagicMock()
    project.settings.get.return_value = None
    project.pipfile.get_package_categories.return_value = ["packages"]
    project.pipfile.parsed = {"packages": {"requests": "*"}}
    project.lockfile.as_dict.return_value = {"default": {}, "_meta": {}}
    monkeypatch.setattr(
        "pipenv.routines.install.install_build_system_packages", mock.Mock()
    )
    monkeypatch.setattr(
        "pipenv.utils.resolver.venv_resolve_deps",
        mock.Mock(side_effect=exc_type(BRACKETED)),
    )
    with pytest.raises(SystemExit):
        do_lock(project, RoutineContext.from_cli(write=True))

    output = " ".join(_plain(capsys.readouterr().err).split())
    assert "Traceback" in output
    assert BRACKETED in output
    assert "[bold]" not in output


@pytest.mark.parametrize("creator", [None, "builtin"])
def test_virtualenv_creation_error_shows_no_markup(python_project, creator):
    from pipenv.exceptions import VirtualenvCreationException
    from pipenv.utils import virtualenv

    python_project.s.PIPENV_VIRTUALENV_CREATOR = creator
    text = f"RuntimeError: {COMPILER_ERROR} {TRAILING_BACKSLASH}"
    failed = SimpleNamespace(returncode=1, stdout="", stderr=text)
    with (
        mock.patch.object(virtualenv, "python_version", return_value="3.12.1"),
        mock.patch.object(virtualenv, "_create_virtualenv_cmd", return_value=["x"]),
        mock.patch.object(virtualenv, "subprocess_run", return_value=failed),
        pytest.raises(VirtualenvCreationException) as exc_info,
    ):
        virtualenv.do_create_virtualenv(python_project, python="python")

    error = text if creator else f"{text} venv fallback error: {text}"
    assert _show(exc_info.value) == f"{error} Failed to create virtual environment."


def test_interrupted_virtualenv_creation_message():
    from pipenv.exceptions import VirtualenvCreationException

    shown = _show(VirtualenvCreationException(extra="Traceback\nKeyboardInterrupt"))
    assert shown == (
        "Virtualenv creation interrupted by user Failed to create virtual environment."
    )


@pytest.mark.parametrize(
    ("verbose", "stderr"),
    [
        (True, [COMPILER_ERROR, TRAILING_BACKSLASH]),
        (False, [f"Downloading {COMPILER_ERROR} (1 MB)"]),
    ],
)
def test_live_resolver_output_is_not_changed(capsys, verbose, stderr):
    from pipenv.utils import err, resolver

    project = mock.MagicMock()
    project.s.is_verbose.return_value = verbose
    process = mock.Mock(args=["python"], stdout=io.StringIO(BRACKETED))
    process.stderr = io.StringIO("\n".join(stderr))
    process.poll.return_value = 0
    status = SimpleNamespace(console=err)
    with mock.patch.object(resolver, "subprocess_run", return_value=process):
        resolver.resolve(["python"], status, project, deadline_seconds=1)

    lines = [line.strip() for line in _plain(capsys.readouterr().err).splitlines()]
    assert lines == [*stderr, *([BRACKETED] if verbose else [])]


@pytest.mark.parametrize("crashed", [True, False])
def test_captured_resolver_output_is_not_changed(capsys, crashed):
    from pathlib import Path

    from pipenv.utils import resolver

    text = f"{COMPILER_ERROR} {TRAILING_BACKSLASH}"

    def fake_resolve(cmd, *args, **kwargs):
        if not crashed:
            Path(cmd[-1]).write_text("{}", encoding="utf-8")
        return SimpleNamespace(returncode=int(crashed), stdout=text, stderr=text)

    project = mock.MagicMock()
    project.s.is_verbose.return_value = False
    request = mock.MagicMock()
    request.to_json_dict.return_value = {}
    with (
        mock.patch.object(resolver, "resolve", side_effect=fake_resolve),
        mock.patch.object(resolver, "ResolverResponse"),
        mock.patch.object(resolver, "_surface_resolver_log"),
        mock.patch.object(resolver, "_dispatch_resolver_response"),
        pytest.raises(RuntimeError) if crashed else contextlib.nullcontext(),
    ):
        resolver._run_resolver_subprocess(
            request=request,
            python_executable="python",
            project=project,
            st=mock.MagicMock(),
        )

    lines = _plain(capsys.readouterr().err).splitlines()
    if crashed:
        assert lines == [f"Output: {text}", f"Error: {text}"]
    else:
        assert lines == [f"Warning: {text}"]
