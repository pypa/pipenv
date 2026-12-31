import json
import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

import pytest


def _checkout(root, line_offset):
    files = {
        "pipenv/__init__.py": "",
        "pipenv/__main__.py": (
            "from pipenv import patched, vendor\n"
            "from pipenv.calls import child\n"
            "child()\n"
        ),
        "pipenv/calls.py": "\n" * line_offset
        + "def parent():\n    return 'parent'\n\ndef child():\n    return 'child'\n",
        "pipenv/patched/__init__.py": "LOADED = True\n",
        "pipenv/vendor/__init__.py": "LOADED = True\n",
        "tests/unit/test_cli.py": (
            "import subprocess\n"
            "import sys\n"
            "from pathlib import Path\n"
            "from pipenv.calls import parent\n"
            "def test_cli():\n"
            "    parent()\n"
            "    subprocess.run([sys.executable, '-m', 'pipenv'],\n"
            "                   cwd=Path(__file__).parent, check=True, timeout=15)\n"
        ),
    }
    for name, content in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")


def test_unit_coverage_counts_cli_in_each_checkout(tmp_path):
    if sys.platform == "win32" or not shutil.which("bash"):
        pytest.skip("the unit coverage script requires bash on POSIX")
    pytest.importorskip("coverage", minversion="7.10.6")
    pytest.importorskip("pytest_cov", minversion="7")

    real_scripts = Path(__file__).resolve().parents[2] / ".github"
    if not real_scripts.is_dir():
        pytest.skip("the source distribution does not include .github")
    scripts = tmp_path / ".github"
    scripts.mkdir()
    for name in ("unit-coverage.sh", "unit-coverage.ini"):
        shutil.copyfile(real_scripts / name, scripts / name)

    # Start a separate coverage run and load only the pytest plugin it needs.
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("COVERAGE_", "COV_CORE_", "PYTEST_"))
        and key != "PIPENV_COVERAGE_ROOT"
    }
    # The script calls "python". Make that the interpreter running this test.
    python = tmp_path / "bin" / "python"
    python.parent.mkdir()
    python.write_text(
        f'#!/bin/sh\nexec {shlex.quote(sys.executable)} "$@"\n', encoding="utf-8"
    )
    python.chmod(0o755)
    env["PATH"] = os.pathsep.join((str(python.parent), env.get("PATH", os.defpath)))
    env["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] = "1"
    env["PYTEST_PLUGINS"] = "pytest_cov.plugin"

    _checkout(tmp_path, 0)
    _checkout(tmp_path / "coverage-base", 10)
    for checkout, script, offset in (
        (tmp_path, ".github/unit-coverage.sh", 0),
        (tmp_path / "coverage-base", "../.github/unit-coverage.sh", 10),
    ):
        env["PYTHONPATH"] = str(checkout)
        result = subprocess.run(
            ["bash", script, "report"],
            cwd=checkout,
            env=env,
            check=False,
            capture_output=True,
            text=True,
            timeout=60,
        )
        assert result.returncode == 0, result.stdout + result.stderr
        report = json.loads((checkout / "report/coverage.json").read_bytes())
        assert set(report["files"]) == {
            "pipenv/__init__.py",
            "pipenv/__main__.py",
            "pipenv/calls.py",
        }
        assert report["files"]["pipenv/calls.py"]["executed_lines"] == [
            offset + line for line in (1, 2, 4, 5)
        ]
