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
