import json
import os
import subprocess
import sys
from pathlib import Path

import pytest


@pytest.mark.parametrize(
    ("options", "expected"),
    [
        ([], ["ruamel.yaml==0.18.6", "requests==2.32.3"]),
        (["--dev-only"], ["zope-interface==7.2"]),
        (["--categories", "docs"], ["backports.zoneinfo==0.2.1"]),
    ],
)
def test_requirements_from_pipfile_keeps_dotted_names(tmp_path, options, expected):
    pipfile = tmp_path / "Pipfile"
    pipfile.write_text(
        '[packages]\n"ruamel-yaml" = "*"\nrequests = "*"\n'
        '\n[dev-packages]\n"zope.interface" = "*"\n'
        '\n[docs]\n"backports_zoneinfo" = "*"\n',
        encoding="utf-8",
    )
    lock = {
        "_meta": {
            "sources": [
                {"url": "https://pypi.org/simple", "name": "pypi", "verify_ssl": True}
            ],
            "hash": {"sha256": "0" * 64},
            "pipfile-spec": 6,
        },
        "default": {
            "ruamel.yaml": {"version": "==0.18.6"},
            "requests": {"version": "==2.32.3"},
            "idna": {"version": "==3.10"},
        },
        "develop": {"zope-interface": {"version": "==7.2"}},
        "docs": {"backports.zoneinfo": {"version": "==0.2.1"}},
    }
    pipfile.with_suffix(".lock").write_text(json.dumps(lock), encoding="utf-8")
    env = {
        **os.environ,
        "PYTHONPATH": str(Path(__file__).resolve().parents[2]),
        "PIPENV_PIPFILE": str(pipfile),
        "PIPENV_IGNORE_VIRTUALENVS": "1",
        "PIPENV_DONT_LOAD_ENV": "1",
    }
    result = subprocess.run(
        [sys.executable, "-m", "pipenv", "requirements", "--from-pipfile", *options],
        cwd=tmp_path,
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == ["-i https://pypi.org/simple", *expected]
