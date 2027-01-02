from pathlib import Path

import pytest

from pipenv.utils.processes import subprocess_run


@pytest.mark.vcs
@pytest.mark.install
@pytest.mark.needs_internet
def test_basic_vcs_install_with_env_var(pipenv_instance_pypi, monkeypatch):
    import sys

    from pipenv.cli.command import cli

    with pipenv_instance_pypi() as p:
        # edge case where normal package starts with VCS name shouldn't be flagged as vcs
        # Use direct cli() invocation (not subprocess) so the shell does not expand
        # ${GIT_HOST} — pipenv stores the literal env-var reference in the lockfile.
        monkeypatch.setenv("GIT_HOST", "github.com")
        monkeypatch.setattr(
            sys,
            "argv",
            [
                "pipenv",
                "install",
                "-v",
                "git+https://${GIT_HOST}/benjaminp/six.git@1.11.0",
                "gitdb2",
            ],
        )
        try:
            cli()
            exit_code = 0
        except SystemExit as e:
            exit_code = e.code if e.code is not None else 0

        assert exit_code == 0
        assert all(package in p.pipfile["packages"] for package in ["six", "gitdb2"])
        assert "git" in p.pipfile["packages"]["six"]
        assert p.lockfile["default"]["six"] == {
            "git": "https://${GIT_HOST}/benjaminp/six.git",
            "ref": "15e31431af97e5e64b80af0a3f598d382bcdd49a",
        }
        assert "gitdb2" in p.lockfile["default"]


@pytest.mark.urls
@pytest.mark.files
@pytest.mark.needs_internet
def test_urls_work(pipenv_instance_pypi):
    with pipenv_instance_pypi() as p:
        # the library this installs is "django-cms"
        url = "https://github.com/lidatong/dataclasses-json/archive/refs/tags/v0.5.7.zip"
        c = p.pipenv(f"install {url}")
        assert c.returncode == 0

        dep = list(p.pipfile["packages"].values())[0]
        assert "file" in dep, p.pipfile

        dep = p.lockfile["default"]["dataclasses-json"]
        assert "file" in dep, p.lockfile


@pytest.mark.urls
@pytest.mark.files
def test_file_urls_work(pipenv_instance_file_pypi):
    with pipenv_instance_file_pypi() as p:
        whl = Path(
            Path(__file__).resolve().parent.parent
            / "pypi"
            / "six"
            / "six-1.11.0-py2.py3-none-any.whl"
        )

        try:
            whl = whl.resolve()
        except OSError:
            whl = whl.absolute()
        wheel_url = whl.as_uri()
        c = p.pipenv(f'install "{wheel_url}"')
        assert c.returncode == 0
        assert "six" in p.pipfile["packages"]
        assert "file" in p.pipfile["packages"]["six"]
        assert "six" in p.lockfile["default"]
        assert "file" in p.lockfile["default"]["six"]
        assert "six-1.11.0-py2.py3-none-any.whl" in p.lockfile["default"]["six"]["file"]


@pytest.mark.urls
@pytest.mark.files
@pytest.mark.install
@pytest.mark.needs_internet
def test_file_sdist_install_reuses_cached_wheel(
    pipenv_instance_pypi, monkeypatch, tmp_path
):
    archive = Path(__file__).resolve().parents[1] / "pypi/jdcal/jdcal-1.4.tar.gz"
    cache_dir = tmp_path / "shared-cache"
    monkeypatch.setenv("PIPENV_CACHE_DIR", str(cache_dir))
    monkeypatch.setenv("PIP_CACHE_DIR", str(cache_dir))
    monkeypatch.setenv("PIPENV_RESOLVER", "pip")

    entries = []
    for _ in range(2):
        with pipenv_instance_pypi() as p:
            c = p.pipenv(f'install "{archive.as_uri()}"')
            assert c.returncode == 0
            entries.append(p.lockfile["default"]["jdcal"])
            assert any((cache_dir / "wheels").rglob("jdcal-1.4-*.whl"))

    assert "file" in entries[0]
    assert "hashes" not in entries[0]
    assert entries[1] == entries[0]


@pytest.mark.e
@pytest.mark.vcs
@pytest.mark.urls
@pytest.mark.install
@pytest.mark.needs_internet
def test_vcs_install(pipenv_instance_pypi):
    with pipenv_instance_pypi() as p:
        c = p.pipenv(
            "install git+https://github.com/lidatong/dataclasses-json.git@v0.5.7"
        )
        assert c.returncode == 0
        assert "dataclasses-json" in p.pipfile["packages"]


@pytest.mark.vcs
@pytest.mark.urls
@pytest.mark.install
@pytest.mark.needs_internet
def test_install_git_tag(pipenv_instance_file_pypi):
    with pipenv_instance_file_pypi() as p:
        c = p.pipenv("install git+https://github.com/benjaminp/six.git@1.11.0")
        assert c.returncode == 0
        assert "six" in p.pipfile["packages"]
        assert "six" in p.lockfile["default"]
        assert "git" in p.lockfile["default"]["six"]
        assert (
            p.lockfile["default"]["six"]["git"] == "https://github.com/benjaminp/six.git"
        )
        assert "ref" in p.lockfile["default"]["six"]


@pytest.mark.urls
@pytest.mark.index
@pytest.mark.install
def test_install_named_index_alias(pipenv_instance_file_pypi):
    """Test that pipenv can install packages from different named index sources.

    This test verifies that the --index parameter works correctly with named aliases
    by setting up two different named sources and installing packages from each.
    """
    with pipenv_instance_file_pypi() as p:
        with open(p.pipfile_path, "w") as f:
            contents = f"""
[[source]]
url = "{p.index_url}"
verify_ssl = true
name = "pypi"

[[source]]
url = "{p.index_url}"
verify_ssl = true
name = "secondary"

[packages]
six = "*"

[dev-packages]
            """.strip()
            f.write(contents)

        # Test installing from the first named index
        c = p.pipenv("install click --index secondary")
        assert c.returncode == 0

        # Test installing from the second named index
        c = p.pipenv("install requests --index pypi")
        assert c.returncode == 0

        # Verify both packages are in the Pipfile with correct index references
        pipfile = p.pipfile
        assert "click" in pipfile["packages"]
        assert "requests" in pipfile["packages"]
        assert pipfile["packages"]["click"]["index"] == "secondary"
        assert pipfile["packages"]["requests"]["index"] == "pypi"


@pytest.mark.urls
@pytest.mark.index
@pytest.mark.install
def test_install_invalid_index_name(pipenv_instance_file_pypi):
    """Test that pipenv install --index with an invalid index name raises an error.

    This test verifies the fix for issue #6168 where using --index with a name
    that doesn't exist in sources and isn't a valid URL would create a malformed
    source entry instead of raising an error.
    """
    with pipenv_instance_file_pypi() as p:
        with open(p.pipfile_path, "w") as f:
            contents = f"""
[[source]]
url = "{p.index_url}"
verify_ssl = true
name = "pypi"

[packages]
            """.strip()
            f.write(contents)

        # Try to install with an invalid index name that doesn't exist
        c = p.pipenv("install six --index nonexistent-index")
        assert c.returncode != 0
        assert "nonexistent-index" in c.stderr
        assert "not found" in c.stderr.lower() or "not a valid url" in c.stderr.lower()


@pytest.mark.urls
@pytest.mark.index
@pytest.mark.install
def test_install_specifying_index_url(pipenv_instance_file_pypi, local_pypi_index_root):
    with pipenv_instance_file_pypi() as p:
        with open(p.pipfile_path, "w") as f:
            contents = f"""
[[source]]
url = "{p.index_url}"
verify_ssl = true
name = "pypi"

[packages]
six = "*"

[dev-packages]

[pipenv]
install_search_all_sources = true
            """.strip()
            f.write(contents)
        # Build a second, distinct local index root (a symlink to the
        # same real index content) so --index actually adds a *new*
        # source rather than matching the existing "pypi" one by URL.
        # Use the local_pypi_index_root fixture's own Path directly
        # rather than reparsing p.index_url's file:// URI - on Windows
        # that reparse is easy to get subtly wrong (a file:// URL has
        # an extra leading "/" before the drive letter).
        second_index_root = local_pypi_index_root.parent / "secondary-index"
        if not second_index_root.exists():
            second_index_root.symlink_to(local_pypi_index_root, target_is_directory=True)
        second_index_url = second_index_root.as_uri()

        c = p.pipenv(f"install dataclasses-json --index {second_index_url}")
        assert c.returncode == 0
        pipfile = p.pipfile
        assert pipfile["source"][1]["url"] == second_index_url
        expected_name = pipfile["source"][1]["name"]
        assert pipfile["packages"]["dataclasses-json"]["index"] == expected_name


@pytest.mark.vcs
@pytest.mark.urls
@pytest.mark.install
def test_install_local_vcs_not_in_lockfile(pipenv_instance_file_pypi):
    # needs_internet dropped: the "git clone" below is of a local fixture
    # path (tests/test_artifacts/git/six), not a real remote.
    with pipenv_instance_file_pypi() as p:
        # six_path = os.path.join(p.path, "six")
        six_path = p._pipfile.get_fixture_path("git/six/")
        c = subprocess_run(["git", "clone", six_path, "./six"])
        assert c.returncode == 0
        c = p.pipenv("install -e ./six")
        assert c.returncode == 0
        six_key = list(p.pipfile["packages"].keys())[0]
        # we don't need the rest of the test anymore, this just works on its own
        assert six_key == "six"


@pytest.mark.vcs
@pytest.mark.urls
@pytest.mark.install
@pytest.mark.needs_internet
def test_get_vcs_refs(pipenv_instance_file_pypi):
    # Doesn't need the local pypi-server: installs purely via a real
    # github.com VCS URL and asserts on real commit hashes, never
    # touching p.index_url.
    with pipenv_instance_file_pypi() as p:
        c = p.pipenv("install -e git+https://github.com/benjaminp/six.git@1.9.0#egg=six")
        assert c.returncode == 0
        assert "six" in p.pipfile["packages"]
        assert "six" in p.lockfile["default"]
        assert (
            p.lockfile["default"]["six"]["ref"]
            == "5efb522b0647f7467248273ec1b893d06b984a59"
        )
        pipfile = Path(p.pipfile_path)
        new_content = pipfile.read_text().replace("1.9.0", "1.11.0")
        pipfile.write_text(new_content)
        c = p.pipenv("lock")
        assert c.returncode == 0
        assert (
            p.lockfile["default"]["six"]["ref"]
            == "15e31431af97e5e64b80af0a3f598d382bcdd49a"
        )
        assert "six" in p.pipfile["packages"]
        assert "six" in p.lockfile["default"]


@pytest.mark.vcs
@pytest.mark.urls
@pytest.mark.install
def test_vcs_entry_supersedes_non_vcs(pipenv_instance_file_pypi):
    """See issue #2181 -- non-editable VCS dep was specified, but not showing up
    in the lockfile -- due to not running pip install before locking and not locking
    the resolution graph of non-editable vcs dependencies.

    needs_internet dropped: Jinja2 is already a local git fixture clone
    (tests/test_artifacts/git/jinja2); Flask only needed "*" and is
    vendored, so swapped the hardcoded real pypi.org for the offline
    index too.
    """
    with pipenv_instance_file_pypi() as p:
        jinja2_uri = p._pipfile.get_fixture_path("git/jinja2").as_uri()
        with open(p.pipfile_path, "w") as f:
            f.write(
                f"""
[[source]]
url = "{p.index_url}"
verify_ssl = true
name = "pypi"

[packages]
Flask = "*"
Jinja2 = {{ref = "2.11.0", git = "{jinja2_uri}"}}
            """.strip()
            )
        c = p.pipenv("install")
        assert c.returncode == 0
        installed_packages = ["Flask", "Jinja2"]
        assert all(k in p.pipfile["packages"] for k in installed_packages)
        assert all(k.lower() in p.lockfile["default"] for k in installed_packages)
        assert all(k in p.lockfile["default"]["jinja2"] for k in ["ref", "git"]), str(
            p.lockfile["default"]
        )
        assert (
            p.lockfile["default"]["jinja2"].get("ref")
            == "bbdafe33ce9f47e3cbfb9415619e354349f11243"
        )
        assert p.lockfile["default"]["jinja2"]["git"] == f"{jinja2_uri}"


@pytest.mark.vcs
@pytest.mark.urls
@pytest.mark.install
@pytest.mark.parametrize("backend", ["pip", "pure-python"])
@pytest.mark.parametrize("active", [True, False])
def test_vcs_can_use_markers(pipenv_instance_file_pypi, monkeypatch, backend, active):
    import sys

    monkeypatch.setenv("PIPENV_RESOLVER", backend)
    operator = "==" if active else "!="
    marker = f"sys_platform {operator} '{sys.platform}'"
    # needs_internet dropped: six comes entirely from a local git fixture
    # clone (tests/test_artifacts/git/six), no regular index package used.
    with pipenv_instance_file_pypi() as p:
        path = p._pipfile.get_fixture_path("git/six/")
        p._pipfile.install(
            "six",
            {
                "git": f"{path.as_uri()}",
                "ref": "1.11.0",
                "markers": marker,
            },
        )
        assert "six" in p.pipfile["packages"]
        c = p.pipenv("install -v")
        assert c.returncode == 0
        assert "six" in p.lockfile["default"]
        assert "git" in p.lockfile["default"]["six"]
        # The pure-Python backend avoids cloning inactive references.
        expected_ref = "15e31431af97e5e64b80af0a3f598d382bcdd49a"
        if backend == "pure-python" and not active:
            expected_ref = "1.11.0"
        assert p.lockfile["default"]["six"]["ref"] == expected_ref


@pytest.mark.install
def test_failed_name_discovery(pipenv_instance_file_pypi):
    with pipenv_instance_file_pypi() as p:
        dep = Path(p.path) / "dep"
        dep.mkdir()
        (dep / "pyproject.toml").write_text(
            '[build-system]\nrequires = []\nbuild-backend = "local"\nbackend-path = ["."]\n'
        )
        (dep / "local.py").write_text(
            "def get_requires_for_build_wheel(config_settings=None):\n"
            '    raise RuntimeError("no metadata")\n'
        )
        pipfile = Path(p.pipfile_path)
        original = b"[packages]\n"
        pipfile.write_bytes(original)

        result = p.pipenv("install ./dep")

        assert result.returncode == 1
        output = result.stdout + result.stderr
        assert "Could not determine the package name of ./dep" in output
        assert "Name it explicitly:" in output
        assert "Traceback" not in output
        assert "Installation Succeeded" not in output
        assert pipfile.read_bytes() == original
