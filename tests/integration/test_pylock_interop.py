"""Install the same offline named lock with three independent consumers."""

import hashlib
import json
import shutil
import subprocess
import sys
from importlib.metadata import distributions, version
from pathlib import Path

import pytest

from pipenv.patched.pip._vendor.packaging.version import Version
from tests.integration.package_fixtures import add_to_index


@pytest.mark.lock
@pytest.mark.parametrize("backend", ["pip", "pure-python", "uv"])
def test_named_lock_interop(pipenv_instance_file_pypi, tmp_path, backend):
    uv = shutil.which("uv")
    if not uv or Version(
        subprocess.check_output([uv, "--version"], text=True).split()[1]
    ) < Version("0.12.20"):
        pytest.skip("Requires uv >= 0.12.20")

    if Version(version("pip")) < Version("26.2.2"):
        pytest.skip("Interop matrix targets pip 26.2.2 or newer")

    index = tmp_path / "index"
    wheel = add_to_index(index, "leaf", "1.2")
    add_to_index(index, "appdemo", "2.0", requires=["leaf>=1"])
    add_to_index(index, "devtool", "3.0")
    for artifact in index.glob("*/*.whl"):
        checksum = hashlib.sha256(artifact.read_bytes()).hexdigest()
        (artifact.parent / "index.html").write_text(
            f'<a href="{artifact.name}#sha256={checksum}">{artifact.name}</a>'
        )
    expected = {"appdemo": "2.0", "leaf": "1.2"}
    with pipenv_instance_file_pypi() as project:
        project.pipfile_path.write_text(
            f'[[source]]\nname="local"\nurl="{index.as_uri()}"\nverify_ssl=true\n'
            '[packages]\nappdemo="==2.0"\n[dev-packages]\ndevtool="==3.0"\n'
            '[pipenv]\nlock_format="pylock"\npylock_name="ci"\n'
        )
        result = project.pipenv(f"lock --backend {backend}")
        assert result.returncode == 0, result.stderr
        lock = Path(project.path) / "pylock.ci.toml"
        original = lock.read_bytes()
        digest = hashlib.sha256(wheel.read_bytes()).hexdigest().encode()
        assert digest in original
        for command, pins in (
            ("sync", expected),
            ("sync --dev", {**expected, "devtool": "3.0"}),
        ):
            result = project.pipenv(command)
            assert result.returncode == 0, result.stderr
            installed = project.pipenv("run python -m pip list --format=json")
            assert installed.returncode == 0, installed.stderr
            assert {
                p["name"]: p["version"]
                for p in json.loads(installed.stdout)
                if p["name"] in {"appdemo", "leaf", "devtool"}
            } == pins
            assert lock.read_bytes() == original
            assert not project.lockfile_path.exists()

        result = project.pipenv("run python -m pip uninstall -y leaf")
        assert result.returncode == 0, result.stderr
        lock.write_bytes(original.replace(digest, b"0" * 64))
        result = project.pipenv("sync")
        assert result.returncode != 0
        assert "hash" in (result.stdout + result.stderr).lower()
        lock.write_bytes(original)

        for tool in ([sys.executable, "-m", "pip"], [uv, "pip", "--offline"]):
            target = tmp_path / Path(tool[0]).stem
            args = [
                *tool,
                "install",
                "--no-index",
                "--target",
                str(target),
                "-r",
                str(lock),
            ]
            result = subprocess.run(args, check=False, capture_output=True, text=True)
            assert result.returncode == 0, result.stderr
            assert {
                d.name: d.version for d in distributions(path=[str(target)])
            } == expected
            assert lock.read_bytes() == original
            lock.write_bytes(original.replace(digest, b"0" * 64))
            shutil.rmtree(target)
            result = subprocess.run(args, check=False, capture_output=True, text=True)
            assert result.returncode != 0 and "hash" in result.stderr.lower(), (
                result.stderr
            )
            lock.write_bytes(original)
