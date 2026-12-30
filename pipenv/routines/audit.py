"""
Audit command implementation using pip-audit for vulnerability scanning.

This module provides the preferred way to audit Python packages for known
security vulnerabilities using pip-audit, which queries the Python Packaging
Advisory Database (PyPI) or Open Source Vulnerabilities (OSV) database.
"""

import json
import logging
import subprocess
import sys
import tempfile
from datetime import UTC, date, datetime
from pathlib import Path

from pipenv.utils import console, err
from pipenv.utils.dependencies import (
    get_lockfile_section_using_pipfile_category,
    parse_categories,
)
from pipenv.utils.processes import run_command
from pipenv.utils.project import ensure_project
from pipenv.utils.shell import project_python


def is_pip_audit_installed(project=None, system=False):
    """Check if pip-audit is installed by trying to run it."""
    if project:
        python = project_python(project, system=system)
    else:
        python = sys.executable

    try:
        result = subprocess.run(
            [python, "-m", "pip_audit", "--version"],
            capture_output=True,
            text=True,
            check=False,
        )
        return result.returncode == 0
    except Exception:
        return False


def install_pip_audit(project, system=False):
    """Install pip-audit."""
    from pipenv.utils import Confirm

    python = project_python(project, system=system)

    console.print(
        "[yellow bold]pip-audit is required for vulnerability scanning but not installed.[/yellow bold]"
    )

    # Nobody can answer the question if stdin is closed (`None`) or empty,
    # for example in CI.
    try:
        install = project.s.PIPENV_YES or (
            sys.stdin is not None
            and Confirm.ask(
                "Would you like to install pip-audit? This will not modify your Pipfile/lockfile.",
                default=True,
            )
        )
    except EOFError:
        console.print()
        install = False

    if not install:
        console.print(
            "[yellow]Vulnerability scanning skipped. Install pip-audit with 'pip install pip-audit'[/yellow]"
        )
        return False

    console.print("[green]Installing pip-audit...[/green]")
    cmd = [python, "-m", "pip", "install", "pip-audit>=2.7.0", "--quiet"]
    c = run_command(cmd)

    if c.returncode != 0:
        err.print(
            "[red]Failed to install pip-audit. Please install it manually with 'pip install pip-audit'[/red]"
        )
        return False

    console.print("[green]pip-audit installed successfully![/green]")
    return True


def build_audit_options(
    output="columns",
    strict=False,
    ignore=None,
    fix=False,
    dry_run=False,
    skip_editable=False,
    local_only=False,
    vulnerability_service="pypi",
    descriptions=False,
    aliases=False,
    output_file=None,
):
    """Build command line options for pip-audit."""
    options = []

    # Output format
    if output and output != "columns":
        options.extend(["-f", output])

    # Vulnerability service
    if vulnerability_service and vulnerability_service != "pypi":
        options.extend(["-s", vulnerability_service])

    # Flags
    if strict:
        options.append("--strict")
    if fix:
        options.append("--fix")
    if dry_run:
        options.append("--dry-run")
    if skip_editable:
        options.append("--skip-editable")
    if local_only:
        options.append("--local")
    if descriptions:
        options.append("--desc")
    if aliases:
        options.append("--aliases")

    # Output file
    if output_file:
        options.extend(["-o", output_file])

    # Ignore specific vulnerabilities
    if ignore:
        for vuln_id in ignore:
            options.extend(["--ignore-vuln", vuln_id])

    return options


def _ignore_ids(project, ignore):
    """An exception expires at the start of its expiry date in UTC."""
    ids = dict.fromkeys(ignore or ())
    if "audit_ignore" not in project.settings:
        return list(ids)
    rules = project.settings["audit_ignore"]
    if not isinstance(rules, dict):
        raise ValueError("pipenv.audit_ignore must be a table.")
    today = datetime.now(UTC).date()
    for advisory, rule in rules.items():
        if (
            not isinstance(rule, dict)
            or not isinstance(rule.get("reason"), str)
            or not rule["reason"].strip()
        ):
            raise ValueError(f"Missing audit ignore reason for {advisory}.")
        try:
            expires = date.fromisoformat(str(rule["expires"]))
        except (KeyError, ValueError) as exc:
            raise ValueError(f"Expected expires = YYYY-MM-DD for {advisory}.") from exc
        if expires <= today:
            err.print(f"Expired audit exception: {advisory} ({expires})", markup=False)
        else:
            ids[advisory] = None
    return list(ids)


def _findings(cmd, ignore):
    """Read unfiltered JSON so aliases count and an error cannot look like a fix."""
    result = subprocess.run(
        [*cmd, "-f", "json", "--aliases", "-o", "-"],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode not in (0, 1) or not result.stdout.strip():
        raise ValueError(result.stderr.strip() or "pip-audit returned no report.")
    dependencies = json.loads(result.stdout)["dependencies"]
    unmatched = set(ignore)
    affected = set()
    for dep in dependencies:
        for vuln in dep.get("vulns", []):
            ids = {vuln["id"], *vuln.get("aliases", [])}
            unmatched.difference_update(ids)
            if ids.isdisjoint(ignore):
                affected.add(dep["name"])
    for advisory in sorted(unmatched):
        err.print(
            f"Unmatched audit ignore: {advisory} (current selection)",
            style="yellow",
            markup=False,
        )
    return affected


def _load_selected_lock(project, categories, read_options):
    """Read primary lock categories and, for a full pylock audit, extras."""
    lockfile = project.lockfile
    if not lockfile.pylock_is_primary:
        return lockfile.load_primary(**read_options), {}

    from pipenv.utils.pylock import PylockFile

    # Check the names first, then convert only the requested categories:
    # conversion would create an empty section for an unknown name.
    pylock = PylockFile.from_path(lockfile.pylock_location)
    selected = None
    if categories:
        known = pylock.categories()
        selected = [
            get_lockfile_section_using_pipfile_category(category)
            for category in parse_categories(categories)
        ]
        for category in selected:
            if category not in known:
                raise ValueError(f"Unknown or invalid lock category: {category}")
    lock = lockfile.load_primary(categories=selected, pylock_file=pylock, **read_options)
    extras = {}
    if not categories and pylock.extras:
        extras = lockfile.load_pylock_extras(
            environment=read_options["environment"], pylock_file=pylock
        )
    return lock, extras


def do_audit(  # noqa: PLR0913
    project,
    *,
    python=False,
    system=False,
    output="columns",
    quiet=False,
    verbose=False,
    strict=False,
    ignore=None,
    fix=False,
    dry_run=False,
    skip_editable=False,
    no_deps=False,
    local_only=False,
    vulnerability_service="pypi",
    descriptions=False,
    aliases=False,
    output_file=None,
    pypi_mirror=None,
    categories="",
    require_hashes=False,
    use_lockfile=False,
    lockfile=None,
):
    """Audit packages for known security vulnerabilities using pip-audit.

    This is the preferred method for vulnerability scanning in pipenv.
    It uses the Python Packaging Advisory Database (PyPI) or OSV database.

    Supports auditing from:
    - The current virtualenv (default)
    - The primary Pipfile.lock or pylock.toml (with --locked)
    - An explicit lock file (``lockfile=PATH``): project discovery is bypassed
      entirely, pip-audit is probed with ``sys.executable`` (never
      auto-installed; missing pip-audit exits 2), and requirement-selection
      failures exit 2. With ``lockfile`` set, ``fix`` is rejected (exit 2)
      because re-locking requires a project Pipfile. When no project exists,
      the ``[pipenv]`` ``audit_ignore`` configuration is ignored silently and
      only ``--ignore-vuln`` applies.
    """
    if dry_run and not fix:
        err.print("--dry-run requires --fix. Omit --dry-run to audit without changes.")
        sys.exit(2)
    locked = use_lockfile or lockfile is not None
    if not locked and (categories or require_hashes or no_deps):
        err.print(
            "--categories, --require-hashes and --no-deps/--disable-pip require --locked."
        )
        sys.exit(2)
    if lockfile is not None and fix:
        err.print(
            "--fix is not supported with an explicit --lockfile. "
            "Re-lock the project with 'pipenv lock' and audit with --locked instead."
        )
        sys.exit(2)
    if locked and (local_only or (fix and (categories or skip_editable))):
        err.print(
            "Use --local only for installed packages and --locked --fix on the full lock."
        )
        sys.exit(2)

    if use_lockfile and lockfile is None and not project.lockfile.any_exists:
        err.print("No Pipfile.lock or pylock.toml found. Run 'pipenv lock' first.")
        sys.exit(1)

    if not verbose:
        logging.getLogger("pipenv").setLevel(logging.ERROR if quiet else logging.WARN)

    if not system and lockfile is None:
        ensure_project(
            project,
            python=python,
            validate=False,
            lockfile_only=use_lockfile,
            warn=False,
            pypi_mirror=pypi_mirror,
        )

    if not quiet and not project.s.is_quiet():
        if locked:
            console.print(
                "[bold]Auditing lockfile packages for vulnerabilities...[/bold]"
            )
        else:
            console.print("[bold]Auditing packages for vulnerabilities...[/bold]")

    # Check if pip-audit is installed. Outside a project (or with an explicit
    # lock file) probe with the current interpreter; inside a project keep
    # probing the project's python. pip-audit is never auto-installed when an
    # explicit --lockfile is given.
    if lockfile is not None:
        pip_audit_available = is_pip_audit_installed(None)
    else:
        pip_audit_available = is_pip_audit_installed(project, system=system)

    if not pip_audit_available:
        if lockfile is not None:
            err.print(
                "[red]pip-audit is required to audit a lock file but is not installed. "
                "Install it with 'pip install pip-audit'.[/red]"
            )
            sys.exit(2)
        if not install_pip_audit(project, system=system):
            console.print("[yellow]Vulnerability audit aborted.[/yellow]")
            # Nothing was audited: a non-zero exit keeps CI from reading it as a pass.
            sys.exit(1)

        # Check again after installation
        if not is_pip_audit_installed(project, system=system):
            err.print(
                "[red]pip-audit installation was reported successful but module not found. "
                "Please try again or install manually with 'pip install pip-audit'[/red]"
            )
            sys.exit(1)

    try:
        if lockfile is not None and not project.pipfile.exists:
            # No project: there is no [pipenv] configuration to honor, so
            # --ignore-vuln config is ignored silently; CLI --ignore-vuln only.
            ignore = list(dict.fromkeys(ignore or ()))
        else:
            ignore = _ignore_ids(project, ignore)
        locked_fix = locked and fix
        audit_python = (
            sys.executable
            if lockfile is not None
            else project_python(project, system=system)
        )
        cmd = [audit_python, "-m", "pip_audit"]
        cmd.extend(
            build_audit_options(
                strict=strict or locked_fix,
                skip_editable=skip_editable,
                local_only=local_only,
                vulnerability_service=vulnerability_service,
            )
        )
        report = build_audit_options(
            output=output,
            ignore=ignore,
            fix=fix and not locked,
            dry_run=dry_run and not locked_fix,
            descriptions=descriptions,
            aliases=aliases,
            output_file=output_file,
        )

        with tempfile.TemporaryDirectory(prefix="pipenv-audit-") as directory:
            candidate = None
            scan = cmd
            lock = None
            if locked:
                from pipenv import pep508checker
                from pipenv.routines.audit_lock import (
                    locked_command,
                    locked_command_for_lockfile,
                    resolve_candidate,
                    show_pin_changes,
                )
                from pipenv.utils.pylock import PylockError
                from pipenv.utils.supply_chain import SupplyChainError

                # --system can select a different Python from the one running Pipenv.
                probe = subprocess.run(
                    [cmd[0], "-I", pep508checker.__file__],
                    capture_output=True,
                    check=True,
                )
                environment = json.loads(probe.stdout)
                read_options = {"repair": False, "environment": environment}

                lock_options = {
                    "categories": categories,
                    "environment": environment,
                    "skip_editable": skip_editable,
                    "require_hashes": require_hashes,
                    "no_deps": no_deps,
                }
                path = Path(directory) / "requirements.txt"
                try:
                    if lockfile is not None:
                        scan = locked_command_for_lockfile(
                            cmd,
                            path,
                            lockfile,
                            categories=categories,
                            environment=environment,
                            skip_editable=skip_editable,
                            require_hashes=require_hashes,
                            no_deps=no_deps,
                        )
                    else:
                        lock, extras = _load_selected_lock(
                            project, categories, read_options
                        )
                        scan = locked_command(
                            cmd, path, lock, extra_sections=extras, **lock_options
                        )
                except (SupplyChainError, PylockError, ValueError) as error:
                    err.print(
                        f"Error selecting locked requirements: {error}",
                        style="red",
                        markup=False,
                        emoji=False,
                    )
                    sys.exit(2)

            if locked_fix or ignore:
                affected = _findings(scan, ignore)
                if locked_fix and affected:
                    err.print(
                        "Re-locking to address: " + ", ".join(sorted(affected)),
                        markup=False,
                    )
                    candidate, candidate_extras = resolve_candidate(
                        project, system, pypi_mirror, lock, extras
                    )
                    scan = locked_command(
                        cmd,
                        path,
                        candidate,
                        extra_sections=candidate_extras,
                        **lock_options,
                    )
                    if dry_run or verbose:
                        show_pin_changes(lock, candidate)
                        show_pin_changes(extras, candidate_extras, prefix="extra ")

            command = scan + report
            if not quiet and not project.s.is_quiet() and verbose:
                console.print(
                    f"Running: {' '.join(command)}",
                    style="dim",
                    markup=False,
                    emoji=False,
                )
            result = subprocess.run(command, check=False)
            if candidate is not None:
                if result.returncode:
                    err.print(
                        "Candidate audit failed. Lock unchanged. Check Pipfile constraints."
                    )
                elif dry_run:
                    err.print(
                        "Dry run: the candidate passed. The current lock still has findings."
                    )
                    sys.exit(1)
                else:
                    if project.pipfile.calculate_hash() != candidate["_meta"]["hash"][
                        "sha256"
                    ] or _load_selected_lock(project, categories, read_options) != (
                        lock,
                        extras,
                    ):
                        raise ValueError(
                            "Project changed during the audit. Retry the fix."
                        )
                    project.lockfile.write(candidate)
                    message = (
                        "Updated lock. Run pipenv sync to install the audited versions."
                    )
                    if any(candidate_extras.values()):
                        message += " Add --extras NAME for an extra."
                    err.print(message)
            sys.exit(result.returncode)
    except Exception as e:
        err.print(f"Error running pip-audit: {e}", style="red", markup=False, emoji=False)
        sys.exit(1)
