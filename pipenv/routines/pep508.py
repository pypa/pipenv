import json
import sys
from pathlib import Path

from pipenv import pep508checker
from pipenv.patched.pip._vendor.rich.markup import escape as rich_escape
from pipenv.utils import console, err
from pipenv.utils.processes import run_command
from pipenv.utils.project import _python_version_matches_required
from pipenv.utils.shell import project_python


def run_pep508_check(project, system, python):
    """Run PEP 508 environment marker checks."""
    pep508checker_path = pep508checker.__file__.rstrip("cdo")
    cmd = [project_python(project, system=system), Path(pep508checker_path).as_posix()]
    c = run_command(cmd, is_verbose=project.s.is_verbose())

    if c.returncode is not None:
        try:
            return json.loads(c.stdout.strip())
        except json.JSONDecodeError:
            err.print(
                f"Failed parsing pep508 results:\n{c.stdout.strip()}\n{c.stderr.strip()}",
                markup=False,
                emoji=False,
            )
            sys.exit(1)
    return {}


def check_pep508_requirements(project, results, quiet):
    """Verify PEP 508 environment markers in Pipfile match the current environment."""
    failed = False

    for marker, specifier in project.pipfile.parsed.get("requires", {}).items():
        if marker not in results or specifier in ("", "*"):
            continue
        actual = results[marker]
        if marker == "python_version":
            # This can be a range, such as the requires-python of a pyproject.toml,
            # and a range can name a patch release.
            actual = results.get("python_full_version", actual)
            matches = _python_version_matches_required(actual, specifier)
        else:
            matches = actual == specifier
        if not matches:
            failed = True
            err.print(
                f"Specifier [green]{rich_escape(str(marker))}[/green]"
                f" does not match [cyan]{rich_escape(str(specifier))}[/cyan] "
                f"([yellow]{rich_escape(str(actual))}[/yellow])."
            )

    if failed:
        err.print("[red]Failed![/red]")
        sys.exit(1)
    elif not quiet and not project.s.is_quiet():
        console.print("[green]Passed![/green]")
