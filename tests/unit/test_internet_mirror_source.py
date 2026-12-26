"""Tests for :func:`pipenv.utils.internet.create_mirror_source`."""

from pipenv.utils.internet import create_mirror_source, is_pypi_url


def test_create_mirror_source_https_is_secure():
    assert (
        create_mirror_source("https://example.org/simple", "example")["verify_ssl"]
        is True
    )


def test_create_mirror_source_http_is_insecure():
    assert (
        create_mirror_source("http://example.org/simple", "example")["verify_ssl"]
        is False
    )


def test_create_mirror_source_file_is_secure():
    """file:// has no TLS to verify, so there's nothing to flag as
    untrusted - marking it verify_ssl=False would make
    prepare_pip_source_args emit a nonsensical "--trusted-host None"
    (file:// URLs have no host for pip's --trusted-host flag)."""
    assert create_mirror_source("file:///tmp/index", "local")["verify_ssl"] is True


def test_create_mirror_source_ftp_is_insecure():
    """Regression for a Copilot PR review finding on #6731: an earlier
    fix for file:// mirrors used `not url.startswith("http://")` to
    decide insecurity, which silently flipped every non-http:// scheme
    (not just file://) to "secure" - losing the --trusted-host flag
    that prepare_pip_source_args supplies for genuinely insecure
    mirrors like ftp://.
    """
    assert (
        create_mirror_source("ftp://example.org/simple", "example")["verify_ssl"] is False
    )


def test_create_mirror_source_uppercase_scheme_is_secure():
    """URL schemes are case-insensitive, so HTTPS/FILE mirrors get the
    same verify_ssl classification as their lowercase forms."""
    assert (
        create_mirror_source("HTTPS://example.org/simple", "example")["verify_ssl"]
        is True
    )
    assert create_mirror_source("FILE:///tmp/index", "local")["verify_ssl"] is True
    assert (
        create_mirror_source("HTTP://example.org/simple", "example")["verify_ssl"]
        is False
    )


def test_is_pypi_url_is_case_insensitive():
    assert is_pypi_url("HTTPS://PYPI.ORG/simple/")
    assert is_pypi_url("https://pypi.org/simple")
    assert not is_pypi_url("https://example.org/simple")


def test_is_pypi_url_path_and_unicode_host_are_not_folded():
    # Case folding stops at the scheme and ASCII hostname: an uppercase
    # path or a dotless-i lookalike host is a different index, not PyPI.
    assert not is_pypi_url("https://pypi.org/SIMPLE")
    assert not is_pypi_url("https://pyp\u0131.org/simple")


def test_is_pypi_url_rejects_path_parameters():
    assert not is_pypi_url("https://pypi.org/simple;other")
    assert not is_pypi_url("https://pypi.org/simple/;other")
    assert not is_pypi_url("https://pypi.org/simple;")


def test_create_pipfile_uppercase_extra_index_is_secure():
    """A mocked ``HTTPS://`` extra index must generate a source with
    ``verify_ssl=True`` so pip arguments carry no ``--trusted-host``."""
    from unittest.mock import MagicMock, patch

    from pipenv.project import Project
    from pipenv.utils.indexes import prepare_pip_source_args

    project = MagicMock()
    project.default_source = {
        "url": "https://pypi.org/simple",
        "verify_ssl": True,
        "name": "pypi",
    }
    project.s.PIPENV_DEFAULT_PYTHON_VERSION = None
    written = {}
    project.pipfile.write_toml.side_effect = written.update

    fake_cmd = MagicMock()
    fake_cmd.cmd_opts.get_option.return_value.default = ["HTTPS://example.org/simple"]
    with (
        patch(
            "pipenv.patched.pip._internal.commands.install.InstallCommand",
            return_value=fake_cmd,
        ),
        patch("pipenv.project.python_version", return_value="3.12"),
    ):
        Project.create_pipfile(project, python="/usr/bin/python3.12")

    source = written["source"][1]
    assert source == {
        "url": "HTTPS://example.org/simple",
        "verify_ssl": True,
        "name": "pip_index_0",
    }
    pip_args = prepare_pip_source_args(written["source"])
    assert "--trusted-host" not in pip_args
    assert "HTTPS://example.org/simple" in pip_args
