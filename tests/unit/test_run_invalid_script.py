"""``pipenv run <name>`` must fail when the ``[scripts]`` entry can't be run."""

from unittest import mock

import pytest

from pipenv.cmdparse import Script
from pipenv.routines.shell import do_run
from pipenv.vendor import tomlkit


@pytest.mark.cli
@pytest.mark.script
@pytest.mark.parametrize(
    "value, message",
    [
        ('""', "Can't run script 'bad'-it's empty?"),
        ("[]", "Can't run script 'bad'-it's empty?"),
        ("42", "Can't run script 'bad': Script must be a string"),
    ],
)
def test_unrunnable_script_exits_non_zero(capsys, value, message):
    parsed = tomlkit.loads(f"[scripts]\nbad = {value}\n")
    project = mock.MagicMock()
    project.venv_locator.location = None
    project.pipfile.build_script.side_effect = lambda name, args: Script.parse(
        parsed["scripts"][name]
    )

    with mock.patch("pipenv.routines.shell.ensure_project"):
        with pytest.raises(SystemExit) as excinfo:
            do_run(project, "bad", [])

    assert excinfo.value.code == 1
    assert message in " ".join(capsys.readouterr().err.split())
