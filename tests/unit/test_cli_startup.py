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
