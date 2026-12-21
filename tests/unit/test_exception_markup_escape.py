"""Exception ``show()`` output must not interpret dynamic text as Rich markup.

Requirement strings carry extras brackets (``requests[security]``) and
resolver/pip output can contain closing-tag shapes (``[/tmp/build]``).
Printing either through Rich markup silently swallows the bracketed text
or raises ``MarkupError`` inside the error handler itself.
"""

import io
import re


def _plain(text):
    return re.sub(r"\x1b\[[0-9;]*m", "", text)


def _show(exc):
    out = io.StringIO()
    exc.show(file=out)
    return _plain(out.getvalue())


def test_pipenv_exception_preserves_extras_brackets():
    from pipenv.exceptions import PipenvException

    output = _show(PipenvException("Could not find requests[security]>=2"))
    assert "requests[security]>=2" in output


def test_pipenv_exception_show_survives_closing_tag_text():
    from pipenv.exceptions import PipenvException

    output = _show(PipenvException("error: [/tmp/build] failed"))
    assert "[/tmp/build] failed" in output


def test_install_error_preserves_extras_brackets():
    from pipenv.exceptions import InstallError

    output = _show(InstallError(["requests[security]"]))
    assert "requests[security]" in output


def test_resolution_failure_preserves_bracketed_resolver_output():
    from pipenv.exceptions import ResolutionFailure

    output = _show(ResolutionFailure("No matching distribution for requests[socks]==99"))
    assert "requests[socks]==99" in output


def test_uninstall_error_preserves_bracketed_package_and_output():
    from pipenv.exceptions import UninstallError

    output = _show(
        UninstallError(
            "requests[socks]",
            ["pip", "uninstall", "requests[socks]"],
            "error: [/tmp/build] failed",
            1,
        )
    )
    assert "requests[socks]" in output
    assert "[/tmp/build] failed" in output


def test_usage_error_preserves_brackets():
    from pipenv.exceptions import PipenvUsageError

    output = _show(PipenvUsageError("bad spec requests[security]"))
    assert "requests[security]" in output


def test_file_error_preserves_bracketed_path():
    from pipenv.exceptions import PipenvFileError

    output = _show(PipenvFileError("/tmp/[weird]/Pipfile"))
    assert "/tmp/[weird]/Pipfile" in output


def test_unstyle_survives_closing_tag_text():
    from pipenv.exceptions import unstyle

    assert unstyle("[/tmp] failed") == "[/tmp] failed"
