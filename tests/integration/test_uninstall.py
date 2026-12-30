import shutil
from pathlib import Path

import pytest

from pipenv.utils.pylock import PylockFile
from pipenv.utils.shell import temp_environ
from tests.integration.package_fixtures import add_to_index


@pytest.mark.install
@pytest.mark.uninstall
@pytest.mark.parametrize("package_arg", ["-e ./demo", "editable-demo"])
def test_uninstall_local_editable(pipenv_instance_file_pypi, package_arg):
    with pipenv_instance_file_pypi() as p:
        package_dir = Path(p.path) / "demo"
        package_dir.mkdir()
        (package_dir / "setup.py").write_text(
            "from setuptools import setup\n"
            'setup(name="editable-demo", version="0.1", py_modules=[])\n'
        )

        c = p.pipenv("install -e ./demo")
        assert c.returncode == 0
        assert p.pipfile["packages"]["editable-demo"]["editable"] is True
        c = p.pipenv("run python -m pip show editable-demo")
        assert c.returncode == 0

        c = p.pipenv(f"uninstall {package_arg}")
        assert c.returncode == 0
        assert "editable-demo" not in p.pipfile["packages"]
        assert "editable-demo" not in p.lockfile["default"]
        c = p.pipenv("run python -m pip show editable-demo")
        assert c.returncode != 0


@pytest.mark.uninstall
@pytest.mark.install
def test_uninstall_requests(pipenv_instance_file_pypi):
    with pipenv_instance_file_pypi() as p:
        c = p.pipenv("install requests")
        assert c.returncode == 0
        assert "requests" in p.pipfile["packages"]

        c = p.pipenv("uninstall requests")
        assert c.returncode == 0
        assert "requests" not in p.pipfile["packages"]
        assert "requests" not in p.lockfile["default"]


@pytest.mark.uninstall
@pytest.mark.install
def test_failed_uninstall_keeps_pipfile_and_lock(
    pipenv_instance_pypi, tmp_path, monkeypatch
):
    index = tmp_path / "simple"
    for name in ("okleaf", "goneleaf"):
        add_to_index(index, name, "1.0.0")

    with pipenv_instance_pypi(index_url=index.as_uri()) as p:
        p._pipfile.install("okleaf", "==1.0.0")
        p._pipfile.install("goneleaf", "==1.0.0")
        result = p.pipenv("install")
        assert result.returncode == 0, result.stderr
        pipfile_before = p.pipfile_path.read_bytes()
        lock_before = p.lockfile_path.read_bytes()

        # Removing okleaf resolves goneleaf again, which the index no longer has.
        shutil.rmtree(index / "goneleaf")
        # A warm resolver cache can still satisfy the pin after the index changes.
        monkeypatch.setenv("PIPENV_CACHE_DIR", str(tmp_path / "cold-cache"))
        result = p.pipenv("uninstall okleaf")
        assert result.returncode != 0
        assert "Removed okleaf from Pipfile." in result.stdout
        assert p.pipfile_path.read_bytes() == pipfile_before
        assert p.lockfile_path.read_bytes() == lock_before
        assert "Restoring the Pipfile and lockfiles..." in result.stderr

        result = p.pipenv("verify")
        assert result.returncode == 0, result.stderr


@pytest.mark.uninstall
def test_uninstall_real_package(pipenv_instance_file_pypi):
    # Originally used "Django" specifically (needed a real functional
    # package, and our extra_pypi stub Django wheels are metadata-only
    # with no real code) - but any already-vendored *real* package
    # works for that purpose. "six" is real, pure-Python, has no
    # transitive dependencies to collide with a fake stub, and resolves
    # fully offline.
    with pipenv_instance_file_pypi() as p:
        c = p.pipenv("install six")
        assert c.returncode == 0
        assert "six" in p.pipfile["packages"]
        assert "six" in p.lockfile["default"]

        c = p.pipenv('run python -c "import six; print(six.__version__)"')
        assert c.returncode == 0

        c = p.pipenv("uninstall six")
        assert c.returncode == 0
        assert "six" not in p.pipfile["dev-packages"]
        assert "six" not in p.lockfile["develop"]
        assert p.lockfile["develop"] == {}

        c = p.pipenv('run python -c "import six"')
        assert c.returncode > 0


@pytest.mark.install
@pytest.mark.uninstall
def test_mirror_uninstall(pipenv_instance_pypi, local_pypi_index_root):
    # The *default* source must stay the literal string
    # "https://pypi.org/simple" for --pypi-mirror to have anything to
    # substitute (is_pypi_url() only matches that literal domain) - but
    # that string is never actually contacted: --pypi-mirror swaps it
    # out for mirror_url before any resolution happens, so the mirror
    # itself can be the offline index. "six" stands in for "Django"
    # here - any real (non-stub) vendored package works; six is real,
    # pure-Python, and has no transitive dependencies to collide with a
    # fake stub.
    with temp_environ(), pipenv_instance_pypi() as p:
        mirror_url = local_pypi_index_root.as_uri()
        assert "pypi.org" not in mirror_url

        c = p.pipenv(f"install six --pypi-mirror {mirror_url}")
        assert c.returncode == 0
        assert "six" in p.pipfile["packages"]
        assert "six" in p.lockfile["default"]
        # Ensure the --pypi-mirror parameter hasn't altered the Pipfile or Pipfile.lock sources
        assert len(p.pipfile["source"]) == 1
        assert len(p.lockfile["_meta"]["sources"]) == 1
        assert p.pipfile["source"][0]["url"] == "https://pypi.org/simple"
        assert p.lockfile["_meta"]["sources"][0]["url"] == "https://pypi.org/simple"

        c = p.pipenv('run python -c "import six; print(six.__version__)"')
        assert c.returncode == 0

        c = p.pipenv(f"uninstall six --pypi-mirror {mirror_url}")
        assert c.returncode == 0
        assert "six" not in p.pipfile["dev-packages"]
        assert "six" not in p.lockfile["develop"]
        assert p.lockfile["develop"] == {}
        # Ensure the --pypi-mirror parameter hasn't altered the Pipfile or Pipfile.lock sources
        assert len(p.pipfile["source"]) == 1
        assert len(p.lockfile["_meta"]["sources"]) == 1
        assert p.pipfile["source"][0]["url"] == "https://pypi.org/simple"
        assert p.lockfile["_meta"]["sources"][0]["url"] == "https://pypi.org/simple"

        c = p.pipenv('run python -c "import six"')
        assert c.returncode > 0


@pytest.mark.files
@pytest.mark.install
@pytest.mark.uninstall
def test_uninstall_all_local_files(pipenv_instance_file_pypi, testsroot):
    archive = Path(testsroot) / "pypi" / "jdcal" / "jdcal-1.4.tar.gz"
    with pipenv_instance_file_pypi() as p:
        result = p.pipenv(f'install "{archive.as_uri()}"')
        assert result.returncode == 0, result.stderr
        assert "jdcal" in p.pipfile["packages"]
        assert "jdcal" in p.lockfile["default"]
        pipfile_before = p.pipfile_path.read_bytes()
        lockfile_before = p.lockfile_path.read_bytes()

        result = p.pipenv("uninstall --all")
        assert result.returncode == 0, result.stderr
        assert "jdcal" in result.stdout
        # A subsequent install or sync must be able to restore the environment.
        assert p.pipfile_path.read_bytes() == pipfile_before
        assert p.lockfile_path.read_bytes() == lockfile_before


@pytest.mark.install
@pytest.mark.uninstall
def test_uninstall_keeps_the_dependencies_of_pinned_packages(
    pipenv_instance_pypi, tmp_path
):
    add_to_index(
        tmp_path,
        "pinnedroot",
        "1.0",
        requires=["pinnedleaf", "extraleaf; extra == 'fast'"],
        extras=["fast"],
    )
    add_to_index(tmp_path, "pinnedleaf", "1.0")
    add_to_index(tmp_path, "goneroot", "1.0", requires=["goneleaf", "pinnedroot[fast]"])
    add_to_index(tmp_path, "extraleaf", "1.0")
    add_to_index(tmp_path, "goneleaf", "1.0")

    with pipenv_instance_pypi(index_url=tmp_path.as_uri()) as p:
        p._pipfile.install("pinnedroot", "*")
        p._pipfile.install("goneroot", "*")
        result = p.pipenv("install")
        assert result.returncode == 0, result.stderr

        assert "extraleaf" in p.lockfile["default"]

        # The new release does not need pinnedleaf, but the lock stays at 1.0.
        # Only goneroot asked for the extra, so extraleaf goes away with it.
        add_to_index(tmp_path, "pinnedroot", "2.0", extras=["fast"])
        result = p.pipenv("uninstall goneroot")
        assert result.returncode == 0, result.stderr
        assert p.lockfile["default"]["pinnedroot"]["version"] == "==1.0"
        assert set(p.lockfile["default"]) == {"pinnedroot", "pinnedleaf"}


@pytest.mark.uninstall
def test_uninstall_all_dev(pipenv_instance_pypi, tmp_path):
    add_to_index(tmp_path, "app", "1.0", requires=["shared"])
    add_to_index(tmp_path, "shared", "1.0")
    add_to_index(tmp_path, "devtool", "1.0")
    add_to_index(tmp_path, "devhelper", "1.0")

    with pipenv_instance_pypi(index_url=tmp_path.as_uri()) as p:
        p._pipfile.install("app", "==1.0")
        p._pipfile.install("devtool", "==1.0", dev=True)
        p._pipfile.install("devhelper", "==1.0", dev=True)
        p._pipfile.install("shared", "==1.0", dev=True)
        result = p.pipenv("install --dev")
        assert result.returncode == 0, result.stderr
        default_lock = p.lockfile["default"]
        assert set(default_lock) == {"app", "shared"}
        assert set(p.lockfile["develop"]) == {"devtool", "devhelper", "shared"}

        result = p.pipenv("uninstall --all-dev")
        assert result.returncode == 0, result.stderr
        assert p.pipfile["dev-packages"] == {}
        assert p.lockfile["develop"] == {}
        assert "app" in p.pipfile["packages"]
        assert p.lockfile["default"] == default_lock

        check_modules = (
            "from importlib.util import find_spec; "
            "assert find_spec('app'); "
            "assert find_spec('shared'); "
            "assert find_spec('devtool') is None; "
            "assert find_spec('devhelper') is None"
        )
        result = p.pipenv(f'run python -c "{check_modules}"')
        assert result.returncode == 0, result.stderr


@pytest.mark.install
@pytest.mark.uninstall
def test_normalize_name_uninstall(pipenv_instance_file_pypi):
    with pipenv_instance_file_pypi() as p:
        with open(p.pipfile_path, "w") as f:
            contents = f"""
# Pre comment
[[source]]
url = "{p.index_url}"
verify_ssl = true
name = "pypi"

[packages]
Requests = "*"
python_DateUtil = "*"
"""
            f.write(contents)

        c = p.pipenv("install")
        assert c.returncode == 0

        c = p.pipenv("uninstall python_dateutil")
        assert c.returncode == 0
        assert "Requests" in p.pipfile["packages"]
        assert "python_DateUtil" not in p.pipfile["packages"]
        with open(p.pipfile_path) as f:
            contents = f.read()
            assert "# Pre comment" in contents


@pytest.mark.install
@pytest.mark.uninstall
def test_uninstall_all_dev_with_shared_dependencies(pipenv_instance_file_pypi):
    with pipenv_instance_file_pypi() as p:
        with open(p.pipfile_path, "w") as f:
            contents = f"""
        [[source]]
        url = "{p.index_url}"
        verify_ssl = true
        name = "pypi"

        [packages]
        pytest = "==4.6.11"

        [dev-packages]
        six = "*"
        """
            f.write(contents)
        c = p.pipenv("install")
        assert c.returncode == 0

        c = p.pipenv("uninstall --all-dev")
        assert c.returncode == 0

        assert "six" in p.lockfile["default"]


@pytest.mark.install
@pytest.mark.uninstall
def test_uninstall_missing_parameters(pipenv_instance_file_pypi):
    with pipenv_instance_file_pypi() as p:
        c = p.pipenv("install six")
        assert c.returncode == 0

        c = p.pipenv("uninstall")
        assert c.returncode != 0
        assert "No package provided!" in c.stderr


@pytest.mark.categories
@pytest.mark.install
@pytest.mark.uninstall
def test_uninstall_category_with_shared_requirement(pipenv_instance_file_pypi):
    with pipenv_instance_file_pypi() as p:
        with open(p.pipfile_path, "w") as f:
            contents = f"""
        [[source]]
        url = "{p.index_url}"
        verify_ssl = true
        name = "pypi"

        [packages]
        six = "*"

        [prereq]
        six = "*"
        """
            f.write(contents)
        c = p.pipenv("install")
        assert c.returncode == 0

        c = p.pipenv("uninstall six --categories default")
        assert c.returncode == 0

        assert "six" in p.lockfile["prereq"]
        assert "six" not in p.lockfile["default"]


@pytest.mark.categories
@pytest.mark.install
@pytest.mark.uninstall
def test_uninstall_multiple_categories(pipenv_instance_file_pypi):
    with pipenv_instance_file_pypi() as p:
        with open(p.pipfile_path, "w") as f:
            contents = f"""
        [[source]]
        url = "{p.index_url}"
        verify_ssl = true
        name = "pypi"

        [after]
        six = "==1.12.0"

        [prereq]
        six = "==1.12.0"
        """
            f.write(contents)
        c = p.pipenv("install")
        assert c.returncode == 0

        c = p.pipenv('uninstall six --categories="prereq after"')
        assert c.returncode == 0

        assert "six" not in p.lockfile.get("prereq", {})
        assert "six" not in p.lockfile["default"]


@pytest.mark.install
@pytest.mark.uninstall
def test_category_sorted_alphabetically_with_directive(pipenv_instance_file_pypi):
    with pipenv_instance_file_pypi() as p:
        with open(p.pipfile_path, "w") as f:
            contents = f"""
[[source]]
url = "{p.index_url}"
verify_ssl = true
name = "pypi"

[pipenv]
sort_pipfile = true

[packages]
parse = "*"
colorama = "*"
build = "*"
atomicwrites = "*"
            """.strip()
            f.write(contents)

        c = p.pipenv("install")
        assert c.returncode == 0

        c = p.pipenv("uninstall build")
        assert c.returncode == 0
        assert "build" not in p.pipfile["packages"]
        assert list(p.pipfile["packages"].keys()) == ["atomicwrites", "colorama", "parse"]


@pytest.mark.install
@pytest.mark.uninstall
def test_sorting_handles_str_values_and_dict_values(pipenv_instance_file_pypi):
    with pipenv_instance_file_pypi() as p:
        with open(p.pipfile_path, "w") as f:
            contents = f"""
[[source]]
url = "{p.index_url}"
verify_ssl = true
name = "pypi"

[pipenv]
sort_pipfile = true

[packages]
zipp = "*"
parse = {{version = "*"}}
colorama = "*"
build = "*"
atomicwrites = {{version = "*"}}
            """.strip()
            f.write(contents)
        c = p.pipenv("install")
        assert c.returncode == 0

        c = p.pipenv("uninstall build")
        assert c.returncode == 0
        assert "build" not in p.pipfile["packages"]
        assert list(p.pipfile["packages"].keys()) == [
            "atomicwrites",
            "colorama",
            "parse",
            "zipp",
        ]


@pytest.mark.install
@pytest.mark.uninstall
def test_category_not_sorted_without_directive(pipenv_instance_file_pypi):
    with pipenv_instance_file_pypi() as p:
        with open(p.pipfile_path, "w") as f:
            contents = f"""
[[source]]
url = "{p.index_url}"
verify_ssl = true
name = "pypi"

[packages]
parse = "*"
colorama = "*"
build = "*"
atomicwrites = "*"
            """.strip()
            f.write(contents)

        c = p.pipenv("install")
        assert c.returncode == 0

        c = p.pipenv("uninstall build")
        assert c.returncode == 0
        assert "build" not in p.pipfile["packages"]
        assert list(p.pipfile["packages"].keys()) == [
            "parse",
            "colorama",
            "atomicwrites",
        ]


@pytest.mark.uninstall
def test_uninstall_without_venv(pipenv_instance_file_pypi):
    with pipenv_instance_file_pypi() as p:
        with open(p.pipfile_path, "w") as f:
            contents = f"""
[[source]]
url = "{p.index_url}"
verify_ssl = true
name = "pypi"

[packages]
colorama = "*"
atomicwrites = "*"
            """.strip()
            f.write(contents)

        c = p.pipenv("install")
        assert c.returncode == 0

        c = p.pipenv("uninstall --all")
        assert c.returncode == 0
        # uninstall --all should not remove packages from Pipfile
        assert list(p.pipfile["packages"].keys()) == ["colorama", "atomicwrites"]


@pytest.mark.install
@pytest.mark.uninstall
@pytest.mark.parametrize(
    "app_dev, pin_dev", [(False, False), (False, True), (True, False)]
)
def test_uninstall_keeps_a_required_package(
    pipenv_instance_pypi, tmp_path, app_dev, pin_dev
):
    add_to_index(tmp_path, "app", "1.0", requires=["shared"])
    add_to_index(tmp_path, "shared", "1.0")
    add_to_index(tmp_path, "unused", "1.0")

    with pipenv_instance_pypi(index_url=tmp_path.as_uri()) as p:
        p._pipfile.install("app", "==1.0", dev=app_dev)
        p._pipfile.install("shared", "==1.0", dev=pin_dev)
        p._pipfile.install("unused", "==1.0", dev=pin_dev)
        result = p.pipenv("install --dev")
        assert result.returncode == 0, result.stderr

        command = "uninstall shared unused"
        result = p.pipenv(command + " --dev" if pin_dev else command)
        assert result.returncode == 0, result.stderr
        assert set(p.pipfile["packages"]) | set(p.pipfile["dev-packages"]) == {"app"}
        assert set(p.lockfile["develop" if app_dev else "default"]) == {"app", "shared"}
        result = p.pipenv("run python -m pip check")
        assert result.returncode == 0, result.stdout
        assert p.pipenv("run python -m pip show unused").returncode != 0


@pytest.mark.install
@pytest.mark.uninstall
def test_uninstall_keeps_a_dependency_when_pyproject_relocks(pipenv_instance_file_pypi):
    with pipenv_instance_file_pypi(pipfile=False) as p:
        manifest = Path(p.path) / "pyproject.toml"
        contents = (
            '[project]\nname = "demo"\nversion = "1.0"\n'
            'dependencies = ["requests==2.19.1", "idna"]\n'
            f'[[tool.pipenv.source]]\nname="local"\nurl="{p.index_url}"\nverify_ssl=true\n'
        )
        manifest.write_text(contents, encoding="utf-8")
        result = p.pipenv("install")
        assert result.returncode == 0, result.stderr

        # Uninstall refreshes the lock without upgrading Requests.
        manifest.write_text(
            contents.replace("requests==2.19.1", "requests"), encoding="utf-8"
        )
        result = p.pipenv("uninstall idna")
        assert result.returncode == 0, result.stderr
        assert "idna" not in manifest.read_text(encoding="utf-8")
        lock = PylockFile.from_path(Path(p.path) / "pylock.toml")
        versions = {pkg["name"]: pkg["version"] for pkg in lock.packages}
        assert versions["requests"] != "2.19.1"
        assert "idna" in versions
        result = p.pipenv("run python -m pip check")
        assert result.returncode == 0, result.stdout


@pytest.mark.install
@pytest.mark.uninstall
@pytest.mark.parametrize("names", ["app shared", "shared app"])
def test_uninstall_removes_both_despite_uninstalled_group(
    pipenv_instance_pypi, tmp_path, names
):
    add_to_index(tmp_path, "app", "1.0", requires=["shared"])
    add_to_index(tmp_path, "shared", "1.0")
    with pipenv_instance_pypi(index_url=tmp_path.as_uri()) as p:
        p._pipfile.install("app", "==1.0")
        p._pipfile.install("shared", "==1.0")
        with p.pipfile_path.open("a") as f:
            f.write('\n[docs]\napp = "==1.0"\n')
        result = p.pipenv("install")
        assert result.returncode == 0, result.stderr
        result = p.pipenv(f"uninstall {names}")
        assert result.returncode == 0, result.stderr
        assert set(p.lockfile["docs"]) == {"app", "shared"}
        for name in ("app", "shared"):
            assert p.pipenv(f"run python -m pip show {name}").returncode == 1
