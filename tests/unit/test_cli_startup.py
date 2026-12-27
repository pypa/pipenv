import subprocess
import sys

import pytest

from pipenv import __version__


@pytest.mark.parametrize(
    "flag, text",
    [("--version", f"pipenv, version {__version__}"), ("--help", "usage: pipenv")],
)
def test_information_flags_skip_project_imports(flag, text):
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import sys; from pipenv import cli; cli(); "
                "assert 'pipenv.project' not in sys.modules; "
                "assert 'pipenv.cli.command' not in sys.modules"
            ),
            flag,
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    assert text in result.stdout


def test_where_skips_pip_requirement_and_network_imports(tmp_path, monkeypatch):
    pipfile = tmp_path / "Pipfile"
    pipfile.write_text("[packages]\n", encoding="utf-8")
    monkeypatch.setenv("PIPENV_PIPFILE", str(pipfile))
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import sys; from pipenv import cli; cli(); "
                "assert 'pipenv.patched.pip._internal.req.req_install' not in sys.modules; "
                "assert 'pipenv.patched.pip._internal.index.package_finder' not in sys.modules; "
                "assert 'pipenv.patched.pip._vendor.urllib3' not in sys.modules; "
                "assert 'http.client' not in sys.modules; "
                "assert 'ssl' not in sys.modules"
            ),
            "--where",
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    assert result.stdout.strip() == str(tmp_path.resolve())
