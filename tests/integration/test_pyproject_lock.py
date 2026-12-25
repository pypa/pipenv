import os
import subprocess
import sys
import tomllib
from pathlib import Path

from pipenv.utils.pylock import PylockFile


def test_lock_pyproject_offline(tmp_path):
    root = Path(__file__).resolve().parents[2]
    manifest = tmp_path / "pyproject.toml"
    manifest.write_text('[project]\ndependencies = ["idna==2.7"]\n', encoding="utf-8")
    env = {
        **os.environ,
        "PYTHONPATH": str(root),
        "PIP_NO_INDEX": "1",
        "PIP_FIND_LINKS": str(root / "tests/pypi/idna"),
    }
    cmd = [sys.executable, "-m", "pipenv", "lock", "--from-pyproject"]
    subprocess.run(cmd, env=env, cwd=tmp_path, check=True)
    path = tmp_path / "pylock.toml"
    PylockFile.from_path(path).validate()
    original = path.read_bytes()
    (package,) = tomllib.loads(original.decode())["packages"]
    assert package["name"] == "idna"
    assert package["version"] == "2.7"
    assert package["wheels"][0]["hashes"]["sha256"]
    assert not (tmp_path / "Pipfile").exists()
    manifest.write_text('[project]\ndependencies = ["idna==0.0"]\n', encoding="utf-8")
    assert subprocess.run(cmd, env=env, cwd=tmp_path, check=False).returncode
    assert path.read_bytes() == original
