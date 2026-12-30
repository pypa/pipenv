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


@pytest.mark.parametrize("var", ["PIP_TRUSTED_HOST", "PIP_TRUSTED_HOSTS"])
def test_environment_trust_is_per_invocation(monkeypatch, tmp_path, var):
    from pipenv.project import Project
    from pipenv.utils.dependencies import add_index_to_pipfile_with_trust_check
    from pipenv.utils.indexes import get_source_list, prepare_pip_source_args
    from pipenv.utils.resolver import Resolver

    path = tmp_path / "Pipfile"
    path.write_text("[packages]\n", encoding="utf-8")
    monkeypatch.setenv("PIPENV_PIPFILE", str(path))
    monkeypatch.delenv("PIPENV_PYPI_MIRROR", raising=False)
    monkeypatch.setenv(var, "Internal.Example.COM:8443")
    url = "https://internal.example.com:8443/simple"
    project = Project(chdir=False)
    add_index_to_pipfile_with_trust_check(project, url)
    stored = project.sources.pipfile_sources()
    assert stored[0]["verify_ssl"] is True

    sources = get_source_list(
        project,
        extra_indexes=["https://internal.example.com:9443/simple"],
        trusted_hosts=get_trusted_hosts(),
    )
    assert [s["verify_ssl"] for s in sources] == [False, True]
    expected = ["--trusted-host", "internal.example.com:8443"]
    assert prepare_pip_source_args(sources) == [
        "-i",
        url,
        *expected,
        "--extra-index-url",
        "https://internal.example.com:9443/simple",
    ]
    resolver = Resolver([], tmp_path, project, stored)
    assert resolver.prepare_pip_args()[2:4] == expected
    assert stored[0]["verify_ssl"] is True

    monkeypatch.delenv(var)
    reopened = Project(chdir=False)
    sources = get_source_list(reopened, trusted_hosts=get_trusted_hosts())
    assert prepare_pip_source_args(sources) == ["-i", url]
    assert "--trusted-host" not in resolver.prepare_pip_args()


def test_environment_index_does_not_save_trust(monkeypatch):
    import os

    from pipenv.project import Project
    from pipenv.utils import pipfile_models

    monkeypatch.setattr(pipfile_models, "DEFAULT_SOURCE_TOML", "")
    monkeypatch.setenv("PIP_CONFIG_FILE", os.devnull)
    monkeypatch.setenv("PIP_INDEX_URL", "https://internal.example.com/simple")
    monkeypatch.setenv("PIP_EXTRA_INDEX_URL", "https://extra.example.com/simple")
    monkeypatch.setenv("PIP_TRUSTED_HOST", "internal.example.com extra.example.com")
    project = Project(chdir=False)
    assert project.default_source["verify_ssl"] is True
    assert "verify_ssl = false" not in pipfile_models.DEFAULT_SOURCE_TOML


def test_placeholder_case_is_significant(monkeypatch):
    from pipenv.utils.indexes import get_source_list, prepare_pip_source_args

    monkeypatch.setenv("PIP_TRUSTED_HOST", "${INDEX_HOST}:8443")
    sources = [
        {"url": f"https://${{{name}}}:8443/simple", "verify_ssl": True}
        for name in ("INDEX_HOST", "index_host")
    ]
    hosts = get_trusted_hosts()
    assert hosts == ["${INDEX_HOST}:8443"]
    selected = get_source_list(None, lockfile_sources=sources, trusted_hosts=hosts)
    assert [s["verify_ssl"] for s in selected] == [False, True]
    assert prepare_pip_source_args(selected)[2:4] == ["--trusted-host", hosts[0]]


def test_explicit_requirements_trust_survives_reload(monkeypatch, tmp_path):
    from pipenv.project import Project
    from pipenv.utils.dependencies import import_requirements

    path = tmp_path / "Pipfile"
    path.write_text("[packages]\n", encoding="utf-8")
    monkeypatch.setenv("PIPENV_PIPFILE", str(path))
    reqs = tmp_path / "requirements.txt"
    reqs.write_text(
        "--index-url https://internal.example.com:8443/simple\n"
        "--trusted-host internal.example.com\nsix\n",
        encoding="utf-8",
    )
    import_requirements(Project(chdir=False), r=reqs)
    assert Project(chdir=False).sources.pipfile_sources()[0]["verify_ssl"] is False


def test_is_trusted_host_case_insensitive_for_hostnames():
    from pipenv.utils.indexes import apply_trusted_hosts, is_trusted_host

    assert is_trusted_host("https://private.repo/simple", ["PRIVATE.Repo"])
    assert is_trusted_host("https://PRIVATE.Repo/simple", ["PRIVATE.Repo"])
    assert is_trusted_host("https://private.repo:8443/simple", ["PRIVATE.Repo:8443"])
    assert not is_trusted_host("https://private.repo:9999/simple", ["PRIVATE.Repo:8443"])
    assert is_trusted_host("https://[2001:DB8::1]:8443/simple", ["[2001:DB8::1]:8443"])
    assert is_trusted_host("https://private.repo/simple", [None, "", "PRIVATE.Repo"])
    # A trailing-dot FQDN is the same host, on either side of the match.
    assert is_trusted_host("https://private.repo./simple", ["private.repo"])
    assert is_trusted_host("https://private.repo/simple", ["private.repo."])
    assert is_trusted_host("https://private.repo.:8443/simple", ["private.repo:8443"])
    assert is_trusted_host("https://private.repo:8443/simple", ["private.repo.:8443"])
    assert not is_trusted_host("https://private.repo.:9999/simple", ["private.repo:8443"])
    assert not is_trusted_host(
        "https://private.repo.evil.example/simple", ["private.repo"]
    )
    # Placeholder spelling is literal: a trailing dot is preserved on both
    # sides, so exact matches pass and dotted/undotted placeholders differ.
    assert is_trusted_host("https://${REPO}./simple", ["${REPO}."])
    assert is_trusted_host("https://${REPO}.:8443/simple", ["${REPO}.:8443"])
    assert not is_trusted_host("https://${REPO}./simple", ["${REPO}"])
    src = {"url": "https://private.repo/simple", "verify_ssl": True}
    assert apply_trusted_hosts(src, ["PRIVATE.Repo"])["verify_ssl"] is False


def test_import_requirements_preserves_env_var_trusted_host(monkeypatch, tmp_path):
    from pipenv.project import Project
    from pipenv.utils.dependencies import import_requirements
    from pipenv.utils.internet import get_host_and_port

    assert get_host_and_port("${PRIVATE_HOST}:8443") == "${PRIVATE_HOST}:8443"
    path = tmp_path / "Pipfile"
    path.write_text("[packages]\n", encoding="utf-8")
    monkeypatch.setenv("PIPENV_PIPFILE", str(path))
    reqs = tmp_path / "requirements.txt"
    reqs.write_text(
        "--index-url https://${PRIVATE_HOST}:8443/simple\n"
        "--trusted-host ${PRIVATE_HOST}:8443\nsix\n",
        encoding="utf-8",
    )
    import_requirements(Project(chdir=False), r=reqs)
    sources = Project(chdir=False).sources.pipfile_sources(expand_vars=False)
    assert sources[0]["verify_ssl"] is False
