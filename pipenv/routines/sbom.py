"""``pipenv sbom`` -- emit a CycloneDX SBOM of the locked dependencies.

Diagnostics are written to stderr; the CycloneDX JSON document is written
to stdout, or atomically to ``--output-file`` via
:func:`pipenv.utils.locking.atomic_open_for_write`.  Exit codes follow the
supply-chain plan table:

* ``0`` -- the SBOM was emitted and no policy violations were found.
* ``1`` -- policy violations were found; nothing is emitted.
* ``2`` -- usage error or incomplete evaluation (unreadable lock,
  unprobeable environment, strict mode with unverifiable evidence,
  unwritable output file); nothing is emitted.
"""

import sys

from pipenv.utils import err
from pipenv.utils.cyclonedx_sbom import SbomError, generate_sbom
from pipenv.utils.dependencies import parse_categories
from pipenv.utils.locking import atomic_open_for_write
from pipenv.utils.policy import check_policy, load_policy
from pipenv.utils.supply_chain import (
    SupplyChainError,
    probe_environment,
    select_inventory,
)


def parse_extras(value):
    """Split an ``--extras`` CLI value on commas/whitespace."""
    if not value:
        return None
    parsed = parse_categories(value)
    return parsed or None


def resolve_inventory(
    project,
    *,
    lockfile=None,
    categories=None,
    extras=None,
    target_python=None,
    all_groups=False,
):
    """Select the inventory for a supply-chain command. Exits 2 on failure.

    Returns ``(inventory, target_python)``. ``categories`` may be a raw CLI
    string or a list; ``extras`` may be a raw CLI string or a list.
    """
    project_exists = project is not None and project.pipfile.exists
    if lockfile is None and not project_exists:
        err.print(
            "No project found and no --lockfile given. "
            "Run inside a project or pass --lockfile PATH.",
            markup=False,
        )
        sys.exit(2)

    if isinstance(categories, str):
        categories = parse_categories(categories) or None
    if isinstance(extras, str):
        extras = parse_extras(extras)

    try:
        if not target_python and project_exists and project.venv_locator.exists:
            target_python = project.venv_locator.python()
        target_python = target_python or sys.executable
        environment = probe_environment(target_python)
        if not categories and not all_groups:
            categories = "default"
        inventory = select_inventory(
            lock_path=lockfile,
            project=None if lockfile else project,
            categories=categories,
            extras=extras,
            environment=environment,
        )
    except SupplyChainError as error:
        err.print(str(error), markup=False)
        sys.exit(2)
    return inventory, target_python


def load_supply_chain_policy(
    project,
    *,
    allow_source=None,
    require_immutable_refs=None,
    require_hashes=None,
):
    """Load the effective policy. Exits 2 on config errors.

    Config comes from ``[tool.pipenv.supply-chain]`` / ``[pipenv.supply-chain]``
    in the current project directory; the lock file itself carries no config.
    """
    try:
        return load_policy(
            project,
            allow_source_cli=allow_source,
            require_immutable_refs_cli=require_immutable_refs,
            require_hashes_cli=require_hashes,
        )
    except SupplyChainError as error:
        err.print(str(error), markup=False)
        sys.exit(2)


def enforce_policy(policy, inventory):
    """Print policy violations and exit 1 if any are found."""
    violations = check_policy(inventory.entries, policy)
    if not violations:
        return
    err.print("Policy violations:", markup=False)
    for violation in violations:
        err.print(
            f"  {violation.name}: {violation.kind}: {violation.detail}", markup=False
        )
    sys.exit(1)


def _write_output(payload, output_file):
    text = payload if payload.endswith("\n") else payload + "\n"
    if output_file is None:
        sys.stdout.write(text)
        sys.stdout.flush()
        return
    try:
        with atomic_open_for_write(output_file, encoding="utf-8") as handle:
            handle.write(text)
    except OSError as error:
        err.print(f"sbom: could not write {output_file}: {error}", markup=False)
        sys.exit(2)


def do_sbom(
    project,
    *,
    lockfile=None,
    categories=None,
    extras=None,
    output_file=None,
    target_python=None,
    all_groups=False,
    strict=False,
    allow_source=None,
    require_immutable_refs=None,
    require_hashes=None,
):
    """Implement ``pipenv sbom``. Exits the process with 0, 1 or 2."""
    inventory, _python = resolve_inventory(
        project,
        lockfile=lockfile,
        categories=categories,
        extras=extras,
        target_python=target_python,
        all_groups=all_groups,
    )
    policy = load_supply_chain_policy(
        project,
        allow_source=allow_source,
        require_immutable_refs=require_immutable_refs,
        require_hashes=require_hashes,
    )
    enforce_policy(policy, inventory)

    gaps = inventory.gap_report()
    if gaps and not strict:
        err.print(
            f"sbom: warning: {len(gaps)} locked entries have unverifiable evidence:",
            markup=False,
        )
        for line in gaps:
            err.print(f"  {line}", markup=False)

    try:
        payload = generate_sbom(inventory, strict=strict)
    except SbomError as error:
        # Nothing is written or printed to stdout.
        err.print(f"sbom: {error.reason}", markup=False)
        sys.exit(2)

    _write_output(payload, output_file)
