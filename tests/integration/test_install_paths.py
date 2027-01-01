import os
import subprocess
import sys
from pathlib import Path

import pytest

from pipenv.patched.pip._vendor.packaging.markers import Marker


@pytest.mark.install
def test_install_editable_project(pipenv_instance_file_pypi, tmp_path):
    with pipenv_instance_file_pypi(pipfile=False) as p:
        root = Path(p.path)
        manifest = root / "pyproject.toml"
        manifest.write_text(
            f"""\
[build-system]
requires = ["setuptools>=64"]
build-backend = "setuptools.build_meta"

[project]
name = "editable-root-demo"
version = "0.1.0"
dependencies = ["idna==2.7"]

[[tool.pipenv.source]]
name = "local"
url = "{p.index_url}"
verify_ssl = true
""",
            encoding="utf-8",
        )
        original = manifest.read_bytes()
        module = root / "src" / "editable_root_demo" / "__init__.py"
        module.parent.mkdir(parents=True)
        module.write_text("VALUE = 'original'\n", encoding="utf-8")

        for command in ("install -e .", "verify"):
            result = p.pipenv(command)
            assert result.returncode == 0, result.stdout + result.stderr
        assert manifest.read_bytes() == original

        def check_import(value):
            result = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "pipenv",
                    "run",
                    "python",
                    "-IB",
                    "-c",
                    (
                        "import idna, editable_root_demo as demo\n"
                        "print(idna.__version__)\n"
                        "print(demo.__file__)\n"
                        "print(demo.VALUE)"
                    ),
                ],
                cwd=tmp_path,
                env={**os.environ, "PIPENV_PIPFILE": str(manifest)},
                capture_output=True,
                text=True,
                check=False,
            )
            assert result.returncode == 0, result.stdout + result.stderr
            version, imported, actual = result.stdout.splitlines()
            assert version == "2.7"
            assert Path(imported).resolve() == module.resolve()
            assert actual == value

        check_import("original")
        module.write_text("VALUE = 'edited'\n", encoding="utf-8")
        check_import("edited")

        result = p.pipenv("install -e .")
        assert result.returncode == 0, result.stdout + result.stderr
        assert manifest.read_bytes() == original

        result = p.pipenv("sync")
        assert result.returncode == 0, result.stdout + result.stderr
        check_import("edited")
        result = p.pipenv("clean --dry-run")
        assert result.returncode == 0, result.stdout + result.stderr
        assert "editable-root-demo" in result.stdout


@pytest.mark.install
@pytest.mark.skipif(
    os.name == "nt",
    reason="This test is not for Windows",
)
def test_install_path_with_spaces(pipenv_instance_file_pypi):
    with pipenv_instance_file_pypi() as p:
        # Create a test directory with spaces in the name
        test_dir = Path(p.path) / "test dir with spaces"
        test_dir.mkdir()

        # Create a simple package in the directory with spaces
        package_dir = test_dir / "simple_package"
        package_dir.mkdir()

        # Create a simple setup.py file
        with open(package_dir / "setup.py", "w") as f:
            f.write("""
from setuptools import setup

setup(
    name="simple-package",
    version="0.1.0",
)
""")

        # Create the package module
        with open(package_dir / "simple_package.py", "w") as f:
            f.write("""
def hello():
    return "Hello from simple package!"
""")

        # Install the package using a path with spaces
        # Use both escaped spaces and quoted path to test both scenarios
        c = p.pipenv(f'install "{package_dir}"')
        assert c.returncode == 0

        # Verify the package was installed correctly
        c = p.pipenv(
            'run python -c "import simple_package; print(simple_package.hello())"'
        )
        assert c.returncode == 0
        assert "Hello from simple package!" in c.stdout

        # Test with escaped spaces
        p.pipenv("uninstall simple-package")
        escaped_path = package_dir.as_posix().replace(" ", "\\ ")
        c = p.pipenv(f"install {escaped_path}")
        assert c.returncode == 0

        # Verify the package was installed correctly
        c = p.pipenv(
            'run python -c "import simple_package; print(simple_package.hello())"'
        )
        assert c.returncode == 0
        assert "Hello from simple package!" in c.stdout


@pytest.mark.install
@pytest.mark.parametrize("matches", [True, False], ids=["matching", "skipped"])
def test_lock_and_sync_editable_path_with_spaces_and_semicolon(
    pipenv_instance_file_pypi, matches
):
    with pipenv_instance_file_pypi() as p:
        package_path = "./my pkg; sub dir"
        package_dir = Path(p.path) / package_path
        package_dir.mkdir()
        dependencies = "[]" if matches else '["missing-editable-test-dependency"]'
        (package_dir / "pyproject.toml").write_text(
            f"""\
[build-system]
requires = ["setuptools>=64"]
build-backend = "setuptools.build_meta"

[project]
name = "editable-local"
version = "0.1.0"
dependencies = {dependencies}
""",
            encoding="utf-8",
        )
        (package_dir / "editable_local.py").write_text("", encoding="utf-8")
        marker = "python_version >= '3.8'" if matches else "python_version < '3'"
        p.pipfile_path.write_text(
            f"""\
[[source]]
url = "{p.index_url}"
verify_ssl = true
name = "pypi"

[packages]
editable-local = {{path = "{package_path}", editable = true, markers = "{marker}"}}
""",
            encoding="utf-8",
        )

        assert p.pipenv("lock --resolver pip").returncode == 0
        entry = p.lockfile["default"]["editable-local"]
        assert entry["path"] == package_path
        assert entry["editable"]
        assert Marker(entry["markers"]) == Marker(marker)

        assert p.pipenv("sync").returncode == 0
        result = p.pipenv(
            'run python -c "from importlib.util import find_spec; '
            "print(find_spec('editable_local') is not None)\""
        )
        assert result.returncode == 0
        assert result.stdout.strip() == str(matches)


@pytest.mark.install
@pytest.mark.parametrize("backend", ["pure-python", "pip"])
def test_lock_and_sync_bare_directory(pipenv_instance_file_pypi, backend):
    """The fixture index also has idna, but the Pipfile selects the local project."""
    with pipenv_instance_file_pypi() as p:
        package = Path(p.path) / "idna"
        package.mkdir()
        (package / "pyproject.toml").write_text(
            """\
[build-system]
requires = ["setuptools>=64"]
build-backend = "setuptools.build_meta"

[project]
name = "idna"
version = "0.3"
""",
            encoding="utf-8",
        )
        (package / "idna.py").touch()
        Path(p.pipfile_path).write_text(
            f"""\
[[source]]
name = "local"
url = "{p.index_url}"
verify_ssl = true

[packages]
idna = {{path = "idna"}}
""",
            encoding="utf-8",
        )
        result = p.pipenv(f"lock --backend {backend}")
        assert result.returncode == 0, result.stderr
        entry = p.lockfile["default"]["idna"]
        assert Path(entry["path"]) == Path("idna")
        assert not entry.get("hashes")
        result = p.pipenv("sync")
        assert result.returncode == 0, result.stderr
        result = p.pipenv("run python -m pip show idna")
        assert result.returncode == 0, result.stderr
        assert "Version: 0.3" in result.stdout
