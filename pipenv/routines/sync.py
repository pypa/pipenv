import os
import sys
from dataclasses import replace

from pipenv import exceptions
from pipenv.patched.pip._vendor.packaging.requirements import (
    InvalidRequirement,
    Requirement,
)
from pipenv.patched.pip._vendor.packaging.utils import canonicalize_name
from pipenv.routines.clean import remove_extraneous_packages
from pipenv.routines.context import RoutineContext
from pipenv.routines.install import (
    _target_marker_environment,
    do_init,
    do_install_dependencies,
)
from pipenv.utils import console, err, fileutils
from pipenv.utils.benchmark_events import span, traced
from pipenv.utils.dependencies import (
    get_lockfile_section_using_pipfile_category,
    is_pinned,
    is_vcs,
    requirement_from_lockfile,
)
from pipenv.utils.project import ensure_project


def _check_category_pins(project, ctx):
    """Check all selected Pipfile.lock sections before installing the first one."""
    selection = ctx.package_selection
    # Named updates sync before resolving to learn which locked dependencies
    # are still needed. They do not use the additive extras selection.
    if selection.packages or selection.editable_packages:
        return
    categories = selection.categories
    if not categories and selection.dev:
        categories = ("packages", "dev-packages")
    if len(categories) < 2 or project.lockfile.uses_pylock:
        return

    lock = project.lockfile.load(expand_env_vars=False, repair=False)
    environment = _target_marker_environment(
        project, allow_global=ctx.target_env.allow_global
    )
    pins = {}
    for category in categories:
        section = get_lockfile_section_using_pipfile_category(category)
        for name, entry in (lock.get(section) or {}).items():
            if isinstance(entry, str):
                entry = {"version": "==" + entry.removeprefix("==")}
            if not is_pinned(entry) or "*" in entry["version"]:
                continue
            if is_vcs(entry) or "path" in entry or "file" in entry:
                continue
            try:
                line = requirement_from_lockfile(name, entry, include_hashes=False)
                req = Requirement(line)
            except InvalidRequirement:
                # Leave malformed entries to the installer.
                continue
            if req.marker and not req.marker.evaluate(environment):
                continue
            key = canonicalize_name(name)
            for other, spec in pins.get(key, []):
                if other != category and (spec & req.specifier).is_unsatisfiable():
                    raise exceptions.PipenvException(
                        f"Conflicting pins for {key}: [{other}] requires {spec}, "
                        f"[{category}] requires {req.specifier}."
                    )
            pins.setdefault(key, []).append((category, req.specifier))


@traced("sync")
def do_sync(project, ctx: RoutineContext):
    """Install packages from the lockfile into the virtualenv.

    Per T_C.9: consumes :class:`~pipenv.routines.context.RoutineContext`
    for every user-facing input (``dev`` / ``python`` / ``bare`` /
    ``clear`` / ``pypi_mirror`` / ``system`` / ``deploy`` /
    ``extra_pip_args`` / ``categories`` / ``site_packages``).

    Two distinct policies are wired below: ``do_init`` runs with
    ``ignore_pipfile=True`` + ``skip_lock=True`` (historical sync-time
    contract); ``do_install_dependencies`` runs with the caller-supplied
    policy unchanged so it reads resolved entries from the lockfile
    rather than the Pipfile.
    """
    target = ctx.target_env
    policy = ctx.install_policy
    exec_opts = ctx.execution_options

    # The lock file needs to exist because sync won't write to it.
    # Accept either Pipfile.lock or pylock.toml.
    if not project.lockfile.any_exists:
        raise exceptions.LockfileNotFound("Pipfile.lock")

    # Removing everything not in the lockfile from a system interpreter
    # would uninstall unrelated packages, so only allow it in a virtualenv.
    if policy.clean and target.system:
        err.print("[bold red]--clean cannot be used with --system.[/bold red]")
        sys.exit(1)

    # Ensure that virtualenv is available if not system.
    # sync only needs the lockfile, so skip Pipfile creation.
    with span(
        "project",
        reason="disabled" if target.system else "reuse",
    ):
        ensure_project(
            project,
            python=target.python,
            validate=False,
            system=target.system,
            deploy=policy.deploy,
            pypi_mirror=target.pypi_mirror,
            clear=policy.clear,
            site_packages=target.site_packages,
            lockfile_only=True,
        )

    # Install everything.
    requirements_dir = fileutils.create_tracked_tempdir(
        suffix="-requirements", prefix="pipenv-"
    )
    if target.system:
        project.s.PIPENV_USE_SYSTEM = True
        os.environ["PIPENV_USE_SYSTEM"] = "1"

    # ``do_init`` gets the historical sync-time pin (don't validate
    # Pipfile<->lock; don't re-lock). ``do_install_dependencies`` MUST
    # keep ``skip_lock=False`` so it reads resolved entries from the
    # lockfile — passing ``skip_lock=True`` here drives it through
    # ``install_req_from_pipfile``, which mangles file:// URLs, extras
    # on URL packages, and editable VCS specs.
    init_ctx = replace(
        ctx,
        install_policy=replace(
            policy,
            ignore_pipfile=True,
            skip_lock=True,
        ),
    )
    do_init(project, init_ctx)
    _check_category_pins(project, ctx)
    do_install_dependencies(project, ctx, requirements_dir)
    if policy.clean and remove_extraneous_packages(project, bare=exec_opts.bare):
        sys.exit(1)
    if not exec_opts.bare and not project.s.is_quiet():
        console.print("[green]All dependencies are now up-to-date![/green]")
