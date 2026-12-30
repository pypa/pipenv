import json
import logging
import os
import sys
from pathlib import Path

from pipenv import pep508checker
from pipenv.patched.pip._vendor.rich.markup import escape as rich_escape
from pipenv.utils import Confirm, console, err, pipfile_models
from pipenv.utils.processes import run_command
from pipenv.utils.project import ensure_project
from pipenv.utils.shell import project_python


def build_safety_options(
    audit_and_monitor=True,
    exit_code=True,
    output="screen",
    save_json="",
    policy_file="",
    safety_project=None,
    temp_requirements_name="",
    quiet=False,
):
    options = [
        "--audit-and-monitor" if audit_and_monitor else "--disable-audit-and-monitor",
        "--exit-code" if exit_code else "--continue-on-error",
    ]
    # Map output formats to safety CLI options
    # "minimal" maps to --short-report for concise output
    formats = {"full-report": "--full-report", "minimal": "--short-report"}

    # When quiet mode is enabled, force JSON output so we can parse it
    if quiet:
        options.append("--output=json")
    elif output in formats:
        options.append(formats.get(output, ""))
    elif output not in ["screen", "default"]:
        options.append(f"--output={output}")

    if save_json:
        options.append(f"--save-json={save_json}")

    if policy_file:
        options.append(f"--policy-file={policy_file}")

    if safety_project:
        options.append(f"--project={safety_project}")

    # Make sure we're using the absolute path to the requirements file
    if temp_requirements_name:
        temp_requirements_path = str(Path(temp_requirements_name).absolute())
        options.extend(["--file", temp_requirements_path])
        if not quiet:
            console.print(
                f"Using requirements file: {temp_requirements_path}",
                style="dim",
                markup=False,
                emoji=False,
            )

    return options


def run_pep508_check(project, system, python):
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


def get_requirements(project, use_installed, categories, system=False):
    if use_installed:
        python = project_python(project, system=system)
        return run_command(
            [python, "-m", "pip", "list", "--format=freeze"],
            is_verbose=project.s.is_verbose(),
        )
    # Use sys.executable -m pipenv to ensure pipenv is found even if not on PATH
    # See: https://github.com/pypa/pipenv/issues/6042
    elif categories:
        return run_command(
            [sys.executable, "-m", "pipenv", "requirements", "--categories", categories],
            is_verbose=project.s.is_verbose(),
        )
    else:
        return run_command(
            [sys.executable, "-m", "pipenv", "requirements"],
            is_verbose=project.s.is_verbose(),
        )


def create_temp_requirements(project, requirements, quiet=False):
    """Create a temporary requirements file that safety can access."""
    # Use the current directory which should be accessible
    temp_file_path = os.path.join(os.getcwd(), f"safety_requirements_{os.getpid()}.txt")

    # Write the requirements to the file
    with open(temp_file_path, "w") as temp_file:
        temp_file.write(requirements.stdout.strip())

    # Make sure the file exists and log its path
    if os.path.exists(temp_file_path):
        if not quiet:
            console.print(
                f"Created temporary requirements file: {temp_file_path}",
                style="dim",
                markup=False,
                emoji=False,
            )
    else:
        err.print(
            f"Failed to create temporary requirements file at {temp_file_path}",
            style="red",
            markup=False,
            emoji=False,
        )

    return Path(temp_file_path).absolute()


def is_safety_installed(project=None, system=False):
    """Check if safety is installed by trying to run it."""
    import subprocess

    if project:
        python = project_python(project, system=system)
    else:
        python = sys.executable

    try:
        # Try to run safety --help to check if it's installed
        result = subprocess.run(
            [python, "-m", "safety", "--help"],
            capture_output=True,
            text=True,
            check=False,
        )
        return result.returncode == 0
    except Exception:
        return False


def install_safety(project, system=False, auto_install=False, quiet=False):
    """Install safety and its dependencies."""
    python = project_python(project, system=system)

    if not quiet:
        console.print(
            "[yellow bold]Safety package is required for vulnerability scanning but not installed.[/yellow bold]"
        )

    install = auto_install
    if not auto_install:
        try:
            install = project.s.PIPENV_YES or (
                sys.stdin is not None
                and not sys.stdin.closed
                and Confirm.ask(
                    "Would you like to install safety? This will not modify your Pipfile/lockfile.",
                    default=True,
                )
            )
        except EOFError:
            console.print()
            install = False

    if not install:
        if not quiet:
            console.print(
                "[yellow]Vulnerability scanning skipped. Install safety with 'pip install pipenv[safety]'[/yellow]"
            )
        return False

    if not quiet:
        console.print("[green]Installing safety...[/green]")
    # Install safety directly rather than as an extra to ensure it works in development mode
    cmd = [python, "-m", "pip", "install", "safety>=3.0.0", "typer>=0.9.0", "--quiet"]
    c = run_command(cmd)

    if c.returncode != 0:
        err.print(
            "[red]Failed to install safety. Please install it manually with 'pip install pipenv[safety]'[/red]"
        )
        sys.exit(1)

    if not quiet:
        console.print("[green]Safety installed successfully![/green]")
    return True


def run_safety_check(cmd, quiet):
    """Run safety check with the given command."""
    # Run safety as a separate process instead of importing it
    import subprocess

    try:
        # Use subprocess to run safety directly
        result = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            check=False,
        )
        return result.stdout, result.stderr, result.returncode
    except Exception as e:
        err.print(f"Error running safety: {e}", style="red", markup=False, emoji=False)
        sys.exit(1)


def parse_safety_output(output, quiet):
    try:
        json_report = json.loads(output)
        meta = json_report.get("report_meta", {})
        vulnerabilities_found = meta.get("vulnerabilities_found", 0)
        db_type = "commercial" if meta.get("api_key", False) else "free"

        if quiet:
            color = "red" if vulnerabilities_found else "green"
            console.print(
                f"[{color}]{rich_escape(str(vulnerabilities_found))} vulnerabilities found.[/{color}]"
            )
        else:
            color = "red" if vulnerabilities_found else "green"
            message = f"Scan complete using Safety's {db_type} vulnerability database."
            console.print()
            console.print(
                f"[{color}]{rich_escape(str(vulnerabilities_found))} vulnerabilities found.[/{color}]"
            )
            console.print()

            for vuln in json_report.get("vulnerabilities", []):
                console.print(
                    f"[bold red]{rich_escape(str(vuln['vulnerability_id']))}[/bold red]: "
                    f"[green]{rich_escape(str(vuln['package_name']))}[/green] "
                    f"[yellow bold]{rich_escape(str(vuln['analyzed_version']))}[/yellow bold] "
                    f"open to vulnerability [bold]{rich_escape(str(vuln['vulnerability_id']))}[/bold] "
                    f"([yellow]{rich_escape(str(vuln['vulnerable_spec']))}[/yellow]). "
                    f"More info: [bold]{rich_escape(str(vuln['more_info_url']))}[/bold]"
                )
                console.print(vuln["advisory"], markup=False, emoji=False)
                console.print()

            console.print(f"[white bold]{message}[/white bold]")

    except json.JSONDecodeError:
        err.print("Failed to parse Safety output.")


def do_check(  # noqa: PLR0913, PLR0917
    project,
    python=False,
    system=False,
    db=None,
    ignore=None,
    output="screen",
    key=None,
    quiet=False,
    verbose=False,
    exit_code=True,
    policy_file="",
    save_json="",
    audit_and_monitor=True,
    safety_project=None,
    pypi_mirror=None,
    use_installed=False,
    categories="",
    auto_install=False,
    scan=False,
):
    if not verbose:
        logging.getLogger("pipenv").setLevel(logging.ERROR if quiet else logging.WARN)

    # If scan option is provided, use the scan command instead
    if scan:
        from pipenv.routines.scan import do_scan

        do_scan(
            project,
            python=python,
            system=system,
            db=db,
            ignore=ignore,
            output=output,
            key=key,
            quiet=quiet,
            verbose=verbose,
            exit_code=exit_code,
            policy_file=policy_file,
            save_json=save_json,
            audit_and_monitor=audit_and_monitor,
            safety_project=safety_project,
            pypi_mirror=pypi_mirror,
            use_installed=use_installed,
            categories=categories,
            auto_install=auto_install,
        )
        return
    # Show deprecation warning when not using scan option
    elif not quiet and not project.s.is_quiet():
        err.print(
            "[yellow bold]DEPRECATION WARNING:[/yellow bold] "
            "The legacy 'check' implementation using Safety is deprecated and "
            "will be removed in v2027.0.0.\n"
            "Please migrate to [green]pipenv audit[/green] which uses pip-audit for vulnerability scanning.\n"
            "pip-audit uses the Python Packaging Advisory Database and requires no API key.\n"
            "Alternatively, use [green]--scan[/green] to use Safety's scan command (requires API key from https://pyup.io)"
        )

    if not system:
        ensure_project(
            project,
            python=python,
            validate=False,
            warn=False,
            pypi_mirror=pypi_mirror,
        )

    if not quiet and not project.s.is_quiet():
        console.print("[bold]Checking PEP 508 requirements...[/bold]")

    results = run_pep508_check(project, system, python)
    check_pep508_requirements(project, results, quiet)

    # Either lock file: ``pipenv requirements`` reads whichever is primary.
    if not project.lockfile.any_exists:
        return

    if not quiet and not project.s.is_quiet():
        if use_installed:
            console.print(
                "[bold]Checking installed packages for vulnerabilities...[/bold]"
            )
        else:
            console.print("[bold]Checking locked packages for vulnerabilities...[/bold]")

    if ignore:
        ignore = [ignore] if not isinstance(ignore, (tuple, list)) else ignore
        if not quiet and not project.s.is_quiet():
            err.print(
                "Notice: Ignoring Vulnerabilit{} {}".format(
                    "ies" if len(ignore) > 1 else "y",
                    f"[yellow]{rich_escape(', '.join(ignore))}[/yellow]",
                )
            )

    requirements = get_requirements(project, use_installed, categories, system=system)
    temp_requirements = create_temp_requirements(project, requirements, quiet=quiet)

    try:
        options = build_safety_options(
            audit_and_monitor=audit_and_monitor,
            exit_code=exit_code,
            output=output,
            save_json=save_json,
            policy_file=policy_file,
            safety_project=safety_project,
            temp_requirements_name=temp_requirements.name,
            quiet=quiet,
        )

        # Check if safety is installed
        if not is_safety_installed(project, system=system):
            if not install_safety(
                project, system=system, auto_install=auto_install, quiet=quiet
            ):
                if not quiet:
                    console.print("[yellow]Vulnerability scanning aborted.[/yellow]")
                return

            # Check again after installation
            if not is_safety_installed(project, system=system):
                # Try to install safety directly using subprocess to ensure it's in the correct environment
                import subprocess

                try:
                    python = project_python(project, system=system)
                    subprocess.run(
                        [python, "-m", "pip", "install", "safety>=3.0.0", "typer>=0.9.0"],
                        capture_output=True,
                        check=True,
                    )
                except Exception:
                    pass  # The explicit availability check below reports failure.

            if not is_safety_installed(project, system=system):
                err.print(
                    "[red]Safety installation was reported successful but module not found. "
                    "Please try again or install manually with 'pip install pipenv[safety]'[/red]"
                )
                sys.exit(1)

        # Use installed safety module
        cmd = [project_python(project, system=system), "-m", "safety", "check"] + options

        if db:
            if not quiet and not project.s.is_quiet():
                console.print(f"Using {db} database", markup=False, emoji=False)
            cmd.append(f"--db={db}")
        elif key or project.s.PIPENV_PYUP_API_KEY:
            cmd.append(f"--key={key or project.s.PIPENV_PYUP_API_KEY}")
        else:
            PIPENV_SAFETY_DB = "https://pyup.io/aws/safety/free/2.0.0/"
            os.environ["SAFETY_ANNOUNCEMENTS_URL"] = (
                f"{PIPENV_SAFETY_DB}announcements.json"
            )
            cmd.append(f"--db={PIPENV_SAFETY_DB}")

        if ignore:
            for cve in ignore:
                cmd.extend(["--ignore", cve])

        os.environ["SAFETY_CUSTOM_INTEGRATION"] = "True"
        os.environ["SAFETY_SOURCE"] = "pipenv"
        os.environ["SAFETY_PURE_YAML"] = "True"

        output, error, exit_code = run_safety_check(cmd, quiet)

        if quiet:
            parse_safety_output(output, quiet)
        else:
            sys.stdout.write(output)
            sys.stderr.write(error)

        sys.exit(exit_code)
    finally:
        # Always clean up the temporary file, even if an exception occurs
        if temp_requirements.exists():
            try:
                temp_requirements.unlink()
            except Exception as e:
                err.print(
                    f"Warning: Failed to delete temporary file {temp_requirements}: {e}",
                    style="yellow",
                    markup=False,
                    emoji=False,
                )
