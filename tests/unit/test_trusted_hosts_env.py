"""Tests for :func:`pipenv.utils.pip.get_trusted_hosts`."""

import pytest

from pipenv.utils.pip import get_trusted_hosts


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    monkeypatch.delenv("PIP_TRUSTED_HOST", raising=False)
    monkeypatch.delenv("PIP_TRUSTED_HOSTS", raising=False)


def test_no_env_vars(monkeypatch):
    assert get_trusted_hosts() == []


def test_pip_singular_env_var(monkeypatch):
    # PIP_TRUSTED_HOST is pip's own variable and the one
    # docs/configuration.md tells users to set.
    monkeypatch.setenv("PIP_TRUSTED_HOST", "internal.example.com")
    assert get_trusted_hosts() == ["internal.example.com"]


def test_pipenv_plural_env_var_still_honored(monkeypatch):
    monkeypatch.setenv("PIP_TRUSTED_HOSTS", "internal.example.com")
    assert get_trusted_hosts() == ["internal.example.com"]


def test_both_env_vars_merge_without_duplicates(monkeypatch):
    monkeypatch.setenv("PIP_TRUSTED_HOST", "a.example.com b.example.com")
    monkeypatch.setenv("PIP_TRUSTED_HOSTS", "b.example.com\tc.example.com")
    assert get_trusted_hosts() == [
        "a.example.com",
        "b.example.com",
        "c.example.com",
    ]


def test_hostnames_are_lowercased(monkeypatch):
    # Comparison sites parse the index URL with urllib3, which lowercases
    # its host, so an uppercase entry would never match.
    monkeypatch.setenv("PIP_TRUSTED_HOST", "Internal.Example.COM:8443")
    assert get_trusted_hosts() == ["internal.example.com:8443"]
