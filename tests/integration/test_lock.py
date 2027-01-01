import hashlib
import json
import os
import shutil
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import mkdtemp

import pytest

from pipenv.utils.shell import temp_environ
from tests.integration.package_fixtures import add_to_index, write_wheel


@pytest.mark.lock
@pytest.mark.requirements
def test_lock_handle_eggs(pipenv_instance_file_pypi):
    """Ensure locking works with packages providing egg formats."""
    with pipenv_instance_file_pypi() as p:
        with open(p.pipfile_path, "w") as f:
            f.write(
                f"""
[[source]]
url = "{p.index_url}"
verify_ssl = true
name = "testindex"

[packages]
RandomWords = "*"
            """
            )
        c = p.pipenv("lock --verbose")
        assert c.returncode == 0
        assert "randomwords" in p.lockfile["default"]
        assert p.lockfile["default"]["randomwords"]["version"] == "==0.2.1"


@pytest.mark.lock
@pytest.mark.requirements
def test_lock_gathers_pyproject_dependencies(pipenv_instance_file_pypi):
    """Ensure that running `pipenv install` doesn't install dev packages"""
    with pipenv_instance_file_pypi() as p:
        with open(p.pipfile_path, "w") as f:
            contents = f"""
[[source]]
url = "{p.index_url}"
verify_ssl = true
name = "pypi"

[packages]
pipenvtest = {{ editable = true, path = "." }}
            """.strip()
            f.write(contents)

        # Write the pyproject.toml
        pyproject_toml_path = os.path.join(
            os.path.dirname(p.pipfile_path), "pyproject.toml"
        )
        with open(pyproject_toml_path, "w") as f:
            contents = """
[build-system]
requires = ["setuptools"]
build-backend = "setuptools.build_meta"

[project]
name = "pipenvtest"
version = "0.0.1"
requires-python = ">=3.8"
dependencies = [
    "six"
]
            """.strip()
            f.write(contents)
        c = p.pipenv("lock")
        assert c.returncode == 0
        assert "six" in p.lockfile["default"]


@pytest.mark.lock
@pytest.mark.requirements
def test_lock_requirements_file(pipenv_instance_file_pypi):
    with pipenv_instance_file_pypi() as p:
        with open(p.pipfile_path, "w") as f:
            contents = f"""
[[source]]
url = "{p.index_url}"
verify_ssl = true
name = "pypi"

[packages]
urllib3 = "==1.23"
[dev-packages]
colorama = "==0.3.9"
            """.strip()
            f.write(contents)

        req_list = ("urllib3==1.23",)

        dev_req_list = ("colorama==0.3.9",)

        c = p.pipenv("lock")
        assert c.returncode == 0

        default = p.pipenv("requirements")
        assert default.returncode == 0
        dev = p.pipenv("requirements --dev-only")

        for req in req_list:
            assert req in default.stdout

        for req in dev_req_list:
            assert req in dev.stdout


@pytest.mark.lock
def test_lock_includes_hashes_for_all_platforms(pipenv_instance_file_pypi):
    """Locking should include hashes for *all* platforms, not just the
    platform we're running lock on."""

    # releases = pytest_pypi.app.packages['yarl'].releases

    releases = {
        "yarl-1.3.0-cp35-cp35m-manylinux1_x86_64.whl": (
            "3890ab952d508523ef4881457c4099056546593fa05e93da84c7250516e632eb"
        ),
        "yarl-1.3.0-cp35-cp35m-win_amd64.whl": "b25de84a8c20540531526dfbb0e2d2b648c13fd5dd126728c496d7c3fea33310",
        "yarl-1.3.0-cp36-cp36m-manylinux1_x86_64.whl": (
            "5badb97dd0abf26623a9982cd448ff12cb39b8e4c94032ccdedf22ce01a64842"
        ),
        "yarl-1.3.0-cp36-cp36m-win_amd64.whl": "c6e341f5a6562af74ba55205dbd56d248daf1b5748ec48a0200ba227bb9e33f4",
        "yarl-1.3.0-cp37-cp37m-win_amd64.whl": "73f447d11b530d860ca1e6b582f947688286ad16ca42256413083d13f260b7a0",
        "yarl-1.3.0.tar.gz": "024ecdc12bc02b321bc66b41327f930d1c2c543fa9a561b39861da9388ba7aa9",
    }

    def get_hash(release_name):
        # Convert a specific filename to a hash like what would show up in a Pipfile.lock.
        return f"sha256:{releases[release_name]}"

    with pipenv_instance_file_pypi() as p:
        with open(p.pipfile_path, "w") as f:
            contents = f"""
[[source]]
url = "{p.index_url}"
verify_ssl = true
name = "testindex"

[packages]
yarl = "==1.3.0"
            """.strip()
            f.write(contents)

        c = p.pipenv("lock")
        assert c.returncode == 0

        lock = p.lockfile
        assert "yarl" in lock["default"]
        assert set(lock["default"]["yarl"]["hashes"]) == {
            get_hash("yarl-1.3.0-cp35-cp35m-manylinux1_x86_64.whl"),
            get_hash("yarl-1.3.0-cp35-cp35m-win_amd64.whl"),
            get_hash("yarl-1.3.0-cp36-cp36m-manylinux1_x86_64.whl"),
            get_hash("yarl-1.3.0-cp36-cp36m-win_amd64.whl"),
            get_hash("yarl-1.3.0-cp37-cp37m-win_amd64.whl"),
            get_hash("yarl-1.3.0.tar.gz"),
        }


@pytest.mark.lock
def test_resolve_skip_unmatched_requirements(pipenv_instance_file_pypi):
    # Pip prints the marker-excluded requirement to stderr; the
    # pure-python backend silently drops marker-excluded top-level
    # requirements instead.  Pin this pip-behaviour assertion to the pip
    # backend so the test documents pip's behaviour rather than the
    # resolver's.
    with pipenv_instance_file_pypi() as p:
        with temp_environ():
            os.environ["PIPENV_RESOLVER"] = "pip"
            p._pipfile.add("missing-package", {"markers": "os_name=='FakeOS'"})
            c = p.pipenv("lock")
        assert c.returncode == 0
        assert (
            'Could not find a matching version of missing-package; os_name == "FakeOS"'
            in c.stderr
        )


@pytest.mark.lock
@pytest.mark.complex
def test_complex_lock_with_vcs_deps(pipenv_instance_file_pypi):
    # needs_internet dropped: both VCS deps are local git fixture clones
    # (tests/test_artifacts/git/requests, git/dateutil); click is vendored.
    with pipenv_instance_file_pypi() as p:
        requests_uri = p._pipfile.get_fixture_path("git/requests").as_uri()
        dateutil_uri = p._pipfile.get_fixture_path("git/dateutil").as_uri()
        with open(p.pipfile_path, "w") as f:
            contents = (
                """
[[source]]
url = "%s"
verify_ssl = false
name = "pypi"

[packages]
click = "==6.7"

[dev-packages]
requests = {git = "%s"}
            """.strip()
                % (p.index_url, requests_uri)
            )
            f.write(contents)

        c = p.pipenv("install")
        assert c.returncode == 0
        lock = p.lockfile
        assert "requests" in lock["develop"]
        assert "click" in lock["default"]

        c = p.pipenv(f"run pip install -e git+{dateutil_uri}#egg=python_dateutil")
        assert c.returncode == 0

        lock = p.lockfile
        assert "requests" in lock["develop"]
        assert "click" in lock["default"]
        assert "python_dateutil" not in lock["default"]
        assert "python_dateutil" not in lock["develop"]


@pytest.mark.lock
@pytest.mark.requirements
def test_lock_with_prereleases(pipenv_instance_file_pypi):
    with pipenv_instance_file_pypi() as p:
        with open(p.pipfile_path, "w") as f:
            contents = f"""
[[source]]
url = "{p.index_url}"
verify_ssl = true
name = "pypi"

[packages]
sqlalchemy = "==1.2.0b3"

[pipenv]
allow_prereleases = true
            """.strip()
            f.write(contents)

        c = p.pipenv("lock")
        assert c.returncode == 0
        assert p.lockfile["default"]["sqlalchemy"]["version"] == "==1.2.0b3"


@pytest.mark.lock
@pytest.mark.maya
@pytest.mark.complex
@pytest.mark.needs_internet
@pytest.mark.flaky(reruns=1)
def test_complex_deps_lock_and_install_properly(pipenv_instance_pypi):
    # This uses the real PyPI because Maya has too many dependencies...
    with pipenv_instance_pypi() as p, open(p.pipfile_path, "w") as f:
        contents = """
[packages]
maya = "*"
            """.strip()
        f.write(contents)

        c = p.pipenv("lock --verbose")
        assert c.returncode == 0

        c = p.pipenv("install")
        assert c.returncode == 0


@pytest.mark.lock
@pytest.mark.extras
def test_lock_matches_local_wheel_extras_by_normalized_name(
    pipenv_instance_pypi, tmp_path
):
    wheel = write_wheel(tmp_path, "shared", "1", extras=["fast-x"])
    add_to_index(tmp_path, "app", "1", requires=["shared[fast-x]"])
    with pipenv_instance_pypi(index_url=tmp_path.as_uri()) as project:
        project._pipfile.install("app", "*")
        project._pipfile.install("shared", {"path": str(wheel), "extras": ["Fast_X"]})

        result = project.pipenv("lock --resolver pure-python")
        assert result.returncode == 0, result.stderr
        assert project.lockfile["default"]["shared"]["extras"] == ["Fast_X"]


@pytest.mark.lock
@pytest.mark.extras
def test_lock_extras_without_install(pipenv_instance_file_pypi):
    with pipenv_instance_file_pypi() as p:
        with open(p.pipfile_path, "w") as f:
            contents = f"""
[[source]]
url = "{p.index_url}"
verify_ssl = true
name = "pypi"

[packages]
requests = {{version = "*", extras = ["socks"]}}
            """.strip()
            f.write(contents)

        c = p.pipenv("lock")
        assert c.returncode == 0
        assert "requests" in p.lockfile["default"]
        assert "pysocks" in p.lockfile["default"]
        assert "markers" in p.lockfile["default"]["pysocks"]

        c = p.pipenv("lock")
        assert c.returncode == 0
        c = p.pipenv("requirements")
        assert c.returncode == 0
        assert "extra == 'socks'" not in c.stdout.strip()


@pytest.mark.lock
@pytest.mark.index
@pytest.mark.install  # private indexes need to be uncached for resolution
@pytest.mark.requirements
@pytest.mark.needs_internet
def test_private_index_lock_requirements(pipenv_instance_pypi):
    # Hardcodes both source URLs literally (testpypi hosts a package -
    # "pipenv-test-private-package" - that only exists there), never
    # touching p.index_url - doesn't need the local pypi-server.
    with pipenv_instance_pypi() as p:
        with open(p.pipfile_path, "w") as f:
            contents = """
[[source]]
url = "https://pypi.org/simple"
verify_ssl = true
name = "pypi"

[[source]]
url = "https://test.pypi.org/simple"
verify_ssl = true
name = "testpypi"

[packages]
pipenv-test-private-package = {version = "*", index = "testpypi"}
            """.strip()
            f.write(contents)
        c = p.pipenv("lock")
        assert c.returncode == 0


@pytest.mark.lock
@pytest.mark.index
@pytest.mark.install  # private indexes need to be uncached for resolution
@pytest.mark.requirements
@pytest.mark.needs_internet
def test_private_index_lock_requirements_for_not_canonical_package(
    pipenv_instance_pypi,
):
    # Same as test_private_index_lock_requirements above: hardcoded
    # testpypi literal, doesn't need the local pypi-server.
    with pipenv_instance_pypi() as p:
        with open(p.pipfile_path, "w") as f:
            contents = """
[[source]]
url = "https://pypi.org/simple"
verify_ssl = true
name = "pypi"

[[source]]
url = "https://test.pypi.org/simple"
verify_ssl = true
name = "testpypi"

[packages]
pipenv_test_private_package = {version = "*", index = "testpypi"}
            """.strip()
            f.write(contents)
        c = p.pipenv("lock")
        assert c.returncode == 0


@pytest.mark.index
@pytest.mark.install
def test_lock_updated_source(pipenv_instance_file_pypi, local_pypi_index_root):
    # p.pypi assumes an http-shaped index_url ending in "/simple" (chop
    # the last path segment to get the host); the file:// fixture's
    # index_url IS the index root (no "/simple" suffix). Build a small
    # mirror dir with a "simple" symlink pointing at the real index
    # root instead, same trick as
    # test_install_basic.py::test_install_does_not_extrapolate_environ.
    with pipenv_instance_file_pypi() as p:
        mirror_dir = Path(mkdtemp(prefix="pypi-url-mirror-"))
        (mirror_dir / "simple").symlink_to(
            local_pypi_index_root, target_is_directory=True
        )
        mirror_url = mirror_dir.as_uri()

        with open(p.pipfile_path, "w") as f:
            contents = """
[[source]]
url = "{url}/${{MY_ENV_VAR}}"
name = "localpypi"
verify_ssl = false

[packages]
requests = "==2.14.0"
            """.strip().format(url=mirror_url)
            f.write(contents)

        with temp_environ():
            os.environ["MY_ENV_VAR"] = "simple"
            c = p.pipenv("lock")
            assert c.returncode == 0
            assert "requests" in p.lockfile["default"]

        with open(p.pipfile_path, "w") as f:
            contents = """
[[source]]
url = "{url}/simple"
name = "localpypi"
verify_ssl = false

[packages]
requests = "==2.14.0"
            """.strip().format(url=mirror_url)
            f.write(contents)

        c = p.pipenv("lock")
        assert c.returncode == 0
        assert "requests" in p.lockfile["default"]


@pytest.mark.vcs
@pytest.mark.lock
def test_lock_editable_vcs_without_install(pipenv_instance_file_pypi):
    # needs_internet dropped: six is a local git fixture clone.
    with pipenv_instance_file_pypi() as p:
        requests_uri = p._pipfile.get_fixture_path("git/six").as_uri()
        with open(p.pipfile_path, "w") as f:
            f.write(
                """
[[source]]
url = "%s"
verify_ssl = false
name = "pypi"

[packages]
six = {git = "%s", editable = true}
            """.strip()
                % (p.index_url, requests_uri)
            )
        c = p.pipenv("lock")
        assert c.returncode == 0
        assert "six" in p.lockfile["default"]


@pytest.mark.vcs
@pytest.mark.lock
def test_lock_editable_vcs_with_ref_in_git(pipenv_instance_file_pypi):
    # needs_internet dropped: requests is a local git fixture clone.
    with pipenv_instance_file_pypi() as p:
        requests_uri = p._pipfile.get_fixture_path("git/requests").as_uri()
        with open(p.pipfile_path, "w") as f:
            f.write(
                """
[[source]]
url = "%s"
verify_ssl = false
name = "pypi"

[packages]
requests = {git = "%s@883caaf", editable = true}
            """.strip()
                % (p.index_url, requests_uri)
            )
        c = p.pipenv("lock")
        assert c.returncode == 0
        assert requests_uri in p.lockfile["default"]["requests"]["git"]
        assert (
            p.lockfile["default"]["requests"]["ref"]
            == "883caaf145fbe93bd0d208a6b864de9146087312"
        )


@pytest.mark.vcs
@pytest.mark.lock
@pytest.mark.extras
def test_lock_editable_vcs_with_extras_without_install(pipenv_instance_file_pypi):
    # needs_internet dropped: requests is a local git fixture clone;
    # idna/certifi/socks(pysocks) are all vendored.
    with pipenv_instance_file_pypi() as p:
        requests_uri = p._pipfile.get_fixture_path("git/requests").as_uri()
        with open(p.pipfile_path, "w") as f:
            f.write(
                """
[[source]]
url = "%s"
verify_ssl = false
name = "pypi"

[packages]
requests = {git = "%s", editable = true, extras = ["socks"]}
            """.strip()
                % (p.index_url, requests_uri)
            )
        c = p.pipenv("lock")
        assert c.returncode == 0
        assert "requests" in p.lockfile["default"]
        assert "idna" in p.lockfile["default"]
        assert "certifi" in p.lockfile["default"]
        assert "socks" in p.lockfile["default"]["requests"]["extras"]
        assert "version" not in p.lockfile["default"]["requests"]


@pytest.mark.vcs
@pytest.mark.lock
def test_lock_editable_vcs_with_markers_without_install(pipenv_instance_file_pypi):
    # needs_internet dropped: requests is a local git fixture clone.
    with pipenv_instance_file_pypi() as p:
        requests_uri = p._pipfile.get_fixture_path("git/requests").as_uri()
        with open(p.pipfile_path, "w") as f:
            f.write(
                """
[[source]]
url = "%s"
verify_ssl = false
name = "pypi"

[packages]
requests = {git = "%s", editable = true, markers = "python_version >= '2.6'"}
            """.strip()
                % (p.index_url, requests_uri)
            )
        c = p.pipenv("lock")
        assert c.returncode == 0
        assert "requests" in p.lockfile["default"]
        assert "idna" in p.lockfile["default"]
        assert "certifi" in p.lockfile["default"]
        assert c.returncode == 0


@pytest.mark.lock
@pytest.mark.install
def test_lockfile_corrupted(pipenv_instance_file_pypi):
    with pipenv_instance_file_pypi() as p:
        with open(p.lockfile_path, "w") as f:
            f.write("{corrupted}")
        c = p.pipenv("install")
        assert c.returncode != 0
        assert "Pipfile.lock is corrupt" in c.stderr


@pytest.mark.lock
def test_lockfile_with_empty_dict(pipenv_instance_file_pypi):
    with pipenv_instance_file_pypi() as p:
        with open(p.lockfile_path, "w") as f:
            f.write("{}")
        c = p.pipenv("install")
        assert c.returncode == 0
        assert p.lockfile["_meta"]


@pytest.mark.vcs
@pytest.mark.lock
def test_vcs_lock_respects_top_level_pins(pipenv_instance_file_pypi):
    """Test that locking VCS dependencies respects top level packages pinned in Pipfiles"""

    with pipenv_instance_file_pypi() as p:
        requests_uri = p._pipfile.get_fixture_path("git/requests").as_uri()
        p._pipfile.add(
            "requests", {"editable": True, "git": f"{requests_uri}", "ref": "v2.18.4"}
        )
        p._pipfile.add("urllib3", "==1.21.1")
        c = p.pipenv("lock")
        assert c.returncode == 0
        assert "requests" in p.lockfile["default"]
        assert "git" in p.lockfile["default"]["requests"]
        assert "urllib3" in p.lockfile["default"]
        assert p.lockfile["default"]["urllib3"]["version"] == "==1.21.1"


@pytest.mark.lock
def test_lock_after_update_source_name(pipenv_instance_file_pypi):
    with pipenv_instance_file_pypi() as p:
        contents = f"""
[[source]]
url = "{p.index_url}"
verify_ssl = true
name = "test"

[packages]
six = "*"
        """.strip()
        with open(p.pipfile_path, "w") as f:
            f.write(contents)
        c = p.pipenv("lock")
        assert c.returncode == 0
        assert p.lockfile["default"]["six"]["index"] == "test"
        with open(p.pipfile_path, "w") as f:
            f.write(contents.replace('name = "test"', 'name = "custom"'))
        c = p.pipenv("lock --clear")
        assert c.returncode == 0
        assert "index" in p.lockfile["default"]["six"]
        assert p.lockfile["default"]["six"]["index"] == "custom", Path(
            p.lockfile_path
        ).read_text()


@pytest.mark.lock
@pytest.mark.needs_internet
def test_lock_nested_direct_url(pipenv_instance_file_pypi):
    """
    The dependency 'test_package' has a declared dependency on
    a PEP508 style VCS URL. This ensures that we capture the dependency
    here along with its own dependencies.

    needs_internet added (was missing): test_package's own wheel
    METADATA hardcodes a real
    `vistir @ git+https://github.com/sarugaku/vistir.git` dependency,
    so this needs real network regardless of index transport. The
    local pypi-server isn't needed though - "test_package" is vendored
    in the same tests/pypi submodule the offline index is built from.
    """
    with pipenv_instance_file_pypi(pipfile=False) as p:
        contents = f"""
[[source]]
url = "{p.index_url}"
verify_ssl = true
name = "local"

[packages]
test_package = "*"
                """.strip()
        with open(p.pipfile_path, "w") as f:
            f.write(contents)
        c = p.pipenv("lock")
        assert c.returncode == 0
        assert "vistir" in p.lockfile["default"]
        assert "colorama" in p.lockfile["default"]
        assert "six" in p.lockfile["default"]


@pytest.mark.lock
@pytest.mark.needs_internet
def test_lock_nested_vcs_direct_url(pipenv_instance_pypi):
    with pipenv_instance_pypi() as p:
        p._pipfile.add(
            "pep508_package",
            {
                "git": "https://github.com/techalchemy/test-project.git",
                "editable": True,
                "ref": "master",
                "subdirectory": "parent_folder/pep508-package",
            },
        )
        c = p.pipenv("lock -v")
        assert c.returncode == 0
        assert "git" in p.lockfile["default"]["pep508-package"]
        assert "sibling-package" in p.lockfile["default"]
        assert "git" in p.lockfile["default"]["sibling-package"]
        assert "subdirectory" in p.lockfile["default"]["sibling-package"]
        assert (
            p.lockfile["default"]["sibling-package"]["subdirectory"]
            == "parent_folder/sibling_package"
        )
        assert "version" not in p.lockfile["default"]["sibling-package"]


@pytest.mark.lock
@pytest.mark.install
def test_lock_package_with_compatible_release_specifier(pipenv_instance_file_pypi):
    with pipenv_instance_file_pypi() as p:
        c = p.pipenv("install six~=1.11")
        assert c.returncode == 0
        assert "six" in p.pipfile["packages"]
        assert p.pipfile["packages"]["six"] == "~=1.11"
        assert "six" in p.lockfile["default"]
        assert "version" in p.lockfile["default"]["six"]
        # Newest six satisfying ~=1.11 (>=1.11, <2.0) in the offline index.
        assert p.lockfile["default"]["six"]["version"] == "==1.17.0"


@pytest.mark.lock
@pytest.mark.install
def test_default_lock_overwrite_dev_lock(pipenv_instance_file_pypi):
    with pipenv_instance_file_pypi() as p:
        c = p.pipenv("install click==6.7")
        assert c.returncode == 0
        c = p.pipenv("install -d flask")
        assert c.returncode == 0
        assert p.lockfile["default"]["click"]["version"] == "==6.7"
        assert p.lockfile["develop"]["click"]["version"] == "==6.7"


@pytest.mark.flaky(reruns=1)
@pytest.mark.lock
@pytest.mark.install
def test_pipenv_respects_package_index_restrictions(pipenv_instance_file_pypi):
    # Verifies pipenv's index-restriction model: a package explicitly
    # keyed to a non-default index ("requests", index="local") resolves
    # from it, while its transitive dependencies (chardet/idna/certifi/
    # urllib3), not themselves keyed to an index, fall back to the
    # *first declared source* ("pypi") - see
    # SearchScope.get_index_urls_locations's `elif self.index_restricted
    # and self.index_urls: index_urls = [self.index_urls[0]]`. Both
    # sources point at the same offline index here (so both "sides" of
    # the restriction are actually satisfiable), but the "local" source
    # is still what gets recorded against "requests" in the lockfile -
    # pinned to ==2.19.1 so the hash assertion below stays stable
    # regardless of how many newer requests versions extra_pypi
    # accumulates over time.
    with pipenv_instance_file_pypi() as p:
        with open(p.pipfile_path, "w") as f:
            contents = """
[[source]]
url = "{url}"
verify_ssl = true
name = "pypi"

[[source]]
url = "{url}"
verify_ssl = true
name = "local"

[packages]
requests = {requirement}
                """.strip().format(
                url=p.index_url, requirement='{version="==2.19.1", index="local"}'
            )
            f.write(contents)

        c = p.pipenv("lock")
        assert c.returncode == 0
        assert "requests" in p.lockfile["default"]
        assert "idna" in p.lockfile["default"]
        assert "certifi" in p.lockfile["default"]
        assert "urllib3" in p.lockfile["default"]
        assert "chardet" in p.lockfile["default"]
        expected_result = {
            "hashes": [
                "sha256:63b52e3c866428a224f97cab011de738c36aec0185aa91cfacd418b5d58911d1",
                "sha256:ec22d826a36ed72a7358ff3fe56cbd4ba69dd7a6718ffd450ff0e9df7a47ce6a",
            ],
            "index": "local",
            # The offline index embeds a data-requires-python attribute
            # (read from the real wheel's own Requires-Python metadata)
            # that pip's marker-folding logic turns into this markers
            # field - the real private pypi server this test used to
            # hit didn't serve that attribute, so the original
            # expected_result lacked it.
            "markers": (
                "python_version >= '2.6' and python_version != '3.0' and "
                "python_version != '3.1' and python_version != '3.2' and "
                "python_version != '3.3'"
            ),
            "version": "==2.19.1",
        }
        assert p.lockfile["default"]["requests"] == expected_result


@pytest.mark.dev
@pytest.mark.lock
@pytest.mark.install
@pytest.mark.parametrize("backend", ["pip", "pure-python"])
def test_dev_lock_use_default_packages_as_constraint(pipenv_instance_file_pypi, backend):
    # See https://github.com/pypa/pipenv/issues/4371
    # See https://github.com/pypa/pipenv/issues/2987
    with pipenv_instance_file_pypi() as p:
        with open(p.pipfile_path, "w") as f:
            contents = f"""
[[source]]
url = "{p.index_url}"
verify_ssl = true
name = "testindex"

[packages]
requests = "<=2.14.0"

[dev-packages]
requests = "*"
                """.strip()
            f.write(contents)

        c = p.pipenv(f"lock --dev --backend {backend}")
        assert c.returncode == 0
        assert "requests" in p.lockfile["default"]
        assert p.lockfile["default"]["requests"]["version"] == "==2.14.0"
        assert "requests" in p.lockfile["develop"]
        assert p.lockfile["develop"]["requests"]["version"] == "==2.14.0"

        # requests 2.14.0 doesn't require these packages
        assert "idna" not in p.lockfile["develop"]
        assert "certifi" not in p.lockfile["develop"]
        assert "urllib3" not in p.lockfile["develop"]
        assert "chardet" not in p.lockfile["develop"]


@pytest.mark.lock
@pytest.mark.parametrize("category", [None, "dev-packages", "prereq"])
def test_lock_disjoint_platform_pins(pipenv_instance_file_pypi, category):
    other_platform = "darwin" if sys.platform == "win32" else "win32"
    pipfile_category = category or "dev-packages"
    lockfile_category = (
        "develop" if pipfile_category == "dev-packages" else pipfile_category
    )
    with pipenv_instance_file_pypi(pipfile=False) as p:
        Path(p.pipfile_path).write_text(
            f"""
[[source]]
url = "{p.index_url}"
verify_ssl = true
name = "test"

[packages]
six = {{version = "==1.12.0", sys_platform = "== '{other_platform}'"}}

[{pipfile_category}]
six = {{version = "==1.11.0", markers = "(sys_platform == '{sys.platform}')"}}
""",
            encoding="utf-8",
        )

        c = p.pipenv(f"lock --categories {category}" if category else "lock")
        assert c.returncode == 0, c.stderr
        assert p.lockfile[lockfile_category]["six"]["version"] == "==1.11.0"
        if category is None:
            assert p.lockfile["default"]["six"]["version"] == "==1.12.0"
            assert p.lockfile["default"]["six"]["markers"] == (
                f"sys_platform == '{other_platform}'"
            )


@pytest.mark.lock
def test_lock_specific_named_category(pipenv_instance_file_pypi):
    with pipenv_instance_file_pypi(pipfile=False) as p:
        contents = f"""
[[source]]
url = "{p.index_url}"
verify_ssl = true
name = "test"

[packages]
requests = "*"

[prereq]
six = "*"
        """.strip()
        with open(p.pipfile_path, "w") as f:
            f.write(contents)
        c = p.pipenv("lock --categories prereq")
        assert c.returncode == 0
        assert p.lockfile["prereq"]["six"]["index"] == "test"
        assert p.lockfile["default"] == {}
        c = p.pipenv("lock --categories packages")
        assert c.returncode == 0
        assert p.lockfile["prereq"]["six"]["index"] == "test"
        assert p.lockfile["default"]["requests"]["index"] == "test"


def test_pinned_pipfile_no_null_markers_when_extras(pipenv_instance_file_pypi):
    with pipenv_instance_file_pypi() as p:
        with open(p.pipfile_path, "w") as f:
            contents = f"""
[[source]]
url = "{p.index_url}"
verify_ssl = true
name = "pypi"

[packages]
dataclasses-json = {{extras = ["dev"], version = "==0.5.7"}}
            """.strip()
            f.write(contents)
        c = p.pipenv("lock")
        assert c.returncode == 0
        assert "dataclasses-json" in p.pipfile["packages"]
        assert "dataclasses-json" in p.lockfile["default"]
        assert p.lockfile["default"]["dataclasses-json"].get("markers", "") is not None


@pytest.mark.index
@pytest.mark.install  # private indexes need to be uncached for resolution
@pytest.mark.skip_lock
@pytest.mark.needs_internet
def test_private_index_skip_lock(pipenv_instance_pypi):
    # Same as test_private_index_lock_requirements above: hardcoded
    # testpypi literal, doesn't need the local pypi-server.
    with pipenv_instance_pypi() as p:
        with open(p.pipfile_path, "w") as f:
            contents = """
[[source]]
url = "https://pypi.org/simple"
verify_ssl = true
name = "pypi"

[[source]]
url = "https://test.pypi.org/simple"
verify_ssl = true
name = "testpypi"

[packages]
pipenv-test-private-package = {version = "*", index = "testpypi"}

[pipenv]
install_search_all_sources = true
            """.strip()
            f.write(contents)
        c = p.pipenv("install --skip-lock")
        assert c.returncode == 0


def _timed_index(root, name, releases, *, requires=()):
    directory = root / name
    files = []
    for version, age in releases:
        wheel = write_wheel(directory, name, version, requires=requires)
        entry = {
            "filename": wheel.name,
            "url": wheel.name,
            "hashes": {"sha256": hashlib.sha256(wheel.read_bytes()).hexdigest()},
        }
        if age is not None:
            uploaded = datetime.now(UTC) - timedelta(days=age)
            entry["upload-time"] = uploaded.isoformat()
        files.append(entry)
    page = {"meta": {"api-version": "1.1"}, "name": name, "files": files}
    (directory / "index.json").write_text(json.dumps(page), encoding="utf-8")


@pytest.mark.lock
@pytest.mark.requirements
@pytest.mark.parametrize("backend", ["pip", "pure-python", "uv"])
@pytest.mark.parametrize("case", ["both", "missing", "recent"])
def test_lock_respects_cool_down_period(
    pipenv_instance_pypi, local_package_server, backend, case
):
    """The same cutoff applies to direct and transitive dependencies."""
    if backend == "uv" and shutil.which("uv") is None:
        pytest.skip("uv is not installed")
    root, url = local_package_server
    releases = {
        "both": [("1.0", 60), ("2.0", 1)],
        "missing": [("1.0", None)],
        "recent": [("2.0", 1)],
    }[case]
    _timed_index(root, "parent", releases, requires=["child"])
    _timed_index(root, "child", releases)
    with pipenv_instance_pypi() as p:
        p.pipfile_path.write_text(
            f"""
[[source]]
url = "{url}"
verify_ssl = false
name = "local"

[packages]
parent = "*"

[pipenv]
cool-down-period = "30d"
"""
        )
        c = p.pipenv(f"lock --backend {backend}")
        if case == "recent" or (backend == "uv" and case == "missing"):
            assert c.returncode != 0
            assert "cool-down-period" in c.stderr
            if case == "missing":
                assert "upload time" in " ".join(c.stderr.split())
            return
        assert c.returncode == 0, c.stderr
        assert {k: v["version"] for k, v in p.lockfile["default"].items()} == {
            "parent": "==1.0",
            "child": "==1.0",
        }
