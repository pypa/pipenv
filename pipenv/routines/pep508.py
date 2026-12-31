import json
import sys
from pathlib import Path

from pipenv import pep508checker
from pipenv.patched.pip._vendor.rich.markup import escape as rich_escape
from pipenv.utils import console, err, pipfile_models
from pipenv.utils.processes import run_command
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
    with open(project.pipfile.location, encoding="utf-8-sig") as pipfile:
        p = pipfile_models.Pipfile.load(pipfile)
    p = pipfile_models.Lockfile.with_meta_from(p)
    failed = False

    for marker, specifier in p._data["_meta"]["requires"].items():
        if marker in results:
            if results[marker] != specifier:
                failed = True
                err.print(
                    f"Specifier [green]{rich_escape(str(marker))}[/green]"
                    f" does not match [cyan]{rich_escape(str(specifier))}[/cyan] "
                    f"([yellow]{rich_escape(str(results[marker]))}[/yellow])."
                )

    if failed:
        err.print("[red]Failed![/red]")
        sys.exit(1)
    elif not quiet and not project.s.is_quiet():
        console.print("[green]Passed![/green]")
