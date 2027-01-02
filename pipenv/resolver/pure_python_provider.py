"""Pure-Python ``resolvelib.AbstractProvider`` adapter for the
in-tree resolver backend (Initiative G phase 3).

This module is the third leg of the Phase 3 trio:

* :mod:`pipenv.resolver.pure_python_requirement` — typed
  :class:`Requirement` (T1, shipped at commit ``a5ac1eff``).
* :mod:`pipenv.resolver.pure_python_metadata` — :class:`MetadataFetcher`
  (T2, shipped at commit ``93bc3f74``).
* **This module** — :class:`PurePythonProvider` that consumes both and
  drives ``resolvelib.Resolver`` directly, replacing pip's
  ``PipProvider`` / ``LinkEvaluator`` / ``Wheel`` pipeline.

The class is built up across T3–T7:

* **T3 (this commit)** — :meth:`PurePythonProvider.__init__` +
  :meth:`PurePythonProvider.identify`.
* **T4** — :meth:`PurePythonProvider.find_matches`.
* **T5** — :meth:`PurePythonProvider.get_preference`.
* **T6** — :meth:`PurePythonProvider.is_satisfied_by`.
* **T7** — :meth:`PurePythonProvider.get_dependencies`.

The four un-implemented hot-path methods raise :class:`NotImplementedError`
with the task label (``"T4"`` etc.) so the eventual integration tests
fail loud with a clear pointer at which follow-up task is missing,
rather than silently returning ``None``.

Critical constraint (enforced by Phase 1's pre-commit grep gate):
**this module must not import from patched-pip's internal package.**
The base class :class:`AbstractProvider` comes from
:mod:`pipenv.patched.pip._vendor.resolvelib.providers` — that path is
``_vendor`` (a third-party-vendored dependency of patched pip), not
``_internal`` (pip's own modules), so the gate is satisfied.

See ``docs/dev/initiative-g-phase3-design.md`` §5.3 for the design
brief and ``initiative-g-phase3-plan.md`` T3 for the validation
matrix.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import replace as _dataclass_replace
from datetime import UTC, datetime
from functools import lru_cache
from typing import Any

from pipenv.patched.pip._vendor.packaging.markers import Marker
from pipenv.patched.pip._vendor.packaging.requirements import (
    Requirement as PackagingRequirement,
)
from pipenv.patched.pip._vendor.packaging.specifiers import InvalidSpecifier, SpecifierSet
from pipenv.patched.pip._vendor.packaging.tags import Tag
from pipenv.patched.pip._vendor.packaging.utils import canonicalize_name
from pipenv.patched.pip._vendor.packaging.version import InvalidVersion, Version
from pipenv.patched.pip._vendor.resolvelib.providers import AbstractProvider
from pipenv.resolver.direct_refs import DirectRefError, PreparedDirectRef
from pipenv.resolver.pure_python_requirement import Requirement

__all__ = ["PurePythonProvider", "_SdistEncountered", "_drive_resolver"]


# Wheels for one release share an immutable version across platforms,
# candidate filtering, sorting and backtracking.
_parsed_version = lru_cache(maxsize=4096)(Version)


def _uploaded_too_recently(candidate, cutoff: datetime) -> bool:
    """Match pip's strict cutoff while retaining files without an upload time."""
    uploaded = getattr(candidate, "upload_time", None)
    if uploaded is None:
        return False
    if uploaded.tzinfo is None:
        uploaded = uploaded.replace(tzinfo=UTC)
    return uploaded >= cutoff


def _strip_extra_clauses(marker: Marker) -> Marker | None:
    """Return a copy of ``marker`` with every ``extra == X`` /
    ``extra != X`` clause removed.

    Used by T7's :meth:`PurePythonProvider.get_dependencies` to scrub
    the extras-gating clauses out of a transitive's marker once the
    parent's extras context has already accepted the requirement.
    The remaining clauses (e.g. ``python_version >= '3.11'``,
    ``sys_platform == 'linux'``) stay so the runtime
    :meth:`is_satisfied_by` check still enforces them.

    Returns ``None`` when nothing of substance remains — e.g. the
    input was ``extra == "foo"`` alone, or every clause referenced
    ``extra``.  ``None`` matches the existing
    :attr:`Requirement.marker` shape for the "no runtime marker"
    case.

    Walks :attr:`Marker._markers` — a recursive
    ``list[tuple | str | list]`` structure where tuples are
    ``(Variable, Op, Value)`` comparisons, ``str`` slots are the
    boolean joiners ``"and"`` / ``"or"``, and nested lists are
    parenthesised sub-expressions.  After filtering, dangling
    joiners (a leading ``"and"`` or trailing ``"or"``) are dropped
    so the re-serialised marker string parses cleanly.
    """

    def _is_extra_clause(node: Any) -> bool:
        if not isinstance(node, tuple) or len(node) != 3:
            return False
        lhs, _op, rhs = node
        lhs_name = getattr(lhs, "value", None)
        rhs_name = getattr(rhs, "value", None)
        return lhs_name == "extra" or rhs_name == "extra"

    def _walk(markers: list[Any]) -> list[Any]:
        out: list[Any] = []
        for node in markers:
            if isinstance(node, list):
                sub = _walk(node)
                if sub:
                    out.append(sub)
            elif isinstance(node, tuple):
                if _is_extra_clause(node):
                    continue
                out.append(node)
            else:
                # Boolean joiner string ("and" / "or") — keep for now;
                # tidy up dangling joiners below.
                out.append(node)
        # Drop a leading / trailing joiner left behind by a stripped
        # clause at the edge of the list.
        while out and isinstance(out[0], str):
            out.pop(0)
        while out and isinstance(out[-1], str):
            out.pop()
        # Collapse runs of consecutive joiner strings (can happen when
        # both sides of an ``and``/``or`` were stripped) — keep the
        # first.  This is rare; most stripped clauses sit at one end.
        cleaned: list[Any] = []
        prev_joiner = False
        for node in out:
            is_joiner = isinstance(node, str)
            if is_joiner and prev_joiner:
                continue
            cleaned.append(node)
            prev_joiner = is_joiner
        return cleaned

    stripped = _walk(marker._markers)
    if not stripped:
        return None
    # Re-serialise and re-parse so the returned object is a fresh
    # :class:`Marker` whose internal state is consistent with its
    # string form (consumers like the lockfile emitter rely on
    # ``str(marker)`` matching the parsed structure).
    from pipenv.patched.pip._vendor.packaging.markers import _format_marker

    try:
        return Marker(_format_marker(stripped))
    except Exception:  # noqa: BLE001
        # Defensive: a malformed re-serialisation falls back to None
        # (no runtime marker) — pip's stance on unparseable markers
        # is the same.
        return None


class _SdistEncountered(Exception):
    """DEPRECATED (Phase 3b T_S3).  Phase 3a's fail-loud sdist signal.

    Phase 3b builds sdists transparently via T_S1 (PEP 517 METADATA
    extraction in :mod:`pipenv.resolver.pure_python_sdist`) and T_S2
    (the routing branch in :meth:`MetadataFetcher.fetch_metadata`),
    so this exception is no longer raised from production code.

    The class is preserved as an importable symbol for back-compat
    with external test suites that referenced the Phase 3a contract;
    the constructor still accepts a candidate and records it on
    :attr:`candidate` so a legacy caller that constructs (but does
    not re-raise) the exception keeps working.

    History (for the audit trail): in Phase 3a, per the design Q-A
    sign-off 2026-05-12, :meth:`PurePythonProvider.get_dependencies`
    raised this when handed a non-wheel candidate and T9's
    :class:`PurePythonBackend.resolve` translated it into a
    structured :class:`InternalError` response.  The Phase 3b T_S3
    work (commit landing this docstring) removed both the raise site
    and the corresponding handler.
    """

    def __init__(self, candidate: Any) -> None:
        # Stored as attribute so T9's catch site can read it back
        # without parsing the exception message.
        self.candidate = candidate
        # Message shape mirrors the design §7 Q-A example: name +
        # version is the minimum context a user needs to find the
        # offending Pipfile entry / transitive parent chain.
        name = getattr(candidate, "name", "<unknown>")
        version = getattr(candidate, "version", "<unknown>")
        super().__init__(f"sdist-only candidate {name} {version!r}")


# Identifier shape — matches the design §5.3 contract: a 2-tuple of
# ``(canonical_name, frozenset(extras))``.  Pinned here as a documented
# alias so T4 / T5 (which consume the identifier from
# ``resolvelib.Resolver`` callbacks) reference the same shape without
# re-declaring it.
Identifier = tuple[str, frozenset[str]]


class PurePythonProvider(AbstractProvider):
    """``resolvelib.AbstractProvider`` over :class:`Requirement` +
    :class:`pipenv.resolver.candidate.Candidate`.

    Phase 3 design §5.3.  The constructor takes the four collaborators
    the hot-path methods (T4–T7) need:

    * ``cache`` — :class:`pipenv.resolver.manifest_cache.ParsedManifestCache`
      (or any object exposing the same ``.get(index_url, name)`` shape).
      T4's :meth:`find_matches` reads candidate lists from here.
    * ``fetcher`` — :class:`pipenv.resolver.fetcher.ParallelFetcher`.
      T4 calls ``.populate([(index_url, name)])`` on cache miss.
    * ``metadata_fetcher`` — :class:`pipenv.resolver.pure_python_metadata.MetadataFetcher`.
      T7's :meth:`get_dependencies` invokes ``.fetch_metadata(candidate)``
      to retrieve ``Requires-Dist`` for wheel candidates.
    * ``target_env`` — a mapping of marker-variable → value (e.g.
      ``{"python_version": "3.12", "sys_platform": "linux"}``).  T6 +
      T7 use this to evaluate :class:`Marker` objects.

    All four are stored verbatim; this class does not own their
    lifecycle.  Tests pass plain sentinels for the cache / fetcher /
    metadata_fetcher when only T3's behaviour is under test.

    Why kwargs-only
    ---------------
    The ``__init__`` signature is ``*, cache, fetcher, metadata_fetcher,
    target_env`` — keyword-only — so that adding a new collaborator in
    Phase 4 (e.g. an ``index_url`` resolver) doesn't break the call
    sites in T8's smoke test and T9's backend.  All four call sites
    pass the args by name today.
    """

    def __init__(
        self,
        *,
        cache: Any,
        fetcher: Any,
        metadata_fetcher: Any,
        target_env: Any,
        index_urls: Sequence[str] = ("https://pypi.org/simple",),
        restricted_indexes: Mapping[str, tuple[str, ...]] | None = None,
        allow_prereleases: bool = False,
        cool_down_cutoff: datetime | None = None,
        # Wheel tags the target interpreter can install; ``None`` skips the check.
        supported_tags: frozenset[Tag] | None = None,
        constraints: Mapping[str, Requirement] | None = None,
        direct_refs: dict[Identifier, PreparedDirectRef] | None = None,
        # Called with ``(parsed_requirement, parent_name)`` for each
        # direct reference found in a Requires-Dist; returns the prepared
        # candidate + metadata.  Injected by the backend (it owns the
        # session / network); ``None`` means transitive direct references
        # are unsupported and raise :class:`DirectRefError`.
        direct_prepare: Any = None,
    ) -> None:
        # ``Any`` rather than concrete types so unit tests can pass
        # plain object sentinels for the fields T3 doesn't touch.  T4–T7
        # tighten types as they consume each collaborator — at which
        # point a static checker will catch a wrong shape at that call
        # site, not here.
        self._cache = cache
        self._fetcher = fetcher
        self._metadata_fetcher = metadata_fetcher
        self._target_env = target_env
        self._constraints = dict(constraints or {})
        # T4: ``index_urls`` is the list of simple-API index URLs to
        # consult for candidates.  Stored as a tuple so the provider
        # can't mutate it mid-resolve (frozen-by-convention).  Order
        # matters — earlier indexes win on duplicate ``(name, version,
        # filename)`` keys (mirrors pip's --index-url precedence).
        self._index_urls: tuple[str, ...] = tuple(index_urls)
        self._restricted_indexes = restricted_indexes or {}
        # T4: ``allow_prereleases`` flips the default
        # ``SpecifierSet.contains(prereleases=...)`` flag.  When
        # ``False`` (default), prereleases are admitted only when the
        # specifier itself opts in (e.g. ``>=2.0a1``) — same semantics
        # as pip's ``--pre``.
        self._allow_prereleases: bool = bool(allow_prereleases)
        self._cool_down_cutoff = cool_down_cutoff
        self._supported_tags = supported_tags
        # T_PARITY_REAL extras-work follow-up (2026-05-13): track
        # conflict-promotion state across :meth:`narrow_requirement_selection`
        # calls.  Mirrors pip's ``_conflict_counts`` /
        # ``_conflict_promoted`` pair in
        # ``pipenv/patched/pip/_internal/resolution/resolvelib/provider.py``.
        # Without these, ``get_preference``'s ``backtrack_causes``-only
        # signal is too local — by the time a high-conflict identifier
        # gets enough backtrack causes to register, the resolver has
        # already pinned a wide unconflicted layer that has to be
        # rolled back.  ``narrow_requirement_selection`` provides the
        # eager promote-on-first-conflict path.
        from collections import defaultdict

        self._conflict_counts: dict[Identifier, int] = defaultdict(int)
        self._conflict_promoted: set[Identifier] = set()
        # Direct references (VCS/URL/local path).  Direct candidates
        # bypass the index entirely — they are prepared upstream (VCS
        # clone + PEP 517 metadata build) by the backend and handed in
        # here.  Transitive direct references discovered inside a
        # package's Requires-Dist are prepared lazily through
        # ``direct_prepare`` and registered the same way.  The caller's
        # dict is kept by reference so transitive direct references
        # discovered during resolution are visible to the translator
        # (it reads the same object to emit ``git``/``file``/``path``
        # entries for every direct reference in the graph).
        self._direct_refs: dict[Identifier, PreparedDirectRef] = (
            direct_refs if direct_refs is not None else {}
        )
        self._direct_by_candidate: dict[Any, PreparedDirectRef] = {}
        for prep in list(self._direct_refs.values()):
            # Register bare twins for extras-carrying direct refs.  Note
            # that ``_register_direct`` also handles bare candidates;
            # the shared dict keeps the caller's copy consistent.
            self._register_direct(prep)
        self._direct_prepare = direct_prepare
        # index provenance: candidate -> index URL that served it (set in
        # ``_collect_cached_candidates``; first index wins when the same
        # artefact is served by several indexes).
        self._provenance: dict[Any, str] = {}
        # Keep the exact index listings used by this resolve. Another process
        # can clear or replace the disk cache before the lock is written.
        self._manifests: dict[tuple[str, str], Any] = {}
        # Per-resolve snapshot of parsed manifest candidates, keyed by
        # project name.  ``find_matches`` runs for the same identifier on
        # every backtracking round; re-reading and re-parsing the on-disk
        # manifest each time dominated large resolves.  Only non-empty
        # reads are memoized so a miss still dispatches ``populate``.
        self._cached_candidates: dict[str, list[Any]] = {}
        # ``find_matches`` results keyed by everything the filters read
        # (see :meth:`_find_matches_key`).  While backtracking out of a
        # conflict resolvelib repeats the same unsatisfiable query
        # thousands of times; pip's ``PackageFinder.find_best_candidate``
        # is ``lru_cache``-d for the same reason.
        self._find_matches_memo: dict[tuple, tuple[Any, ...]] = {}
        # Backtracking expands the same artifact repeatedly.  Its metadata
        # and the target marker environment are fixed for this resolve, so
        # keep the parsed dependency set keyed by artifact and extras.
        self._dependencies_memo: dict[tuple, tuple[Requirement, ...]] = {}

    # ------------------------------------------------------------------
    # T3 — identify
    # ------------------------------------------------------------------

    def identify(self, requirement_or_candidate: Any) -> Identifier:
        """Group-key for ``resolvelib``: ``(canonical_name, frozenset(extras))``.

        Accepts both :class:`Requirement` and
        :class:`pipenv.resolver.candidate.Candidate` instances.  Two
        graph elements with the same identifier are merged into the
        same group by ``resolvelib`` — different extras are different
        groups by design (e.g. ``django`` vs ``django[argon2]``).

        Implementation note
        -------------------
        We branch on ``isinstance(req_or_cand, Requirement)`` for the
        :class:`Requirement` path so static checkers see the type
        narrowing on ``.extras``.  The :class:`Candidate` path uses
        ``getattr(..., "extras", frozenset())`` — duck-typing over
        ``.name`` and ``.extras`` rather than importing ``Candidate``
        directly.  That keeps this module's import graph one node
        smaller and dodges any future circular if T9's backend wants
        to hand the provider a :class:`Candidate` subclass.

        Both branches return a 2-tuple whose second element is a
        :class:`frozenset` — never ``None``, never a ``list`` — so
        ``hash(identifier)`` works unconditionally and the
        ``resolvelib`` invariant "identifiers are hashable" holds.

        The ``name`` field is already PEP-503-canonical on
        :class:`Requirement` (T1's ``from_pipfile_entry`` runs
        ``canonicalize_name``).  :class:`Candidate.name` is documented
        as canonical too (caller's responsibility, see the
        ``Candidate`` field docstring) — we don't re-canonicalise.
        """
        if isinstance(requirement_or_candidate, Requirement):
            return (
                requirement_or_candidate.name,
                requirement_or_candidate.extras,
            )

        # Candidate (or any duck-type with ``.name`` / ``.extras``).
        # ``.extras`` defaults to ``frozenset()`` if missing — survives
        # against pre-T3 ``Candidate`` instances that pre-date the
        # field addition (defensive: ``Candidate`` itself defaults to
        # ``frozenset()`` via ``field(default_factory=frozenset)`` so
        # this fallback should never fire in practice).
        name: str = requirement_or_candidate.name
        extras: frozenset[str] = getattr(requirement_or_candidate, "extras", frozenset())
        return (name, extras)

    # ------------------------------------------------------------------
    # T4 — find_matches
    # ------------------------------------------------------------------

    def find_matches(
        self,
        identifier: Identifier,
        requirements: Mapping[Identifier, Iterable[Requirement]],
        incompatibilities: Mapping[Identifier, Iterable[Any]],
    ) -> list[Any]:
        """Return compatible :class:`Candidate`\\ s ordered
        highest-version-first.

        Owned by T4 — the hot path of resolution.  Reads candidate lists
        from :class:`pipenv.resolver.manifest_cache.ParsedManifestCache`
        for each configured index URL, filters them against the merged
        constraints carried in ``requirements`` (specifier intersection)
        and the rejected-set in ``incompatibilities``, applies the
        candidate's own ``requires_python`` gate against
        :meth:`_target_python`, and returns the
        filtered list sorted by :class:`packaging.version.Version`
        descending.

        Algorithm
        ---------
        1. Unpack ``(name, _extras)`` from ``identifier``.
        2. Materialise ``requirements[identifier]`` (an iterator —
           consume eagerly because resolvelib hands us a one-shot view).
        3. Pull cached candidates for ``(index_url, name)`` from every
           configured index.  Concatenate non-``None`` results.
        4. If every index missed, dispatch a single
           :meth:`fetcher.populate` for the package — single round-trip
           per index — and re-read the cache.  Still missing on every
           index → return ``[]`` (no candidates available; caller will
           treat as a resolution dead-end rather than this method
           raising).
        5. Deduplicate by ``(name, version, filename)``.  Same artifact
           served by mirror indexes shouldn't be doubled.
        6. Build the rejected-version-by-identity tuple set for
           ``incompatibilities[identifier]``.
        7. Filter:
           * every ``req.specifier.contains(version, prereleases=...)``
             holds across all ``reqs``;
           * the candidate's identity tuple is not in ``rejected``;
           * the candidate's ``requires_python`` (if non-empty) admits
             :meth:`_target_python`.
        8. Sort by :class:`packaging.version.Version` descending.

        sdist / wheel handling
        ----------------------
        Per the Phase 3 design (Q-A) ``find_matches`` returns sdists
        AND wheels — the sdist-only signal triggers later inside
        :meth:`get_dependencies` (T7) when the resolver actually tries
        to expand a transitive's deps.  Q-F's top-level pre-check
        (T9) is a separate concern and runs in
        :class:`PurePythonBackend.resolve` before this method is
        invoked.  Returning all artifacts here keeps the layering
        clean.

        Apply source restrictions before candidate deduplication, including
        on a warm cache populated by an earlier category.
        """
        name, _extras = identifier
        reqs: list[Requirement] = list(requirements.get(identifier, []))
        if constraint := self._constraints.get(name):
            reqs.append(constraint)

        direct = self._direct_refs.get(identifier)
        if direct is not None:
            return self._filter_direct_matches(
                direct, identifier, reqs, incompatibilities
            )

        # Step 3-4: read cache; on full miss, dispatch populate then
        # re-read.  We use a tiny private helper because the same shape
        # runs twice.
        cached = self._collect_cached_candidates(name)
        if not cached:
            populate = getattr(self._fetcher, "populate", None)
            if populate is not None:
                populate([(idx, name) for idx in self._indexes_for(name)])
            cached = self._collect_cached_candidates(name)
        if not cached:
            return []

        # Rejected set, keyed on ``(name, version, filename)`` so an
        # incompatibility from a different cache copy still matches by
        # identity tuple.  Built before the memo lookup because it is
        # part of the key.
        rejected: frozenset[tuple[str, str, str]] = frozenset(
            (c.name, c.version, c.filename) for c in incompatibilities.get(identifier, [])
        )

        memo_key = self._find_matches_key(identifier, reqs, rejected)
        memo = self._find_matches_memo.get(memo_key)
        if memo is not None:
            return list(memo)

        # Step 5: dedup on ``(name, version, filename)`` — same wheel
        # served by mirror indexes is a single artifact.
        seen: set[tuple[str, str, str]] = set()
        unique: list[Any] = []
        for cand in cached:
            # A newly uploaded wheel must not hide an older sdist.
            if self._cool_down_cutoff and _uploaded_too_recently(
                cand, self._cool_down_cutoff
            ):
                continue
            key = (cand.name, cand.version, cand.filename)
            if key in seen:
                continue
            seen.add(key)
            unique.append(cand)

        unique = self._drop_unusable_wheels(unique, reqs)

        # Step 5b: per-version sdist suppression.  When a release has a
        # wheel anywhere in the cache (even if that wheel later gets
        # rejected by ``rejected`` / requires_python / yanked filters),
        # the sdist is not a useful alternative — it's the same package,
        # same metadata, and would produce the same downstream conflict
        # at the cost of a PEP 517 build.  Pip's ``PackageFinder``
        # publishes one canonical Link per version (wheel preferred);
        # we mirror that here by dropping sdists whose version has a
        # wheel companion BEFORE the reject/satisfies filtering, so
        # backtracking past the wheel doesn't rediscover the sdist.
        # Bench fixture trigger: ``sentry-protos`` / ``grpcio-status``
        # exploding into dozens of sdist builds during backtracking.
        wheel_versions_in_cache = {c.version for c in unique if c.is_wheel}
        unique = [
            c for c in unique if c.is_wheel or c.version not in wheel_versions_in_cache
        ]

        # Step 7: filter.  Two-pass prerelease policy mirrors pip's
        # ``get_applicable_candidates``
        # (``pipenv/patched/pip/_internal/index/package_finder.py``):
        # the strict pass rejects every prerelease unconditionally; if
        # it yields zero candidates AND ``_allow_prereleases`` isn't
        # set, the PEP-440 fallback pass re-runs with prereleases
        # admitted.  See :meth:`_candidate_satisfies_requirements` for
        # the per-spec ``prereleases`` handling and the rationale for
        # not using the broken ``prereleases=None`` per-item shape.
        target_python = self._target_python()

        def _filter_pass(strict_prereleases: bool) -> list[Any]:
            out: list[Any] = []
            # All wheels for a release share the version predicate. Rebuild
            # this memo for the relaxed pass and keep file checks below.
            matches_version: dict[str, bool] = {}
            for cand in unique:
                if cand.version not in matches_version:
                    matches_version[cand.version] = (
                        self._candidate_satisfies_requirements(
                            cand, reqs, strict_prereleases=strict_prereleases
                        )
                    )
                if not matches_version[cand.version]:
                    continue
                if not self._candidate_requires_python_ok(cand, target_python):
                    continue
                if self._candidate_is_skippable_yanked(cand, reqs):
                    continue
                out.append(cand)
            return out

        def _not_rejected(cands: list[Any]) -> list[Any]:
            return [c for c in cands if (c.name, c.version, c.filename) not in rejected]

        stable = _filter_pass(strict_prereleases=True)
        filtered = _not_rejected(stable)
        # PEP-440 fallback: no stables matched, admit prereleases.  Stables
        # that only a conflict ruled out still count as matched: running out
        # of them is an error to report, not an opt-in to prereleases.
        if (
            not filtered
            and not self._allow_prereleases
            and (not stable or any(req.specifier.prereleases for req in reqs))
        ):
            filtered = _not_rejected(_filter_pass(strict_prereleases=False))

        # Step 8: sort by ``(Version, is_wheel)`` descending.  Highest
        # version wins; within a version, wheel beats sdist
        # (``True > False`` and ``reverse=True`` lifts wheels above
        # sdists at the same version).  Mirrors pip's
        # ``PackageFinder._sort_links_by_priority`` behaviour: when an
        # artifact exists as both a wheel and an sdist at the same
        # release, the wheel is the canonical pick — picking the sdist
        # forces a PEP 517 build for nothing and (worse) can break
        # resolution when the sdist's build backend isn't installable
        # (see ``python3-saml 1.16.0`` / ``redis-py-cluster 2.1.3`` on
        # the bench fixture, both wheel-available but pure-python was
        # silently routing to the sdist build path).
        #
        # ``InvalidVersion`` is surfaced as a parse error rather than
        # silently sorting last — an unparseable version in the cache
        # is a bug upstream (PEP 691 parser should have rejected it)
        # and we want loud failure here.
        filtered.sort(
            key=lambda c: (_parsed_version(c.version), bool(c.is_wheel)),
            reverse=True,
        )

        # Step 9: propagate the identifier's extras onto each candidate.
        # The PEP 691 simple-API doesn't report ``provides_extras``, so
        # the cache's :class:`Candidate.extras` always parses as
        # ``frozenset()``.  Pip's :class:`ExtrasCandidate` wraps a base
        # candidate with the requested extras so that
        # :meth:`get_dependencies` can iterate marker-gated
        # ``Requires-Dist`` entries against the right
        # ``extra=<name>`` context (see
        # ``pipenv/patched/pip/_internal/resolution/resolvelib/candidates.py``).
        # Our pure-python analog: when the resolvelib identifier carries
        # extras (the user wrote ``pkg = { extras = [...], ... }`` or a
        # transitive issued ``pkg[extras]``), clone the filtered
        # candidates so ``candidate.extras`` matches the identifier.
        # T7's :meth:`get_dependencies` reads ``candidate.extras`` as
        # ``parent_extras`` and feeds it into
        # :meth:`_marker_active_for_extras`; without this step the
        # ``extra == "<name>"`` marker on the transitive line
        # (e.g. ``psycopg-binary; extra == "binary"`` on
        # ``psycopg[binary]``) evaluates False under ``extra=""`` and
        # the transitive silently disappears from the lockfile.
        # T_PARITY_REAL bench trigger: project 01 (``django`` +
        # ``psycopg[binary]``) — pp's lock was missing
        # ``psycopg-binary``.
        if _extras:
            expanded = []
            for cand in filtered:
                clone = _dataclass_replace(cand, extras=_extras)
                if cand in self._provenance:
                    self._provenance[clone] = self._provenance[cand]
                expanded.append(clone)
            filtered = expanded
        self._find_matches_memo[memo_key] = tuple(filtered)
        return filtered

    # -- T4 helpers -----------------------------------------------------

    @staticmethod
    def _find_matches_key(
        identifier: Identifier,
        reqs: Sequence[Requirement],
        rejected: frozenset[tuple[str, str, str]],
    ) -> tuple:
        """Memo key for :meth:`find_matches`.

        Covers every input the filter steps read: the identifier
        (name + extras), each requirement's specifier and its
        prerelease opt-in (order-insensitive — every requirement must
        be satisfied, and the yanked check is an any-``==`` test), and
        the rejected ``(name, version, filename)`` set.  The cached
        candidates, ``target_env`` and ``allow_prereleases`` are fixed
        for the provider's lifetime.
        """
        spec_key = frozenset(req.match_key for req in reqs)
        return (identifier, spec_key, rejected)

    def _drop_unusable_wheels(
        self, candidates: list[Any], reqs: Sequence[Requirement]
    ) -> list[Any]:
        """Drop wheels built for another platform or interpreter.

        A release with nothing else to install must not be locked, and the
        dependencies must come from a wheel that ``sync`` can install.

        If the release also has an sdist that can be installed, it stays
        installable.  Its wheels are kept as the metadata source then, so
        locking does not start a build.
        """
        supported = self._supported_tags
        if supported is None:
            return candidates
        target_python = self._target_python()

        def fits(cand: Any) -> bool:
            return cand.wheel_tags is None or not supported.isdisjoint(cand.wheel_tags)

        def eligible(cand: Any) -> bool:
            return self._candidate_requires_python_ok(
                cand, target_python
            ) and not self._candidate_is_skippable_yanked(cand, reqs)

        installable = [c for c in candidates if fits(c) and eligible(c)]
        with_wheel = {c.version for c in installable if c.is_wheel}
        with_sdist = {c.version for c in installable if not c.is_wheel}
        metadata_only = with_sdist - with_wheel
        return [
            c
            for c in candidates
            if fits(c) or (c.version in metadata_only and eligible(c))
        ]

    def _indexes_for(self, name):
        return self._restricted_indexes.get(name, self._index_urls)

    def _collect_cached_candidates(self, name: str) -> list[Any]:
        """Walk the allowed index URLs, concatenating non-empty
        cache hits.  Returns ``[]`` when every index misses."""
        memo = self._cached_candidates.get(name)
        if memo is not None:
            return memo
        out: list[Any] = []
        for index_url in self._indexes_for(name):
            manifest = self._cache.get(index_url, name)
            if manifest is None:
                continue
            self._manifests[index_url, name] = manifest
            # The translator defaults to the first index. A package pin
            # can select a different source even with one default URL.
            if self._index_urls != (index_url,):
                for cand in manifest.candidates:
                    self._provenance.setdefault(cand, index_url)
            # ``manifest.candidates`` is a tuple per
            # :class:`CachedManifest`; extend rather than append.
            out.extend(manifest.candidates)
        if out:
            self._cached_candidates[name] = out
        return out

    def _candidate_satisfies_requirements(
        self,
        candidate: Any,
        reqs: Sequence[Requirement],
        *,
        strict_prereleases: bool = True,
    ) -> bool:
        """Return ``True`` iff the candidate version satisfies every
        ``req.specifier`` in ``reqs``.

        An empty ``reqs`` is treated as "any version is acceptable" —
        ``resolvelib`` can legitimately call ``find_matches`` with no
        requirements registered for the identifier yet (the identifier
        is in the graph but every constraint has already been pruned).

        Prerelease policy: ``_allow_prereleases`` (the ``--pre`` flag
        analog) or ``specifier.prereleases is True`` (the specifier
        itself opts in, e.g. ``>=2.0a1``) admits prereleases for that
        requirement.  Otherwise, ``strict_prereleases`` decides:

        * ``True`` (default, the first :meth:`find_matches` pass) —
          pass ``prereleases=False`` to :meth:`SpecifierSet.contains`,
          which strictly rejects every prerelease.  This mirrors pip's
          ``get_applicable_candidates`` first pass.

        * ``False`` (the PEP-440 fallback pass) — pass
          ``prereleases=True`` so prereleases are admitted when the
          strict pass yielded nothing.

        Why we don't use ``prereleases=None``
        -------------------------------------
        ``SpecifierSet.contains(v, prereleases=None)`` is implemented
        via :meth:`SpecifierSet.filter` over a SINGLE-element iterable.
        The filter then applies PEP-440's "no final release matched,
        so accept prereleases" fallback on that one-element list and
        admits the prerelease unconditionally.  Pip avoids this trap
        by calling ``specifier.filter()`` over the FULL candidate list
        at once (see
        ``pipenv/patched/pip/_internal/index/package_finder.py``
        ``get_applicable_candidates``), where the fallback only
        triggers when zero stables matched.  Our per-candidate shape
        can't replicate that semantics with ``prereleases=None`` —
        the two-pass scheme in :meth:`find_matches` is the equivalent.
        Bench fixture trigger: ``billiard 4.3.0rc1``,
        ``hiredis 3.4.0.dev0``, ``sentry-sdk 3.0.0a7`` all admitted
        under transitive ``>=X`` constraints when pip picked the
        stable below.
        """
        try:
            version_obj = _parsed_version(candidate.version)
        except InvalidVersion:
            # Same loud-failure rationale as the sort step — the cache
            # should never carry an unparseable version.
            return False
        for req in reqs:
            spec = req.specifier
            prereleases: bool
            if self._allow_prereleases or spec.prereleases:
                prereleases = True
            elif strict_prereleases:
                prereleases = False
            else:
                prereleases = True
            if not spec.contains(version_obj, prereleases=prereleases):
                return False
        return True

    def _target_python(self) -> str | None:
        """Return the Python release that ``requires_python`` is checked
        against, or ``None`` when the target environment names none.

        ``python_version`` is only ``X.Y``, which a specifier reads as
        ``X.Y.0``, so ``python_full_version`` is preferred.  Like pip, drop
        a prerelease suffix: Python ``3.16.0a3`` satisfies ``>=3.16``.
        """
        if not isinstance(self._target_env, Mapping):
            return None
        full_version = self._target_env.get("python_full_version")
        if full_version:
            try:
                # A CPython source build reports e.g. ``3.16.0a3+``.
                return _parsed_version(full_version.removesuffix("+")).base_version
            except InvalidVersion:
                pass
        return self._target_env.get("python_version")

    def _candidate_requires_python_ok(
        self,
        candidate: Any,
        target_python: str | None,
    ) -> bool:
        """Return ``True`` iff the candidate's ``requires_python``
        admits ``target_python``.

        ``requires_python`` of ``None`` / empty string is treated as
        "no constraint" and accepted.  ``target_python`` of ``None``
        (no marker info available) is also treated as accept — the
        caller can pin a stricter ``target_env`` if it cares.

        An unparseable ``requires_python`` falls through to accept
        rather than silently dropping the candidate — mirrors pip's
        :func:`evaluate_link` behaviour (an index with a malformed
        ``requires-python`` advertisement shouldn't make the package
        invisible).
        """
        requires_python = getattr(candidate, "requires_python", None)
        if not requires_python:
            return True
        if not target_python:
            return True
        return self._supports_python(requires_python, target_python)

    @staticmethod
    @lru_cache(maxsize=1024)
    def _supports_python(requires_python: str, target_python: str) -> bool:
        try:
            spec = SpecifierSet(requires_python)
        except InvalidSpecifier:
            return True
        # ``requires-python`` SpecifierSets typically aren't marked
        # ``prereleases=True`` even though Python prereleases (e.g.
        # ``3.13.0a1``) routinely appear as ``target_python``.  Pass
        # ``prereleases=True`` here so an alpha Python isn't silently
        # dropped — pip does the same.
        try:
            return spec.contains(target_python, prereleases=True)
        except InvalidVersion:
            return True

    def _candidate_is_skippable_yanked(
        self,
        candidate: Any,
        reqs: Sequence[Requirement],
    ) -> bool:
        """Return ``True`` for a yanked candidate that should be filtered out.

        PEP 592: a yanked release is excluded from automatic selection.
        Clients SHOULD only install yanked files when the user explicitly
        pins to that exact version — i.e. at least one ``Requirement``
        carries an ``==<exact version>`` specifier matching the
        candidate's version.

        Mirrors pip's behaviour
        (:meth:`pip._internal.index.collector.LinkCollector` filters
        yanked links unless the requirement is an exact-version pin).

        Returns ``False`` for non-yanked candidates (no skipping needed).
        Returns ``False`` for yanked candidates that *are* explicitly
        pinned (the user opted in).  Returns ``True`` only when a
        yanked candidate would be picked unintentionally.
        """
        if not getattr(candidate, "yanked", False):
            return False
        try:
            cand_ver = _parsed_version(candidate.version)
        except InvalidVersion:
            # Unparseable version — defer to the version-sort step's
            # loud-failure path; don't second-guess here.
            return False
        for req in reqs:
            for spec in req.specifier:
                if spec.operator != "==":
                    continue
                try:
                    if Version(spec.version) == cand_ver:
                        return False
                except InvalidVersion:
                    continue
        return True

    def _filter_direct_matches(
        self,
        direct: PreparedDirectRef,
        identifier: Identifier,
        reqs: Sequence[Requirement],
        incompatibilities: Mapping[Identifier, Iterable[Any]],
    ) -> list[Any]:
        """Filter a prepared direct-ref candidate (no index lookup).

        Applies the same requires-python gate and rejection list as the
        index path; the (empty) specifier on direct requirements is
        always satisfied.
        """
        candidate = direct.candidate
        rejected = {
            (c.name, c.version, c.filename) for c in incompatibilities.get(identifier, ())
        }
        if (candidate.name, candidate.version, candidate.filename) in rejected:
            return []
        target_python = self._target_python()
        if not self._candidate_requires_python_ok(candidate, target_python):
            return []
        return [candidate]

    def _register_direct(self, direct: PreparedDirectRef) -> None:
        """Register a direct reference so the resolver can resolve and
        lock it without any index lookup.

        Direct references with extras ALSO register a bare twin — the
        same artefact with ``extras=frozenset()`` — mirroring pip's
        ``ExtrasCandidate`` wrapping: the tie-down requirement pinning
        the bare ``(name, frozenset())`` identifier to the direct
        candidate's exact version needs a candidate to resolve against,
        otherwise resolution backtracks into index lookups that fail.
        Both identifiers produce lock entries; the lock emitter merges
        entries that share a name, so the twin never produces a
        duplicate line in the lock file.
        """
        self._direct_refs[(direct.name, frozenset(direct.extras))] = direct
        self._direct_by_candidate[direct.candidate] = direct
        if direct.extras:
            bare_direct = _dataclass_replace(
                direct,
                candidate=_dataclass_replace(direct.candidate, extras=frozenset()),
                extras=frozenset(),
            )
            if (bare_direct.name, frozenset()) not in self._direct_refs:
                self._direct_refs[(bare_direct.name, frozenset())] = bare_direct
            self._direct_by_candidate[bare_direct.candidate] = bare_direct

    # ------------------------------------------------------------------
    # T5 — get_preference (Q-C strict mirror of pip's tuple shape)
    # ------------------------------------------------------------------

    def get_preference(
        self,
        identifier: Identifier,
        resolutions: Mapping[Identifier, Any],
        candidates: Mapping[Identifier, Iterable[Any]],
        information: Mapping[Identifier, Iterable[Any]],
        backtrack_causes: Sequence[Any],
    ) -> tuple:
        """Return a sort key driving ``resolvelib``'s ordering — strict
        mirror of pip's ``get_preference`` per Initiative G Phase 3 Q-C.

        Source (side-by-side audit reference)
        -------------------------------------
        pip's canonical implementation lives at
        ``pipenv/patched/pip/_internal/resolution/resolvelib/provider.py``
        in ``PipProvider.get_preference`` (around line 176 — the line
        number drifts with pip-vendor updates).  The pip tuple in
        ``return``-order at the time of writing (low = preferred):

        1. ``not conflict_promoted`` — identifiers that have repeatedly
           caused conflicts get promoted to the front via the separate
           ``narrow_requirement_selection`` callback.
        2. ``not direct`` — ``ExplicitRequirement`` (URL-direct) entries.
        3. ``not pinned`` — ``==<version>`` with no wildcard.
        4. ``not upper_bounded`` — ``<``, ``<=``, ``~=``, ``==<ver>.*``.
        5. ``requested_order`` — integer rank of the identifier in
           ``_user_requested`` (``math.inf`` when not user-requested).
        6. ``not unfree`` — has at least one operator.
        7. ``identifier`` — lexicographic tie-breaker.

        Our mirror — Q-C and the design §5.3 summary
        --------------------------------------------
        We render the four leading axes called out in the plan T5
        validation matrix.  See the parity-divergence bullet on the
        T5 plan entry for the components we deliberately do NOT
        mirror today (and why):

        * ``not conflict_promoted`` — derived directly from
          ``backtrack_causes`` here, NOT from a separate promoted-set
          maintained by ``narrow_requirement_selection``.  We don't
          ship ``narrow_requirement_selection`` in Phase 3, so the
          backtrack count is the closest signal available.
        * ``not direct`` — pip's "direct" is ``ExplicitRequirement``
          (URL-direct).  Our :class:`Requirement` doesn't model
          URL-direct yet (T1's ``source`` is one of
          ``{"pipfile", "transitive", "constraint"}``); we render
          the closest analog by treating ``source == "pipfile"`` as
          Pipfile-direct.  Same ordering intent: user-declared beats
          transitive.
        * ``not upper_bounded`` — kept (matches pip's slot).
        * ``requested_order`` — pip's ``_user_requested`` map isn't
          available to us; omitted.  Lockfile parity is still gated
          on T15 / T_PARITY_REAL which will surface any user-visible
          divergence.

        Tuple shape this method returns (low = preferred):

            (not has_backtracked,        # False (has caused backtracks) first
             not is_pipfile,             # False (pipfile) first
             not is_pinned,              # False (pinned) first
             not is_upper_bounded,       # False (has <,<=,~=,==*) first
             not is_unfree,              # False (has any op) first
             identifier_name)            # alphabetical tie-break

        T_PARITY_REAL extras-roundtrip note (2026-05-13)
        ------------------------------------------------
        The ``not has_backtracked`` slot used to be a bare
        ``backtrack_count`` ascending — i.e. identifiers with zero
        backtracks sorted FIRST, identifiers that had caused
        conflicts sorted LAST.  That's the inverse of pip's intent:
        pip's ``not promoted`` (``PipProvider.get_preference``, the
        first slot) puts conflict-promoted identifiers FIRST so the
        resolver surfaces the conflict early and prunes the
        backtrack tree, instead of pinning a wide unconflicted
        layer only to roll it all back later.  Flipping to a
        boolean signal — ``False`` (has backtracked) sorts before
        ``True`` (clean record) — matches pip's promote-to-front
        intent.  Bench-fixture trigger: with the extras-roundtrip
        fix in place, the constraint graph picks up
        ``protobuf<6`` (from ``sentry-protos``) plus
        ``grpcio-status<2,>=1.49.1`` (from
        ``google-api-core[grpc]``) plus the rest of the
        google-cloud-* ``protobuf<7,>=4.25`` constraints; without
        promote-to-front, the resolver thrashes through dozens of
        sentry-kafka-schemas / sentry-protos combinations before
        backtracking far enough to pick ``sentry-kafka-schemas
        0.1.x`` (which doesn't pull sentry-protos at all).

        See ``docs/dev/initiative-g-phase3-design.md`` §5.3 and
        ``initiative-g-phase3-plan.md`` T5 for rationale.
        """
        # Step 1: collect the ``RequirementInformation`` rows for this
        # identifier.  Mirrors pip's ``has_information`` guard at
        # ``provider.py`` lines 207-227: information may be absent
        # transiently between state transitions and we must not blow
        # up on that.
        info_rows = list(information.get(identifier, []))

        # Step 2: source-flag — ``source == "pipfile"`` is our analog
        # of pip's ``direct``.  See divergence note above.
        is_pipfile = any(
            getattr(row.requirement, "source", None) == "pipfile" for row in info_rows
        )

        # Step 3: walk every ``SpecifierSet`` attached to any of the
        # requirement rows and break it into a list of ``(operator,
        # version)`` tuples — mirrors pip's ``operators`` comprehension
        # at provider.py lines 230-234.
        operators: list[tuple[str, str]] = []
        for row in info_rows:
            spec_set = getattr(row.requirement, "specifier", None)
            if spec_set is None:
                continue
            operators.extend((spec.operator, spec.version) for spec in spec_set)

        # Step 4: derive pinned / upper-bounded / unfree from the
        # operator list — mirrors provider.py lines 236-241 verbatim.
        # ``op[:2] == "=="`` covers both ``==`` and ``===`` (the latter
        # is pip's arbitrary-equality, also pin-shaped).
        is_pinned = any((op[:2] == "==") and ("*" not in ver) for op, ver in operators)
        is_upper_bounded = any(
            (op in ("<", "<=", "~=")) or (op == "==" and "*" in ver)
            for op, ver in operators
        )
        is_unfree = bool(operators)

        # Step 5: backtrack-cause count for this identifier.  Pip
        # routes this through ``narrow_requirement_selection`` +
        # ``_conflict_promoted`` (see divergence note above); we render
        # the raw count here, lower = better.  Match on the identifier
        # tuple via ``self.identify`` so a ``RequirementInformation``
        # whose requirement has the same ``(name, extras)`` counts.
        backtrack_count = 0
        for row in backtrack_causes:
            req = getattr(row, "requirement", None)
            if req is None:
                continue
            try:
                row_id = self.identify(req)
            except Exception:
                # Defensive: a malformed requirement in the backtrack
                # list shouldn't crash preference computation — skip
                # it and let resolution proceed.  ``resolvelib``
                # invariants say this can't happen, but pip applies
                # the same defensiveness around ``ireqs`` parsing.
                continue
            if row_id == identifier:
                backtrack_count += 1

        # Step 6: identifier name for the lexicographic tie-break.  Our
        # identifier is a ``(name, frozenset(extras))`` tuple — we sort
        # on ``name`` first then ``sorted(extras)`` so the order is
        # deterministic across runs.  Same intent as pip's trailing
        # ``identifier`` slot.
        name, extras = identifier
        identifier_key = (name, tuple(sorted(extras)))

        # Promote-to-front: identifiers that have already caused
        # backtracking (either in the current cycle via
        # ``backtrack_count > 0`` or persistently via
        # :attr:`_conflict_promoted`, populated by
        # :meth:`narrow_requirement_selection`) get a False here
        # (sorts before True), matching pip's ``not conflict_promoted``
        # slot.  Backtracking is expensive when it propagates through a
        # wide unconflicted layer; resolving high-conflict identifiers
        # earlier prunes the search tree.
        has_backtracked = backtrack_count > 0 or identifier in self._conflict_promoted

        return (
            not has_backtracked,
            not is_pipfile,
            not is_pinned,
            not is_upper_bounded,
            not is_unfree,
            identifier_key,
        )

    # ------------------------------------------------------------------
    # T_PARITY_REAL extras-work follow-up (2026-05-13)
    # — narrow_requirement_selection: focus the resolver on
    # conflict-prone identifiers per pip's
    # ``PipProvider.narrow_requirement_selection``.
    # ------------------------------------------------------------------

    # Mirror pip's ``_CONFLICT_PRIORITY_THRESHOLD``
    # (``pipenv/patched/pip/_internal/resolution/resolvelib/provider.py``)
    # — an identifier needs to appear as an unresolved backtrack cause
    # at least this many times before it gets promoted persistently.
    _CONFLICT_PRIORITY_THRESHOLD = 8

    def narrow_requirement_selection(
        self,
        identifiers: Iterable[Identifier],
        resolutions: Mapping[Identifier, Any],
        candidates: Mapping[Identifier, Iterable[Any]],
        information: Mapping[Identifier, Iterable[Any]],
        backtrack_causes: Sequence[Any],
    ) -> Iterable[Identifier]:
        """Return a subset of ``identifiers`` to focus on first.

        Mirrors pip's
        :meth:`PipProvider.narrow_requirement_selection` algorithm
        (``pipenv/patched/pip/_internal/resolution/resolvelib/provider.py``
        line 120) — called O(1) times per backtrack step (vs.
        :meth:`get_preference` which is O(n)) so it's the right place
        to do filtering that involves walking ``backtrack_causes``.

        Three-tier strategy, lifted verbatim from pip:

        1. **Active backtrack causes** — if any
           ``backtrack_causes`` row points at an identifier that's
           also in the current selection AND not yet pinned, return
           ONLY those identifiers.  Forces the resolver to surface
           the conflict immediately rather than pinning unrelated
           packages first.

        2. **Conflict-promoted** — identifiers that have crossed the
           :attr:`_CONFLICT_PRIORITY_THRESHOLD` (i.e. have been a
           backtrack cause that many times) stay promoted across
           backtrack steps.  Returned next.

        3. **Default** — return the full ``identifiers`` iterable
           unchanged.

        Bench-fixture trigger (2026-05-13): the
        ``sentry-kafka-schemas`` ↔ ``sentry-protos`` ↔ ``protobuf``
        ↔ ``grpcio`` ↔ ``grpcio-status`` constraint web that the
        extras-roundtrip fix surfaces.  Without narrowing,
        ``get_preference`` is called per-identifier and the resolver
        thrashes through dozens of unrelated candidates before
        learning to pin the conflict packages first.  Narrowing
        focuses the search.
        """
        # Resolvelib hands us a fresh iterator each call — materialise
        # so we can pre-flight checks AND fall through to "all"
        # without re-iterating a one-shot view.
        identifiers = list(identifiers)
        if not identifiers:
            return identifiers

        # Step 1: walk backtrack_causes, track per-identifier conflict
        # counts, populate ``_conflict_promoted`` once an identifier
        # crosses the threshold.  Mirrors pip lines 142-152.
        backtrack_idents: set[Identifier] = set()
        for info in backtrack_causes:
            req = getattr(info, "requirement", None)
            parent = getattr(info, "parent", None)
            for source in (req, parent):
                if source is None:
                    continue
                try:
                    name = self.identify(source)
                except Exception:  # noqa: BLE001
                    continue
                backtrack_idents.add(name)
                # Only bump the persistent counter for identifiers
                # that are NOT already pinned — pinning resolves a
                # conflict; only unresolved ones deserve promotion.
                if name not in resolutions:
                    self._conflict_counts[name] += 1
                    if self._conflict_counts[name] >= self._CONFLICT_PRIORITY_THRESHOLD:
                        self._conflict_promoted.add(name)

        # Step 2: collect the live backtrack causes that are also
        # currently-considered identifiers AND already-promoted
        # identifiers.  Mirrors pip lines 154-166.
        current_backtrack_causes: list[Identifier] = []
        promoted: list[Identifier] = []
        for identifier in identifiers:
            if identifier in backtrack_idents:
                current_backtrack_causes.append(identifier)
                continue
            if identifier in self._conflict_promoted:
                promoted.append(identifier)

        # Step 3: prefer the live backtrack causes; fall back to
        # persistently-promoted; finally the full list.  Pip's
        # exact precedence at lines 168-174.
        if current_backtrack_causes:
            return current_backtrack_causes
        if promoted:
            return promoted
        return identifiers

    # ------------------------------------------------------------------
    # T6 — is_satisfied_by (final-acceptance predicate)
    # ------------------------------------------------------------------

    def is_satisfied_by(
        self,
        requirement: Requirement,
        candidate: Any,
    ) -> bool:
        """Return ``True`` iff ``candidate`` satisfies ``requirement``.

        This is the predicate ``resolvelib.AbstractProvider`` calls when
        a candidate has been chosen for a requirement and the resolver
        needs final confirmation it's a valid pick.  Signature from
        ``pipenv/patched/pip/_vendor/resolvelib/providers.py:127``::

            def is_satisfied_by(self, requirement, candidate) -> bool: ...

        Three checks (per design §5.3 / plan T6):

        1. **Version**: ``candidate.version in requirement.specifier``
           via :meth:`SpecifierSet.contains`.  Prerelease policy mirrors
           T4's :meth:`find_matches` (admit when either the specifier
           opts in or :attr:`_allow_prereleases` is set).

        2. **Extras compatibility**: every extra in
           ``requirement.extras`` must be a subset of
           ``candidate.extras`` (which models
           ``provides_extras``) — BUT when the candidate's
           ``extras`` is empty we treat it as "metadata not yet loaded"
           and admit the candidate.  This mirrors pip's
           :meth:`SpecifierRequirement.is_satisfied_by` at
           ``pipenv/patched/pip/_internal/resolution/resolvelib/requirements.py:111``
           which checks ONLY the specifier — pip relies on the
           ``(name, extras)`` identifier grouping (see
           :meth:`identify`) to prevent ``django`` candidates from
           ever being matched against ``django[argon2]`` requirements.
           In Phase 3 we keep the same lazy-metadata stance: the
           METADATA file is only fetched by T7's
           :meth:`get_dependencies` (the expensive path), so at the
           point ``is_satisfied_by`` runs, ``provides_extras`` is
           typically unknown.  Once a future caller does populate the
           field, this method strict-checks.  See parity-divergence
           note recorded on the T6 plan entry.

        3. **Marker**: when ``requirement.marker`` is not ``None``,
           evaluate it against the resolver's :attr:`_target_env`
           (overriding :func:`pipenv.patched.pip._vendor.packaging.markers.default_environment`).
           ``marker is None`` passes unconditionally.

        Pip source reference for the audit trail
        ----------------------------------------
        Pip's ``PipProvider.is_satisfied_by``
        (``pipenv/patched/pip/_internal/resolution/resolvelib/provider.py:300``)
        is a one-liner ``return requirement.is_satisfied_by(candidate)``
        delegating to the concrete ``Requirement`` subclass — for
        ``SpecifierRequirement`` (the common case) that's just the
        specifier check at ``requirements.py:111``.  Pip does NOT
        evaluate markers here either: marker filtering happens upstream
        when ``iter_dependencies`` builds the requirement list.  Our
        :class:`Requirement` doesn't pre-filter by marker (T7 will when
        building transitive requirements), so we evaluate the marker
        defensively at the predicate.  Records as a parity-divergence
        candidate for T_PARITY_MATRIX — strictly more conservative than
        pip's behaviour (admits a strict subset of what pip admits).
        """
        # ------------ Check 1: version ------------
        try:
            version_obj = _parsed_version(candidate.version)
        except InvalidVersion:
            # Same loud-failure stance as T4: an unparseable version in
            # the cache is an upstream bug, and silently admitting it
            # here would mask it.
            return False

        spec = requirement.specifier
        # Prerelease policy at the predicate: mirror pip's
        # :meth:`SpecifierRequirement.is_satisfied_by` at
        # ``pipenv/patched/pip/_internal/resolution/resolvelib/requirements.py:121``
        # — pass ``prereleases=True`` unconditionally.  Pip's rationale
        # (paraphrased from the comment there): ``PackageFinder``
        # filtered prereleases out upstream, so by the time the
        # predicate runs, an arriving prerelease candidate was already
        # admitted by the prerelease policy.  Our :meth:`find_matches`
        # plays the ``PackageFinder`` role here (T4 already filters
        # prereleases via :attr:`_allow_prereleases` + each specifier's
        # ``prereleases`` flag), so this method should not re-apply the
        # policy and silently reject a candidate :meth:`find_matches`
        # legitimately handed back.
        if not spec.contains(version_obj, prereleases=True):
            return False

        # ------------ Check 2: extras compatibility ------------
        # ``candidate.extras`` is the closest analog to METADATA's
        # ``Provides-Extra``.  Empty frozenset → metadata not loaded;
        # admit per the lazy-metadata clause above.  Non-empty →
        # strict subset check.
        candidate_extras: frozenset[str] = getattr(candidate, "extras", frozenset())
        if candidate_extras and not requirement.extras <= candidate_extras:
            return False

        # ------------ Check 3: marker ------------
        marker = requirement.marker
        if marker is not None:
            env = self._marker_environment()
            try:
                if not marker.evaluate(env):
                    return False
            except Exception:
                # A malformed marker shouldn't crash resolution — pip
                # surfaces this as a warning and treats the marker as
                # "doesn't apply".  We adopt the same defensive
                # stance: treat unevaluable markers as not-satisfied
                # so the candidate is rejected rather than crashing.
                return False

        return True

    def _marker_environment(self) -> dict[str, Any]:
        """Build the environment dict used to evaluate
        :class:`Marker` instances on requirements.

        Starts from :func:`pipenv.patched.pip._vendor.packaging.markers.default_environment`
        (running-Python defaults) and overlays
        ``self._target_env`` so the resolver evaluates markers against
        the *target* Python rather than the running Python.  This is
        what lets a CI host running Python 3.13 resolve a lockfile
        targeting 3.10.

        Only used by :meth:`is_satisfied_by` today; T7's
        :meth:`get_dependencies` will reuse it to filter transitive
        requirements by marker.
        """
        from pipenv.patched.pip._vendor.packaging.markers import default_environment

        env: dict[str, Any] = dict(default_environment())
        if isinstance(self._target_env, Mapping):
            env.update(self._target_env)
        return env

    # ------------------------------------------------------------------
    # T7 — get_dependencies (transitive requirement expansion)
    # ------------------------------------------------------------------

    def get_dependencies(self, candidate: Any) -> list[Requirement]:
        """Return the candidate's transitive :class:`Requirement` set.

        Signature contract — :class:`AbstractProvider` from
        ``pipenv/patched/pip/_vendor/resolvelib/providers.py:138``::

            def get_dependencies(self, candidate) -> Iterable[Requirement]: ...

        Algorithm (per design §5.3 + plan T7, updated in Phase 3b T_S3):

        1. **Metadata fetch (wheel OR sdist)**: invoke
           ``self._metadata_fetcher(candidate)`` — a caller-supplied
           callable that returns a
           :class:`pipenv.resolver.pure_python_metadata.CoreMetadata`.
           T9 wires the production stack so that this callable is a
           thin closure around :func:`fetch_metadata`, which itself
           routes wheel candidates to advertised sidecar ``METADATA``
           files or wheel-range fetching, and sdist candidates through
           T_S1's PEP 517 build path —
           both producing the same :class:`CoreMetadata` shape.  Tests
           supply a stub mapping ``candidate.url`` → ``CoreMetadata``.

           Phase 3a (pre-T_S3) had a fail-loud guard here that raised
           :class:`_SdistEncountered` on non-wheel candidates and
           T9 translated to :class:`InternalError`; that guard is gone
           in Phase 3b — sdists now resolve transparently.  The
           :class:`_SdistEncountered` class remains importable for
           back-compat (see its docstring).
        2. **Parse + filter** each entry in ``metadata.requires_dist``:
           - Parse via :class:`pipenv.patched.pip._vendor.packaging.requirements.Requirement`
             — that's the packaging parser (NOT this module's T1
             :class:`Requirement` dataclass; the parser yields
             ``name / extras / specifier / marker`` which we then
             translate INTO our T1 model).
           - Skip the entry if its marker is non-``None`` and evaluates
             False under the candidate's extras (see below).
           - Otherwise build a new :class:`Requirement` with
             ``source="transitive"`` and
             ``parent=<canonicalised candidate name>``.
        3. **Return** as a list.  ``resolvelib`` accepts any iterable;
           list is cheapest to consume and avoids accidental
           single-pass-iterator bugs in downstream callers.

        Marker semantics (parent-extras context)
        ----------------------------------------
        We mirror pip's three-branch logic at
        ``pipenv/patched/pip/_internal/metadata/importlib/_dists.py:224``::

            if not req.marker:
                yield req
            elif not extras and req.marker.evaluate({"extra": ""}):
                yield req
            elif any(req.marker.evaluate({"extra": e}) for e in extras):
                yield req

        i.e. the requirement's marker is evaluated against a marker
        environment that includes ``extra``: when the parent candidate
        requested no extras, ``extra=""`` is the context; when it
        requested ``[dev]``, ``extra="dev"`` is the context.  This is
        what makes ``Requires-Dist: pytest; extra=='dev'`` correctly
        survive only when the parent was ``django[dev]``.

        Non-extra markers (e.g. ``python_version < '3.8'``) are
        evaluated against the same overlay; pip and we both rely on
        the marker's ``extra=`` clause being a top-level conjunct, so
        an env with ``extra=""`` doesn't accidentally satisfy a
        ``python_version`` marker that's actually False.

        Parity-divergence note for T_PARITY_MATRIX
        ------------------------------------------
        Pip ALSO synthesises a "depends on the exact base" requirement
        (``factory.make_requirement_from_candidate(self.base)`` at
        ``candidates.py:533``) when expanding an
        :class:`ExtrasCandidate`.  We don't model :class:`ExtrasCandidate`
        as a separate node yet (T1's :class:`Requirement` carries
        ``extras`` directly and our :meth:`identify` partitions on
        ``(name, extras)``); the equivalent constraint emerges from the
        ``(name, frozenset())`` identifier sharing candidates with
        ``(name, frozenset({"dev"}))`` via the cache.  Records as a
        candidate divergence for the T_PARITY_MATRIX doc; lockfile
        byte-identity in T15 / T_PARITY_REAL is the gate.

        Pip ALSO swallows malformed ``Requires-Dist`` lines at
        ``_dists.py:224`` (the ``get_requirement`` call raises
        :class:`InvalidRequirement`; pip doesn't catch).  We propagate
        the same exception — a malformed METADATA body is a wheel-side
        bug worth surfacing rather than silently dropping a real dep.
        """
        memo_key = (
            getattr(candidate, "name", None),
            getattr(candidate, "version", None),
            getattr(candidate, "url", None),
            frozenset(getattr(candidate, "extras", frozenset())),
        )
        cached_deps = self._dependencies_memo.get(memo_key)
        if cached_deps is not None:
            return list(cached_deps)

        # --------------- Metadata fetch (wheel OR sdist) -----------
        # Phase 3b T_S3: dropped the ``if not candidate.is_wheel: raise
        # _SdistEncountered(candidate)`` guard.  Sdist candidates now
        # resolve transparently because T_S2's
        # :meth:`MetadataFetcher.fetch_metadata` branches on
        # ``candidate.is_wheel`` and routes sdists through T_S1's PEP
        # 517 builder.  ``self._metadata_fetcher`` is a callable (see
        # __init__ docstring); T9 binds a session + cache around T2's
        # :func:`fetch_metadata`; tests pass a dict-backed stub.
        direct = self._direct_by_candidate.get(candidate)
        if direct is not None:
            # Direct references carry their pre-built metadata — no
            # index fetch, no PEP 517 rebuild for the resolution phase.
            metadata = direct.metadata
        else:
            # Metadata fetch (wheel OR sdist).  The caller passes either a
            # real ``fetch_metadata`` closure (production) or a dict-backed
            # stub (tests).
            metadata = self._metadata_fetcher(candidate)

        # Canonicalise the parent name once — multiple Requires-Dist
        # entries will share it.  Mirrors T1's
        # :meth:`Requirement.from_pipfile_entry` behaviour
        # (canonicalisation at construction time so resolvelib's
        # ``(name, extras)`` identifier groups by canonical name).
        parent_name = canonicalize_name(getattr(candidate, "name", ""))

        # Marker environment: the SAME overlay used by T6's
        # :meth:`is_satisfied_by` (built from
        # :func:`packaging.markers.default_environment` overlaid with
        # ``self._target_env``).  The ``extra=`` slot is added per
        # requirement below.
        base_env = self._marker_environment()

        # Parent extras (frozenset) — drives the marker-context fork.
        # Empty frozenset → use ``extra=""`` context (single iteration).
        parent_extras: frozenset[str] = getattr(candidate, "extras", frozenset())

        deps: list[Requirement] = []

        # Synthetic base-version requirement (mirrors pip's
        # :class:`ExtrasCandidate.iter_dependencies` shape at
        # ``pipenv/patched/pip/_internal/resolution/resolvelib/candidates.py``
        # line 533 — ``yield factory.make_requirement_from_candidate(self.base)``).
        # When the parent candidate carries extras, emit a tie-down
        # FIRST that pins the BARE ``(name, frozenset())`` identifier
        # to the exact version of THIS candidate.  Without this, the
        # bare and extras-flavoured identifiers explore version space
        # independently and backtracking explodes when any unrelated
        # transitive pulls the bare name (sentry-bench fixture: many
        # google-cloud-* packages pull ``google-api-core[grpc]``
        # while the user pulled bare ``google-api-core>=2.15.0``,
        # producing two streams that diverge on every backtrack).
        # Pip yields this FIRST, before the extras-gated transitives,
        # so resolvelib sees the version pin before exploring the
        # cascade — order matters for convergence speed.
        cand_version = getattr(candidate, "version", None)
        if parent_extras and cand_version:
            deps.append(
                Requirement(
                    name=parent_name,
                    specifier=SpecifierSet(f"=={cand_version}"),
                    extras=frozenset(),
                    marker=None,
                    source="transitive",
                    parent=parent_name,
                )
            )

        for raw_spec in metadata.requires_dist:
            # ``packaging.requirements.Requirement`` parses the line.
            # We pre-strip leading/trailing whitespace defensively;
            # CoreMetadata already does this on construction
            # (pure_python_metadata.py:592-596), but a stray empty
            # line in a hand-crafted test fixture shouldn't crash the
            # parser.
            raw_spec = raw_spec.strip()
            if not raw_spec:
                continue
            parsed = PackagingRequirement(raw_spec)

            # Marker filter — mirror pip's _dists.py:230-235.
            if parsed.marker is not None:
                if not self._marker_active_for_extras(
                    parsed.marker, base_env, parent_extras
                ):
                    continue

            # Direct reference inside Requires-Dist (PEP 508 ``name @
            # url``).  Not an index candidate — prepare it (clone /
            # download / PEP 517 build), register it with the provider
            # so ``find_matches`` serves the prepared candidate, and
            # emit the requirement.
            if getattr(parsed, "url", None):
                if self._direct_prepare is None:
                    raise DirectRefError(
                        f"direct reference {raw_spec!r} from {parent_name} "
                        f"needs a direct-reference preparer — none was "
                        f"provided to this resolver instance"
                    )
                prepared = self._direct_prepare(parsed, parent_name=parent_name)
                self._register_direct(prepared)
                deps.append(
                    Requirement(
                        name=canonicalize_name(prepared.name),
                        specifier=SpecifierSet(""),
                        extras=frozenset(prepared.extras),
                        marker=(
                            _strip_extra_clauses(parsed.marker)
                            if parsed.marker is not None
                            else None
                        ),
                        source="transitive",
                        parent=parent_name,
                        introducing_marker=parsed.marker,
                    )
                )
                continue

            # Translate parser-side fields into our T1 dataclass.
            # ``packaging``'s ``.extras`` is a ``set`` (mutable); freeze
            # so the dataclass's ``__hash__`` is well-defined.
            #
            # Dual-marker note (Initiative G Phase 3b, T_M2):
            # We populate BOTH ``marker`` and ``introducing_marker``
            # with the parser's ``.marker`` because the two fields play
            # different roles downstream:
            #   * ``marker`` — the constraint-side marker used by T6's
            #     :meth:`is_satisfied_by` when evaluating a candidate
            #     against this transitive.  The legacy T7 test contract
            #     (``test_extra_marker_kept_when_parent_requested_that_extra``)
            #     pins this to the parser's marker on transitives.
            #   * ``introducing_marker`` — the Requires-Dist-side marker
            #     read by T_M3's ``_translate_mapping`` to emit a
            #     ``markers="..."`` clause on the lockfile entry so the
            #     pure-python lockfile output matches pip.
            # The two fields could in principle be unified, but keeping
            # them distinct preserves the existing T7 contract while
            # letting T_M3 evolve marker-canonicalisation independently
            # of the resolver's evaluator semantics.
            # Strip any ``extra == X`` / ``extra != X`` clauses from
            # the marker before attaching it to the resulting
            # :class:`Requirement`.  The extras-gating role has already
            # been consumed at this point (the requirement only made it
            # past :meth:`_marker_active_for_extras` because the
            # parent's extras context satisfied the clause), and
            # keeping the clause on the runtime marker means T6's
            # :meth:`is_satisfied_by` would re-evaluate it under the
            # plain target env (no ``extra`` key) and reject every
            # candidate — pip dodges this by emitting requirements
            # without the extras clause once the gate has passed.
            # ``introducing_marker`` keeps the ORIGINAL marker so the
            # lockfile emitter (T_M3 :func:`_introducing_marker_for`)
            # still records the precise ``Requires-Dist`` text.
            runtime_marker = (
                _strip_extra_clauses(parsed.marker) if parsed.marker is not None else None
            )
            deps.append(
                Requirement(
                    name=canonicalize_name(parsed.name),
                    specifier=parsed.specifier,
                    extras=frozenset(canonicalize_name(e) for e in parsed.extras),
                    marker=runtime_marker,
                    source="transitive",
                    parent=parent_name,
                    introducing_marker=parsed.marker,
                )
            )

        self._dependencies_memo[memo_key] = tuple(deps)
        return deps

    def _marker_active_for_extras(
        self,
        marker: Any,
        base_env: Mapping[str, Any],
        parent_extras: frozenset[str],
    ) -> bool:
        """Return ``True`` iff ``marker`` evaluates True for the parent's
        extras context (mirrors pip's _dists.py:230-235).

        Branch logic:

        * **No parent extras** (``parent_extras == frozenset()``):
          evaluate once under ``{"extra": ""}``.  This is what makes a
          plain ``Requires-Dist: foo; python_version<'3.8'`` survive
          (the marker has no ``extra==`` clause and ``extra=""`` is
          irrelevant to it) while a ``Requires-Dist: foo; extra=='dev'``
          is filtered out (the marker's ``extra=='dev'`` is False under
          ``extra=""``).
        * **Parent has extras**: evaluate the marker once per extra,
          ORing the results.  Pip uses ``any(...)`` over
          ``[{"extra": e} for e in extras]``; we match exactly.

        Defensive: a malformed marker (e.g. references an unknown
        marker variable) is treated as inactive — same loud-failure
        stance as T6's :meth:`is_satisfied_by` (better to surface the
        issue via "this dep didn't apply" than to crash mid-resolve).
        Pip silently ignores the same shape per
        :meth:`Marker.evaluate`'s "missing key" path.
        """
        # Build a fresh environment per evaluation so we don't mutate
        # the caller's ``base_env`` (which is shared across all
        # Requires-Dist lines in a single get_dependencies call).
        if not parent_extras:
            env = dict(base_env)
            env["extra"] = ""
            try:
                return bool(marker.evaluate(env))
            except Exception:  # noqa: BLE001
                return False

        for extra in parent_extras:
            env = dict(base_env)
            env["extra"] = extra
            try:
                if marker.evaluate(env):
                    return True
            except Exception:  # noqa: BLE001
                # Continue trying other extras — a marker that's
                # malformed under one extra context may still evaluate
                # successfully under another (rare but possible).
                continue
        return False


# ---------------------------------------------------------------------------
# T8 — _drive_resolver: thin wrapper around resolvelib.Resolver
# ---------------------------------------------------------------------------


def _drive_resolver(
    requirements: Iterable[Requirement],
    provider: PurePythonProvider,
    *,
    reporter: Any = None,
    max_rounds: int = 200_000,
) -> Any:
    """Convenience wrapper around :class:`resolvelib.Resolver` for
    unit and integration tests.

    Production code (T9's :class:`PurePythonBackend`) calls this helper
    too, so the wiring of provider → reporter → :meth:`Resolver.resolve`
    lives in exactly one place.  Translation of
    :class:`ResolutionImpossible` into the backend's
    :class:`ResolverResponse` shape is T9's concern — this helper
    deliberately does not catch the exception.  (Phase 3b T_S3 removed
    :class:`_SdistEncountered` from the production path; sdist
    METADATA is now built transparently inside the provider's
    :meth:`get_dependencies` via T_S1+T_S2.)

    Parameters
    ----------
    requirements:
        Iterable of top-level :class:`Requirement` instances (typically
        the parsed Pipfile entries).  Consumed eagerly inside resolvelib;
        no need to re-yield.
    provider:
        Configured :class:`PurePythonProvider`.  All five
        ``AbstractProvider`` methods (T3–T7) must be functional —
        :func:`_drive_resolver` does not patch around half-implemented
        providers.
    reporter:
        Optional :class:`resolvelib.BaseReporter` subclass (or
        compatible duck-type).  Defaults to a freshly-instantiated
        :class:`BaseReporter` (no-op callbacks) when ``None`` is passed.
        T9 may pass a logging reporter; tests use the default.
    max_rounds:
        Forwarded verbatim to :meth:`Resolver.resolve`.  Mirrors pip's
        ``limit_how_complex_resolution_can_be = 200_000`` from
        :mod:`pip._internal.resolution.resolvelib.resolver` — the
        100-round resolvelib default trips on real-world Pipfiles
        (the ~100-package bench fixture exhausts it inside the first
        category) and pip-backend parity demands the same headroom.
        Raise only if a real lock genuinely needs more rounds —
        bumping further usually masks a circular-dep bug upstream.

    Returns
    -------
    A :class:`resolvelib.resolvers.abstract.Result` namedtuple with
    ``.mapping`` (resolved candidates keyed on the provider's
    identifier tuple), ``.graph`` (dep DAG), and ``.criteria``
    (per-identifier resolution metadata).  Callers typically only need
    ``.mapping``.

    Raises
    ------
    :class:`resolvelib.ResolutionImpossible`
        Propagated from :meth:`Resolver.resolve` when no satisfying
        assignment exists.  T9 catches and translates.
    """
    from pipenv.patched.pip._vendor.resolvelib import BaseReporter, Resolver

    if reporter is None:
        reporter = BaseReporter()
    return Resolver(provider, reporter).resolve(requirements, max_rounds=max_rounds)
