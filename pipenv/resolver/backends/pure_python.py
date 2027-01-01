"""``pure-python`` resolver backend (Initiative G Phase 3, T9).

Implements the Initiative F ``Backend`` protocol over the
:class:`pipenv.resolver.pure_python_provider.PurePythonProvider` (T3-T8)
+ :func:`pipenv.resolver.pure_python_metadata.fetch_metadata` (T2) +
:class:`pipenv.resolver.pure_python_requirement.Requirement` (T1)
chain.

Flow inside :meth:`PurePythonBackend.resolve`:

1. Build the active :class:`Requirement` set from ``request.packages.specs``.
2. **Pre-fetch** active top-level package candidates via
   :meth:`ParallelFetcher.populate` (Q-B).
3. **Top-level emptiness pre-check** (Phase 3b T_S4): scan cached
   candidates for each top-level package; abort with a structured
   :class:`ResolutionError` if any top-level has ZERO candidates
   across every configured index.  Catches typos, yanked-only
   releases, and cold-cache + total-fetch-failure cases at startup
   instead of 30 s into a doomed resolve.  Phase 3a's older
   wheel-availability variant of this gate (which fired on
   sdist-only top-levels) is gone — T_S2/T_S3 build sdists
   transparently so sdist-only top-levels resolve normally.
4. Drive :class:`resolvelib.Resolver` via
   :func:`pipenv.resolver.pure_python_provider._drive_resolver`; any
   sdist METADATA needed during expansion is built transparently via
   T_S2's :meth:`MetadataFetcher.fetch_metadata` routing (Phase 3b
   T_S3 removed the Phase 3a ``_SdistEncountered`` handler — sdists
   no longer reach an error path).
5. :class:`resolvelib.ResolutionImpossible` →
   :class:`ResolutionError`; any other exception →
   :class:`InternalError`; otherwise translate the resolved candidate
   mapping into a tuple of :class:`LockedRequirement` and return
   :class:`ResolverSuccess`.

See ``docs/dev/initiative-g-phase3-design.md`` §5.4 and
``initiative-g-phase3-plan.md`` T9.

The backend uses packaging, resolvelib and urllib3 from patched pip's
``_vendor`` namespace and keeps pip internals out of the resolver.
"""

from __future__ import annotations

import os
import re
import sys
import traceback
from collections import defaultdict
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

from pipenv.exceptions import ResolutionFailure
from pipenv.patched.pip._vendor.packaging import tags
from pipenv.patched.pip._vendor.packaging.requirements import InvalidRequirement
from pipenv.patched.pip._vendor.packaging.requirements import (
    Requirement as PackagingRequirement,
)
from pipenv.patched.pip._vendor.packaging.specifiers import (
    InvalidSpecifier,
    SpecifierSet,
)
from pipenv.patched.pip._vendor.packaging.utils import canonicalize_name
from pipenv.patched.pip._vendor.packaging.version import InvalidVersion, Version
from pipenv.resolver.auth import extract_url_credentials
from pipenv.resolver.backends._pipfile import pipfile_context
from pipenv.resolver.direct_refs import (
    DirectRefError,
    PreparedDirectRef,
    direct_reference_from_requirement,
    name_mismatch_message,
    parse_direct_reference,
    prepare_direct_reference,
)
from pipenv.resolver.pep691_types import FetchError
from pipenv.resolver.pure_python_metadata import (
    MetadataCache,
    fetch_metadata,
)
from pipenv.resolver.pure_python_provider import (
    PurePythonProvider,
    _drive_resolver,
    _uploaded_too_recently,
)
from pipenv.resolver.pure_python_requirement import Requirement
from pipenv.resolver.schema import (
    SCHEMA_VERSION,
    Diagnostics,
    DistributionFile,
    InternalError,
    LockedRequirement,
    ResolutionError,
    ResolverRequest,
    ResolverResponse,
    ResolverSuccess,
    VCSPin,
)


class PurePythonBackend:
    """Resolver backend that drives the pure-Python resolvelib provider.

    Attributes
    ----------
    cache:
        :class:`pipenv.resolver.manifest_cache.ParsedManifestCache` (or
        compatible) — the candidate-listing store the provider's
        :meth:`find_matches` reads.
    fetcher:
        :class:`pipenv.resolver.fetcher.ParallelFetcher` (or compatible)
        — used to populate the cache for the top-level package set
        before resolution starts.
    session:
        Duck-typed HTTP session passed verbatim to
        :func:`fetch_metadata`.  Production hands us a configured
        ``urllib3.PoolManager``; tests pass a :class:`mock.MagicMock`.
    metadata_cache:
        :class:`MetadataCache` used as the read-through cache for
        wheel-METADATA bodies.
    target_env:
        Optional mapping of marker-environment variables (``python_version``,
        ``sys_platform``, etc.).  Defaults to a snapshot of the running
        interpreter's :func:`packaging.markers.default_environment`
        (added lazily on first use).
    index_urls:
        Tuple of simple-API index URLs to consult for candidates.
    """

    name: str = "pure-python"

    def __init__(
        self,
        *,
        cache: Any = None,
        fetcher: Any = None,
        session: Any = None,
        metadata_cache: MetadataCache | Any = None,
        target_env: dict | None = None,
        index_urls: Sequence[str] = ("https://pypi.org/simple",),
    ) -> None:
        # All collaborators default to ``None`` so the class is
        # zero-arg-constructible — the Initiative F registry's
        # :func:`pipenv.resolver.backends.get_backend` helper invokes
        # ``cls()`` for class-shaped registry entries (see T10).  A
        # backend created without collaborators answers ``.name`` and
        # ``.is_available()`` correctly; ``.resolve()`` requires the
        # dispatcher to inject collaborators (production wiring lives
        # in the Phase 4 dispatcher work).  Tests pass collaborators
        # explicitly via keyword args.
        self._cache = cache
        self._fetcher = fetcher
        self._session = session
        self._metadata_cache = metadata_cache
        self._target_env = target_env
        self._index_urls: tuple[str, ...] = tuple(index_urls)

    # ------------------------------------------------------------------
    # Backend protocol
    # ------------------------------------------------------------------

    def is_available(self) -> bool:
        """The pure-python backend is always available — it ships
        in-tree as part of ``pipenv.resolver``; there is no external
        binary or optional dependency to probe for.
        """
        return True

    def resolve(self, request: ResolverRequest) -> ResolverResponse:
        """Run resolution against the typed request envelope.

        Returns a typed :class:`ResolverResponse`.  Failure modes are
        translated to structured ``result`` variants rather than raised
        out of the backend (per the Initiative F ``Backend`` contract).
        """
        # Bootstrap collaborators from the request when not pre-injected
        # (T9b, 2026-05-12).  Production code arrives here via the
        # Initiative F registry's ``get_backend("pure-python")`` helper
        # which calls ``cls()`` with no args (T10) — so the four
        # collaborators are ``None`` on ``self``.  Unit tests still
        # inject them via ``__init__`` kwargs; the bootstrap is
        # idempotent and only fills fields that are currently ``None``.
        self._bootstrap_from_request(request)

        # --- index URLs from request.sources ----------------------------
        # request.sources is the post-mirror-substitution source list;
        # if empty (subprocess fixtures sometimes omit it) fall through
        # to the backend's configured default.
        request_index_urls = tuple(s.url for s in request.sources) or self._index_urls

        # Match pip's restricted index search. Only an explicit package pin
        # may select another source, including for transitive dependencies.
        default_indexes = request_index_urls[:1]

        # T_M4 (Initiative G Phase 3b): URL→name map for the lockfile
        # ``index`` field.  Pip writes ``index=<source-name>`` (e.g.
        # ``"pypi"``) per the Pipfile ``[[source]]`` block, NOT the raw
        # URL.  We build the map here so the translator can look up the
        # source name for each resolved candidate.  Empty when
        # ``request.sources`` is empty (no mapping possible — the
        # translator falls back to emitting the URL verbatim).
        url_to_name: dict[str, str] = {s.url: s.name for s in request.sources}

        # Direct references need network access (clone / download) before
        # the index pre-fetch happens; create the session here.  The
        # Step 2 block below then reuses it (it only builds when missing).
        self._ensure_session(request)

        # ---- Step 1: build Requirement set -----------------------------
        # Inactive dependencies must not trigger the empty-index check
        # or enter resolvelib as requirements no candidate can satisfy.
        requirements: list[Requirement] = []
        skipped = []
        active_names = []
        skipped_locked: list[LockedRequirement] = []
        direct_prepared: dict[tuple[str, frozenset], PreparedDirectRef] = {}
        category = request.category or "packages"
        entries, foreign = pipfile_context(
            "packages" if category == "default" else category
        )
        skipped_entries = {
            canonicalize_name(name): entry
            for name, entry in entries.items()
            if isinstance(entry, dict) and entry.get("skip_resolver") is True
        }
        # A pin in another category can constrain a transitive dependency.
        # Keep the original source URLs (including authentication) for fetches.
        pins = {canonicalize_name(k): v for k, v in foreign.items()}
        for name, entry in entries.items():
            if isinstance(entry, dict) and entry.get("index"):
                pins[canonicalize_name(name)] = entry["index"]
        by_name = {source.name: source.url for source in request.sources}
        restricted: dict[str, tuple[str, ...]] = {
            name: (by_name[index],) if index in by_name else ()
            for name, index in pins.items()
        }
        for name, spec_value in request.packages.specs.items():
            if canonicalize_name(name) in skipped_entries:
                skipped_locked.append(
                    _locked_skipped_pipfile_entry(
                        name, skipped_entries[canonicalize_name(name)]
                    )
                )
                continue
            line = spec_value.strip() if isinstance(spec_value, str) else ""
            direct = parse_direct_reference(line) if line else None
            if direct is not None:
                env = self._resolved_target_env()
                if direct.marker is not None and not direct.marker.evaluate(env):
                    skipped_locked.append(_locked_skipped_direct(direct))
                    continue
                try:
                    prepared = prepare_direct_reference(direct, session=self._session)
                except DirectRefError as exc:
                    return ResolverResponse(
                        schema_version=SCHEMA_VERSION,
                        result=ResolutionError(
                            kind="resolution_error",
                            conflicts=(),
                            pip_message=(
                                f"The pure-python backend cannot resolve the direct "
                                f"reference {direct.raw!r}: {exc}"
                            ),
                        ),
                        diagnostics=Diagnostics(),
                    )
                if prepared.name != canonicalize_name(name):
                    return ResolverResponse(
                        schema_version=SCHEMA_VERSION,
                        result=ResolutionError(
                            kind="resolution_error",
                            conflicts=(),
                            pip_message=name_mismatch_message(
                                name, direct.url, prepared.name
                            ),
                        ),
                        diagnostics=Diagnostics(),
                    )
                direct_prepared[(prepared.name, frozenset(prepared.extras))] = prepared
                requirements.append(
                    Requirement(
                        name=prepared.name,
                        specifier=SpecifierSet(""),
                        extras=frozenset(prepared.extras),
                        marker=direct.marker,
                        source="pipfile",
                        parent=None,
                    )
                )
                continue
            entry = self._spec_value_to_pipfile_entry(name, spec_value)
            if entry is None:
                return ResolverResponse(
                    schema_version=SCHEMA_VERSION,
                    result=ResolutionError(
                        kind="resolution_error",
                        conflicts=(),
                        pip_message=(
                            f"The pure-python backend cannot resolve the direct "
                            f"reference for {name!r}. Run `pipenv lock --backend pip`."
                        ),
                    ),
                    diagnostics=Diagnostics(),
                )
            key = canonicalize_name(name)
            if key not in restricted and len(request_index_urls) > 1:
                from pipenv.utils.indexes import parse_indexes

                index_url = parse_indexes(line)[0]
                if index_url:
                    target = extract_url_credentials(index_url)[0].rstrip("/")
                    restricted[key] = tuple(
                        url
                        for url in request_index_urls
                        if extract_url_credentials(url)[0].rstrip("/") == target
                    )
            requirement = Requirement.from_pipfile_entry(name, entry)
            if requirement.marker and not requirement.marker.evaluate(
                self._resolved_target_env()
            ):
                skipped.append(requirement)
                continue
            requirements.append(requirement)
            active_names.append(name)
        top_level_names = sorted(active_names)

        # ---- Step 2: pre-fetch (Q-B) -----------------------------------
        targets = [
            (idx, name)
            for name in top_level_names
            for idx in restricted.get(canonicalize_name(name), default_indexes)
        ]
        # Skip the pre-fetch entirely when every top-level requirement is
        # a direct reference — there is nothing to populate from the
        # index for them.
        problems = {}
        if targets:
            try:
                for package, outcome in self._fetcher.populate(targets).items():
                    if isinstance(outcome, FetchError) and outcome.has_problem_details:
                        problems[package] = outcome.message
            except Exception:  # noqa: BLE001
                # Pre-fetch failures are non-fatal in production (Q-B
                # says the provider falls through to lazy ``populate``
                # on cache miss).  Surface the error to
                # diagnostics-style behaviour but continue — let
                # ``find_matches`` retry on miss.  The top-level
                # emptiness pre-check below catches the case where
                # pre-fetch *and* every lazy retry leave the cache
                # empty for some top-level (typo / yanked-only / total
                # network blackout); resolvelib's own error path covers
                # the "candidates exist but none satisfy" case.
                pass

        # ---- Step 3: top-level emptiness pre-check (T_S4) --------------
        # For each top-level package, scan cached candidates across
        # configured indexes.  If a top-level has ZERO candidates on
        # *every* configured index → fail loud BEFORE driving
        # resolvelib.  This catches typos, yanked-only releases, and
        # cold-cache + every-fetch-failed cases with a clear message
        # instead of letting resolvelib raise its own opaque
        # "no candidates available" error 30 s later.
        #
        # NB Phase 3a fired this gate on sdist-only top-levels too;
        # T_S2 (sdists build via PEP 517) and T_S3 (no fail-loud on
        # sdist encounter) made that branch obsolete and it was
        # removed in T_S4 — sdist-only top-levels now resolve
        # normally.
        def quarantine_details(names):
            details = []
            for name in sorted(set(names)):
                indexes = restricted.get(canonicalize_name(name), default_indexes)
                manifests = [self._cache.get(url, name) for url in indexes]
                if any(getattr(m, "candidates", ()) for m in manifests):
                    continue
                for manifest in manifests:
                    status = getattr(manifest, "project_status", None)
                    if status and status.status == "quarantined":
                        reason = f": {status.reason}" if status.reason else "."
                        details.append(f"{name} is quarantined on the index{reason}")
                        break
            return details

        empty_top_level: list[str] = []
        problem_details = []
        for name in top_level_names:
            saw_any = False
            for idx in restricted.get(canonicalize_name(name), default_indexes):
                manifest = self._cache.get(idx, name)
                if manifest is None:
                    continue
                if any(True for _ in getattr(manifest, "candidates", ())):
                    saw_any = True
                    break
            if not saw_any:
                empty_top_level.append(name)
                if name in problems:
                    problem_details.append(f"{name}: {problems[name]}")

        if empty_top_level:
            names = sorted(empty_top_level)
            details = quarantine_details(names)
            index_plural = "es" if len(request_index_urls) > 1 else ""
            pip_message = (
                f"Pure-python backend cannot resolve {names!r}: no candidates "
                f"found in the configured index{index_plural}."
            )
            if details:
                pip_message += "\n" + "\n".join(details)
            else:
                pip_message += (
                    "  Check the package name (typo?), confirm releases on the index, "
                    "or retry with `pipenv lock --backend pip` if the package is "
                    "available through pip's resolver but not the simple-API."
                )
            return ResolverResponse(
                schema_version=SCHEMA_VERSION,
                result=ResolutionError(
                    kind="resolution_error",
                    conflicts=(),
                    pip_message=(
                        f"Pure-python backend cannot resolve {names!r}:\n"
                        + "\n".join(problem_details)
                        if problem_details
                        else pip_message
                    ),
                ),
                diagnostics=Diagnostics(),
            )

        # ---- Step 4: construct provider --------------------------------
        # Bind a metadata-fetcher closure around T2's fetch_metadata so
        # the provider's get_dependencies (T7) receives a callable that
        # only takes a Candidate.
        session = self._session
        metadata_cache = self._metadata_cache

        def _metadata_fetcher(candidate: Any):
            return fetch_metadata(candidate, session, cache=metadata_cache)

        cutoff = request.options.cool_down_cutoff
        cool_down_cutoff = datetime.fromisoformat(cutoff) if cutoff else None
        provider = PurePythonProvider(
            cool_down_cutoff=cool_down_cutoff,
            cache=self._cache,
            fetcher=self._fetcher,
            metadata_fetcher=_metadata_fetcher,
            target_env=self._resolved_target_env(),
            supported_tags=_supported_tags(request.python_marker_override),
            index_urls=default_indexes,
            restricted_indexes=restricted,
            allow_prereleases=bool(request.options.pre),
            constraints=self._default_constraints(request),
            direct_refs=direct_prepared,
            direct_prepare=self._prepare_transitive_direct,
        )

        # ---- Step 5: drive resolvelib ----------------------------------
        # Local import to avoid module-load-time cost for callers who
        # never select this backend.
        from pipenv.patched.pip._vendor.resolvelib import ResolutionImpossible
        from pipenv.resolver.pure_python_sdist import SdistBuildError

        try:
            result = _drive_resolver(requirements, provider)
        except SdistBuildError as exc:
            # A package that cannot be built is not a bug in the resolver. The pip
            # backend reports it as a failed resolution too.
            return ResolverResponse(
                schema_version=SCHEMA_VERSION,
                result=ResolutionError(
                    kind="resolution_error", conflicts=(), pip_message=str(exc)
                ),
                diagnostics=Diagnostics(),
            )
        except ResolutionImpossible as exc:
            pip_message = self._format_resolution_impossible(exc)
            details = quarantine_details(
                info.requirement.name
                for info in exc.causes
                if getattr(info.requirement, "name", None)
            )
            if details:
                pip_message += "\n" + "\n".join(details)
            return ResolverResponse(
                schema_version=SCHEMA_VERSION,
                result=ResolutionError(
                    kind="resolution_error",
                    # ConflictRecord has fields {package, version,
                    # requires} — these are pip-style English-table
                    # rows, not resolvelib's RequirementInformation
                    # shape.  We leave this empty (the pip_message
                    # carries the same information in a free-text
                    # form) rather than synthesise an awkward
                    # translation that would diverge from the pip
                    # backend's format.
                    conflicts=(),
                    pip_message=pip_message,
                ),
                diagnostics=Diagnostics(),
            )
        except Exception as exc:  # noqa: BLE001
            return ResolverResponse(
                schema_version=SCHEMA_VERSION,
                result=InternalError(
                    kind="internal_error",
                    message=str(exc),
                    traceback=traceback.format_exc(),
                ),
                diagnostics=Diagnostics(),
            )

        # ---- Step 6: translate resolved mapping ------------------------
        # T_M3 (Initiative G Phase 3b): the translator now reads the
        # ``criteria`` side-channel from the resolvelib ``Result`` to
        # emit ``markers`` clauses, so we hand it the full Result rather
        # than just ``.mapping``.
        # T_M4 (Initiative G Phase 3b): thread the URL→name map so the
        # translator can emit the source NAME for the ``index`` field
        # instead of the URL (pip-parity).
        try:
            project_statuses: dict[str, str] = {}
            locked = self._translate_mapping(
                result,
                request_index_urls,
                url_to_name,
                direct_refs=direct_prepared,
                index_provenance=provider._provenance,
                indexed_names={canonicalize_name(n) for n in top_level_names}
                | set(restricted),
                project_statuses=project_statuses,
                cool_down_cutoff=cool_down_cutoff,
                manifests=provider._manifests,
            )
        except ResolutionFailure as exc:
            return ResolverResponse(
                schema_version=SCHEMA_VERSION,
                result=ResolutionError(
                    kind="resolution_error", conflicts=(), pip_message=str(exc)
                ),
                diagnostics=Diagnostics(),
            )
        # Like the pip and uv backends, keep inactive top-level entries
        # for other platforms unless already resolved as a dependency.
        if skipped:
            resolved = {item.name for item in locked}
            locked += tuple(
                LockedRequirement(
                    name=req.name,
                    version=str(req.specifier) or "*",
                    extras=tuple(sorted(req.extras)),
                    markers=str(req.marker),
                )
                for req in skipped
                if req.name not in resolved
            )
        # ``skip_resolver`` Pipfile entries are locked as-is, mirroring
        # the pip and uv backends: they never touch the resolver.
        if skipped_locked:
            locked_names = {item.name for item in locked}
            locked += tuple(
                entry for entry in skipped_locked if entry.name not in locked_names
            )
        return ResolverResponse(
            schema_version=SCHEMA_VERSION,
            result=ResolverSuccess(kind="success", locked=locked),
            diagnostics=Diagnostics(project_statuses=project_statuses or None),
        )

    # ------------------------------------------------------------------
    # Bootstrap (T9b — 2026-05-12)
    # ------------------------------------------------------------------

    def _bootstrap_from_request(self, request: ResolverRequest) -> None:
        """Populate missing collaborators from the request envelope.

        Idempotent: only fills fields that are currently ``None`` on
        ``self``.  Tests that pass collaborators via ``__init__``
        kwargs are unaffected — their pre-injected values short-circuit
        every branch below.

        Production wiring (the Initiative F registry path) lands here
        with all four fields at ``None`` because
        :func:`pipenv.resolver.backends.get_backend` invokes ``cls()``
        with no args (T10).  Constructor signatures are pinned to the
        existing modules:

        * :class:`pipenv.resolver.pep691.PEP691Client` — ``(session,
          *, netrc_path, cert, verify)``.
        * :class:`pipenv.resolver.fetcher.ParallelFetcher` — ``(client,
          cache, *, max_workers, default_ttl)``.
        * :class:`pipenv.resolver.manifest_cache.ParsedManifestCache` —
          ``(root, schema_version)``.
        * :class:`pipenv.resolver.pure_python_metadata.MetadataCache` —
          ``(root)``.

        Cache-dir resolution mirrors the production prefetch path at
        ``pipenv/routines/lock.py::_prefetch_index_manifests_if_enabled``:
        ``$PIPENV_CACHE_DIR / "pipenv-manifests"`` for the manifest
        cache root.  ``ResolverRequest`` carries no ``cache_dir`` field
        of its own (see ``pipenv/resolver/schema.py``), so we fall back
        to the environment variable with a user-cache default — this
        matches the convention :class:`pipenv.environments.Setting`
        uses to resolve :attr:`PIPENV_CACHE_DIR` on the parent side.

        ``verify_ssl`` is taken from the *first* source on the request
        (Phase 3 single-policy simplification).  Multi-policy fan-out
        across heterogeneous source sets is the lock-route's
        responsibility — when the dispatcher constructs the backend
        with collaborators pre-built, the FU2 per-policy fan-out at
        ``lock.py`` applies and this branch is skipped entirely.
        """
        # Session was created up front (before Step 1) so the
        # direct-reference preparation can download/clone artefacts.
        self._ensure_session(request)

        # ``[requires]`` may name another Python than the one running us.
        if self._target_env is None and request.python_marker_override:
            full_version = request.python_marker_override
            self._target_env = {
                **self._resolved_target_env(),
                "python_version": ".".join(full_version.split(".")[:2]),
                "python_full_version": full_version,
            }

        # Manifest cache: filesystem-backed, rooted under PIPENV_CACHE_DIR.
        if self._cache is None:
            from pipenv.resolver.manifest_cache import ParsedManifestCache

            cache_root = self._cache_dir_from_request(request) / "pipenv-manifests"
            self._cache = ParsedManifestCache(cache_root)

        # Parallel fetcher: needs a PEP691Client wrapping the session +
        # the manifest cache built above.  ``verify`` is sourced from
        # the first request source (Phase 3 single-policy default).
        if self._fetcher is None:
            from pipenv.resolver.fetcher import ParallelFetcher
            from pipenv.resolver.pep691 import PEP691Client

            verify = bool(request.sources[0].verify_ssl) if request.sources else True
            client = PEP691Client(self._session, verify=verify)
            self._fetcher = ParallelFetcher(client, self._cache)

        # Metadata cache: separate filesystem cache (different on-disk
        # schema vs. manifest cache, so a sibling directory rather than
        # nesting under ``pipenv-manifests``).
        if self._metadata_cache is None:
            metadata_root = (
                self._cache_dir_from_request(request) / "pipenv-manifests" / "metadata-v1"
            )
            self._metadata_cache = MetadataCache(metadata_root)

    @staticmethod
    def _cache_dir_from_request(request: ResolverRequest) -> Path:
        """Resolve the on-disk cache root.

        ``ResolverRequest`` does not carry a ``cache_dir`` field today;
        we mirror the parent-side default chain used by
        :class:`pipenv.environments.Setting`::

            $PIPENV_CACHE_DIR
              → pip's USER_CACHE_DIR (fallback to ~/.cache/pipenv on
                POSIX, %LOCALAPPDATA%/pipenv/Cache on Windows)

        We deliberately do NOT import pip-internal locations here —
        that's the coupling Initiative G exists to break.  The
        ``~/.cache/pipenv`` fallback is the Linux default of pip's
        USER_CACHE_DIR and is good enough for the bootstrap path;
        production runs always have ``PIPENV_CACHE_DIR`` set by the
        parent.
        """
        env_value = os.environ.get("PIPENV_CACHE_DIR")
        if env_value:
            return Path(env_value)
        return Path.home() / ".cache" / "pipenv"

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _default_constraints(request: ResolverRequest) -> dict[str, Requirement]:
        from pipenv.utils.dependencies import (
            filter_disjoint_platform_constraints,
            get_constraints_from_deps,
            get_constraints_from_resolved_deps,
            get_pipfile_category_using_lockfile_section,
        )

        category = get_pipfile_category_using_lockfile_section(request.category)
        if request.resolved_default_deps is not None:
            pins = {
                entry.name: entry.to_lockfile_dict()
                for entry in request.resolved_default_deps.entries
            }
            specs = get_constraints_from_resolved_deps(pins)
        else:
            if not category or category == "packages":
                return {}
            # A category-only operation can reach the resolver without first
            # locking [packages]. Match pip's fallback to the Pipfile.
            from pipenv.project import Project

            project = Project(chdir=False)
            if not project.pipfile.exists or not project.settings.get(
                "use_default_constraints", True
            ):
                return {}
            defaults = filter_disjoint_platform_constraints(
                project.pipfile.packages, project.pipfile.get_section(category)
            )
            specs = get_constraints_from_deps(defaults)

        constraints = {}
        for spec in specs:
            parsed = PackagingRequirement(spec)
            if parsed.specifier:
                constraint = Requirement.from_pipfile_entry(
                    parsed.name, str(parsed.specifier), source="constraint"
                )
                constraints[constraint.name] = constraint
        return constraints

    @staticmethod
    def _spec_value_to_pipfile_entry(
        name: str, spec_value: str
    ) -> str | dict[str, Any] | None:
        """Parse a pip install line, returning None for unsupported direct references."""
        line = (spec_value or "").strip()
        if not line or line == "*":
            return "*"

        # Skip quoted marker values when looking for trailing pip options.
        for match in re.finditer(r"""'[^']*'|"[^"]*"|\s+(?:-i\b|--)""", line):
            if match[0][0].isspace():
                line = line[: match.start()]
                break
        if " @ " in line:
            # As in the uv backend, separate a URL from its marker.
            line = line.replace("; ", " ; ", 1)
        if line.startswith(("=", ">", "<", "!", "~")):
            line = name + line
        try:
            parsed = PackagingRequirement(line)
        except InvalidRequirement:
            # Legacy editable refs and bare paths also select specific artifacts.
            first = line.split(maxsplit=1)[0]
            if first in ("-e", "--editable") or "/" in first or "\\" in first:
                return None
            raise

        if parsed.url:
            return None
        version = str(parsed.specifier) or "*"
        if not parsed.extras and not parsed.marker:
            return version
        entry: dict[str, Any] = {"version": version}
        if parsed.extras:
            entry["extras"] = sorted(parsed.extras)
        if parsed.marker:
            entry["markers"] = str(parsed.marker)
        return entry

    def _resolved_target_env(self) -> dict:
        """Return a marker-environment dict for the provider.

        Computed lazily so test fixtures that pass an explicit
        ``target_env`` win, and production paths get the running
        interpreter's defaults without paying the cost on every
        ``resolve`` call from a long-lived process.
        """
        if self._target_env is not None:
            return self._target_env
        # Default to the running interpreter's marker environment.
        # ``packaging.markers.default_environment`` is the canonical
        # PEP 508 source; we route through the vendored copy so this
        # module avoids any patched-pip-internal coupling.
        from pipenv.patched.pip._vendor.packaging.markers import default_environment

        env = dict(default_environment())
        self._target_env = env
        return env

    def _ensure_session(self, request: ResolverRequest) -> None:
        """Create the shared HTTP session if none was injected.

        Mirrors what Step 2 used to do inline; hoisted so the direct
        reference preparation in Step 1 can download/clone artefacts
        before the candidate manifests are fetched.
        """
        if self._session is not None:
            return
        verify = bool(request.sources[0].verify_ssl) if request.sources else True
        try:
            from pipenv.utils.internet import get_requests_session

            self._session = get_requests_session(verify_ssl=verify)
        except Exception:  # noqa: BLE001 — last-resort fallback.
            from pipenv.patched.pip._vendor.urllib3 import PoolManager

            self._session = PoolManager()

    def _prepare_transitive_direct(self, parsed, parent_name: str) -> PreparedDirectRef:
        """Build a direct reference discovered inside a package's
        ``Requires-Dist`` (e.g. ``vistir @ git+https://...``)."""
        ref = direct_reference_from_requirement(parsed)
        if ref is None:
            raise DirectRefError(
                f"could not parse direct reference {parsed!r} in a dependency of {parent_name}"
            )
        return prepare_direct_reference(ref, session=self._session)

    @staticmethod
    def _merge_direct_entries(
        a: LockedRequirement, b: LockedRequirement
    ) -> LockedRequirement:
        """Merge a bare twin with the extras twin of the same direct ref."""
        extras = tuple(sorted(set(a.extras) | set(b.extras)))
        hashes = tuple(sorted(set(a.hashes) | set(b.hashes)))
        return LockedRequirement(
            name=a.name,
            version=a.version,
            extras=extras,
            # Both already have the marker for all requirements of the package.
            markers=a.markers,
            hashes=hashes,
            index=None,
            vcs=a.vcs,
            file=a.file,
            path=a.path,
            editable=a.editable or b.editable,
            no_binary=a.no_binary or b.no_binary,
            subdirectory=a.subdirectory,
        )

    @staticmethod
    def _format_resolution_impossible(exc: Any) -> str:
        """Render a :class:`ResolutionImpossible` as a multi-line
        ``pip_message`` body.

        Each cause is rendered as ``"  - <parent> requires <name><spec>"``
        so the user can locate the conflict without parsing resolvelib
        internals.
        """
        lines = ["Resolution impossible — conflicting constraints:"]
        causes = getattr(exc, "causes", None) or ()
        for info in causes:
            req = getattr(info, "requirement", None)
            parent = getattr(info, "parent", None)
            parent_label: str
            if parent is None:
                parent_label = "<root>"
            else:
                p_name = getattr(parent, "name", None)
                p_version = getattr(parent, "version", None)
                if p_name and p_version:
                    parent_label = f"{p_name} {p_version}"
                else:
                    parent_label = str(parent)
            req_name = getattr(req, "name", "<unknown>")
            req_spec = getattr(req, "specifier", "")
            lines.append(f"  - {parent_label} requires {req_name}{req_spec}")
        return "\n".join(lines)

    @staticmethod
    def _name_and_extras(identifier: Any, candidate: Any) -> tuple[str, frozenset]:
        """Return the package name and extras of an entry in ``Result.mapping``."""
        # identifier is (name, frozenset(extras)) per T3.
        try:
            name, extras = identifier
        except (TypeError, ValueError):
            name, extras = str(identifier), frozenset()
        return getattr(candidate, "name", name), extras

    def _translate_mapping(
        self,
        result: Any,
        index_urls: Sequence[str],
        url_to_name: dict[str, str] | None = None,
        direct_refs: dict[tuple[str, frozenset], PreparedDirectRef] | None = None,
        index_provenance: dict[Any, str] | None = None,
        project_statuses: dict[str, str] | None = None,
        cool_down_cutoff: datetime | None = None,
        manifests: dict[tuple[str, str], Any] | None = None,
        indexed_names: set[str] | None = None,
    ) -> tuple[LockedRequirement, ...]:
        """Translate the resolvelib ``Result`` into typed
        :class:`LockedRequirement` entries.

        ``result`` is the :class:`resolvelib.resolvers.abstract.Result`
        namedtuple ``(mapping, graph, criteria)``.  Today we read
        ``mapping`` (resolved candidates) and ``criteria`` (per-identifier
        :class:`Criterion` whose ``.information`` is the list of
        :class:`RequirementInformation` rows that selected each candidate).

        Field mapping (per :class:`LockedRequirement` in
        ``pipenv/resolver/schema.py``):

        * ``name``       ← ``candidate.name``
        * ``version``    ← ``"==" + candidate.version`` (matches the
          existing pip-backend lockfile shape — see
          ``Entry.get_cleaned_dict`` / ``_clean_version``).
        * ``extras``     ← all extras requested for the same package
        * ``markers``    ← ``and``-join of:
            - the Requires-Python marker derived from
              ``candidate.requires_python`` (T_M3), and
            - the ``or``-join of every ``Requirement.introducing_marker``
              in the criteria's ``information`` rows of all identifiers
              with the same package name, so of ``pkg`` and ``pkg[extra]``
              (T_M2 + T_M3). Rows whose parent is the package itself do
              not count.
          ``None`` when neither source contributes.  See
          :func:`_requires_python_to_marker` and
          :func:`_introducing_marker_for` for the per-source rules.
        * ``hashes`` and ``files`` cover every artifact for the selected
          version on the selected index, including other platforms.
        * ``index`` records the source for direct requirements and explicit
          pins. Unpinned transitive dependencies omit it, as in pip.

        Backward-compat: callers that hand us a bare ``.mapping`` dict
        (older test fixtures pre-T_M3 used ``_FakeResult(mapping=...)``
        without criteria) get ``criteria = {}`` and markers fall back
        to the Requires-Python contribution only.  Callers that hand
        us a plain ``dict`` (no ``.mapping`` attribute) are also
        supported — we treat it as the mapping directly.  Callers that
        omit ``url_to_name`` get an empty map ⇒ all candidates fall
        through to the URL-verbatim fallback (back-compat for legacy
        fixtures from before T_M4 introduced the third parameter).
        """
        # Default index for the lockfile entries — Phase 3 takes the
        # first configured URL.
        default_index = index_urls[0] if index_urls else None
        # T_M4: empty mapping when callers omit ``url_to_name`` (older
        # test fixtures and the pre-T_M4 signature).  An empty map ⇒
        # ``dict.get`` always falls back to the URL verbatim, preserving
        # the pre-T_M4 behaviour for those callers.
        url_to_name = url_to_name or {}

        # Tolerate both the resolvelib ``Result`` shape (with ``.mapping``
        # and ``.criteria``) and a bare-dict mapping (pre-T_M3 tests).
        mapping = getattr(result, "mapping", result)
        criteria = getattr(result, "criteria", {}) or {}

        locked: list[LockedRequirement] = []
        direct_merge: dict[tuple, int] = {}
        # The lock has one entry for "pkg" and "pkg[extra]", so its marker has
        # to cover the requirements of both. What a package requires of itself,
        # as "pkg[extra]" does of "pkg", does not say when it is needed.
        information: dict[str, list[Any]] = defaultdict(list)
        index_extras: dict[str, set[str]] = defaultdict(set)
        for identifier, candidate in mapping.items():
            name, extras = self._name_and_extras(identifier, candidate)
            # Separate requirements for pkg[a] and pkg[b] share one lock
            # entry. Direct references are merged by their locator below.
            if (
                extras
                and getattr(candidate, "version", None) is not None
                and identifier not in (direct_refs or {})
            ):
                index_extras[name].update(extras)
            information[name].extend(
                info
                for info in getattr(criteria.get(identifier), "information", None) or ()
                if getattr(getattr(info, "parent", None), "name", None) != name
            )
        for identifier, candidate in mapping.items():
            cand_name, extras_set = self._name_and_extras(identifier, candidate)
            cand_version = getattr(candidate, "version", None)
            if cand_version is None:
                # Skip non-versioned candidates defensively — resolvelib
                # should never produce one but a malformed test fixture
                # would otherwise crash the LockedRequirement constructor.
                continue

            requires_python_marker = _requires_python_to_marker(
                getattr(candidate, "requires_python", None)
            )
            introducing_marker = _introducing_marker_for(information[cand_name])
            marker_string = _combine_markers([requires_python_marker, introducing_marker])

            direct = (direct_refs or {}).get(identifier)
            if direct is not None:
                # Direct reference (VCS / URL / local path): the lock entry
                # records the locator rather than a version + index.
                entry = LockedRequirement(
                    name=cand_name,
                    version=(
                        None if direct.vcs or direct.editable else f"=={cand_version}"
                    ),
                    extras=tuple(sorted(extras_set or ())),
                    markers=marker_string,
                    hashes=tuple(direct.hashes),
                    editable=direct.editable,
                    vcs=(
                        VCSPin(
                            backend=direct.vcs,
                            url=direct.url or "",
                            ref=direct.ref,
                            subdirectory=direct.subdirectory,
                        )
                        if direct.vcs
                        else None
                    ),
                    file=direct.url
                    if (direct.url and not direct.vcs and not direct.path)
                    else None,
                    path=direct.path,
                    subdirectory=direct.subdirectory,
                )
                # Bare-extras twins share the same artefact; merge them
                # into a single lock entry instead of emitting a duplicate.
                merge_key = (
                    cand_name,
                    entry.version,
                    entry.editable,
                    (
                        (
                            entry.vcs.backend,
                            entry.vcs.url,
                            entry.vcs.ref,
                            entry.vcs.subdirectory,
                        )
                        if entry.vcs
                        else None
                    ),
                    entry.file,
                    entry.path,
                    entry.subdirectory,
                )
                prev = direct_merge.get(merge_key)
                if prev is not None:
                    locked[prev] = self._merge_direct_entries(locked[prev], entry)
                else:
                    direct_merge[merge_key] = len(locked)
                    locked.append(entry)
                continue

            # Identical names and versions on different indexes can describe
            # different bytes. Both lock formats must use the selected source.
            source_url = (index_provenance or {}).get(candidate, default_index)
            hashes_iter: set[str] = set()
            files: list[DistributionFile] = []
            manifest = None
            if source_url:
                manifest = (manifests or {}).get((source_url, cand_name))
                if manifest is None:
                    manifest = self._cache.get(source_url, cand_name)
            if source_url and manifest is not None:
                status = getattr(manifest, "project_status", None)
                if (
                    project_statuses is not None
                    and status
                    and status.status in ("archived", "deprecated")
                ):
                    project_statuses[canonicalize_name(cand_name)] = status.status
                for sibling in manifest.candidates:
                    if getattr(sibling, "version", None) != cand_version:
                        continue
                    if cool_down_cutoff and _uploaded_too_recently(
                        sibling, cool_down_cutoff
                    ):
                        continue
                    dist_file = _distribution_file(sibling, source_url, self._session)
                    if dist_file is not None:
                        files.append(dist_file)
                        hashes_iter.update(dist_file.hashes)
                    else:
                        hashes_iter.update(_artifact_hashes(sibling))
            if not hashes_iter:
                hashes_iter.update(_artifact_hashes(candidate))
            hashes_tuple = tuple(sorted(hashes_iter))

            index_value = None
            if source_url and (
                indexed_names is None or canonicalize_name(cand_name) in indexed_names
            ):
                index_value = url_to_name.get(source_url, source_url)

            locked.append(
                LockedRequirement(
                    name=cand_name,
                    version=f"=={cand_version}",
                    extras=tuple(sorted(index_extras.get(cand_name, ()))),
                    markers=marker_string,
                    hashes=hashes_tuple,
                    index=index_value,
                    files=tuple(files),
                )
            )

        return tuple(locked)


# ---------------------------------------------------------------------------
# T_M3 — marker translation helpers (Initiative G Phase 3b)
# ---------------------------------------------------------------------------


def _artifact_hashes(candidate: Any) -> list[str]:
    return sorted(
        f"{h.algo}:{h.value}"
        for h in getattr(candidate, "hashes", frozenset()) or ()
        if getattr(h, "algo", None) and getattr(h, "value", None)
    )


def _distribution_file(
    candidate: Any, index_url: str, session: Any
) -> DistributionFile | None:
    """Describe a cached index file for ``pylock.toml`` (GH-6909).

    Credentials are removed from both URLs so they never reach the
    response file; the parent strips them from ``pylock.toml`` anyway.
    """
    filename = getattr(candidate, "filename", None)
    url = getattr(candidate, "url", None)
    if not filename or not url:
        return None
    hashes = _artifact_hashes(candidate)
    if not hashes:
        from pipenv.utils.sources import Sources

        hashes.append(Sources.hash_artifact(session, url))
    size = getattr(candidate, "size", None)
    upload_time = getattr(candidate, "upload_time", None)
    return DistributionFile(
        name=filename,
        url=extract_url_credentials(url)[0],
        index_url=extract_url_credentials(index_url)[0],
        hashes=tuple(hashes),
        size=size if isinstance(size, int) and not isinstance(size, bool) else None,
        upload_time=(
            upload_time.isoformat() if isinstance(upload_time, datetime) else None
        ),
    )


def _supported_tags(python_full_version: str | None) -> frozenset[tags.Tag]:
    """Return the wheel tags to accept, for the Python in ``[requires]`` if it
    differs from the one running the resolver."""
    version = Version(python_full_version).release[:2] if python_full_version else ()
    if (
        len(version) < 2
        or version == sys.version_info[:2]
        or sys.implementation.name != "cpython"
    ):
        return frozenset(tags.sys_tags())
    interpreter = f"cp{''.join(map(str, version))}"
    return frozenset(tags.cpython_tags(version)) | frozenset(
        tags.compatible_tags(version, interpreter)
    )


def _locked_skipped_direct(direct) -> LockedRequirement:
    """LockedRequirement for a marker-inactive direct reference.

    The entry is kept (with the locator intact, like the pip backend
    does for skipped requirements) but no clone/build is attempted and
    no hashes are recorded.
    """
    if direct.name:
        name = direct.name
    else:
        tail = direct.url.rstrip("/").rsplit("/", 1)[-1].split("#")[0]
        for suffix in sorted(
            (".tar.gz", ".tar.bz2", ".tar", ".zip", ".tgz", ".whl"),
            key=len,
            reverse=True,
        ):
            if tail.lower().endswith(suffix):
                tail = tail[: -len(suffix)]
                break
        name = tail or "direct-reference"
    markers = str(direct.marker) if direct.marker is not None else None
    return LockedRequirement(
        name=name,
        version=None if direct.vcs else "*",
        extras=tuple(sorted(direct.extras)),
        markers=markers,
        hashes=(),
        index=None,
        vcs=(
            VCSPin(
                backend=direct.vcs,
                url=direct.url,
                ref=direct.ref,
                subdirectory=direct.subdirectory,
            )
            if direct.vcs
            else None
        ),
        file=None if direct.vcs or direct.is_path else direct.url,
        path=direct.url if direct.is_path else None,
        editable=direct.editable,
        subdirectory=direct.subdirectory if not direct.vcs else None,
    )


def _locked_skipped_pipfile_entry(name: str, entry: dict) -> LockedRequirement:
    """Build a LockedRequirement straight from a ``skip_resolver`` Pipfile
    entry — the package is never handed to the resolver, matching what
    the pip and uv backends emit for skipped entries (``editable``/``path``
    inclusions, markers kept verbatim, no resolution artifacts)."""
    from pipenv.utils.dependencies import translate_markers

    entry = dict(entry)
    extras = entry.get("extras") or ()
    if isinstance(extras, str):
        extras = tuple(e.strip() for e in extras.split(",") if e.strip())
    translated = translate_markers(entry)
    version = translated.get("version") or entry.get("version") or "*"
    markers = translated.get("markers")
    vcs = next(
        (kind for kind in ("git", "hg", "svn", "bzr") if entry.get(kind)),
        None,
    )
    return LockedRequirement(
        name=name,
        version=version,
        extras=tuple(sorted(extras)),
        markers=markers,
        hashes=(),
        index=None,
        vcs=(
            VCSPin(
                backend=vcs,
                url=entry[vcs],
                ref=entry.get("ref"),
                subdirectory=entry.get("subdirectory"),
            )
            if vcs
            else None
        ),
        path=entry.get("path"),
        file=entry.get("file"),
        editable=bool(entry.get("editable")),
        no_binary=bool(entry.get("no_binary", False)),
        subdirectory=entry.get("subdirectory") if vcs is None else None,
    )


_SPEC_PART_RE = re.compile(r"^(==|!=|>=|<=|>|<|~=|===)\s*(.+)$")


def _requires_python_to_marker(requires_python: str | None) -> str | None:
    """Translate a ``Requires-Python`` specifier-set string into a
    canonical marker string.

    Examples::

        ">=3.10"     → "python_version >= '3.10'"
        ">=3.8,<4"   → "python_version >= '3.8' and python_version < '4'"
        ">=3.8.1"    → "python_full_version >= '3.8.1'"
        ">3.8"       → "python_full_version > '3.8'"
        "<=3.8"      → "python_full_version <= '3.8'"
        "==3.*"      → "python_version >= '3.0' and python_version < '4.0'"
        None / ""    → None
        unparseable  → None  (defensive)

    The emitted clause order follows the source string (pip's
    behaviour), and trailing ``.*`` wildcards on ``==``/``!=`` are
    dropped, matching how pip stringifies these markers.  A major-only
    wildcard keeps its meaning: ``python_version`` is ``3.12``, so it is
    never equal to ``3``.
    """
    from pipenv.utils.markers import _expand_major_wildcard

    if not requires_python:
        return None
    try:
        SpecifierSet(requires_python)
    except (InvalidSpecifier, ValueError):
        return None
    parts: list[str] = []
    chunks = [
        chunk
        for raw in requires_python.split(",")
        for chunk in _expand_major_wildcard(raw.strip())
    ]
    for chunk in chunks:
        m = _SPEC_PART_RE.match(chunk)
        if not m:
            continue
        op, ver = m.groups()
        ver = ver.strip().strip("'").strip('"')
        # Without a wildcard, these operators treat 3.8.0 and 3.8.1 differently
        # for ``3.8``, while ``python_version`` is ``3.8`` on both.
        splits_minor = op in (">", "!=", "<=", "==") and not ver.endswith(".*")
        if op in ("==", "!=") and ver.endswith(".*") and ver.count(".") > 1:
            ver = ver[:-2]
        # ``python_version`` is only ``X.Y``, so a bound that names a micro
        # version must compare against ``python_full_version`` (as the pip
        # backend's ``format_pyversion`` does): ``python_version >= '3.8.1'``
        # is false on every 3.8.x.
        full = splits_minor or ver.count(".") >= 2
        key = "python_full_version" if full else "python_version"
        parts.append(f"{key} {op} '{ver}'")
    if not parts:
        return None
    return " and ".join(parts)


def _introducing_marker_for(criterion_information: Any) -> str | None:
    """OR-combine ``introducing_marker`` strings from every requirement
    that selected the candidate (T_M2 populates the slot on each
    transitive :class:`Requirement`).

    Rationale for the OR-join (with parentheses on each clause):
    a candidate is admitted to the lockfile because *every* introducing
    requirement was active in the resolver's environment.  At install
    time, the candidate is needed if ANY of those requirements is
    active.  The lockfile's ``markers`` clause therefore encodes the
    union of preconditions — a logical ``or``.  Parentheses preserve
    precedence when a downstream consumer AND-merges this with another
    marker clause (e.g. the Requires-Python contribution combined in
    :meth:`_translate_mapping`).

    Empty ``information`` → returns ``None`` (no contribution).  A
    requirement with no marker at all (an unconditional Pipfile entry or
    an unmarked ``Requires-Dist`` line) makes the union always true, so
    it also returns ``None``: the candidate is needed everywhere and the
    conditional parents must not narrow it.  Single non-None marker →
    its string verbatim (no parens — readability over uniformity,
    matches what pip emits).  Duplicates (same marker string from
    multiple parents) are deduplicated, preserving insertion order so
    the output is fixture-stable.
    """
    markers_seen: list[str] = []
    for info in criterion_information or ():
        req = getattr(info, "requirement", None)
        intro = getattr(req, "introducing_marker", None)
        if intro is None:
            # Top-level (Pipfile) requirements carry no ``introducing_marker``
            # — the requirement's own marker IS the lockfile marker pip
            # records for them.
            intro = getattr(req, "marker", None)
        text = str(intro).strip() if intro is not None else ""
        if not text:
            # Unconditional requirement: ``x or True`` is ``True``.
            return None
        if text in markers_seen:
            continue
        markers_seen.append(text)
    if not markers_seen:
        return None
    if len(markers_seen) == 1:
        return markers_seen[0]
    return " or ".join(f"({m})" for m in markers_seen)


_MARKER_CLAUSE_RE = re.compile(
    r"^\(?\s*([A-Za-z_][A-Za-z0-9_.]*)\s*(==|!=|>=|<=|>|<|~=)\s*"
    r"('[^']*'|\"[^\"]*\")\s*\)?\s*$"
)


def _simplify_marker_conjunction(marker: str) -> str:
    """Collapse redundant clauses in a top-level ``and`` marker conjunction.

    Only the simple shape ``a and b and c`` with single comparisons and no
    ``or`` is rewritten: duplicate clauses are dropped, and for each
    marker variable the tightest bound survives (largest lower bound,
    smallest upper bound; ``>=`` preferred over ``>`` and ``<`` over
    ``<=`` on ties). Anything richer is returned unchanged.
    """
    if " or " in marker:
        return marker
    clauses = [c.strip() for c in marker.split(" and ")]
    parsed = []
    for clause in clauses:
        m = _MARKER_CLAUSE_RE.match(clause)
        if m is None:
            return marker
        value = m.group(3)
        parsed.append((m.group(1), m.group(2), value.strip("'\"")))

    uniq = []
    seen = set()
    for item in parsed:
        if item in seen:
            continue
        seen.add(item)
        uniq.append(item)

    drop = set()
    groups: dict[tuple[str, str], list[int]] = {}
    for i, (var, op, _val) in enumerate(uniq):
        if op in (">=", ">"):
            groups.setdefault((var, "lower"), []).append(i)
        elif op in ("<=", "<"):
            groups.setdefault((var, "upper"), []).append(i)
    for (_var, kind), idxs in groups.items():
        if len(idxs) < 2:
            continue
        try:
            vals = [Version(uniq[i][2]) for i in idxs]
        except InvalidVersion:
            continue
        if kind == "lower":
            best = max(
                range(len(idxs)), key=lambda i: (vals[i], uniq[idxs[i]][1] == ">=")
            )
        else:
            best = min(range(len(idxs)), key=lambda i: (vals[i], uniq[idxs[i]][1] == "<"))
        for j in range(len(idxs)):
            if j != best:
                drop.add(idxs[j])

    changed = len(uniq) != len(parsed) or bool(drop)
    if not changed:
        # Nothing was simplified — return the original string untouched
        # so quote style and ordering survive.
        return marker
    return " and ".join(
        f"{uniq[i][0]} {uniq[i][1]} '{uniq[i][2]}'"
        for i in range(len(uniq))
        if i not in drop
    )


def _is_wrapped(marker: str) -> bool:
    """Return ``True`` when one pair of parentheses encloses all of
    ``marker``.

    ``(a) or (b)`` starts with ``(`` and ends with ``)`` but is *not*
    wrapped: its first parenthesis closes before the ``or``.  Quoted
    marker values are skipped so a ``)`` inside a literal is ignored.
    """
    if not (marker.startswith("(") and marker.endswith(")")):
        return False
    depth = 0
    quote = None
    for i, ch in enumerate(marker):
        if quote:
            if ch == quote:
                quote = None
            continue
        if ch in "'\"":
            quote = ch
        elif ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0 and i != len(marker) - 1:
                return False
    return depth == 0


def _combine_markers(parts: Sequence[str | None]) -> str | None:
    """AND-join non-None marker strings.  Returns ``None`` when every
    contribution is ``None`` / empty.

    Single non-None part → that part verbatim (no surrounding
    parens — keeps the simple ``python_version >= '3.10'`` form for the
    common "Requires-Python only" case).  Multiple parts → joined with
    ``" and "`` in the supplied order (caller controls ordering; the
    translator passes Requires-Python first then introducing markers).
    """

    def _paren(part: str) -> str:
        # ``a or b`` must bind tighter than the ``and`` being added,
        # otherwise "a or b and c" silently changes meaning.
        if " or " in part and not _is_wrapped(part):
            return f"({part})"
        return part

    non_none = [p for p in parts if p]
    if not non_none:
        return None
    if len(non_none) == 1:
        return _simplify_marker_conjunction(non_none[0])
    return _simplify_marker_conjunction(" and ".join(_paren(p) for p in non_none))


__all__ = ["PurePythonBackend"]
