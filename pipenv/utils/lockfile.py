"""The ``Lockfile`` subsystem of :class:`pipenv.project.Project`.

Fourth of the Initiative D extractions (after ``Sources`` in T_D.2,
``Settings`` in T_D.3, and ``VenvLocator`` in T_D.4). The 13
``Lockfile``-classified methods on ``pipenv.project.Project`` move into
this module, accessed via a ``@cached_property`` ``Project.lockfile``.

Per T_D.1 §8.1 maintainer sign-off pylock.toml (PEP 751) support is NOT
folded into this extraction. The ``Lockfile`` class handles only the
legacy ``Pipfile.lock`` format; pylock seams (in :attr:`content`,
:meth:`as_dict`, :meth:`write`, :attr:`any_exists`,
:attr:`pylock_exists`, :attr:`pylock_location`, :attr:`pylock_output_path`)
carry ``# TODO(pylock):`` tags so they remain greppable for the 2027
follow-up where the format-detection layer will be re-designed.

Behaviour is preserved verbatim from the previous in-``Project``
implementation; this is a relocation, not a rewrite. ``Lockfile`` holds
a back-reference to the owning ``Project`` because:

- ``meta()`` needs ``project.pipfile.calculate_hash()`` and
  ``project.sources.pipfile_sources()`` (cross-subsystem reads).
- ``content`` / :meth:`load` need ``project.pipfile.location`` and may
  call ``project.pipfile.write_toml`` indirectly via :meth:`write` self-call.
- :attr:`package_names` reads ``project.pipfile.get_package_categories(for_lockfile=True)``.

API rename (matches T_D.2 Sources / T_D.4 VenvLocator patterns):

  project.lockfile(categories=...)   -> project.lockfile.as_dict(categories=...)
  project.lockfile_location          -> project.lockfile.location
  project.lockfile_exists            -> project.lockfile.exists
  project.lockfile_content           -> project.lockfile.content
  project.lockfile_package_names     -> project.lockfile.package_names
  project.any_lockfile_exists        -> project.lockfile.any_exists
  project.pylock_location            -> project.lockfile.pylock_location
  project.pylock_exists              -> project.lockfile.pylock_exists
  project.pylock_output_path         -> project.lockfile.pylock_output_path
  project.get_lockfile_meta()        -> project.lockfile.meta()
  project.get_lockfile_hash()        -> project.lockfile.hash()
  project.load_lockfile(...)         -> project.lockfile.load(...)
  project.write_lockfile(content)    -> project.lockfile.write(content)

The orchestrating ``Project.get_or_create_lockfile`` stays on
``Project`` per T_D.1 §2 (``coordinator`` bucket — it crosses
``Lockfile`` + ``Sources`` + ``Pipfile`` boundaries).

See ``docs/dev/initiative-d-inventory.md`` for the T_D.1 inventory.
"""

from __future__ import annotations

import json
import os
import shutil
from contextlib import contextmanager
from json.decoder import JSONDecodeError
from pathlib import Path
from tempfile import TemporaryDirectory

from pipenv.utils import err, pipfile_models
from pipenv.utils.dependencies import get_canonical_names
from pipenv.utils.exceptions import LockfileCorruptException
from pipenv.utils.locking import atomic_open_for_write, resolve_write_target
from pipenv.utils.pylock import (
    PylockError,
    PylockFile,
    PylockGenerationError,
    find_pylock_file,
    resolver_files_key,
)
from pipenv.utils.shell import expand_url_credentials


def _preferred_newlines(f, default: str = "\n") -> str:
    if isinstance(f.newlines, str):
        return f.newlines
    return default


class Lockfile:
    """``Pipfile.lock`` subsystem of :class:`Project`.

    Constructed with a back-reference to its owning ``Project``. Holds
    no cache state of its own — every read goes through the project's
    on-disk lockfile, and writes are atomic. The one exception is the
    distribution files the resolver reported in this process, which
    :meth:`write` hands to the pylock.toml writer (GH-6909).

    The pylock.toml (PEP 751) detection seams in this class are tagged
    ``# TODO(pylock):`` per the T_D.1 §8.1 maintainer sign-off; the
    eventual format-aware redesign happens in 2027, not here.
    """

    def __init__(self, project):
        self._project = project
        self._resolver_files: dict = {}
        self._extras_data: dict | None = None
        self._persist_repairs = True
        # Only retain output bytes while an upgrade can roll back.
        self.published: dict[Path, bytes] | None = None

    @contextmanager
    def without_persisting_repairs(self):
        """Keep metadata repair in memory while reading this project's locks."""
        previous = self._persist_repairs
        self._persist_repairs = False
        try:
            yield
        finally:
            self._persist_repairs = previous

    # ---- location / existence ---------------------------------------------

    @property
    def location(self) -> str:
        """Returns the canonical ``Pipfile.lock`` path (``<Pipfile>.lock``)."""
        manifest = Path(self._project.pipfile.location)
        if manifest.name == "pyproject.toml":
            return str(manifest.with_name("Pipfile.lock"))
        return f"{manifest}.lock"

    @property
    def exists(self) -> bool:
        """Returns True if a ``Pipfile.lock`` file exists on disk."""
        return Path(self.location).is_file()

    # TODO(pylock): pylock.toml location/existence accessors live here as
    # a transitional convenience. The 2027 redesign should separate these
    # into a dedicated pylock subsystem behind a format-detection layer.
    @property
    def pylock_location(self) -> str | None:
        """Locate an existing pylock, preferring the configured output file."""
        configured_path = Path(self.pylock_output_path)
        if configured_path.is_file():
            return str(configured_path)
        pylock_path = find_pylock_file(self._project.pipfile.project_directory)
        if pylock_path:
            return str(pylock_path)
        return None

    @property
    def pylock_exists(self) -> bool:
        """Returns True if a ``pylock.toml`` file exists."""
        return self.pylock_location is not None

    @property
    def any_exists(self) -> bool:
        """Returns True if either ``Pipfile.lock`` or ``pylock.toml`` exists."""
        # TODO(pylock): merge into a single ``exists`` once the format-
        # detection layer subsumes pylock.
        return self.exists or self.pylock_exists

    @property
    def pylock_is_primary(self) -> bool:
        """Whether whole-lock readers should read ``pylock.toml``.

        True when it is the configured only lock file (``lock_format =
        "pylock"``) or the only lock file present (GH-6910).
        """
        return self.pylock_exists and (
            self._project.settings.pylock_only or not self.exists
        )

    @property
    def uses_pylock(self) -> bool:
        """Whether installation should use the available pylock file."""
        return self.pylock_exists and (
            self._project.settings.use_pylock or not self.exists
        )

    @property
    def pylock_pipfile_hash(self) -> str | None:
        """Return the Pipfile hash recorded in ``pylock.toml``, if any.

        ``pylock.toml`` has no ``_meta`` block; pipenv records the Pipfile
        hash it locked from in ``[tool.pipenv]``. Older files (and files
        generated by other tools) carry no hash and return ``None``.

        An existing but unreadable file raises ``PylockError`` / ``OSError``
        instead of returning ``None`` so callers can tell an unverifiable
        legacy lock from a corrupt one.
        """
        path = self.pylock_location
        if path is None:
            return None
        return PylockFile.from_path(path).pipfile_hash

    @property
    def pylock_output_path(self) -> str:
        """Returns the path where ``pylock.toml`` should be written.

        Defaults to ``<project>/pylock.toml``; can be overridden by
        ``[pipenv] pylock_name = "..."`` to produce
        ``pylock.<name>.toml``.
        """
        # TODO(pylock): move to the future pylock subsystem.
        pylock_name = self._project.settings.get("pylock_name")
        if pylock_name:
            return str(
                Path(self._project.pipfile.project_directory)
                / f"pylock.{pylock_name}.toml"
            )
        directory = Path(self._project.pipfile.project_directory)
        default = directory / "pylock.toml"
        if not default.exists() and not self.exists:
            named = sorted(directory.glob("pylock.*.toml"))
            if len(named) > 1:
                from pipenv.exceptions import PipenvUsageError

                raise PipenvUsageError("Multiple named locks found. Set pylock_name.")
            if named:
                return str(named[0])
        return str(default)

    # ---- content readers --------------------------------------------------

    def _pylock_marker_environment(self):
        """Marker variables of the target virtualenv, for reading ``pylock.toml``.

        A package can be listed more than once in ``pylock.toml``; the entry is
        picked for the virtualenv's Python rather than the one running pipenv.
        """
        # Imported lazily: the install routine imports this module.
        from pipenv.routines.install import _target_marker_environment

        return _target_marker_environment(
            self._project, allow_global=bool(self._project.s.PIPENV_USE_SYSTEM)
        )

    def load_pylock(
        self,
        categories=None,
        validate=False,
        pylock_file=None,
        *,
        environment=None,
        extras=None,
    ):
        """Read pylock entries for the target interpreter and category selection.

        With ``validate``, a structurally broken pylock raises instead of being read
        with its missing fields defaulted: cleanup must not treat a lock it cannot
        read as one that locks nothing. A caller that already parsed the
        pylock passes it as ``pylock_file`` so the file is read only once.
        """
        path = self.pylock_location
        if path is None:
            raise FileNotFoundError("No pylock.toml found")
        pylock = pylock_file if pylock_file is not None else PylockFile.from_path(path)
        if validate and "packages" not in pylock.data:
            raise PylockError(f"{path}: missing required field: packages")
        sources = self._project.sources
        return pylock.convert_to_pipenv_lockfile(
            environment=(
                self._pylock_marker_environment() if environment is None else environment
            ),
            categories=categories,
            fallback_sources=[
                sources.populate_source(source)
                for source in sources.pipfile_sources(
                    expand_vars=False, apply_mirror=False
                )
            ],
            extras=extras,
        )

    @property
    def content(self):
        """Returns the lockfile content, checking ``pylock.toml`` first.

        Was ``Project.lockfile_content`` before T_D.5.
        """
        if self.uses_pylock:
            try:
                return self.load_pylock()
            except Exception as e:
                err.print(
                    f"Error loading pylock.toml: {e}",
                    style="bold yellow",
                    markup=False,
                    emoji=False,
                )
        return self.load()

    def as_dict(self, categories=None):
        """Returns the lockfile data dict, divided by category.

        Was ``Project.lockfile(categories=...)`` before T_D.5. Falls
        back to deriving meta from the Pipfile when neither a
        ``Pipfile.lock`` nor a ``pylock.toml`` can be read.
        """
        project = self._project
        lockfile_loaded = False
        lockfile = None
        if self.exists and not self.pylock_is_primary:
            try:
                lockfile = self.load(expand_env_vars=False)
                lockfile_loaded = True
            except LockfileCorruptException:
                raise
            except Exception:
                # Try the pylock/Pipfile-derived fallbacks below when a legacy
                # lockfile exists but cannot be loaded for another reason.
                pass
        # TODO(pylock): format-detection seam — pylock fallback.
        if not lockfile_loaded and self.pylock_exists:
            try:
                # Convert every category independently: locking writes this
                # data back, so it must not be narrowed to an install selection.
                lockfile = self.load_pylock()
                lockfile_loaded = True
            except Exception:
                # An unreadable pylock falls through to deriving lock data
                # from the Pipfile, matching the legacy fallback behavior.
                pass
        if (
            not lockfile_loaded
            and Path(project.pipfile.location).name == "pyproject.toml"
        ):
            lockfile = {"_meta": self.meta()}
            lockfile_loaded = True
        if not lockfile_loaded:
            with open(project.pipfile.location, encoding="utf-8-sig") as pf:
                model_lock = pipfile_models.Lockfile.with_meta_from(
                    pipfile_models.Pipfile.load(pf), categories=categories
                )
                lockfile = model_lock._data

        if categories is None:
            categories = project.pipfile.get_package_categories(for_lockfile=True)
        for category in categories:
            lock_section = lockfile.get(category)
            if lock_section is None:
                lockfile[category] = {}

        return lockfile

    def load(self, expand_env_vars: bool = True, *, repair=True):
        """Read ``Pipfile.lock`` from disk, repairing missing ``_meta``.

        Was ``Project.load_lockfile`` before T_D.5.
        """
        project = self._project
        lockfile_modified = False
        lockfile_path = Path(self.location)
        pipfile_path = Path(project.pipfile.location)

        try:
            with lockfile_path.open(encoding="utf-8-sig") as lock:
                try:
                    j = json.load(lock)
                    project._lockfile_newlines = _preferred_newlines(lock)
                except JSONDecodeError as e:
                    raise LockfileCorruptException(str(lockfile_path)) from e
        except FileNotFoundError:
            j = {}

        if repair and not j.get("_meta"):
            if pipfile_path.exists():
                with pipfile_path.open(encoding="utf-8-sig") as pf:
                    default_lockfile = pipfile_models.Lockfile.with_meta_from(
                        pipfile_models.Pipfile.load(pf), categories=[]
                    )
                    j["_meta"] = default_lockfile._data["_meta"]
                    lockfile_modified = True
            else:
                # No Pipfile available; provide minimal _meta so callers
                # don't break. This can happen when only pylock.toml exists.
                j["_meta"] = {
                    "hash": {"sha256": ""},
                    "pipfile-spec": 6,
                    "requires": {},
                    "sources": [],
                }
                lockfile_modified = True

        if repair and j.get("default") is None:
            j["default"] = {}
            lockfile_modified = True

        if repair and j.get("develop") is None:
            j["develop"] = {}
            lockfile_modified = True

        # With pylock.toml as the only lock file, repairing the in-memory
        # data must not write a lock built from it (GH-6910).
        if (
            lockfile_modified
            and self._persist_repairs
            and not project.settings.pylock_only
        ):
            self.write(j)

        if expand_env_vars:
            # Expand environment variables in Pipfile.lock at runtime.
            # Use expand_url_credentials() so that passwords with special
            # characters are URL-encoded after expansion (#4868).
            for i, _ in enumerate(j.get("_meta", {}).get("sources", [])):
                j["_meta"]["sources"][i]["url"] = expand_url_credentials(
                    j["_meta"]["sources"][i]["url"]
                )

        return j

    def load_primary(
        self, *, repair=True, environment=None, categories=None, pylock_file=None
    ) -> dict:
        """Read the primary lock file in Pipfile.lock shape, env vars unexpanded.

        Pass categories to evaluate pylock markers for a specific selection, and
        ``pylock_file`` to convert an already parsed pylock.
        From ``pylock.toml`` the index URLs are the Pipfile's, unexpanded, as
        ``Pipfile.lock`` keeps them; the pylock reader expands credentials
        (GH-6910). Pass repair=False to avoid writing missing metadata to disk.
        """
        if self.pylock_is_primary:
            return {
                **self.load_pylock(
                    categories=categories,
                    environment=environment,
                    pylock_file=pylock_file,
                ),
                "_meta": self.meta(),
            }
        return self.load(expand_env_vars=False, repair=repair)

    # ---- writer -----------------------------------------------------------

    def remember_resolver_files(self, locked) -> None:
        """Keep a resolved package's distribution files for pylock.toml.

        ``locked`` is a :class:`pipenv.resolver.schema.LockedRequirement`.
        :meth:`write` passes the files to
        :meth:`PylockFile.from_lockfile`, which then skips the Simple API
        request for that package (GH-6909).
        """
        key = resolver_files_key(locked.name, locked.version, locked.index)
        self._resolver_files[key] = tuple(locked.files)

    def remember_extras_data(self, extras_data: dict | None) -> None:
        """Keep resolved optional-dependency lock sections for ``pylock.toml``.

        Passed out of band from ``Pipfile.lock`` content so user-defined
        Pipfile categories (such as ``[_extras]``) never collide with internal
        extras state. An empty dict explicitly clears previous extras; ``None``
        lets :meth:`write` preserve existing locked extras on partial updates.
        """
        self._extras_data = extras_data

    @property
    def pending_extras_data(self) -> dict | None:
        """Read the extra sections staged for the next lock write."""
        return self._extras_data

    def _pylock_fallback_sources(self) -> list[dict]:
        sources = self._project.sources
        return [
            sources.populate_source(source)
            for source in sources.pipfile_sources(expand_vars=False, apply_mirror=False)
        ]

    def extras_for_export(self, lockfile_data, declared_extras):
        """Read extras and artifacts from the project lock, never a previous export."""
        path = Path(self.pylock_output_path)
        if not path.is_file():
            raise PylockGenerationError(
                f"Cannot export optional dependencies without {path}. "
                "Run 'pipenv lock' instead."
            )
        source = PylockFile.from_path(path)
        recorded = lockfile_data.get("_meta", {}).get("hash", {}).get("sha256")
        if (
            not recorded
            or recorded != source.pipfile_hash
            or recorded != self._project.pipfile.calculate_hash()
        ):
            raise PylockGenerationError(
                f"Pipfile.lock and {path} must both match pyproject.toml to export "
                "optional dependencies. Run 'pipenv lock' instead."
            )

        sources = self._pylock_fallback_sources()
        sections = source.extras_lock_sections(
            environment=self._pylock_marker_environment(), fallback_sources=sources
        )
        missing = [name for name in declared_extras if name not in sections]
        if missing:
            raise PylockGenerationError(
                f"{path} is missing locked optional dependencies "
                f"({', '.join(missing)}). Run 'pipenv lock' instead."
            )
        return (
            {name: sections[name] for name in declared_extras},
            source.resolver_files_map(fallback_sources=sources),
        )

    def load_pylock_extras(
        self, *, environment=None, path=None, pylock_file=None
    ) -> dict:
        """Read locked optional-dependency sections from ``pylock.toml``."""
        if pylock_file is None:
            raw_path = self.pylock_location if path is None else path
            if raw_path is None:
                return {}
            target = Path(raw_path)
            if not target.exists():
                return {}
            pylock_file = PylockFile.from_path(target)
        return pylock_file.extras_lock_sections(
            environment=(
                self._pylock_marker_environment() if environment is None else environment
            ),
            fallback_sources=self._pylock_fallback_sources(),
        )

    def load_pylock_resolver_files(self, *, path=None) -> dict:
        """Read recorded artifact metadata from ``pylock.toml`` as resolver files."""
        raw_path = self.pylock_location if path is None else path
        if raw_path is None:
            return {}
        target = Path(raw_path)
        if not target.exists():
            return {}
        pylock = PylockFile.from_path(target)
        return pylock.resolver_files_map(fallback_sources=self._pylock_fallback_sources())

    def apply_pyproject_pylock_metadata(self, pylock: PylockFile) -> None:
        """Stamp ``pyproject.toml`` metadata and application-group placement on *pylock*."""
        if Path(self._project.pipfile.location).name != "pyproject.toml":
            return
        from pipenv.utils.project_formats import (
            APPLICATION_GROUP,
            is_application_manifest,
        )

        pylock.data["tool"]["pipenv"]["generated_from"] = "pyproject.toml"
        if APPLICATION_GROUP in pylock.dependency_groups and is_application_manifest(
            self._project.pipfile.location
        ):
            # PEP 751 keeps default and optional groups disjoint.
            pylock.dependency_groups.remove(APPLICATION_GROUP)
            pylock.default_groups.append(APPLICATION_GROUP)

    def write(self, content) -> None:
        """Write out the lockfile (atomic).

        Was ``Project.write_lockfile`` before T_D.5. ``[pipenv] lock_format``
        picks the files: ``Pipfile.lock`` (the default), ``pylock.toml``
        alone, or both (GH-6910).
        """
        project = self._project
        lock_format = project.settings.lock_format
        # Resolver files and optional-dependency sections belong to the lock
        # being written now; take them so a later write() in the same process
        # cannot reuse them (GH-6909).
        resolver_files, self._resolver_files = self._resolver_files, {}
        extras_data, self._extras_data = self._extras_data, None
        s = project._lockfile_encoder.encode(content)
        if lock_format == "pipfile":
            target = Path(self.location)
            written = self._write_json(target, s)
            if self.published is not None:
                self.published[target] = written
            return
        try:
            if (
                extras_data is None
                and Path(project.pipfile.location).name == "pyproject.toml"
                and self.pylock_exists
            ):
                try:
                    extras_data = self.load_pylock_extras()
                    for key, dists in self.load_pylock_resolver_files().items():
                        resolver_files.setdefault(key, dists)
                except Exception:
                    extras_data = None
            encoded_extras = (
                json.loads(project._lockfile_encoder.encode(extras_data))
                if extras_data
                else None
            )
            pylock = PylockFile.from_lockfile(
                lockfile_path=self.location,
                pylock_path=self.pylock_output_path,
                resolver_files=resolver_files,
                # The JSON just encoded, so the data matches Pipfile.lock.
                lockfile_data=json.loads(s),
                extras_data=encoded_extras,
                record_attestation_identities=project.settings.record_attestation_identities,
            )
            self.apply_pyproject_pylock_metadata(pylock)
            # A partial upgrade can leave a stale transitive pin in develop.
            # Check the combined install before replacing either lock. Avoid
            # overwriting a dev requirement without resolving its dependents.
            if content.get("develop") and project.settings.get(
                "use_default_constraints", True
            ):
                seen = set()
                for package in pylock.get_packages_for_environment(
                    dependency_groups=pylock.groups_for_categories(["default", "develop"])
                ):
                    name = package["name"]
                    if name in seen:
                        raise PylockGenerationError(
                            f"Conflicting entries for {name!r} in the default and "
                            "development groups. Make sure that the Pipfile has your "
                            "change, then run pipenv lock to resolve them together."
                        )
                    seen.add(name)
            if lock_format == "both":
                self._write_pair(s, pylock)
            else:
                written = pylock.write()
                if self.published is not None:
                    self.published[pylock.path] = written
            err.print(
                f"Generated pylock.toml at {self.pylock_output_path}",
                style="bold green",
                markup=False,
                emoji=False,
            )
        except Exception as e:
            err.print(
                f"Error generating pylock.toml: {e}",
                style="bold red",
                markup=False,
                emoji=False,
            )
            if isinstance(e, PylockError):
                raise
            raise PylockGenerationError(str(e)) from e

    def _write_json(self, path, encoded):
        if not encoded.endswith("\n"):
            encoded += "\n"
        newline = self._project._lockfile_newlines
        content = encoded.replace("\n", newline).encode("utf-8")
        with atomic_open_for_write(path, binary=True) as f:
            f.write(content)
        return content

    def _write_pair(self, encoded, pylock):
        """Stage both formats before publishing and undo a failed second rename."""
        target = resolve_write_target(Path(self.location))
        output = resolve_write_target(pylock.path)
        # The second rename would replace the lock that the first one published.
        if os.path.realpath(target) == os.path.realpath(output):
            raise PylockGenerationError(
                f"{self.location} and {pylock.path} resolve to the same file: {output}. "
                'With lock_format = "both", each lock needs its own file.'
            )
        # A rename needs the staged file on the same filesystem as its target.
        with (
            TemporaryDirectory(dir=target.parent) as directory,
            TemporaryDirectory(dir=output.parent) as output_directory,
        ):
            stage = Path(directory)
            # Not target.name: a symlink can lead to any name, even the backup's.
            staged_json = stage / "Pipfile.lock"
            json_bytes = self._write_json(staged_json, encoded)
            staged_pylock = PylockFile(
                path=Path(output_directory) / output.name, data=pylock.data
            )
            pylock_bytes = staged_pylock.write()
            PylockFile.from_path(staged_pylock.path).raise_for_malformed_fields()

            backup = stage / "original"
            existed = target.exists() or target.is_symlink()
            if existed:
                shutil.copy2(target, backup, follow_symlinks=False)
            staged_json.replace(target)
            try:
                staged_pylock.path.replace(output)
            except BaseException:
                if not target.exists() or target.read_bytes() != json_bytes:
                    raise
                if existed:
                    backup.replace(target)
                else:
                    target.unlink(missing_ok=True)
                raise

            if self.published is not None:
                self.published[Path(self.location)] = json_bytes
                self.published[pylock.path] = pylock_bytes

    # ---- derived accessors -----------------------------------------------

    @property
    def package_names(self) -> dict[str, set[str]]:
        """Returns a per-category dict of canonicalized lockfile package
        names plus a ``combined`` aggregate.

        Was ``Project.lockfile_package_names`` before T_D.5.
        """
        project = self._project
        results: dict[str, set[str]] = {
            "combined": set(),
        }
        content = self.content
        for category in project.pipfile.get_package_categories(for_lockfile=True):
            category_packages = get_canonical_names(content.get(category, {}).keys())
            results[category] = set(category_packages)
            results["combined"] = results["combined"] | category_packages
        return results

    def meta(self) -> dict:
        """Build the ``_meta`` block for the lockfile from the Pipfile.

        Was ``Project.get_lockfile_meta`` before T_D.5.
        """
        # Imported lazily to avoid a top-level vendor import.
        from pipenv.utils.pipfile_models import PIPFILE_SPEC_CURRENT
        from pipenv.utils.sources import Sources

        project = self._project
        if "source" in project.pipfile.parsed:
            sources = [dict(source) for source in project.pipfile.parsed["source"]]
        else:
            sources = project.sources.pipfile_sources(expand_vars=False)
        if not isinstance(sources, list):
            sources = [sources]
        return {
            "hash": {"sha256": project.pipfile.calculate_hash()},
            "pipfile-spec": PIPFILE_SPEC_CURRENT,
            "sources": [Sources.populate_source(s) for s in sources],
            "requires": project.pipfile.parsed.get("requires", {}),
        }

    def hash(self) -> str | None:
        """Return the cached ``_meta.hash.sha256`` from the lockfile.

        Was ``Project.get_lockfile_hash`` before T_D.5. Returns ``None``
        when no lockfile exists; returns the empty string when the
        lockfile is present but corrupted or has no hash. Reads the hash
        recorded in ``pylock.toml`` when that is the primary lock file.
        """
        if self.pylock_is_primary:
            try:
                return self.pylock_pipfile_hash or ""
            except (OSError, PylockError):
                return ""
        lockfile_path = Path(self.location)
        if not lockfile_path.exists():
            return None

        try:
            lockfile = self.load(expand_env_vars=False)
        except LockfileCorruptException:
            return ""
        if "_meta" in lockfile and hasattr(lockfile, "keys"):
            return lockfile["_meta"].get("hash", {}).get("sha256") or ""
        return ""
