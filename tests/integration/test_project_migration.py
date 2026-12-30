import json
import shutil
import subprocess
from pathlib import Path

import pytest

from pipenv.patched.pip._vendor.packaging.version import Version
from pipenv.utils.pylock import PylockFile


@pytest.mark.lock
@pytest.mark.parametrize("legacy", [False, True])
def test_standard_project_lifecycle(pipenv_instance_file_pypi, legacy):
    with pipenv_instance_file_pypi(pipfile=False) as project:
        root = Path(project.path)
        manifest = root / "pyproject.toml"
        lock = root / "pylock.toml"
        source = f'name = "pypi"\nurl = "{project.index_url}"\nverify_ssl = true\n'
        if legacy:
            project.pipfile_path.write_text(
                "[[source]]\n" + source + '[packages]\nsix = "==1.16.0"\n'
            )
            assert project.pipenv("lock").returncode == 0
            before = project.lockfile_path.read_bytes()
            assert project.pipenv("migrate --dry-run").returncode == 0
            assert not manifest.exists() and not lock.exists()
            assert project.lockfile_path.read_bytes() == before
            assert project.pipenv("migrate").returncode == 0
            assert (root / "Pipfile.lock.bak").read_bytes() == before
        else:
            manifest.write_text(
                '[project]\nname = "example"\nversion = "1"\n'
                'dependencies = ["six==1.16.0"]\n[[tool.pipenv.source]]\n' + source
            )
            assert project.pipenv("lock").returncode == 0
        pins = [(p["name"], p["version"]) for p in PylockFile.from_path(lock).packages]
        assert pins == [("six", "1.16.0")]
        baseline = manifest.read_bytes(), lock.read_bytes()
        for command in ("verify", "sync", "install --deploy", "requirements"):
            assert project.pipenv(command).returncode == 0
            assert baseline == (manifest.read_bytes(), lock.read_bytes())
        assert project.pipenv("upgrade six==1.17.0").returncode == 0
        assert PylockFile.from_path(lock).packages[0]["version"] == "1.17.0"
        assert project.pipenv("uninstall six").returncode == 0
        assert not PylockFile.from_path(lock).packages
        assert not project.pipfile_path.exists()
        assert not project.lockfile_path.exists()


@pytest.mark.lock
def test_uv_selects_implicit_default(pipenv_instance_file_pypi):
    uv = shutil.which("uv")
    if not uv or Version(
        subprocess.check_output([uv, "--version"], text=True).split()[1]
    ) < Version("0.12.20"):
        pytest.skip("Requires uv >= 0.12.20")
    with pipenv_instance_file_pypi() as project:
        project.pipfile_path.write_text(
            f'[[source]]\nname="pypi"\nurl="{project.index_url}"\nverify_ssl=true\n'
            '[packages]\nsix="==1.16.0"\n[pipenv]\nlock_format="pylock"\n'
        )
        assert project.pipenv("lock").returncode == 0
        result = subprocess.run(
            [
                uv,
                "pip",
                "install",
                "--dry-run",
                "--target",
                "target",
                "-r",
                "pylock.toml",
            ],
            cwd=project.path,
            capture_output=True,
            text=True,
            check=True,
        )
        assert "six==1.16.0" in result.stdout + result.stderr


@pytest.mark.lock
def test_migrate_recreates_installed_packages(pipenv_instance_file_pypi):
    with pipenv_instance_file_pypi() as project:
        project.pipfile_path.write_text(
            f'[[source]]\nname="local"\nurl="{project.index_url}"\nverify_ssl=true\n'
            '[packages]\nsix="==1.16.0"\n[dev-packages]\ntomli="==2.0.1"\n'
        )

        def run(command):
            result = project.pipenv(command)
            assert result.returncode == 0, result.stderr
            return result.stdout

        def installed():
            return {
                p["name"]: p["version"]
                for p in json.loads(run("run python -m pip list --format=json"))
            }

        run("lock")
        run("sync --dev")
        before = installed()
        assert before["six"] == "1.16.0"
        assert before["tomli"] == "2.0.1"
        run("migrate")
        run("run python -m pip uninstall -y six tomli")
        assert {"six", "tomli"}.isdisjoint(installed())
        run("sync --dev")
        assert installed() == before
        assert not project.lockfile_path.exists()
