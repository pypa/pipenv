import os
from tempfile import TemporaryDirectory
from unittest.mock import MagicMock, PropertyMock, patch

import pytest

from pipenv.cmdparse import Script
from pipenv.routines.shell import do_run_posix
from pipenv.shells import _get_activate_script, _get_deactivate_wrapper_script
from pipenv.utils.environment import load_dot_env
from pipenv.utils.pipfile import NON_CATEGORY_SECTIONS
from pipenv.utils.shell import temp_environ
from pipenv.utils.virtualenv import warn_in_virtualenv


@pytest.mark.core
def test_suppress_nested_venv_warning(capsys, project):
    # Capture the stderr of warn_in_virtualenv to test for the presence of the
    # courtesy notice.
    project.s.PIPENV_VIRTUALENV = "totallyrealenv"
    project.s.PIPENV_VERBOSITY = -1
    warn_in_virtualenv(project)
    output, err = capsys.readouterr()
    assert "Courtesy Notice" not in err


@pytest.mark.core
def test_load_dot_env_from_environment_variable_location(monkeypatch, capsys, project):
    with (
        temp_environ(),
        monkeypatch.context(),
        TemporaryDirectory(prefix="pipenv-", suffix="") as tempdir,
    ):
        dotenv_path = os.path.join(tempdir, "test.env")
        key, val = "SOME_KEY", "some_value"
        with open(dotenv_path, "w") as f:
            f.write(f"{key}={val}")

        project.s.PIPENV_DOTENV_LOCATION = str(dotenv_path)
        load_dot_env(project)
        assert os.environ[key] == val


@pytest.mark.core
def test_doesnt_load_dot_env_if_disabled(monkeypatch, capsys, project):
    with (
        temp_environ(),
        monkeypatch.context(),
        TemporaryDirectory(prefix="pipenv-", suffix="") as tempdir,
    ):
        dotenv_path = os.path.join(tempdir, "test.env")
        key, val = "SOME_KEY", "some_value"
        with open(dotenv_path, "w") as f:
            f.write(f"{key}={val}")

        project.s.PIPENV_DOTENV_LOCATION = str(dotenv_path)
        project.s.PIPENV_DONT_LOAD_ENV = True
        load_dot_env(project)
        assert key not in os.environ
        project.s.PIPENV_DONT_LOAD_ENV = False
        load_dot_env(project)
        assert key in os.environ


@pytest.mark.core
def test_load_dot_env_warns_if_file_doesnt_exist(monkeypatch, capsys, project):
    with (
        temp_environ(),
        monkeypatch.context(),
        TemporaryDirectory(prefix="pipenv-", suffix="") as tempdir,
    ):
        dotenv_path = os.path.join(tempdir, "does-not-exist.env")
        project.s.PIPENV_DOTENV_LOCATION = str(dotenv_path)
        load_dot_env(project)
        output, err = capsys.readouterr()
        assert "WARNING" in err.upper()
        message = " ".join(err.split())
        assert ".env does not exist! Not loading environment variables." in message


@pytest.mark.core
def test_load_dot_env_quiet_with_verbosity(monkeypatch, capsys, project):
    """Test that PIPENV_VERBOSITY=-1 suppresses the .env loading message."""
    with (
        temp_environ(),
        monkeypatch.context(),
        TemporaryDirectory(prefix="pipenv-", suffix="") as tempdir,
    ):
        dotenv_path = os.path.join(tempdir, "test.env")
        key, val = "SOME_KEY", "some_value"
        with open(dotenv_path, "w") as f:
            f.write(f"{key}={val}")

        project.s.PIPENV_DOTENV_LOCATION = str(dotenv_path)
        # Set verbosity to -1 (quiet mode via environment variable)
        project.s.PIPENV_VERBOSITY = -1
        load_dot_env(project)
        output, err = capsys.readouterr()
        # The .env file should still be loaded
        assert os.environ[key] == val
        # But the "Loading .env" message should be suppressed
        assert "Loading .env" not in err


@pytest.mark.core
def test_load_dot_env_shows_message_without_quiet(monkeypatch, capsys, project):
    """Test that the .env loading message is shown when not in quiet mode."""
    with (
        temp_environ(),
        monkeypatch.context(),
        TemporaryDirectory(prefix="pipenv-", suffix="") as tempdir,
    ):
        dotenv_path = os.path.join(tempdir, "test.env")
        key, val = "ANOTHER_KEY", "another_value"
        with open(dotenv_path, "w") as f:
            f.write(f"{key}={val}")

        project.s.PIPENV_DOTENV_LOCATION = str(dotenv_path)
        # Ensure verbosity is at default (0)
        project.s.PIPENV_VERBOSITY = 0
        # Ensure PIPENV_ACTIVE is not set
        os.environ.pop("PIPENV_ACTIVE", None)
        load_dot_env(project)
        output, err = capsys.readouterr()
        # The .env file should be loaded
        assert os.environ[key] == val
        # And the "Loading .env" message should be shown
        assert "Loading .env" in err


@pytest.mark.core
def test_load_dot_env_suppresses_message_when_pipenv_active(monkeypatch, capsys, project):
    """Test that the .env loading message is suppressed when PIPENV_ACTIVE is set.

    This handles nested pipenv invocations (e.g., `pipenv run` executing a script
    that itself runs pipenv commands). The .env should still be loaded, but the
    message should not be printed again.

    Fixes #6328
    """
    with (
        temp_environ(),
        monkeypatch.context(),
        TemporaryDirectory(prefix="pipenv-", suffix="") as tempdir,
    ):
        dotenv_path = os.path.join(tempdir, "test.env")
        key, val = "NESTED_KEY", "nested_value"
        with open(dotenv_path, "w") as f:
            f.write(f"{key}={val}")

        project.s.PIPENV_DOTENV_LOCATION = str(dotenv_path)
        # Ensure verbosity is at default (0) - message would normally show
        project.s.PIPENV_VERBOSITY = 0
        # Set PIPENV_ACTIVE to simulate nested pipenv invocation
        os.environ["PIPENV_ACTIVE"] = "1"
        load_dot_env(project)
        output, err = capsys.readouterr()
        # The .env file should still be loaded
        assert os.environ[key] == val
        # But the "Loading .env" message should be suppressed
        assert "Loading .env" not in err


@pytest.mark.core
@pytest.mark.parametrize(
    "flags, shell_env, dotenv, expected",
    [
        (["--verbose"], {}, "SOME_KEY=1", 1),
        (["--quiet"], {}, "SOME_KEY=1", -1),
        (["--verbose"], {}, "PIPENV_VERBOSITY=-1", 1),
        (["--quiet"], {}, "PIPENV_VERBOSE=1", -1),
        # Without a flag, .env still overrides the variables of the shell.
        ([], {}, "PIPENV_VERBOSE=1", 1),
        ([], {"PIPENV_VERBOSE": "1"}, "PIPENV_VERBOSE=0", 0),
        ([], {"PIPENV_VERBOSE": "1"}, "PIPENV_VERBOSITY=-1", -1),
    ],
)
def test_verbosity_flags_survive_dot_env(
    monkeypatch, tmp_path, flags, shell_env, dotenv, expected
):
    from pipenv.cli import command

    (tmp_path / "Pipfile").write_text("[packages]\n")
    (tmp_path / ".env").write_text(f"{dotenv}\n")
    seen = []
    monkeypatch.setitem(
        command._DISPATCH,
        "scripts",
        lambda args, state: seen.append(state.project.s.PIPENV_VERBOSITY),
    )
    monkeypatch.setattr("sys.argv", ["pipenv", "scripts", *flags])
    monkeypatch.chdir(tmp_path)
    with temp_environ():
        for name in ("PIPENV_VERBOSE", "PIPENV_QUIET", "PIPENV_VERBOSITY"):
            os.environ.pop(name, None)
        os.environ["PIPENV_PIPFILE"] = str(tmp_path / "Pipfile")
        os.environ.update(shell_env)
        command.cli()
    assert seen == [expected]


@pytest.mark.core
def test_do_run_posix_expands_project_dir_from_child_env():
    script = Script("python", ["-c", "print('ok')", "$PIPENV_PROJECT_DIR/marker.txt"])
    env = {"PATH": "/usr/bin", "PIPENV_PROJECT_DIR": "/tmp/project-root"}

    with temp_environ():
        os.environ["PIPENV_PROJECT_DIR"] = "/outer/project"
        with patch("pipenv.routines.shell.system_which", return_value="/usr/bin/python"):
            with patch("os.execve") as execve:
                do_run_posix(
                    project=MagicMock(), script=script, command="python", env=env
                )

    execve.assert_called_once_with(
        "/usr/bin/python",
        ["/usr/bin/python", "-c", "print('ok')", "/tmp/project-root/marker.txt"],
        {"PATH": "/usr/bin", "PIPENV_PROJECT_DIR": "/tmp/project-root"},
    )


@pytest.mark.core
def test_do_run_posix_preserves_callable_source_env_text():
    from pipenv.vendor import tomlkit

    table = tomlkit.inline_table()
    table["call"] = 'pkg.mod:func("$PIPENV_PROJECT_DIR/literal")'
    script = Script.parse(table)
    script.extend(["$PIPENV_PROJECT_DIR/arg.txt"])
    env = {"PATH": "/usr/bin", "PIPENV_PROJECT_DIR": "/tmp/project-root"}

    with patch("pipenv.routines.shell.system_which", return_value="/usr/bin/python"):
        with patch("os.execve") as execve:
            do_run_posix(project=MagicMock(), script=script, command="call", env=env)

    execve.assert_called_once_with(
        "/usr/bin/python",
        [
            "/usr/bin/python",
            "-c",
            'import pkg.mod as _m; _m.func("$PIPENV_PROJECT_DIR/literal")',
            "/tmp/project-root/arg.txt",
        ],
        {"PATH": "/usr/bin", "PIPENV_PROJECT_DIR": "/tmp/project-root"},
    )


@pytest.mark.core
def test_deactivate_wrapper_script_includes_unset_pipenv_active():
    """Test that deactivate wrapper scripts include 'unset PIPENV_ACTIVE' or equivalent."""
    # Test bash - should use 'declare -f' to copy function and 'unset PIPENV_ACTIVE'
    bash_script = _get_deactivate_wrapper_script("bash")
    assert "unset PIPENV_ACTIVE" in bash_script
    assert "_pipenv_old_deactivate" in bash_script
    assert "declare -f" in bash_script

    # Test zsh - should use 'functions -c' to copy function (not 'declare -f' which fails in zsh)
    # See: https://github.com/pypa/pipenv/issues/6503
    zsh_script = _get_deactivate_wrapper_script("zsh")
    assert "unset PIPENV_ACTIVE" in zsh_script
    assert "_pipenv_old_deactivate" in zsh_script
    assert "functions -c" in zsh_script
    assert "declare -f" not in zsh_script  # zsh doesn't handle this in eval correctly

    # Test fish - should use 'set -e PIPENV_ACTIVE'
    fish_script = _get_deactivate_wrapper_script("fish")
    assert "set -e PIPENV_ACTIVE" in fish_script
    assert "_pipenv_old_deactivate" in fish_script

    # Test csh - should use 'unsetenv PIPENV_ACTIVE'
    csh_script = _get_deactivate_wrapper_script("csh")
    assert "unsetenv PIPENV_ACTIVE" in csh_script

    # Test plain sh - should have unset PIPENV_ACTIVE
    sh_script = _get_deactivate_wrapper_script("sh")
    assert "unset PIPENV_ACTIVE" in sh_script

    # Test powershell - should use Remove-Item Env:PIPENV_ACTIVE
    pwsh_script = _get_deactivate_wrapper_script("pwsh")
    assert "PIPENV_ACTIVE" in pwsh_script
    assert "Remove-Item" in pwsh_script

    # Test unknown shell - should return empty string
    unknown_script = _get_deactivate_wrapper_script("unknown_shell")
    assert unknown_script == ""

    # Test nushell - returns empty for now (different paradigm)
    nu_script = _get_deactivate_wrapper_script("nu")
    assert nu_script == ""


# ---------------------------------------------------------------------------
# Tests for _parse_pip_conf_indexes (pip.conf support – GH #5710)
# ---------------------------------------------------------------------------


def _make_configuration(flat_conf: dict, trusted_host_map: dict | None = None):
    """Build a minimal mock of pip's Configuration that satisfies
    _parse_pip_conf_indexes.

    :param flat_conf: dict mapping "section.key" → value, e.g.
        ``{"global.index-url": "https://example.com/simple"}``
    :param trusted_host_map: dict mapping "section.trusted-host" → string
        value (space-separated if multiple hosts), used by get_value.
    """
    from pipenv.patched.pip._internal.exceptions import ConfigurationError

    trusted_host_map = trusted_host_map or {}

    configuration = MagicMock()
    # _dictionary returns {filename: {section.key: value}}; wrap in one file
    configuration._dictionary = {"fake_pip.conf": flat_conf}

    def _get_value(key):
        if key in flat_conf:
            return flat_conf[key]
        if key in trusted_host_map:
            return trusted_host_map[key]
        raise ConfigurationError(f"No such key - {key}")

    configuration.get_value.side_effect = _get_value
    return configuration


class TestParsePipConfIndexes:
    """Unit tests for _parse_pip_conf_indexes."""

    def _call(self, flat_conf, trusted_host_map=None):
        from pipenv.project import _parse_pip_conf_indexes

        configuration = _make_configuration(flat_conf, trusted_host_map)
        return _parse_pip_conf_indexes(configuration)

    # ------------------------------------------------------------------
    # index-url
    # ------------------------------------------------------------------

    def test_index_url_https_verify_ssl_true(self):
        indexes, extras = self._call(
            {"global.index-url": "https://pypi.example.com/simple"}
        )
        assert len(indexes) == 1
        assert indexes[0]["url"] == "https://pypi.example.com/simple"
        assert indexes[0]["verify_ssl"] is True
        assert indexes[0]["name"] == "pip_conf_index_global"
        assert extras == []

    def test_index_url_http_verify_ssl_false(self):
        indexes, extras = self._call({"global.index-url": "http://internal.repo/simple"})
        assert len(indexes) == 1
        assert indexes[0]["verify_ssl"] is False

    def test_index_url_trusted_host_disables_verify_ssl(self):
        """When the host appears in trusted-host, verify_ssl must be False."""
        indexes, _ = self._call(
            {"global.index-url": "https://private.repo/simple"},
            trusted_host_map={"global.trusted-host": "private.repo"},
        )
        assert indexes[0]["verify_ssl"] is False

    def test_index_url_trusted_host_multiple_hosts_string(self):
        """trusted-host with space-separated hosts – only matching host disables SSL."""
        indexes, _ = self._call(
            {"global.index-url": "https://other.repo/simple"},
            trusted_host_map={
                "global.trusted-host": "private.repo other.repo yetanother.repo"
            },
        )
        assert indexes[0]["verify_ssl"] is False

    def test_index_url_trusted_host_newline_separated(self):
        """trusted-host with newline-separated hosts (pip multi-line config)."""
        indexes, _ = self._call(
            {"global.index-url": "https://other.repo/simple"},
            trusted_host_map={"global.trusted-host": "private.repo\nother.repo"},
        )
        assert indexes[0]["verify_ssl"] is False

    def test_index_url_non_matching_trusted_host_keeps_verify_ssl(self):
        """A trusted-host that does not match the index URL must not affect verify_ssl."""
        indexes, _ = self._call(
            {"global.index-url": "https://other.repo/simple"},
            trusted_host_map={"global.trusted-host": "unrelated.repo"},
        )
        assert indexes[0]["verify_ssl"] is True

    # ------------------------------------------------------------------
    # extra-index-url
    # ------------------------------------------------------------------

    def test_extra_index_url_single(self):
        """A single extra-index-url is returned in pip_conf_extra_indexes."""
        indexes, extras = self._call(
            {"global.extra-index-url": "https://extra.repo/simple"}
        )
        assert indexes == []
        assert len(extras) == 1
        assert extras[0]["url"] == "https://extra.repo/simple"
        assert extras[0]["verify_ssl"] is True
        assert extras[0]["name"] == "pip_conf_extra_index_global"

    def test_extra_index_url_multiple_space_separated(self):
        """Multiple whitespace-separated URLs in extra-index-url become separate entries."""
        _, extras = self._call(
            {
                "global.extra-index-url": (
                    "https://repo1.example.com/simple https://repo2.example.com/simple"
                )
            }
        )
        assert len(extras) == 2
        assert extras[0]["url"] == "https://repo1.example.com/simple"
        assert extras[0]["name"] == "pip_conf_extra_index_global_0"
        assert extras[1]["url"] == "https://repo2.example.com/simple"
        assert extras[1]["name"] == "pip_conf_extra_index_global_1"

    def test_extra_index_url_multiple_newline_separated(self):
        """Newline-separated URLs (pip multi-line) also expand to separate entries."""
        _, extras = self._call(
            {
                "global.extra-index-url": (
                    "https://repo1.example.com/simple\nhttps://repo2.example.com/simple"
                )
            }
        )
        assert len(extras) == 2

    def test_extra_index_url_trusted_host(self):
        """trusted-host applies to extra-index-url entries too."""
        _, extras = self._call(
            {"global.extra-index-url": "https://private.repo/simple"},
            trusted_host_map={"global.trusted-host": "private.repo"},
        )
        assert extras[0]["verify_ssl"] is False

    # ------------------------------------------------------------------
    # Combined index-url + extra-index-url
    # ------------------------------------------------------------------

    def test_index_url_and_extra_index_url_together(self):
        """Both index-url and extra-index-url can be present simultaneously."""
        indexes, extras = self._call(
            {
                "global.index-url": "https://pypi.example.com/simple",
                "global.extra-index-url": "https://extra.repo/simple",
            }
        )
        assert len(indexes) == 1
        assert len(extras) == 1
        assert indexes[0]["url"] == "https://pypi.example.com/simple"
        assert extras[0]["url"] == "https://extra.repo/simple"

    # ------------------------------------------------------------------
    # Empty / no relevant keys
    # ------------------------------------------------------------------

    def test_empty_config_returns_empty_lists(self):
        indexes, extras = self._call({})
        assert indexes == []
        assert extras == []

    def test_irrelevant_keys_are_ignored(self):
        indexes, extras = self._call({"global.timeout": "60", "global.retries": "5"})
        assert indexes == []
        assert extras == []

    @pytest.mark.parametrize(
        "url",
        [
            # The trusted host is only a suffix of the real host.
            "https://private.repo.evil.example/simple",
            # The trusted host appears in the path, not the authority.
            "https://evil.example/private.repo/simple",
            # The trusted host appears in the userinfo, not the authority.
            "https://user:private.repo@evil.example/simple",
        ],
    )
    def test_trusted_host_substring_elsewhere_keeps_verify_ssl(self, url):
        """trusted-host matches the URL host exactly, not any substring.

        A substring check would disable SSL verification for a different
        host that merely contains the trusted name.
        """
        indexes, extras = self._call(
            {"global.index-url": url, "global.extra-index-url": url},
            trusted_host_map={"global.trusted-host": "private.repo"},
        )
        assert indexes[0]["verify_ssl"] is True
        assert extras[0]["verify_ssl"] is True

    def test_trusted_host_case_insensitive(self):
        indexes, _ = self._call(
            {"global.index-url": "https://private.repo/simple"},
            trusted_host_map={"global.trusted-host": "PRIVATE.Repo"},
        )
        assert indexes[0]["verify_ssl"] is False

    def test_trusted_host_with_port_matches_only_that_port(self):
        indexes, _ = self._call(
            {"global.index-url": "https://private.repo:9999/simple"},
            trusted_host_map={"global.trusted-host": "private.repo:8443"},
        )
        assert indexes[0]["verify_ssl"] is True
        indexes, _ = self._call(
            {"global.index-url": "https://private.repo:8443/simple"},
            trusted_host_map={"global.trusted-host": "private.repo:8443"},
        )
        assert indexes[0]["verify_ssl"] is False


@pytest.mark.core
def test_get_activate_script_windows_full_path():
    """Test that _get_activate_script handles Windows full paths with .exe extension.

    Windows shell settings can contain a full executable path, e.g.
    'C:\\Program Files\\PowerShell\\7\\pwsh.exe'. The function must correctly
    identify the shell from the path stem, not the endswith check.
    See: https://github.com/pypa/pipenv/issues/6532
    """
    venv = "/path/to/venv"

    # PowerShell 7 (pwsh) - Windows full path
    script = _get_activate_script(r"C:\Program Files\PowerShell\7\pwsh.exe", venv)
    assert ".ps1" in script

    # Windows PowerShell (powershell) - Windows full path
    script = _get_activate_script(
        r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe", venv
    )
    assert ".ps1" in script

    # Bare shell names still work (POSIX-style)
    script = _get_activate_script("pwsh", venv)
    assert ".ps1" in script

    script = _get_activate_script("powershell", venv)
    assert ".ps1" in script


def test_get_activate_script_powershell_quotes_path_with_space():
    """PowerShell has no backslash escapes, so the path is quoted instead."""
    if os.name == "nt":
        venv = r"C:\Users\Jae Min\.virtualenvs\proj-abc"
        expected = r". 'C:\Users\Jae Min\.virtualenvs\proj-abc\Scripts\Activate.ps1'"
    else:
        venv = "/home/jae min/.virtualenvs/proj-abc"
        expected = ". '/home/jae min/.virtualenvs/proj-abc/bin/activate.ps1'"
    assert _get_activate_script("pwsh", venv).strip() == expected
    assert _get_activate_script("powershell", venv).strip() == expected


def test_get_activate_script_powershell_non_ascii_path_is_ascii():
    """PowerShell decodes pipenv's output with the console code page, which is
    not the one Python writes with, so non-ASCII characters are spelled as
    [char] codes to keep ``pipenv activate | Invoke-Expression`` working.
    """
    if os.name == "nt":
        venv = "C:\\Users\\Jos\u00e9 $x\\.virtualenvs\\proj-abc"
        expected = (
            r'. "C:\Users\Jos$([char]0x00e9) `$x\.virtualenvs\proj-abc'
            r'\Scripts\Activate.ps1"'
        )
    else:
        venv = "/home/jos\u00e9 $x/.virtualenvs/proj-abc"
        expected = (
            '. "/home/jos$([char]0x00e9) `$x/.virtualenvs/proj-abc/bin/activate.ps1"'
        )
    script = _get_activate_script("pwsh", venv).strip()
    assert script == expected
    assert script.isascii()
    emoji = _get_activate_script("powershell", venv.replace("\u00e9", "\U0001f600"))
    assert "$([char]0xd83d)$([char]0xde00)" in emoji


@pytest.mark.skipif(os.name != "nt", reason="Windows virtualenv layout only")
def test_get_activate_script_posix_shell_on_windows():
    r"""Git Bash on Windows needs forward slashes and the Scripts directory.

    Backslashes are escape characters to bash, so ``source C:\Users\...``
    loses them, and a Windows virtualenv has no ``bin/activate`` at all.
    """
    venv = r"C:\Users\Jae Min\.virtualenvs\proj-abc"
    script = _get_activate_script("bash", venv).strip()
    assert script == r"source C:/Users/Jae\ Min/.virtualenvs/proj-abc/Scripts/activate"
    script = _get_activate_script(r"C:\Program Files\Git\bin\bash.exe", venv)
    assert script.strip().endswith("/Scripts/activate")


def test_get_activate_script_escapes_quotes_for_posix_shells():
    """A quote in the path (C:\\Users\\IanO'Neill, #6795) must not open an
    unterminated string in bash, zsh or fish."""
    venv = "/home/IanO'Neill/x\"y;z/.virtualenvs/proj-abc"
    bin_dir = "Scripts" if os.name == "nt" else "bin"
    expected = (
        f"source /home/IanO\\'Neill/x\\\"y\\;z/.virtualenvs/proj-abc/{bin_dir}/activate"
    )
    assert _get_activate_script("bash", venv).strip() == expected
    assert _get_activate_script("fish", venv).strip() == expected + ".fish"


@pytest.mark.core
@pytest.mark.parametrize(
    "shell, command",
    [
        ("/bin/sh", "."),
        ("dash", "."),
        ("ash", "."),
        ("ksh", "."),
        ("bash", "source"),
        ("zsh", "source"),
    ],
)
def test_get_activate_script_uses_dot_for_plain_posix_shells(shell, command):
    """``source`` is not in POSIX, and dash has no such command.

    See: https://github.com/pypa/pipenv/issues/1371
    """
    bin_dir = "Scripts" if os.name == "nt" else "bin"
    script = _get_activate_script(shell, "/venvs/proj-abc").strip()
    assert script == f"{command} /venvs/proj-abc/{bin_dir}/activate"


@pytest.mark.core
@pytest.mark.skipif(os.name == "nt", reason="PTY/pexpect not available on Windows")
def test_fork_compat_sentinel_handshake():
    """Regression test for GH-3615, GH-6572, GH-6633.

    fork_compat hands a newly-spawned interactive shell over to
    ``pexpect.interact()`` after sending a few internal setup commands
    (source activate, deactivate wrapper).  To avoid leaking any of those
    setup commands (or sentinel text) into the user's terminal the
    implementation MUST:

    * Wait for the shell to finish its startup before sending activate
      (GH-3615) — oh-my-zsh's update dialogue otherwise consumes activate.
    * NOT call ``c.setecho(True/False)`` at all (GH-6633) — toggling kernel
      pty ECHO fights with the shell's own readline termios management and
      produces either permanently-disabled echo (GH-6572) or double-echoed
      keystrokes (GH-6633: ``1234`` → ``11223344``).
    * Drain the final sentinel twice — once for the shell echoing the
      ``echo …`` command back at us, once for the command's actual output —
      so no ``__PIPENV_SHELL_READY__`` text is left in the pexpect buffer
      for ``interact()`` to flush to stdout.
    """
    from pipenv.shells import Shell

    shell = Shell("/bin/bash")

    mock_child = MagicMock()
    mock_child.expect.return_value = 0  # every expect() succeeds
    mock_child.interact.return_value = None
    mock_child.exitstatus = 0

    call_order = []

    def _setecho(state):
        call_order.append(("setecho", state))

    def _sendline(line):
        call_order.append(("sendline", line))

    def _expect(pattern, timeout=30):
        call_order.append(("expect", pattern))
        return 0

    mock_child.setecho.side_effect = _setecho
    mock_child.sendline.side_effect = _sendline
    mock_child.expect.side_effect = _expect

    with (
        patch("pipenv.vendor.pexpect.spawn", return_value=mock_child),
        patch(
            "pipenv.shells._get_activate_script", return_value="source /venv/bin/activate"
        ),
        patch("pipenv.shells._get_deactivate_wrapper_script", return_value=""),
        patch("pipenv.shells.get_terminal_size") as mock_size,
        patch("pipenv.shells.temp_environ"),
        patch("pipenv.shells.signal.signal"),
        patch("sys.exit"),
    ):
        mock_size.return_value = MagicMock(lines=24, columns=80)

        shell.fork_compat("/path/to/venv", "/project", [])

    # GH-6633: fork_compat must NOT touch setecho — the shell's own readline
    # is responsible for termios, and toggling pty ECHO fights with it.
    setecho_calls = [item for item in call_order if item[0] == "setecho"]
    assert setecho_calls == [], (
        f"fork_compat must not call setecho at all (GH-6633), got: {setecho_calls}"
    )

    # GH-3615: startup sentinel expect must precede the activate sendline.
    startup_expect_idx = next(
        i
        for i, item in enumerate(call_order)
        if item[0] == "expect" and "__PIPENV_STARTUP_READY__" in str(item[1])
    )
    activate_idx = next(
        i
        for i, item in enumerate(call_order)
        if item == ("sendline", "source /venv/bin/activate")
    )
    assert startup_expect_idx < activate_idx, (
        "Startup sentinel expect must complete before the activate script "
        "is sent (GH-3615)"
    )

    # Ready sentinel must be sent AFTER activate.
    ready_send_idx = next(
        i
        for i, item in enumerate(call_order)
        if item[0] == "sendline" and "__PIPENV_SHELL_READY__" in item[1]
    )
    assert activate_idx < ready_send_idx, "Ready sentinel must be sent after activate"

    # GH-6633 / GH-6636: the ready sentinel must be expected TWICE so the
    # command-echo copy and the actual-output copy are both consumed from
    # the pexpect buffer — otherwise ``__PIPENV_SHELL_READY__`` leaks to
    # the user's terminal when interact() flushes the buffer.
    ready_expects = [
        item
        for item in call_order
        if item[0] == "expect" and "__PIPENV_SHELL_READY__" in str(item[1])
    ]
    assert len(ready_expects) >= 2, (
        "Ready sentinel must be expected twice so both the command-echo and "
        f"output-echo copies are drained (GH-6633), got {len(ready_expects)}"
    )


@pytest.mark.core
def test_install_uses_metadata_name_for_headers():
    """Regression test for GH-5717: headers directory must use the wheel's
    own metadata name (original casing) rather than the canonicalised/
    lowercased requirement name that comes from the lockfile.

    Example: CPyCppyy is stored as 'cpycppyy' in the lockfile (due to
    pep423_name() in LockedRequirement.from_install_requirement), so self.req.name
    is 'cpycppyy'.  But the wheel's METADATA has 'Name: CPyCppyy'.
    The headers must land in …/include/site/pythonX.Y/CPyCppyy/ not
    …/cpycppyy/ so that downstream consumers (cppyy) can find them.

    The fix reads self.metadata["Name"] from the wheel and passes that as
    dist_name to get_scheme() and install_wheel(), overriding the lowercase
    req.name.
    """
    from pipenv.patched.pip._internal.req.req_install import InstallRequirement

    captured = {}

    def fake_get_scheme(dist_name, **kwargs):
        captured["dist_name"] = dist_name
        return MagicMock()

    def fake_install_wheel(name, *args, **kwargs):
        captured["install_name"] = name

    mock_req = MagicMock()
    mock_req.name = "cpycppyy"  # lowercase — as stored in the lockfile

    ireq = InstallRequirement.__new__(InstallRequirement)
    ireq.req = mock_req
    ireq.isolated = False
    ireq.local_file_path = "/fake/CPyCppyy-1.12.13-cp312-cp312-linux_x86_64.whl"
    ireq.install_succeeded = None
    ireq.user_supplied = True

    # is_wheel, is_direct, and metadata are all read-only properties on
    # InstallRequirement, so they must be patched at the class level.
    # metadata returns a dict-like object mimicking the wheel's METADATA file.
    metadata_mock = {"Name": "CPyCppyy"}
    with (
        patch.object(
            InstallRequirement, "is_wheel", new_callable=PropertyMock, return_value=True
        ),
        patch.object(
            InstallRequirement, "is_direct", new_callable=PropertyMock, return_value=False
        ),
        patch.object(
            InstallRequirement,
            "metadata",
            new_callable=PropertyMock,
            return_value=metadata_mock,
        ),
        patch(
            "pipenv.patched.pip._internal.req.req_install.get_scheme",
            side_effect=fake_get_scheme,
        ),
        patch(
            "pipenv.patched.pip._internal.operations.install.wheel.install_wheel",
            side_effect=fake_install_wheel,
        ),
    ):
        ireq.install()

    assert captured["dist_name"] == "CPyCppyy", (
        f"get_scheme should receive 'CPyCppyy' (from wheel metadata) not {captured['dist_name']!r}"
    )
    assert captured["install_name"] == "CPyCppyy", (
        f"install_wheel should receive 'CPyCppyy' (from wheel metadata) not {captured['install_name']!r}"
    )


@pytest.mark.core
def test_get_deactivate_wrapper_script_windows_full_path():
    """Test that _get_deactivate_wrapper_script handles Windows full paths with .exe extension.

    See: https://github.com/pypa/pipenv/issues/6532
    """
    # PowerShell 7 (pwsh) - Windows full path
    script = _get_deactivate_wrapper_script(r"C:\Program Files\PowerShell\7\pwsh.exe")
    assert "PIPENV_ACTIVE" in script
    assert "Remove-Item" in script

    # Windows PowerShell (powershell) - Windows full path
    script = _get_deactivate_wrapper_script(
        r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe"
    )
    assert "PIPENV_ACTIVE" in script
    assert "Remove-Item" in script


# ── Tests for [build-system] support (issue #3651) ──────────────────────────


@pytest.mark.core
def test_build_system_excluded_from_non_category_sections():
    """[build-system] must be listed in NON_CATEGORY_SECTIONS so it is never
    treated as a package category by get_package_categories."""
    assert "build-system" in NON_CATEGORY_SECTIONS


@pytest.mark.core
def test_pipfile_build_requires_empty_when_no_section(project):
    """pipfile.build_requires returns [] when Pipfile has no [build-system]."""
    with (
        patch.object(
            type(project.pipfile),
            "exists",
            new_callable=PropertyMock,
            return_value=True,
        ),
        patch.object(
            type(project.pipfile),
            "parsed",
            new_callable=PropertyMock,
            return_value={},
        ),
    ):
        assert project.pipfile.build_requires == []


@pytest.mark.core
def test_pipfile_build_requires_empty_when_no_pipfile(project):
    """pipfile.build_requires returns [] when there is no Pipfile at all."""
    with patch.object(
        type(project.pipfile),
        "exists",
        new_callable=PropertyMock,
        return_value=False,
    ):
        assert project.pipfile.build_requires == []


@pytest.mark.core
def test_pipfile_build_requires_reads_requires_list(project):
    """pipfile.build_requires returns the list of packages from [build-system].requires."""
    fake_pipfile = {
        "build-system": {
            "requires": ["stwrapper>=1.0", "setuptools>=40.8.0", "wheel"],
        }
    }
    with (
        patch.object(
            type(project.pipfile),
            "exists",
            new_callable=PropertyMock,
            return_value=True,
        ),
        patch.object(
            type(project.pipfile),
            "parsed",
            new_callable=PropertyMock,
            return_value=fake_pipfile,
        ),
    ):
        result = project.pipfile.build_requires
        assert result == ["stwrapper>=1.0", "setuptools>=40.8.0", "wheel"]


@pytest.mark.core
def test_build_system_not_in_package_categories(project):
    """get_package_categories must never include 'build-system' (or its lockfile
    counterpart) in the returned list."""
    fake_pipfile = {
        "source": [
            {"url": "https://pypi.org/simple", "verify_ssl": True, "name": "pypi"}
        ],
        "packages": {"requests": "*"},
        "dev-packages": {"pytest": "*"},
        "build-system": {"requires": ["setuptools"]},
    }
    with (
        patch.object(
            type(project.pipfile),
            "exists",
            new_callable=PropertyMock,
            return_value=True,
        ),
        patch.object(
            type(project.pipfile),
            "parsed",
            new_callable=PropertyMock,
            return_value=fake_pipfile,
        ),
    ):
        categories = project.pipfile.get_package_categories()
        assert "build-system" not in categories
        lockfile_categories = project.pipfile.get_package_categories(for_lockfile=True)
        assert "build-system" not in lockfile_categories


@pytest.mark.core
def test_install_build_system_packages_no_op_when_empty(project):
    """install_build_system_packages does nothing when pipfile.build_requires is []."""
    from pipenv.routines.install import install_build_system_packages

    with (
        patch.object(
            type(project.pipfile),
            "build_requires",
            new_callable=PropertyMock,
            return_value=[],
        ),
        patch("pipenv.routines.install.pip_install_deps") as mock_pip_install,
    ):
        install_build_system_packages(project)
        mock_pip_install.assert_not_called()


@pytest.mark.core
def test_install_build_system_packages_calls_pip_install(project):
    """install_build_system_packages calls pip_install_deps with the build requires."""
    from pipenv.routines.install import install_build_system_packages

    build_requires = ["stwrapper>=1.0", "setuptools"]

    # Create a fake subprocess result that succeeds
    fake_proc = MagicMock()
    fake_proc.returncode = 0
    fake_proc.communicate.return_value = (b"", b"")

    with (
        patch.object(
            type(project.pipfile),
            "build_requires",
            new_callable=PropertyMock,
            return_value=build_requires,
        ),
        patch.object(
            type(project),
            "settings",
            new_callable=PropertyMock,
            return_value={},
        ),
        patch(
            "pipenv.routines.install.get_source_list",
            return_value=[
                {"url": "https://pypi.org/simple", "verify_ssl": True, "name": "pypi"}
            ],
        ),
        patch(
            "pipenv.routines.install.pip_install_deps",
            return_value=[fake_proc],
        ) as mock_pip_install,
    ):
        install_build_system_packages(project)

    mock_pip_install.assert_called_once()
    call_kwargs = mock_pip_install.call_args
    assert call_kwargs[1]["deps"] == build_requires
    assert call_kwargs[1]["ignore_hashes"] is True


# --- Tests for --extras CLI option ---


@pytest.mark.core
def test_parse_extras_single():
    """Test that extras_option parses a single extra category."""
    from pipenv.cli.options import parse_categories

    result = parse_categories("systemd")
    assert result == ["systemd"]


@pytest.mark.core
def test_parse_extras_multiple_comma():
    """Test that extras_option parses comma-separated extras."""
    from pipenv.cli.options import parse_categories

    result = parse_categories("systemd,monitoring")
    assert result == ["systemd", "monitoring"]


@pytest.mark.core
def test_parse_extras_multiple_space():
    """Test that extras_option parses space-separated extras."""
    from pipenv.cli.options import parse_categories

    result = parse_categories("systemd monitoring")
    assert result == ["systemd", "monitoring"]


@pytest.mark.core
def test_parse_categories_mixed_separators():
    from pipenv.cli.options import parse_categories

    assert parse_categories(" \tsystemd, monitoring\n docs\t") == [
        "systemd",
        "monitoring",
        "docs",
    ]


@pytest.mark.core
@pytest.mark.parametrize(
    "command, options, expected",
    [
        ("sync", ["--extras", "systemd"], ["packages", "systemd"]),
        ("install", ["--extras", "web,api web"], ["packages", "web", "api"]),
        (
            "sync",
            ["--categories", "packages,web", "--extras", "web api"],
            ["packages", "web", "api"],
        ),
        ("sync", ["--dev", "--extras", "web"], ["packages", "dev-packages", "web"]),
        ("install", ["--dev", "--extras", "web", "six"], ["dev-packages", "web"]),
        ("uninstall", ["--extras", "web", "six"], ["packages", "web"]),
        ("uninstall", ["--dev", "--extras", "web", "six"], ["dev-packages", "web"]),
    ],
)
@pytest.mark.parametrize("has_pylock", [False, True])
def test_extras_option(tmp_path, monkeypatch, has_pylock, command, options, expected):
    from pipenv.cli.options import apply_extra_categories, build_parser, build_state

    monkeypatch.chdir(tmp_path)
    (tmp_path / "Pipfile").write_text("[packages]\n")
    if has_pylock:
        (tmp_path / "pylock.toml").write_text('lock-version = "1.0"\n')
    args = build_parser().parse_args([command, *options])
    state = build_state(args)
    apply_extra_categories(args, state)
    assert state.installstate.categories == expected


@pytest.mark.core
@pytest.mark.parametrize("command", ["install", "sync", "uninstall", "update"])
@pytest.mark.parametrize("options, expected", [([], []), (["--categories=ci"], ["ci"])])
@pytest.mark.parametrize("manifest", ["pylock.toml", "pyproject.toml"])
def test_extras_are_not_categories_without_pipfile(
    tmp_path, monkeypatch, command, options, expected, manifest
):
    """An extra and a dependency group can have the same name."""
    from pipenv.cli.options import apply_extra_categories, build_parser, build_state

    monkeypatch.chdir(tmp_path)
    (tmp_path / manifest).write_text("")
    if manifest == "pyproject.toml":
        monkeypatch.setenv("PIPENV_PIPFILE", str(tmp_path / manifest))
    args = build_parser().parse_args([command, "--extras", "cli", *options])
    state = build_state(args)
    apply_extra_categories(args, state)
    assert state.installstate.extras == "cli"
    assert state.installstate.categories == expected


@pytest.mark.core
@pytest.mark.parametrize(
    "command, options, expected",
    [
        ("sync", [], ["packages", "docs", "web"]),
        ("update", [], ["packages", "docs", "web"]),
        ("sync", ["--dev"], ["packages", "dev-packages", "web"]),
        ("update", ["--dev"], ["packages", "dev-packages", "web"]),
        ("sync", ["--categories", "ci"], ["packages", "ci", "web"]),
        ("update", ["--categories", "ci"], ["packages", "ci", "web"]),
        ("update", ["six"], ["docs"]),
        ("update", ["-e", "./demo"], ["docs"]),
    ],
)
def test_extras_with_default_categories(
    tmp_path, monkeypatch, command, options, expected
):
    from pipenv.cli.command import _DISPATCH
    from pipenv.cli.options import build_parser, build_state

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PIPENV_DEFAULT_CATEGORIES", "docs")
    (tmp_path / "Pipfile").write_text("[packages]\n[docs]\n[web]\n")
    args = build_parser().parse_args([command, "--extras", "web", *options])
    with patch(f"pipenv.routines.{command}.do_{command}") as routine:
        _DISPATCH[command](args, build_state(args))
    assert list(routine.call_args.args[1].package_selection.categories) == expected


@pytest.mark.core
@pytest.mark.parametrize(
    "manifest, expected",
    [
        ("pyproject.toml", ["docs", "dev-packages", "lint"]),
        ("Pipfile", ["docs", "Dev", "lint", "develop", "dev", "dev-packages"]),
    ],
)
@pytest.mark.parametrize("use_default", [False, True])
def test_dev_category_alias(tmp_path, monkeypatch, manifest, expected, use_default):
    from pipenv.cli.options import (
        apply_default_categories,
        apply_dev_group,
        build_parser,
        build_state,
    )

    monkeypatch.chdir(tmp_path)
    if manifest == "pyproject.toml":
        (tmp_path / manifest).write_text('[dependency-groups]\nDev = ["iniconfig"]\n')
    else:
        (tmp_path / manifest).write_text('[dev]\niniconfig = "*"\n')
    categories = "docs,Dev lint develop dev dev-packages"
    if use_default:
        monkeypatch.setenv("PIPENV_DEFAULT_CATEGORIES", categories)
        args = build_parser().parse_args(["sync"])
    else:
        args = build_parser().parse_args(["requirements", "--categories", categories])

    state = build_state(args)
    apply_dev_group(args, state)
    apply_default_categories(args, state)
    if use_default:
        assert args.categories is None
    else:
        assert args.categories == (
            "docs,dev-packages,lint" if manifest == "pyproject.toml" else categories
        )
    assert state.installstate.categories == expected


@pytest.mark.core
@pytest.mark.parametrize("command", ["audit", "sbom", "verify"])
def test_dev_category_with_explicit_lockfile(tmp_path, monkeypatch, command):
    from pipenv.cli.options import (
        apply_default_categories,
        apply_dev_group,
        build_parser,
        build_state,
    )

    monkeypatch.chdir(tmp_path)
    (tmp_path / "pyproject.toml").write_text('[dependency-groups]\ndev = ["iniconfig"]\n')
    args = build_parser().parse_args(
        [command, "--lockfile", "other/pylock.toml", "--categories", "dev"]
    )

    state = build_state(args)
    apply_dev_group(args, state)
    apply_default_categories(args, state)
    assert args.categories == "dev"
    assert state.installstate.categories == ["dev"]


@pytest.mark.core
@pytest.mark.parametrize("use_default", [False, True])
@pytest.mark.parametrize("load_dotenv", [False, True])
def test_dev_category_alias_uses_dotenv_manifest(
    tmp_path, monkeypatch, use_default, load_dotenv
):
    from pipenv.cli.command import _DISPATCH, cli
    from pipenv.cli.options import apply_default_categories

    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("PIPENV_PIPFILE", raising=False)
    monkeypatch.delenv("PIPENV_DOTENV_LOCATION", raising=False)
    if load_dotenv:
        monkeypatch.delenv("PIPENV_DONT_LOAD_ENV", raising=False)
    else:
        monkeypatch.setenv("PIPENV_DONT_LOAD_ENV", "1")
    (tmp_path / "pyproject.toml").write_text('[dependency-groups]\ndev = ["pytest"]\n')
    (tmp_path / "legacy").mkdir()
    pipfile = tmp_path / "legacy" / "Pipfile"
    pipfile.write_text('[dev]\niniconfig = "*"\n')
    (tmp_path / ".env").write_text(
        "PIPENV_PIPFILE=legacy/Pipfile\nPIPENV_DEFAULT_CATEGORIES=dev\n"
    )
    expected = "dev" if load_dotenv else "dev-packages"
    if use_default:
        if load_dotenv:
            monkeypatch.delenv("PIPENV_DEFAULT_CATEGORIES", raising=False)
        else:
            monkeypatch.setenv("PIPENV_DEFAULT_CATEGORIES", "dev")
        argv = ["pipenv", "sync"]
    else:
        argv = ["pipenv", "requirements", "--categories", "dev"]
    monkeypatch.setattr("sys.argv", argv)

    with temp_environ(), patch.dict(_DISPATCH, {argv[1]: MagicMock()}):
        assert cli() == 0
        args, state = _DISPATCH[argv[1]].call_args.args
        apply_default_categories(args, state)  # as cmd_sync does

    if load_dotenv:
        assert state.project.s.PIPENV_PIPFILE == str(pipfile.resolve())
    assert args.categories == (None if use_default else expected)
    assert state.installstate.categories == [expected]


# --- Tests for shell detection (GH-5478) ---


@pytest.mark.core
def test_detect_info_prefers_shell_env_on_windows():
    """On Windows, prefer $SHELL to avoid selecting a pyenv cmd shim.

    See: https://github.com/pypa/pipenv/issues/5478
    """
    from pathlib import PurePosixPath

    from pipenv.shells import detect_info

    mock_project = MagicMock()
    mock_project.s.PIPENV_SHELL_EXPLICIT = None
    mock_project.s.PIPENV_SHELL = "/usr/bin/bash"

    # Patch both os.name and Path to avoid WindowsPath instantiation on Linux.
    with patch("pipenv.shells.os.name", "nt"), patch("pipenv.shells.Path", PurePosixPath):
        name, path = detect_info(mock_project)
        assert name == "bash"
        assert path == "/usr/bin/bash"


@pytest.mark.core
def test_detect_info_explicit_takes_priority_over_shell_env():
    """PIPENV_SHELL_EXPLICIT should always win, even on Windows."""
    from pathlib import PurePosixPath

    from pipenv.shells import detect_info

    mock_project = MagicMock()
    mock_project.s.PIPENV_SHELL_EXPLICIT = "/usr/bin/cmd"
    mock_project.s.PIPENV_SHELL = "/usr/bin/bash"

    # Patch both os.name and Path to avoid WindowsPath instantiation on Linux.
    with patch("pipenv.shells.os.name", "nt"), patch("pipenv.shells.Path", PurePosixPath):
        name, path = detect_info(mock_project)
        assert name == "cmd"
        assert path == "/usr/bin/cmd"


@pytest.mark.core
def test_detect_info_prefers_running_shell_on_posix():
    from pipenv.shells import detect_info

    project = MagicMock()
    project.s.PIPENV_SHELL_EXPLICIT = None
    project.s.PIPENV_SHELL = "/bin/bash"

    with (
        patch("pipenv.shells.os.name", "posix"),
        patch("pipenv.shells.os.getppid", return_value=42),
        patch(
            "pipenv.shells._parent_command", side_effect=[(20, ["uv"]), (1, ["/bin/zsh"])]
        ) as lookup,
    ):
        assert detect_info(project) == ("zsh", "/bin/zsh")
        lookup.assert_called_with(20)


@pytest.mark.core
def test_detect_info_falls_back_to_shell_env():
    from pipenv.shells import ShellDetectionFailure, detect_info

    project = MagicMock()
    project.s.PIPENV_SHELL_EXPLICIT = None
    project.s.PIPENV_SHELL = "/bin/bash"
    with (
        patch("pipenv.shells._parent_command", side_effect=OSError),
        patch("pipenv.shells._windows_shell", return_value=None),
    ):
        assert detect_info(project) == ("bash", "/bin/bash")
        project.s.PIPENV_SHELL = None
        with pytest.raises(ShellDetectionFailure):
            detect_info(project)


# --- Regression tests for argparse migration (GH-6628, GH-6626) ---


@pytest.mark.core
def test_python_flag_before_subcommand_is_preserved():
    """Regression test for GH-6628: ``pipenv --python 3.11 sync`` must not
    lose the ``--python`` value when the subparser's default overwrites it.
    """
    from pipenv.cli.options import build_parser

    parser = build_parser()
    args, _ = parser.parse_known_args(["--python", "3.11", "sync"])

    # Fill in SUPPRESS defaults the same way cli() does.
    for attr in ("python", "pypi_mirror", "verbose", "quiet", "clear", "system"):
        if not hasattr(args, attr):
            setattr(args, attr, None)

    assert args.python == "3.11"


@pytest.mark.core
def test_python_flag_after_subcommand_is_preserved():
    """Regression test for GH-6628: ``pipenv sync --python 3.11`` must work."""
    from pipenv.cli.options import build_parser

    parser = build_parser()
    args, _ = parser.parse_known_args(["sync", "--python", "3.11"])

    for attr in ("python", "pypi_mirror", "verbose", "quiet", "clear", "system"):
        if not hasattr(args, attr):
            setattr(args, attr, None)

    assert args.python == "3.11"


@pytest.mark.core
def test_python_flag_defaults_to_none_when_absent():
    """When ``--python`` is not provided at all, state.python must be None."""
    from pipenv.cli.options import build_parser

    parser = build_parser()
    args, _ = parser.parse_known_args(["sync"])

    for attr in ("python", "pypi_mirror", "verbose", "quiet", "clear", "system"):
        if not hasattr(args, attr):
            setattr(args, attr, None)

    assert args.python is None


@pytest.mark.core
@pytest.mark.parametrize(
    "argv, value, expected",
    [
        (["install"], None, None),
        (["install"], "0", False),
        (["install"], "false", False),
        (["install"], "off", False),
        (["install"], "1", True),
        (["install"], "invalid", None),
        (["--site-packages", "install"], "0", True),
        (["--no-site-packages", "install"], "1", False),
        (["install", "--site-packages"], "0", True),
        (["install", "--no-site-packages"], "1", False),
    ],
)
def test_install_site_packages(monkeypatch, tmp_path, argv, value, expected):
    """Explicit flags on either side of install override PIPENV_SITE_PACKAGES."""
    from pipenv.cli.command import cli

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("sys.argv", ["pipenv", *argv])
    if value is None:
        monkeypatch.delenv("PIPENV_SITE_PACKAGES", raising=False)
    else:
        monkeypatch.setenv("PIPENV_SITE_PACKAGES", value)

    with patch("pipenv.routines.install.do_install") as install:
        assert cli() == 0
    assert install.call_args.args[1].target_env.site_packages is expected


@pytest.mark.core
def test_install_accepts_repeatable_config_settings():
    """Build backend settings should be parsed as package install options."""
    from pipenv.cli.options import build_parser

    parser = build_parser()
    args = parser.parse_args(
        [
            "install",
            "--editable",
            ".",
            "--config-settings",
            "editable_mode=strict",
            "--config-settings",
            "build_number=42",
        ]
    )

    assert args.config_settings == ["editable_mode=strict", "build_number=42"]


@pytest.mark.core
def test_run_passes_verbose_to_remaining():
    """Regression test for GH-6626: ``pipenv run ./manage.py test --verbose``
    must pass ``--verbose`` through to the user's process, not consume it as a
    pipenv flag.  As of #6641 pass-through args are captured in ``run_args``
    (argparse REMAINDER) rather than the top-level ``remaining`` list.
    """
    from pipenv.cli.options import build_parser

    parser = build_parser()
    args, remaining = parser.parse_known_args(["run", "./manage.py", "test", "--verbose"])
    passthrough = list(getattr(args, "run_args", []) or []) + list(remaining)
    assert "--verbose" in passthrough


@pytest.mark.core
def test_run_passes_short_v_to_remaining():
    """Regression test for GH-6626: ``-v`` after the run command must be
    passed through to the user's process.
    """
    from pipenv.cli.options import build_parser

    parser = build_parser()
    args, remaining = parser.parse_known_args(["run", "./manage.py", "test", "-v"])
    passthrough = list(getattr(args, "run_args", []) or []) + list(remaining)
    assert "-v" in passthrough


@pytest.mark.core
def test_run_passes_quiet_to_remaining():
    """Regression test for GH-6626: ``--quiet`` / ``-q`` must pass through."""
    from pipenv.cli.options import build_parser

    parser = build_parser()
    args, remaining = parser.parse_known_args(["run", "pytest", "-q", "--tb=short"])
    passthrough = list(getattr(args, "run_args", []) or []) + list(remaining)
    assert "-q" in passthrough
    assert "--tb=short" in passthrough


@pytest.mark.core
def test_run_system_flag_still_works():
    """``pipenv run --system python -c '...'`` must still recognise --system."""
    from pipenv.cli.options import build_parser

    parser = build_parser()
    args, remaining = parser.parse_known_args(
        ["run", "--system", "python", "-c", "print('hi')"]
    )

    for attr in ("python", "pypi_mirror", "verbose", "quiet", "clear", "system"):
        if not hasattr(args, attr):
            setattr(args, attr, None)

    assert args.system is True
    assert args.run_command == "python"
    passthrough = list(getattr(args, "run_args", []) or []) + list(remaining)
    assert passthrough == ["-c", "print('hi')"]


@pytest.mark.core
def test_run_passes_dash_h_through_to_command():
    """Regression test for GH-6641: ``pipenv run psql -h localhost`` must
    pass ``-h`` through to psql instead of consuming it as pipenv's help flag.
    """
    from pipenv.cli.options import build_parser

    parser = build_parser()
    args, remaining = parser.parse_known_args(["run", "psql", "-h", "localhost"])
    assert args.run_command == "psql"
    assert args.help is False
    passthrough = list(getattr(args, "run_args", []) or []) + list(remaining)
    assert passthrough == ["-h", "localhost"]


@pytest.mark.core
@pytest.mark.parametrize(
    ("argv", "command", "forwarded"),
    [
        (["webtest", "--", "--coverage"], "webtest", ["--", "--coverage"]),
        (["--system", "tool", "--"], "tool", ["--"]),
        (["tool", "--", "--", "-h"], "tool", ["--", "--", "-h"]),
        (["--", "-tool", "--", "--system"], "-tool", ["--", "--system"]),
        (["npm", "test", "--", "-v"], "npm", ["test", "--", "-v"]),
        (["--"], None, []),
    ],
)
def test_run_preserves_separators_after_command(argv, command, forwarded):
    from pipenv.cli.options import build_parser

    args = build_parser().parse_args(["run", *argv])
    assert args.run_command == command
    assert args.run_args == forwarded


@pytest.mark.core
def test_run_help_before_command_still_shows_help():
    """``pipenv run --help`` and ``pipenv run -h`` with no command must still
    trigger help (not be swallowed by the REMAINDER positional)."""
    from pipenv.cli.options import build_parser

    parser = build_parser()
    for flag in ("--help", "-h"):
        args, _ = parser.parse_known_args(["run", flag])
        assert args.help is True, f"{flag} failed to set help"
        assert args.run_command is None


# --- Regression test for shell history pollution (GH-6627) ---


@pytest.mark.core
@pytest.mark.skipif(os.name == "nt", reason="PTY/pexpect not available on Windows")
def test_fork_compat_sendline_commands_have_leading_space():
    """Regression test for GH-6627: internal sendline commands in fork_compat
    must be prefixed with a space so they are not recorded in shell history
    (most shells honour HISTCONTROL=ignorespace by default).
    """
    from pipenv.shells import Shell

    shell = Shell("/bin/bash")

    mock_child = MagicMock()
    mock_child.setecho.return_value = None
    mock_child.expect.return_value = 0
    mock_child.interact.return_value = None
    mock_child.exitstatus = 0

    sent_lines = []

    def _sendline(line):
        sent_lines.append(line)

    mock_child.sendline.side_effect = _sendline

    with (
        patch("pipenv.vendor.pexpect.spawn", return_value=mock_child),
        patch(
            "pipenv.shells._get_activate_script",
            return_value=" source /venv/bin/activate",
        ),
        patch(
            "pipenv.shells._get_deactivate_wrapper_script",
            return_value='eval "deactivate() { builtin deactivate; }"',
        ),
        patch("pipenv.shells.get_terminal_size") as mock_size,
        patch("pipenv.shells.temp_environ"),
        patch("pipenv.shells.signal.signal"),
        patch("sys.exit"),
    ):
        mock_size.return_value = MagicMock(lines=24, columns=80)

        shell.fork_compat("/path/to/venv", "/project", [])

    # Every internal sendline must start with a space.
    for line in sent_lines:
        assert line.startswith(" "), (
            f"sendline {line!r} must start with a space to avoid history pollution"
        )
