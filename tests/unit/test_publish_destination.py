"""Unit tests for :mod:`pipenv.routines.publish` — destination resolution.

Covers :func:`pipenv.routines.publish.resolve_repository`:

* built-in ``pypi`` / ``testpypi`` names (with and without a config file)
* ``.pypirc`` parsing in both the modern (``[distutils] index-servers``) and
  the legacy (lone ``[pypi]`` section) formats
* ``--repository-url`` / ``TWINE_REPOSITORY_URL`` direct URLs
* flag/env/flag-vs-env conflict detection
* missing vs. unparseable config files
* HTTPS enforcement and the loopback exception (http allowed only for
  localhost / 127.0.0.1 / ::1)
* userinfo stripping from the display URL and from the sanitized URL
"""

from __future__ import annotations

import argparse
from pathlib import Path

import pytest

from pipenv.routines.publish import (
    DEFAULT_REPOSITORY_URL,
    PublishUsageError,
    resolve_repository,
)


@pytest.fixture(autouse=True)
def clean_env(monkeypatch, tmp_path):
    """Isolate from the host environment: no TWINE_* vars, no ~/.pypirc."""
    for var in ("TWINE_REPOSITORY", "TWINE_REPOSITORY_URL", "TWINE_CONFIG_FILE"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    yield


def make_args(**overrides):
    args = argparse.Namespace(
        repository=None,
        repository_url=None,
        config_file=None,
    )
    for key, value in overrides.items():
        setattr(args, key, value)
    return args


def write_pypirc(tmp_path: Path, body: str) -> Path:
    path = tmp_path / ".pypirc"
    path.write_text(body, encoding="utf-8")
    return path


MODERN_PYPIRC = """\
[distutils]
index-servers =
    internal
    mirror

[internal]
repository = https://internal.example.com/legacy/
username = alice
password = super-secret

[mirror]
repository = https://mirror.example.com/legacy/
"""

LEGACY_PYPIRC = """\
[pypi]
repository = https://legacy.example.com/legacy/
username = bob
password = hunter2
"""


# ── built-ins ─────────────────────────────────────────────────────────────


def test_builtin_pypi_without_config():
    repo = resolve_repository(make_args(repository="pypi"))
    assert repo.url == "https://upload.pypi.org/legacy/"
    assert repo.display == "https://upload.pypi.org/legacy/"
    assert repo.source == "builtin"


def test_builtin_testpypi_without_config():
    repo = resolve_repository(make_args(repository="testpypi"))
    assert repo.url == "https://test.pypi.org/legacy/"
    assert repo.source == "builtin"


def test_builtin_names_are_case_insensitive():
    repo = resolve_repository(make_args(repository="PyPI"))
    assert repo.url == "https://upload.pypi.org/legacy/"


# ── default fallback ───────────────────────────────────────────────────────


def test_default_is_pypi_when_nothing_configured():
    repo = resolve_repository(make_args())
    assert repo.url == DEFAULT_REPOSITORY_URL
    assert repo.source == "default"


def test_missing_config_file_falls_through_to_default():
    args = make_args(config_file="/definitely/not/here/.pypirc")
    repo = resolve_repository(args)
    assert repo.url == DEFAULT_REPOSITORY_URL
    assert repo.source == "default"


def test_missing_config_file_still_allows_builtins():
    args = make_args(repository="testpypi", config_file="/definitely/not/here.pypirc")
    repo = resolve_repository(args)
    assert repo.url == "https://test.pypi.org/legacy/"
    assert repo.source == "builtin"


# ── flags and environment ──────────────────────────────────────────────────


def test_repository_url_flag():
    repo = resolve_repository(make_args(repository_url="https://example.com/legacy/"))
    assert repo.url == "https://example.com/legacy/"
    assert repo.source == "flag"


def test_repository_url_env(monkeypatch):
    monkeypatch.setenv("TWINE_REPOSITORY_URL", "https://env2.example.com/legacy/")
    repo = resolve_repository(make_args())
    assert repo.url == "https://env2.example.com/legacy/"
    assert repo.source == "env"


def test_env_repository_name(monkeypatch):
    monkeypatch.setenv("TWINE_REPOSITORY", "testpypi")
    repo = resolve_repository(make_args())
    assert repo.url == "https://test.pypi.org/legacy/"
    assert repo.source == "builtin"


def test_both_env_vars_set_is_an_error(monkeypatch):
    monkeypatch.setenv("TWINE_REPOSITORY", "pypi")
    monkeypatch.setenv("TWINE_REPOSITORY_URL", "https://example.com/")
    with pytest.raises(PublishUsageError, match="both set"):
        resolve_repository(make_args())


def test_flag_and_both_flags_is_an_error():
    with pytest.raises(PublishUsageError, match="mutually exclusive"):
        resolve_repository(
            make_args(repository="pypi", repository_url="https://example.com/")
        )


def test_flag_name_plus_env_url_conflict(monkeypatch):
    monkeypatch.setenv("TWINE_REPOSITORY_URL", "https://env.example.com/")
    with pytest.raises(PublishUsageError, match="conflicts"):
        resolve_repository(make_args(repository="pypi"))


def test_flag_url_plus_env_name_conflict(monkeypatch):
    monkeypatch.setenv("TWINE_REPOSITORY", "pypi")
    with pytest.raises(PublishUsageError, match="conflicts"):
        resolve_repository(make_args(repository_url="https://example.com/"))


def test_flag_wins_over_env_of_same_kind(monkeypatch):
    monkeypatch.setenv("TWINE_REPOSITORY", "pypi")
    repo = resolve_repository(make_args(repository="testpypi"))
    assert repo.url == "https://test.pypi.org/legacy/"


def test_flag_url_wins_over_env_url(monkeypatch):
    monkeypatch.setenv("TWINE_REPOSITORY_URL", "https://env.example.com/")
    repo = resolve_repository(make_args(repository_url="https://flag.example.com/"))
    assert repo.url == "https://flag.example.com/"
    assert repo.source == "flag"


@pytest.mark.parametrize("variable", ["TWINE_REPOSITORY", "TWINE_REPOSITORY_URL"])
@pytest.mark.parametrize("value", ["", "  "])
def test_blank_destination_never_defaults_to_pypi(monkeypatch, variable, value):
    monkeypatch.setenv(variable, value)
    with pytest.raises(PublishUsageError, match=variable):
        resolve_repository(make_args())
    with pytest.raises(PublishUsageError, match=variable):
        resolve_repository(make_args(repository="testpypi"))


# ── pypirc: modern format ──────────────────────────────────────────────────


def test_modern_pypirc_named_section(tmp_path):
    config = write_pypirc(tmp_path, MODERN_PYPIRC)
    repo = resolve_repository(make_args(repository="internal", config_file=str(config)))
    assert repo.url == "https://internal.example.com/legacy/"
    assert repo.source == "pypirc"


def test_modern_pypirc_second_section(tmp_path):
    config = write_pypirc(tmp_path, MODERN_PYPIRC)
    repo = resolve_repository(make_args(repository="mirror", config_file=str(config)))
    assert repo.url == "https://mirror.example.com/legacy/"
    assert repo.source == "pypirc"


def test_modern_pypirc_name_not_declared_falls_back_to_builtin(tmp_path):
    config = write_pypirc(tmp_path, MODERN_PYPIRC)
    repo = resolve_repository(make_args(repository="pypi", config_file=str(config)))
    assert repo.url == "https://upload.pypi.org/legacy/"
    assert repo.source == "builtin"


def test_modern_pypirc_unknown_name_errors(tmp_path):
    config = write_pypirc(tmp_path, MODERN_PYPIRC)
    with pytest.raises(PublishUsageError, match="nope"):
        resolve_repository(make_args(repository="nope", config_file=str(config)))


def test_modern_pypirc_declared_but_missing_section(tmp_path):
    config = write_pypirc(
        tmp_path,
        "[distutils]\nindex-servers = internal ghost\n\n[internal]\nrepository = https://i.example.com/\n",
    )
    with pytest.raises(PublishUsageError, match="ghost"):
        resolve_repository(make_args(repository="ghost", config_file=str(config)))


def test_modern_pypirc_section_without_repository_key(tmp_path):
    config = write_pypirc(
        tmp_path,
        "[distutils]\nindex-servers = internal\n\n[internal]\nusername = alice\n",
    )
    with pytest.raises(PublishUsageError, match="repository"):
        resolve_repository(make_args(repository="internal", config_file=str(config)))


def test_pypirc_overrides_builtin(tmp_path):
    config = write_pypirc(
        tmp_path,
        "[distutils]\nindex-servers = pypi\n\n[pypi]\nrepository = https://mirror.example.com/legacy/\n",
    )
    repo = resolve_repository(make_args(repository="pypi", config_file=str(config)))
    assert repo.url == "https://mirror.example.com/legacy/"
    assert repo.source == "pypirc"


# ── pypirc: legacy format ─────────────────────────────────────────────────


def test_legacy_pypirc_single_pypi_section(tmp_path):
    config = write_pypirc(tmp_path, LEGACY_PYPIRC)
    repo = resolve_repository(make_args(repository="pypi", config_file=str(config)))
    assert repo.url == "https://legacy.example.com/legacy/"
    assert repo.source == "pypirc"


# ── config file resolution order ───────────────────────────────────────────


def test_config_file_flag_beats_env(monkeypatch, tmp_path):
    config = write_pypirc(tmp_path, MODERN_PYPIRC)
    monkeypatch.setenv("TWINE_CONFIG_FILE", "/definitely/not/here.pypirc")
    repo = resolve_repository(make_args(repository="internal", config_file=str(config)))
    assert repo.url == "https://internal.example.com/legacy/"


def test_config_file_env_used_when_flag_absent(monkeypatch, tmp_path):
    config = write_pypirc(tmp_path, MODERN_PYPIRC)
    monkeypatch.setenv("TWINE_CONFIG_FILE", str(config))
    repo = resolve_repository(make_args(repository="internal"))
    assert repo.url == "https://internal.example.com/legacy/"


def test_config_file_env_unparseable(monkeypatch, tmp_path):
    config = write_pypirc(tmp_path, "this is [ not = valid ini\n[unclosed")
    monkeypatch.setenv("TWINE_CONFIG_FILE", str(config))
    with pytest.raises(PublishUsageError):
        resolve_repository(make_args(repository="internal"))


# ── unparseable config ─────────────────────────────────────────────────────


def test_unparseable_config_names_path(tmp_path):
    config = write_pypirc(tmp_path, "[broken\n\n[broken2\n")
    with pytest.raises(PublishUsageError) as excinfo:
        resolve_repository(make_args(repository="pypi", config_file=str(config)))
    assert str(config) in str(excinfo.value)


def test_unparseable_config_with_url_flag_is_ignored(tmp_path):
    # An explicit URL does not consult the config at all.
    config = write_pypirc(tmp_path, "[broken\n")
    repo = resolve_repository(
        make_args(repository_url="https://example.com/", config_file=str(config))
    )
    assert repo.url == "https://example.com/"


# ── HTTPS enforcement ──────────────────────────────────────────────────────


def test_http_non_loopback_rejected():
    with pytest.raises(PublishUsageError, match="insecure"):
        resolve_repository(make_args(repository_url="http://example.com/legacy/"))


def test_http_loopback_allowed():
    for url in (
        "http://localhost/simple/",
        "http://localhost:8080/legacy/",
        "http://127.0.0.1/",
        "http://127.0.0.1:9999/pkg/",
        "http://[::1]/",
        "http://[::1]:8080/pkg/",
    ):
        repo = resolve_repository(make_args(repository_url=url))
        assert repo.url == url
        assert repo.source == "flag"


def test_http_loopback_display_includes_brackets():
    repo = resolve_repository(make_args(repository_url="http://[::1]:8080/pkg/"))
    assert repo.display == "http://[::1]:8080/pkg/"


def test_http_other_loopback_like_hosts_rejected():
    with pytest.raises(PublishUsageError):
        resolve_repository(make_args(repository_url="http://127.0.0.2/"))


def test_ftp_scheme_rejected():
    with pytest.raises(PublishUsageError, match="https"):
        resolve_repository(make_args(repository_url="ftp://example.com/"))


def test_missing_scheme_rejected():
    with pytest.raises(PublishUsageError, match="absolute"):
        resolve_repository(make_args(repository_url="example.com/legacy/"))


def test_missing_host_rejected():
    with pytest.raises(PublishUsageError):
        resolve_repository(make_args(repository_url="https://"))


def test_invalid_port_rejected():
    with pytest.raises(PublishUsageError):
        resolve_repository(make_args(repository_url="https://example.com:99999/"))


def test_https_with_port_allowed():
    repo = resolve_repository(
        make_args(repository_url="https://example.com:8443/legacy/")
    )
    assert repo.display == "https://example.com:8443/legacy/"


# ── credentials ────────────────────────────────────────────────────────────


def test_userinfo_stripped_from_url_and_display():
    repo = resolve_repository(
        make_args(repository_url="https://alice:s3cret@example.com/legacy/")
    )
    assert "alice" not in repo.url
    assert "s3cret" not in repo.url
    assert "alice" not in repo.display
    assert "s3cret" not in repo.display
    assert repo.url == "https://example.com/legacy/"
    assert repo.display == "https://example.com/legacy/"


def test_userinfo_warning_printed(capsys):
    resolve_repository(
        make_args(repository_url="https://alice:s3cret@example.com/legacy/")
    )
    captured = capsys.readouterr()
    assert "s3cret" not in captured.err
    assert "credentials" in captured.err.lower()


def test_credentials_error_message_redacted(tmp_path):
    # If an error message must include the URL, credentials must not appear.
    with pytest.raises(PublishUsageError) as excinfo:
        resolve_repository(
            make_args(repository_url="http://alice:s3cret@example.com/legacy/")
        )
    assert "s3cret" not in str(excinfo.value)


def test_malformed_config_does_not_print_offending_line(tmp_path):
    config = write_pypirc(tmp_path, "password = private-value\n")
    with pytest.raises(PublishUsageError) as error:
        resolve_repository(make_args(repository="pypi", config_file=str(config)))
    assert "private-value" not in str(error.value)


@pytest.mark.parametrize("flag", ["repository", "repository_url"])
def test_empty_explicit_destination_never_defaults_to_pypi(flag):
    with pytest.raises(PublishUsageError, match="empty"):
        resolve_repository(make_args(**{flag: ""}))


@pytest.mark.parametrize(
    "name, url",
    [
        ("pypi", "https://upload.pypi.org/legacy/"),
        ("testpypi", "https://test.pypi.org/legacy/"),
    ],
)
def test_credentials_only_builtin_keeps_named_config(tmp_path, name, url):
    config = write_pypirc(
        tmp_path, f"[{name}]\nusername = __token__\npassword = example\n"
    )
    repo = resolve_repository(make_args(repository=name, config_file=str(config)))
    assert (repo.url, repo.name, repo.source) == (url, name, "pypirc")


def test_explicit_blank_builtin_url_is_rejected(tmp_path):
    config = write_pypirc(tmp_path, "[pypi]\nrepository =\n")
    with pytest.raises(PublishUsageError, match="repository"):
        resolve_repository(make_args(repository="pypi", config_file=str(config)))
