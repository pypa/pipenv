import contextlib
import sys
import traceback
from pathlib import Path

from pipenv.exceptions import ResolutionFailure
from pipenv.patched.pip._vendor.rich.markup import escape as rich_escape
from pipenv.routines.context import RoutineContext
from pipenv.routines.manifest_routing import is_pyproject_backed
from pipenv.utils import err
from pipenv.utils.benchmark_events import span, traced
from pipenv.utils.dependencies import (
    disjoint_platforms,
    filter_disjoint_platform_constraints,
    get_pipfile_category_using_lockfile_section,
)
from pipenv.utils.project_formats import combine_default_and_extras


def _clear_parsed_manifest_cache(project) -> None:
    """Invalidate the Initiative G phase-1 parsed-manifest cache.

    Wired in T17: ``pipenv lock --clear`` (and ``pipenv install
    --clear`` via the same lock path) must wipe our pipenv-owned
    parsed-manifest cache in addition to pip's HTTP cache.  Without
    this, our cache becomes a poisoning surface the user can't easily
    nuke.

    Best-effort: failures here must never block the lock/install
    operation (the cache is opportunistic, not load-bearing in phase
    1).  ``ParsedManifestCache.clear_all`` already swallows ``rmtree``
    errors via ``ignore_errors=True``; this wrapper adds an outer
    guard against import-time / construction-time failures.
    """
    try:
        from pipenv.resolver.manifest_cache import ParsedManifestCache

        # MUST match the cache_root used by
        # :func:`_prefetch_index_manifests_if_enabled` below — otherwise
        # ``--clear`` wipes the wrong path and the prefetcher's cache
        # silently survives.  Surfaced by T20's integration test
        # ``test_clear_invalidates_parsed_manifest_cache`` (the test had
        # to seed the WRONG path to keep passing while the production
        # code disagreed with itself).
        cache_root = Path(project.s.PIPENV_CACHE_DIR) / "pipenv-manifests"
        ParsedManifestCache(cache_root).clear_all()
    except Exception:  # noqa: BLE001 — defensive; never block the resolve.
        pass


def _prefetch_index_manifests_if_enabled(
    project, lockfile_categories, *, clear: bool, default_enabled: bool = False
) -> None:
    """Best-effort: pre-fetch top-level package indexes in parallel.

    For plain PyPI the pure-Python backend already prefetches active
    requirements. Keep the parent pass for custom source policies and
    explicit opt-ins.
    All exceptions are swallowed so the lock continues with cold-cache
    behaviour on any failure mode.

    The underlying transport is pip's own ``PipSession`` (obtained via
    :func:`pipenv.utils.internet.get_requests_session`).  That guarantees
    pip's on-disk ``SafeFileCache`` is warmed as a side-effect of our
    fetches — the resolver subprocess invoked later will hit a warm
    cache without us having to reverse-engineer pip's CacheControl
    on-disk format.  Our own parsed-manifest cache (T7) is also
    populated for Phase 3 reuse.

    ``--clear`` short-circuits the prefetch: the user explicitly asked
    for a fresh resolution, so we honour that.

    No URL is logged at any verbosity level (URLs may carry credentials
    before stripping).  When verbose, a single summary line is emitted:
    ``Prefetched N package indexes in M.MMs.``

    FU2 (Initiative G Phase-3 follow-up #2): per-source ``verify_ssl``
    fan-out.  T19's first cut built ONE :class:`ParallelFetcher` and
    routed every target through whichever verify policy was most common
    among Pipfile sources, so a mixed-policy project (e.g., private
    self-signed index alongside public PyPI) silently fell through to
    pip's cold fetch for minority-policy sources.  This refactor builds
    one fetcher per unique ``verify_ssl`` value among the project's
    sources and dispatches each target through the fetcher matching its
    source's policy.

    Single-policy projects (the common case — one PyPI source,
    ``verify_ssl=true``) see identical behaviour to T19: exactly one
    fetcher constructed, zero overhead.

    Each fetcher uses at most 10 workers, matching PipSession's default
    urllib3 connection pool.  Mixed TLS policies get separate sessions.

    Initiative G phase 2 — T19, plus phase-3 follow-up FU2.
    See ``initiative-g-phase1-2-plan.md`` §T19 for the design rationale
    and §FU2 for the per-source fan-out brief.
    """
    if clear:
        return
    try:
        setting = project.settings.get("prefetch_index_manifests")
        if setting is not True and (setting is not None or not default_enabled):
            return
    except Exception:
        return

    # Lazy imports — when the setting is disabled the
    # cost of importing T7/T8/T9 modules is zero.  Same goes for the
    # ``time`` module and ``get_requests_session``.
    import time

    try:
        from pathlib import Path

        from pipenv.resolver.fetcher import ParallelFetcher
        from pipenv.resolver.manifest_cache import ParsedManifestCache
        from pipenv.resolver.pep691 import PEP691Client
        from pipenv.utils.internet import get_requests_session
    except Exception:
        # Phase-1 modules not present in this build, or something else
        # unexpected at import time.  Opt-out cleanly.
        return

    # ------------------------------------------------------------------
    # Collect (index_url, package_name, verify_ssl) targets across
    # categories x sources.  The verify flag rides with each target so
    # the FU2 fan-out below can group by policy.
    # ------------------------------------------------------------------
    try:
        sources = project.sources.pipfile_sources()
    except Exception:
        return
    if not sources:
        return

    # The resolver subprocess has its own in-memory cache. Hydrating the
    # same PyPI manifests here first only warms the disk cache, even on a
    # warm lock. Keep the existing fan-out for custom and mixed indexes.
    if (
        setting is None
        and len(sources) == 1
        and sources[0].get("url")
        in ("https://pypi.org/simple", "https://pypi.org/simple/")
        and sources[0].get("verify_ssl", True)
    ):
        return

    targets: list[tuple[str, str, bool]] = []
    for category in lockfile_categories:
        pipfile_category = get_pipfile_category_using_lockfile_section(category)
        try:
            if project.pipfile.exists:
                packages = project.pipfile.parsed.get(pipfile_category, {})
            else:
                packages = project.pipfile.get_section(pipfile_category)
        except Exception:
            packages = {}
        if not packages:
            continue
        for package_name, entry in packages.items():
            pin = entry.get("index") if isinstance(entry, dict) else None
            for source in sources:
                if pin and source.get("name") != pin:
                    continue
                index_url = source.get("url", "")
                if not index_url:
                    continue
                verify = bool(source.get("verify_ssl", True))
                targets.append((index_url, package_name, verify))

    if not targets:
        return

    # ------------------------------------------------------------------
    # Resolve cache root and build a PipSession per verify-policy.
    # Sharing one session per (verify_ssl) value keeps the connection
    # pool warm while honouring per-source TLS-validation toggles.
    # ------------------------------------------------------------------
    try:
        cache_root = Path(project.s.PIPENV_CACHE_DIR) / "pipenv-manifests"
    except Exception:
        return

    sessions_by_verify: dict[bool, object] = {}
    for source in sources:
        verify = bool(source.get("verify_ssl", True))
        if verify in sessions_by_verify:
            continue
        try:
            sessions_by_verify[verify] = get_requests_session(verify_ssl=verify)
        except Exception:
            continue

    if not sessions_by_verify:
        return

    # ------------------------------------------------------------------
    # FU2: build one fetcher per verify policy.  Cache root is shared
    # across all fetchers (single ``ParsedManifestCache`` instance — the
    # on-disk schema is identical regardless of which fetcher wrote it,
    # and ``ParsedManifestCache.put`` already serialises concurrent
    # writers via atomic ``os.replace``).
    # ------------------------------------------------------------------
    try:
        cache = ParsedManifestCache(cache_root)
    except Exception:
        return

    def _build_fetcher(session: object, verify: bool):
        # One bad policy must not prevent the other from prefetching;
        # extracted into a helper so the per-policy ``try``/``except``
        # doesn't sit inside the loop body (ruff PERF203).
        try:
            client = PEP691Client(session, verify=verify)
            return ParallelFetcher(client, cache, max_workers=10)
        except Exception:
            return None

    fetchers_by_verify: dict[bool, object] = {}
    for verify, session in sessions_by_verify.items():
        fetcher = _build_fetcher(session, verify)
        if fetcher is not None:
            fetchers_by_verify[verify] = fetcher

    if not fetchers_by_verify:
        return

    # Group targets by their source's verify policy.  Targets whose
    # verify value has no matching fetcher (e.g., session construction
    # failed earlier for that policy) are silently dropped — best-effort
    # contract: they fall through to pip's cold fetch.
    targets_by_verify: dict[bool, list[tuple[str, str]]] = {}
    for index_url, package_name, verify in targets:
        if verify not in fetchers_by_verify:
            continue
        targets_by_verify.setdefault(verify, []).append((index_url, package_name))

    if not targets_by_verify:
        return

    try:
        quiet = bool(project.s.is_quiet())
    except Exception:
        quiet = False
    try:
        verbose = bool(project.s.is_verbose())
    except Exception:
        verbose = False

    def _safe_populate(fetcher, group_targets):
        # Best-effort per-policy populate: a per-fetcher exception must
        # not abort the OTHER fetchers' populate.  Extracted from the
        # loop body so the ``try``/``except`` isn't flagged by ruff
        # PERF203 — same swallow-and-continue semantics as T19, just
        # applied per-policy.
        try:
            fetcher.populate(group_targets)
        except Exception:
            # Prefetch is an optional optimization; normal resolution can
            # proceed when a source-specific cache population fails.
            pass

    start = time.perf_counter()
    for verify, group_targets in targets_by_verify.items():
        _safe_populate(fetchers_by_verify[verify], group_targets)
    elapsed = time.perf_counter() - start

    if verbose and not quiet:
        # Count unique package names across ALL policy groups —
        # ``targets`` carries one tuple per source-fan-out, so the raw
        # length would overstate the work.
        unique_names = len({name for (_, name, _) in targets})
        try:
            err.print(
                f"[dim]Prefetched {unique_names} package indexes in {elapsed:.2f}s.[/dim]"
            )
        except Exception:
            # Even logging failures must not break the lock.
            pass


def _diagnose_extra_conflict(default_packages, non_empty_extras, resolve_once):
    """Identify which extras conflict when joint resolution fails."""
    if default_packages:
        try:
            resolve_once(default_packages)
        except ResolutionFailure:
            return None

    for extra_name, extra_pkgs in non_empty_extras.items():
        combined = combine_default_and_extras(default_packages, {extra_name: extra_pkgs})
        try:
            resolve_once(combined)
        except ResolutionFailure:
            if default_packages:
                try:
                    resolve_once(extra_pkgs)
                except ResolutionFailure:
                    return (
                        f"Optional dependency extra {extra_name!r} could not be resolved."
                    )
                return (
                    f"Conflicting optional dependencies: extra {extra_name!r} "
                    "conflicts with default project dependencies."
                )
            return f"Optional dependency extra {extra_name!r} could not be resolved."

    accepted: list[str] = []
    for extra_name in non_empty_extras:
        subset = {name: non_empty_extras[name] for name in [*accepted, extra_name]}
        try:
            resolve_once(combine_default_and_extras(default_packages, subset))
        except ResolutionFailure:
            for other in accepted:
                pair = {
                    other: non_empty_extras[other],
                    extra_name: non_empty_extras[extra_name],
                }
                try:
                    resolve_once(combine_default_and_extras(default_packages, pair))
                except ResolutionFailure:
                    return (
                        f"Conflicting optional dependencies: extras {other!r} and "
                        f"{extra_name!r} cannot be locked together."
                    )
            names = ", ".join(repr(name) for name in [*accepted, extra_name])
            return (
                f"Conflicting optional dependencies: extras {names} cannot be "
                "locked together."
            )
        accepted.append(extra_name)

    names = ", ".join(repr(name) for name in non_empty_extras)
    return f"Conflicting optional dependencies: extras {names} cannot be locked together."


def _lock_default_and_extras(
    project,
    lockfile,
    extras_packages,
    *,
    clear,
    pre,
    system,
    pypi_mirror,
    extra_pip_args,
    resolver_backend,
    write,
    quiet,
):
    """Resolve ``[project.dependencies]`` and all extras together."""
    from pipenv.utils.resolver import venv_resolve_deps

    default_packages = project.pipfile.get_section("packages")
    non_empty_extras = {name: pkgs for name, pkgs in extras_packages.items() if pkgs}
    extras_lock = {name: {} for name in extras_packages}
    old_default_lock = lockfile.pop("default", None)
    try:
        old_extras_lock = project.lockfile.load_pylock_extras()
    except Exception:
        old_extras_lock = {}

    if not non_empty_extras:
        project.lockfile.remember_extras_data(extras_lock)
        if old_default_lock is not None:
            lockfile["default"] = old_default_lock
        return False

    combined_packages = combine_default_and_extras(default_packages, non_empty_extras)

    def _resolve_once(packages, *, constraints=None, old_data=None):
        target_lock = {"default": {}}
        resolved = venv_resolve_deps(
            packages,
            which=project.venv_locator._which,
            project=project,
            pipfile_category="packages",
            clear=clear,
            pre=pre,
            allow_global=system,
            pypi_mirror=pypi_mirror,
            pipfile=packages,
            lockfile=target_lock,
            old_lock_data=old_data,
            extra_pip_args=extra_pip_args,
            resolved_default_deps=constraints,
            resolver_backend=resolver_backend,
        )
        return resolved if resolved is not None else target_lock.get("default", {})

    if write and not quiet:
        err.print("Locking [yellow]\\[packages][/yellow] and optional dependencies...")

    try:
        joint_resolved = _resolve_once(combined_packages, old_data=old_default_lock)
    except RuntimeError:
        sys.exit(1)
    except ResolutionFailure:
        conflict_msg = _diagnose_extra_conflict(
            default_packages, non_empty_extras, _resolve_once
        )
        if conflict_msg:
            err.print(conflict_msg, style="bold red", markup=False, emoji=False)
        if project.s.is_verbose():
            err.print(traceback.format_exc(), markup=False, emoji=False)
        sys.exit(1)
    except Exception:
        err.print(traceback.format_exc(), markup=False, emoji=False)
        sys.exit(1)

    if not default_packages and len(non_empty_extras) == 1:
        only_extra = next(iter(non_empty_extras))
        lockfile["default"] = {}
        extras_lock[only_extra] = joint_resolved
    else:
        try:
            if default_packages:
                default_constraints = filter_disjoint_platform_constraints(
                    joint_resolved, default_packages
                )
                lockfile["default"] = _resolve_once(
                    default_packages,
                    constraints=default_constraints,
                    old_data=old_default_lock,
                )
            else:
                lockfile["default"] = {}

            for extra_name, extra_pkgs in non_empty_extras.items():
                if write and not quiet:
                    err.print(
                        f"Locking [yellow]\\[optional-dependencies.{extra_name}][/yellow] "
                        "dependencies..."
                    )
                extra_constraints = filter_disjoint_platform_constraints(
                    joint_resolved, extra_pkgs
                )
                extras_lock[extra_name] = _resolve_once(
                    extra_pkgs,
                    constraints=extra_constraints,
                    old_data=old_extras_lock.get(extra_name),
                )
        except RuntimeError:
            sys.exit(1)
        except ResolutionFailure:
            if project.s.is_verbose():
                err.print(traceback.format_exc(), markup=False, emoji=False)
            sys.exit(1)
        except Exception:
            err.print(traceback.format_exc(), markup=False, emoji=False)
            sys.exit(1)

    project.lockfile.remember_extras_data(extras_lock)
    return True


def _lock_optional_dependencies(
    project,
    lockfile,
    lockfile_categories,
    *,
    clear,
    pre,
    system,
    pypi_mirror,
    extra_pip_args,
    resolver_backend,
    write,
    quiet,
):
    """Lock ``[project.optional-dependencies]`` alongside default deps, or clear stale extras."""
    if not (is_pyproject_backed(project) and "default" in lockfile_categories):
        return False, None
    extras_packages = project.pipfile.get_optional_dependencies()
    if not extras_packages:
        # Relocking default dependencies after removing the last optional
        # dependency must clear stale extras from the previous lock.
        project.lockfile.remember_extras_data({})
        return False, None
    locked = _lock_default_and_extras(
        project,
        lockfile,
        extras_packages,
        clear=clear,
        pre=pre,
        system=system,
        pypi_mirror=pypi_mirror,
        extra_pip_args=extra_pip_args,
        resolver_backend=resolver_backend,
        write=write,
        quiet=quiet,
    )
    return locked, (lockfile.get("default", {}) if locked else None)


def _retained_default_pins(project, lockfile):
    """Get the "default" pins that stay in the lock while other categories are locked.

    The new lock gets the hash of the whole Pipfile, so it must not keep a pin that
    ``[packages]`` does not allow anymore.
    """
    from pipenv.routines.update import (
        get_outdated_default_pins,
        get_retained_default_pins,
    )

    outdated = get_outdated_default_pins(project, lockfile)
    if outdated:
        err.print(
            f"\\[packages] does not allow the locked {rich_escape(', '.join(outdated))} "
            "anymore. Lock \\[packages] as well, for example with pipenv lock.",
            style="bold red",
        )
        sys.exit(1)
    return get_retained_default_pins(project, lockfile)


@traced("lock")
def do_lock(project, ctx: RoutineContext):
    """Executes the freeze functionality.

    Per T_C.9: consumes :class:`~pipenv.routines.context.RoutineContext`
    for every user-facing input (``system`` / ``clear`` / ``pre`` /
    ``write`` / ``quiet`` / ``pypi_mirror`` / ``categories`` /
    ``extra_pip_args``).
    """
    from pipenv.utils.resolver import _selected_backend_for_request

    target = ctx.target_env
    policy = ctx.install_policy
    sel = ctx.package_selection
    exec_opts = ctx.execution_options

    system = target.system
    pypi_mirror = target.pypi_mirror
    clear = policy.clear
    pre = policy.pre
    quiet = exec_opts.quiet
    write = exec_opts.write
    extra_pip_args = list(exec_opts.extra_pip_args) if exec_opts.extra_pip_args else None
    categories = list(sel.categories) if sel.categories else None

    resolver_backend = _selected_backend_for_request(project, exec_opts.resolver)

    # T17: ``--clear`` must invalidate our parsed-manifest cache in
    # addition to pip's HTTP/resolution caches.  Runs at the top of
    # the lock so a cache wipe is visible to every resolve in this
    # invocation (and to the prefetch helper below, which is a no-op
    # under ``clear=True`` regardless — see T19).
    if clear:
        _clear_parsed_manifest_cache(project)

    if not pre:
        pre = project.settings.get("allow_prereleases")

    # Install any [build-system].requires packages first so they are available
    # when the resolver runs setup.py egg_info on local packages (issue #3651).
    from pipenv.routines.install import install_build_system_packages

    install_build_system_packages(
        project,
        allow_global=system,
        pypi_mirror=pypi_mirror,
    )

    # Cleanup lockfile.
    if not categories:
        lockfile_categories = project.pipfile.get_package_categories(for_lockfile=True)
    else:
        lockfile_categories = categories.copy()
        if "dev-packages" in categories:
            lockfile_categories.remove("dev-packages")
            lockfile_categories.insert(0, "develop")
        if "packages" in categories:
            lockfile_categories.remove("packages")
            lockfile_categories.insert(0, "default")
    manifest_changed = project.lockfile.hash() != project.pipfile.calculate_hash()
    # Create the lockfile.
    lockfile = project.lockfile.as_dict(categories=lockfile_categories)
    for category in lockfile_categories:
        for k, v in lockfile.get(category, {}).copy().items():
            if not hasattr(v, "keys"):
                del lockfile[category][k]

    # The pure-Python backend consumes the parsed index cache.
    _prefetch_index_manifests_if_enabled(
        project,
        lockfile_categories,
        clear=clear,
        default_enabled=resolver_backend == "pure-python",
    )

    # Determine whether to enforce default constraints on non-default categories.
    # When enabled (the default), resolved pins from the default category
    # (including transitive deps) are passed as constraints when resolving
    # non-default categories.  This prevents conflicting version pins across
    # categories (gh-4665, gh-4473).
    # Users can opt out via [pipenv] use_default_constraints = false in Pipfile.
    use_default_constraints = project.settings.get("use_default_constraints", True)

    default_locked_with_extras, resolved_default_deps = _lock_optional_dependencies(
        project,
        lockfile,
        lockfile_categories,
        clear=clear,
        pre=pre,
        system=system,
        pypi_mirror=pypi_mirror,
        extra_pip_args=extra_pip_args,
        resolver_backend=resolver_backend,
        write=write,
        quiet=quiet,
    )
    # When "default" is not locked again, the pins it already has are used.
    if (
        use_default_constraints
        and "default" not in lockfile_categories
        and project.lockfile.any_exists
    ):
        resolved_default_deps = _retained_default_pins(project, lockfile)

    from pipenv.utils.resolver import (
        LockContext,
        _get_cool_down_cutoff,
        venv_resolve_deps,
    )

    lock_context = LockContext(_get_cool_down_cutoff(project))
    # Resolve package to generate constraints before resolving other categories
    for category in lockfile_categories:
        if category == "default" and default_locked_with_extras:
            continue
        pipfile_category = get_pipfile_category_using_lockfile_section(category)
        packages = project.pipfile.get_section(pipfile_category)

        if write:
            if not quiet:  # Alert the user of progress.
                err.print(
                    f"Locking [yellow]\\[{pipfile_category}][/yellow] dependencies..."
                )

        # Prune old lockfile category as new one will be created.
        # Initialize to None so that downstream venv_resolve_deps gets a
        # well-defined sentinel when the category isn't in the lockfile
        # yet (first lock, or a newly-added category) — without this,
        # the unconditional reference at the venv_resolve_deps call
        # site below raises UnboundLocalError when the pop hits KeyError.
        old_lock_data = None
        with contextlib.suppress(KeyError):
            old_lock_data = lockfile.pop(category)

        # Empty-category fast path: when the Pipfile section is empty
        # (the common case for projects that don't use ``[dev-packages]``
        # or one of the optional groups) there is nothing to lock, so
        # we can skip the full resolver subprocess invocation entirely.
        # Profiling on a 30-package Pipfile (May 2026) showed the
        # second-category resolve cost ~6 s of wall time even with an
        # empty section: each call spawns the resolver subprocess,
        # re-imports pipenv + pip + the schema module, instantiates
        # ``Resolver`` + ``PackageFinder`` + ``Session``, and — when
        # ``use_default_constraints`` is on — walks the index for every
        # default-category transitive pin to confirm the empty
        # category doesn't conflict with anything.  All of that work
        # produces an empty section; popping ``old_lock_data`` above
        # already cleared any stale entries.  We just need to leave
        # an empty dict behind for the lockfile writer.
        if not packages:
            lockfile[category] = {}
            # ``resolved_default_deps`` stays ``None`` for ``default``
            # (correct: nothing to constrain non-default categories
            # with) and unchanged for non-default categories.
            continue

        # For non-default categories, pass resolved default deps as constraints
        # so the resolver produces compatible version pins.
        category_default_deps = None
        if (
            category != "default"
            and use_default_constraints
            and resolved_default_deps is not None
        ):
            category_default_deps = filter_disjoint_platform_constraints(
                resolved_default_deps, packages
            )

        try:
            # Mutates the lockfile
            venv_resolve_deps(
                packages,
                which=project.venv_locator._which,
                project=project,
                pipfile_category=pipfile_category,
                clear=clear,
                pre=pre,
                allow_global=system,
                pypi_mirror=pypi_mirror,
                pipfile=packages,
                lockfile=lockfile,
                old_lock_data=old_lock_data,
                extra_pip_args=extra_pip_args,
                resolved_default_deps=category_default_deps,
                resolver_backend=resolver_backend,
                lock_context=lock_context,
            )
        except RuntimeError:
            sys.exit(1)
        except ResolutionFailure as exc:
            if (
                category_default_deps
                and "default" not in lockfile_categories
                and "conflict" in str(exc).lower()
            ):
                err.print(
                    "To resolve all categories together, run pipenv lock.",
                    style="yellow",
                )
            # The resolver already printed pip's message; a traceback for
            # an unresolvable requirement is just noise.
            if project.s.is_verbose():
                err.print(traceback.format_exc(), markup=False, emoji=False)
            sys.exit(1)
        except Exception:
            err.print(traceback.format_exc(), markup=False, emoji=False)
            sys.exit(1)

        # After resolving default, capture the resolved pins for constraining
        # subsequent categories.
        if category == "default":
            resolved_default_deps = lockfile.get("default", {})

    # Overwrite any non-default category packages with default packages,
    # but only when use_default_constraints is enabled.
    if use_default_constraints:
        for category in lockfile_categories:
            if category == "default":
                continue
            if lockfile.get(category):
                lockfile[category].update(
                    overwrite_with_default(
                        lockfile.get("default", {}),
                        lockfile[category],
                        dev_statuses=lock_context.statuses.get(category),
                    )
                )
    # Several categories can lock the same project. Keep stdout machine-readable.
    lock_statuses = {
        name: status
        for category, statuses in lock_context.statuses.items()
        for name, status in statuses.items()
        if name in lockfile.get(category, {})
    }
    for name, status in sorted(lock_statuses.items()):
        err.print(f"Warning: {name} is {status}.", markup=False, emoji=False)
    if write:
        meta = project.lockfile.meta()
        if categories:
            from pipenv.routines.update import get_stale_names

            # The hash covers the whole manifest. With other categories missing or
            # outdated, it would make verify and --deploy accept this lock.
            stale = get_stale_names(
                project,
                lockfile,
                lockfile_categories,
                manifest_changed=manifest_changed,
            )
            if stale:
                err.print(
                    f"Lockfile is out of date for {rich_escape(', '.join(stale))}. "
                    "Run pipenv lock to refresh it.",
                    style="yellow",
                )
                meta["hash"] = {"sha256": "stale"}
        lockfile["_meta"] = meta
        from pipenv.utils.pylock import PylockError

        try:
            with span("write"):
                project.lockfile.write(lockfile)
        except PylockError:
            sys.exit(1)
        if not quiet:
            lock_name = (
                Path(project.lockfile.pylock_output_path).name
                if project.settings.pylock_only
                else "Pipfile.lock"
            )
            err.print(
                f"Updated {lock_name} ({project.lockfile.hash()})!",
                style="bold",
            )
    else:
        return lockfile
    return None


def overwrite_with_default(default, dev, *, dev_statuses=None):
    for pkg in set(dev) & set(default):
        if not disjoint_platforms(default[pkg], dev[pkg]):
            dev[pkg] = default[pkg]
            # The replaced source's status no longer applies to this pin.
            if dev_statuses is not None:
                dev_statuses.pop(pkg, None)
    return dev
