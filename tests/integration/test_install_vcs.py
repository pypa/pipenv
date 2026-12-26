import os

import pytest


@pytest.mark.basic
@pytest.mark.install
def test_install_github_vcs(pipenv_instance_file_pypi, local_adaptix_git_repo):
    with pipenv_instance_file_pypi() as p:
        c = p.pipenv(f"install git+{local_adaptix_git_repo.as_uri()}@2.16")
        assert not c.returncode
        assert "dataclass-factory" in p.pipfile["packages"]


@pytest.mark.basic
@pytest.mark.install
@pytest.mark.needs_internet
@pytest.mark.parametrize("use_credentials", [True, False])
def test_install_github_vcs_with_credentials(pipenv_instance_pypi, use_credentials):
    """Stays on real github.com: exercises ${GIT_USERNAME}:${GIT_PASSWORD}
    @${GIT_REPO} substitution in an https:// URL specifically, which a
    file:// URI (no host/credential components) can't stand in for.
    """
    with pipenv_instance_pypi() as p:
        # Set environment variables
        os.environ["GIT_REPO"] = "github.com/reagento/adaptix.git"
        if use_credentials:
            os.environ["GIT_USERNAME"] = "git"  # Use 'git' as a dummy username
            os.environ["GIT_PASSWORD"] = ""  # Empty password for public repos
            url = "git+https://${GIT_USERNAME}:${GIT_PASSWORD}@${GIT_REPO}@2.16"
        else:
            url = "git+https://${GIT_REPO}@2.16"
        if os.name == "nt":
            c = p.pipenv(f"install {url} -v")
        else:
            c = p.pipenv(f"install '{url}' -v")
        assert c.returncode == 0, f"Install failed with error: {c.stderr}"

        assert "dataclass-factory" in p.pipfile["packages"]

        # Check if the URL in the lockfile still contains the environment variables
        lockfile_content = p.lockfile
        assert "${GIT_REPO}" in lockfile_content["default"]["dataclass-factory"]["git"]
        if use_credentials:
            assert (
                "${GIT_USERNAME}"
                in lockfile_content["default"]["dataclass-factory"]["git"]
            )
            assert (
                "${GIT_PASSWORD}"
                in lockfile_content["default"]["dataclass-factory"]["git"]
            )

        # Verify that the package is installed and usable
        c = p.pipenv('run python -c "import dataclass_factory"')
        assert c.returncode == 0, f"Failed to import library: {c.stderr}"


@pytest.mark.vcs
@pytest.mark.urls
@pytest.mark.install
def test_install_vcs_ref_by_commit_hash(
    pipenv_instance_file_pypi, local_git_repo_with_two_commits
):
    repo, first, second = local_git_repo_with_two_commits
    with pipenv_instance_file_pypi() as p:
        result = p.pipenv(f'install -e "git+{repo.as_uri()}@{first}#egg=commitpkg"')
        assert result.returncode == 0, result.stderr
        assert p.pipfile["packages"]["commitpkg"]["ref"] == first
        assert p.lockfile["default"]["commitpkg"]["ref"] == first

        p.pipfile_path.write_text(p.pipfile_path.read_text().replace(first, second))
        result = p.pipenv("lock")
        assert result.returncode == 0, result.stderr
        assert p.pipfile["packages"]["commitpkg"]["ref"] == second
        assert p.lockfile["default"]["commitpkg"]["ref"] == second


@pytest.mark.vcs
@pytest.mark.dev
@pytest.mark.install
@pytest.mark.needs_internet
def test_vcs_dev_package_install(pipenv_instance_pypi):
    """Ensure VCS packages can be properly installed into dev-packages via --dev flag with existing Pipfile.

    Stays on real github.com and needs_internet: pins the exact real
    commit hash (4dd2978...) that pytest-xdist's v3.6.1 tag resolves to
    upstream, and checks a real transitive dependency (execnet) - not
    something a local fixture repo can reproduce, since git commit
    hashes are derived from real content/history we don't control.
    Previously missing the needs_internet marker despite needing it.
    """
    with pipenv_instance_pypi() as p:
        # Create a Pipfile with some existing packages
        with open(p.pipfile_path, "w") as f:
            contents = """
[[source]]
url = "https://pypi.org/simple"
verify_ssl = true
name = "pypi"

[packages]
six = "*"

[dev-packages]
pytest-xdist = {git = "https://github.com/pytest-dev/pytest-xdist.git", ref = "v3.6.1"}
            """.strip()
            f.write(contents)

        # Install a VCS package with --dev flag
        c = p.pipenv("install --dev -v")
        assert c.returncode == 0

        # Verify package appears in dev-packages in Pipfile
        assert "pytest-xdist" in p.pipfile["dev-packages"]
        assert (
            p.pipfile["dev-packages"]["pytest-xdist"]["git"]
            == "https://github.com/pytest-dev/pytest-xdist.git"
        )
        assert p.pipfile["dev-packages"]["pytest-xdist"]["ref"] == "v3.6.1"

        # Verify package appears in develop section of lockfile
        assert "pytest-xdist" in p.lockfile["develop"]
        assert (
            p.lockfile["develop"]["pytest-xdist"]["git"]
            == "https://github.com/pytest-dev/pytest-xdist.git"
        )
        assert (
            p.lockfile["develop"]["pytest-xdist"]["ref"]
            == "4dd2978031eaf7017c84a1cc77667379a2b11c64"
        )

        # Verify the package is importable
        c = p.pipenv('run python -c "import xdist"')
        assert c.returncode == 0

        # Test that dependencies were also installed correctly
        c = p.pipenv('run python -c "import execnet"')  # pytest-xdist depends on execnet
        assert c.returncode == 0

        # Verify no duplicate entries in default packages
        assert "pytest-xdist" not in p.pipfile.get("packages", {})
        assert "pytest-xdist" not in p.lockfile.get("default", {})
