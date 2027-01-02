"""The ``Pipfile`` subsystem of :class:`pipenv.project.Project`.

Fifth (and final) of the Initiative D extractions, after ``Sources``
(T_D.2), ``Settings`` (T_D.3), ``VenvLocator`` (T_D.4), and ``Lockfile``
(T_D.5). The 38 ``Pipfile``-classified methods on
``pipenv.project.Project`` move into the :class:`Pipfile` class in this
module, accessed via a ``@cached_property`` ``Project.pipfile``.

Naming-collision note: this file already hosted a legacy wrapper
dataclass called ``Pipfile`` (used by :mod:`pipenv.utils.locking`).
T_D.6 renamed that legacy class to :class:`LegacyPipfile` so the
unqualified name ``Pipfile`` is now reserved for the Initiative-D
subsystem.

Behaviour is preserved verbatim from the previous in-``Project``
implementation; this is a relocation, not a rewrite. :class:`Pipfile`
owns the ``parsed_pipfile`` mtime cache (was ``_parsed_pipfile_cache``
/ ``_parsed_pipfile_mtime_ns`` on ``Project``) — the cache lives with
the subsystem that owns the file, and :meth:`Pipfile.write_toml`
invalidates it directly.

API rename (matches T_D.2 Sources / T_D.4 VenvLocator / T_D.5 Lockfile
patterns; the ``pipfile_`` and ``_pipfile`` prefixes/suffixes drop
because the subsystem itself is named ``pipfile``):

  project.parsed_pipfile                 -> project.pipfile.parsed
  project.pipfile_location               -> project.pipfile.location
  project.pipfile_exists                 -> project.pipfile.exists
  project.pipfile_is_empty               -> project.pipfile.is_empty
  project.read_pipfile()                 -> project.pipfile.read()
  project.name                           -> project.pipfile.name
  project.project_directory              -> project.pipfile.project_directory
  project.required_python_version        -> project.pipfile.required_python_version
  project.requirements_location          -> project.pipfile.requirements_location
  project.requirements_exists            -> project.pipfile.requirements_exists
  project.get_pipfile_section(...)       -> project.pipfile.get_section(...)
  project.get_package_categories(...)    -> project.pipfile.get_package_categories(...)
  project.pipfile_package_names          -> project.pipfile.package_names
  project.write_toml(...)                -> project.pipfile.write_toml(...)
  project.has_script(...)                -> project.pipfile.has_script(...)
  project.build_script(...)              -> project.pipfile.build_script(...)
  project.proper_names                   -> project.pipfile.proper_names
  project.register_proper_name(...)      -> project.pipfile.register_proper_name(...)
  project.pipfile_build_requires         -> project.pipfile.build_requires
  project.calculate_pipfile_hash()       -> project.pipfile.calculate_hash()
  project.all_packages                   -> project.pipfile.all_packages
  project.packages                       -> project.pipfile.packages
  project.dev_packages                   -> project.pipfile.dev_packages
  project.get_editable_packages(cat)     -> project.pipfile.get_editable_packages(cat)
  project.get_package_name_in_pipfile(...) -> project.pipfile.get_package_name(...)
  project.get_pipfile_entry(...)         -> project.pipfile.get_entry(...)
  project.remove_package_from_pipfile(...) -> project.pipfile.remove_package(...)
  project.remove_packages_from_pipfile(...) -> project.pipfile.remove_packages(...)
  project.reset_category_in_pipfile(...) -> project.pipfile.reset_category(...)
  project.generate_package_pipfile_entry(...) -> project.pipfile.generate_entry(...)
  project.add_package_to_pipfile(...)    -> project.pipfile.add_package(...)
  project.add_pipfile_entry_to_pipfile(...) -> project.pipfile.add_entry(...)
  project.add_packages_to_pipfile_batch(...) -> project.pipfile.add_packages_batch(...)
  project.recase_pipfile()               -> project.pipfile.recase()
  project.ensure_proper_casing()         -> project.pipfile.ensure_proper_casing()
  project.proper_case_section(...)       -> project.pipfile.proper_case_section(...)

Cross-subsystem references:

- ``Lockfile.meta()`` calls ``project.pipfile.calculate_hash()``.
- ``Sources.add_index_to_pipfile`` writes via ``project.pipfile.write_toml``.
- ``VenvLocator`` reads ``project.pipfile.exists``,
  ``project.pipfile.parsed``, ``project.pipfile.project_directory``,
  ``project.pipfile.name``, ``project.pipfile.location``.
- ``Settings.update`` writes via ``project.pipfile.write_toml``.
- ``project.proper_names`` lives on ``Pipfile`` (the conceptual owner —
  case-fixing the Pipfile) but reads the on-disk path through
  ``project.venv_locator.proper_names_db_path``.

See ``docs/dev/initiative-d-inventory.md`` (esp. §2, §3, §5, §8.5) for
the cluster boundary and lazy-init notes.
"""

from __future__ import annotations

import contextlib
import io
import itertools
import os
import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

from pipenv import environments
from pipenv.exceptions import (
    PipenvException,
    RequirementsConflictError,
    RequirementsIndexError,
)
from pipenv.patched.pip._vendor.packaging.utils import canonicalize_name
from pipenv.patched.pip._vendor.rich.markup import escape as rich_escape
from pipenv.utils import console, err, pipfile_models
from pipenv.utils.constants import VCS_LIST
from pipenv.utils.dependencies import (
    determine_package_name,
    determine_path_specifier,
    determine_vcs_specifier,
    expansive_install_req_from_line,
    extract_vcs_url,
    get_canonical_names,
    import_requirements,
    is_editable,
    is_vcs,
    normalize_editable_path_for_pip,
    normalize_vcs_url,
    pep423_name,
    split_target_and_marker,
)
from pipenv.utils.internet import get_url_name, proper_case, url_scheme
from pipenv.utils.markers import RequirementError
from pipenv.utils.shell import iter_search_directories
from pipenv.utils.toml import (
    cleanup_toml,
    convert_toml_outline_tables,
    tomlkit_value_to_python,
)
from pipenv.vendor import tomlkit
from pipenv.vendor.tomlkit.container import OutOfOrderTableProxy
from pipenv.vendor.tomlkit.items import AoT, Comment, SingleKey, Table, Whitespace

DEFAULT_NEWLINES = "\n"

# Sections that are not package categories (used by ``get_package_categories``).
NON_CATEGORY_SECTIONS = {
    "build-system",
    "pipenv",
    "requires",
    "scripts",
    "source",
}


_VALID_PACKAGE_NAME_CASE_MODES = ("off", "canonical", "pypi")


def _normalize_package_name_case(value) -> str:
    """Coerce a ``[pipenv] package_name_case`` setting to one of
    ``off`` / ``canonical`` / ``pypi``.  ``None``, missing, ``False``, and
    the string ``"false"`` all map to ``off``; any unrecognised value also
    falls back to ``off`` (silent — there is no project layer here to
    surface a warning, and the safe default is "do nothing").
    """
    if value is None or value is False:
        return "off"
    if isinstance(value, bool):
        # ``True`` is permissive — treat as "do something offline".
        return "canonical"
    text = str(value).strip().lower()
    if text in _VALID_PACKAGE_NAME_CASE_MODES:
        return text
    if text in ("", "false", "none", "no", "0"):
        return "off"
    return "off"


def find_pipfile(max_depth=3):
    """Return the nearest supported project manifest."""
    from pipenv.utils.project_formats import manifest_in

    for directory in iter_search_directories(max_depth):
        candidate = manifest_in(directory)
        if candidate is not None:
            return str(candidate)

    raise RuntimeError("No Pipfile found!")


def preferred_newlines(f):
    if isinstance(f.newlines, str):
        return f.newlines
    return DEFAULT_NEWLINES


def ensure_pipfile(
    project, validate=True, skip_requirements=False, system=False, pipfile_categories=None
):
    """Creates a Pipfile for the project, if it doesn't exist."""

    # Assert Pipfile exists.
    python = (
        project.venv_locator._which("python")
        if not (project.s.USING_DEFAULT_PYTHON or system)
        else None
    )
    if project.pipfile.is_empty:
        # If there's a requirements file, but no Pipfile...
        if project.pipfile.requirements_exists and not skip_requirements:
            # Get the directory containing the requirements file
            requirements_path = Path(project.pipfile.requirements_location)
            requirements_dir_path = requirements_path.parent

            console.print(
                f"[bold]requirements.txt[/bold] found in "
                f"[bold yellow]{rich_escape(str(requirements_dir_path))}[/bold yellow] "
                "instead of [bold]Pipfile[/bold]! Converting..."
            )
            pipfile_existed = project.pipfile.exists
            # Create a Pipfile...
            project.create_pipfile(python=python)
            with console.status(
                "Importing requirements...", spinner=project.s.PIPENV_SPINNER
            ) as st:
                # Import requirements.txt.
                try:
                    import_requirements(
                        project,
                        categories=pipfile_categories,
                        replace_default_source=True,
                    )
                except (RequirementsConflictError, RequirementsIndexError):
                    # The next command would use the new Pipfile and never import
                    # the requirements.
                    pipfile_path = Path(project.pipfile.location)
                    if pipfile_existed:
                        pipfile_path.write_text("")
                    else:
                        pipfile_path.unlink()
                    raise
                except Exception:
                    err.print(environments.PIPENV_SPINNER_FAIL_TEXT.format("Failed..."))
                else:
                    st.console.print(
                        environments.PIPENV_SPINNER_OK_TEXT.format("Success!")
                    )
            # Warn the user of side-effects.
            console.print(
                "[bold red]Warning[/bold red]: Your [bold]Pipfile[/bold] now contains pinned versions, "
                "if your [bold]requirements.txt[/bold] did. \n"
                'We recommend updating your [bold]Pipfile[/bold] to specify the [bold]"*"'
                "[/bold] version, instead."
            )
        else:
            err.print(
                f"Creating {Path(project.pipfile.location).name} for this project...",
                style="bold",
                markup=False,
            )
            # Create the pipfile if it doesn't exist.
            project.create_pipfile(python=python)
    # Validate the Pipfile's contents.
    if validate and project.venv_locator.exists and not project.s.PIPENV_SKIP_VALIDATION:
        # Ensure that Pipfile is using proper casing.
        p = project.pipfile.parsed
        changed = project.pipfile.ensure_proper_casing()
        # Write changes out to disk.
        if changed:
            err.print("Fixing package names in Pipfile...", style="bold")
            project.pipfile.write_toml(p)


def reorder_source_keys(
    data: tomlkit.toml_document.TOMLDocument,
) -> tomlkit.toml_document.TOMLDocument:
    sources: list[Any] = []
    for source_key in ["source", "sources"]:
        sources.extend(data.get(source_key, tomlkit.aot()).value)
    new_source_aot = tomlkit.aot()
    for entry in sources:
        table = tomlkit.table()  # type: tomlkit.items.Table
        source_entry = PipfileLoader.populate_source(entry.copy())
        for key in ["name", "url", "verify_ssl"]:
            table.update({key: source_entry[key]})
        new_source_aot.append(table)
    data["source"] = new_source_aot
    if data.get("sources", None):
        del data["sources"]
    return data


@dataclass
class ProjectFile:
    location: Path
    line_ending: str
    model: Any | None = field(default_factory=dict)

    @classmethod
    def read(
        cls, location: str | Path, model_cls, invalid_ok: bool = False
    ) -> ProjectFile:
        # Convert string location to Path
        path = Path(location)
        if not path.exists() and not invalid_ok:
            raise FileNotFoundError(location)
        try:
            with path.open(encoding="utf-8-sig") as f:
                model = model_cls.load(f)
                line_ending = preferred_newlines(f)
        except Exception:
            if not invalid_ok:
                raise
            model = {}
            line_ending = DEFAULT_NEWLINES
        return cls(location=path, line_ending=line_ending, model=model)

    def write(self) -> None:
        with self.location.open("w", encoding="utf-8", newline=self.line_ending) as f:
            if self.model:
                self.model.dump(f)

    def dumps(self) -> str:
        if self.model:
            strio = io.StringIO()
            self.model.dump(strio)
            return strio.getvalue()
        return ""


class PipfileLoader(pipfile_models.Pipfile):
    @classmethod
    def validate(cls, data: tomlkit.toml_document.TOMLDocument) -> None:
        for key, klass in pipfile_models.PIPFILE_SECTIONS.items():
            if key not in data or key == "sources":
                continue
            with contextlib.suppress(Exception):
                klass.validate(data[key])

    @classmethod
    def ensure_package_sections(
        cls, data: tomlkit.toml_document.TOMLDocument
    ) -> tomlkit.toml_document.TOMLDocument:
        """Ensure that all pipfile package sections are present in the given
        toml document.

        :param :class:`~tomlkit.toml_document.TOMLDocument` data: The toml document to
            ensure package sections are present on
        :return: The updated toml document, ensuring ``packages`` and ``dev-packages``
            sections are present
        :rtype: :class:`~tomlkit.toml_document.TOMLDocument`
        """
        package_keys = (
            k for k in pipfile_models.PIPFILE_SECTIONS if k.endswith("packages")
        )
        for key in package_keys:
            if key not in data:
                data.update({key: tomlkit.table()})
        return data

    @classmethod
    def populate_source(cls, source):
        """Derive missing values of source from the existing fields."""
        # Only URL parameter is mandatory, let the KeyError be thrown.
        if "name" not in source:
            source["name"] = get_url_name(source["url"])
        if "verify_ssl" not in source:
            source["verify_ssl"] = url_scheme(source["url"]) == "https"
        if not isinstance(source["verify_ssl"], bool):
            source["verify_ssl"] = str(source["verify_ssl"]).lower() == "true"
        return source

    @classmethod
    def load(cls, f: Any, encoding: str | None = None) -> PipfileLoader:
        content = f.read()
        if encoding is not None:
            content = content.decode(encoding)
        _data = tomlkit.loads(content)
        should_reload = "source" not in _data
        _data = reorder_source_keys(_data)
        if should_reload:
            if "sources" in _data:
                # reorder_source_keys folded a non-empty plural "sources"
                # table into "source"; only a (degenerate) empty plural table
                # reaches here, so round-trip the reworked document.
                data = tomlkit.loads(tomlkit.dumps(_data))
            else:
                # Start with the default sources and append the original
                # nodes, including comments and whitespace, in file order.
                doc = tomlkit.loads(pipfile_models.DEFAULT_SOURCE_TOML)
                original = tomlkit.loads(content)
                if original.body and not isinstance(original.body[0][1], Whitespace):
                    doc.add(tomlkit.nl())
                for key, item in original.body:
                    doc.append(key, item)
                data = tomlkit.loads(tomlkit.dumps(doc))
        else:
            data = tomlkit.loads(content)
        data = cls.ensure_package_sections(data)
        instance = cls(data)
        instance._data = dict(instance._data)
        return instance

    def __contains__(self, key: str) -> bool:
        if key not in self._data:
            package_keys = self._data.get("packages", {}).keys()
            dev_package_keys = self._data.get("dev-packages", {}).keys()
            return any(key in pkg_list for pkg_list in (package_keys, dev_package_keys))
        return True

    def __getattribute__(self, key: str) -> Any:
        if key == "source":
            return self._data[key]
        return super().__getattribute__(key)


@dataclass
class LegacyPipfile:
    """Legacy wrapper around the Pipfile model.

    Named ``LegacyPipfile`` so the unqualified ``Pipfile`` name is
    reserved for the Initiative-D subsystem class below. The sole
    consumer is :meth:`pipenv.utils.locking.Lockfile.lockfile_from_pipfile`.
    """

    path: Path
    projectfile: ProjectFile
    pipfile: PipfileLoader | None = None
    _pyproject: tomlkit.TOMLDocument | None = field(default_factory=tomlkit.document)
    build_system: dict | None = field(default_factory=dict)
    _requirements: list | None = field(default_factory=list)
    _dev_requirements: list | None = field(default_factory=list)

    def __post_init__(self):
        # Validators or equivalent logic here
        self.path = self._get_path(self.path)
        self.projectfile = self._get_projectfile(self.projectfile, {"path": self.path})
        self.pipfile = self._get_pipfile(self.pipfile, {"projectfile": self.projectfile})

    @staticmethod
    def _get_path(v: Path) -> Path:
        return v or Path(os.curdir).absolute()

    @staticmethod
    def _get_projectfile(v: ProjectFile, values: dict) -> ProjectFile:
        return v or LegacyPipfile.load_projectfile(os.curdir, create=False)

    @staticmethod
    def _get_pipfile(v: PipfileLoader, values: dict) -> PipfileLoader:
        return v or values["projectfile"].model

    @property
    def root(self):
        return self.path.parent

    @property
    def extended_keys(self):
        return list(
            itertools.product(("packages", "dev-packages"), ("", "vcs", "editable"))
        )

    def get_deps(self, dev=False, only=True):
        from pipenv.utils.dependencies import merge_items

        deps: dict[str, dict[str, list[str] | str]] = {}
        if dev:
            deps.update(dict(self.pipfile._data.get("dev-packages", {})))
            if only:
                return deps
        return tomlkit_value_to_python(
            merge_items([deps, dict(self.pipfile._data.get("packages", {}))])
        )

    def get(self, k):
        return self.__getitem__(k)

    def __contains__(self, k):
        return k in self.extended_keys or k in self.pipfile

    def __getitem__(self, k, *args, **kwargs):
        retval = None
        pipfile = self.pipfile
        section = None
        pkg_type = None
        try:
            retval = pipfile[k]
        except KeyError:
            if "-" in k:
                section, _, pkg_type = k.rpartition("-")
                vals = getattr(pipfile.get(section, {}), "_data", {})
                vals = tomlkit_value_to_python(vals)
                if pkg_type == "vcs":
                    retval = {k: v for k, v in vals.items() if is_vcs(v)}
                elif pkg_type == "editable":
                    retval = {k: v for k, v in vals.items() if is_editable(v)}
            if retval is None:
                raise
        else:
            retval = getattr(retval, "_data", retval)
        return retval

    def __getattr__(self, k, *args, **kwargs):
        pipfile = self.pipfile
        try:
            retval = super().__getattribute__(k)
        except AttributeError:
            retval = getattr(pipfile, k, None)
        return retval

    @property
    def requires_python(self) -> str | None:
        assert self.pipfile is not None
        return getattr(
            self.pipfile.requires,
            "python_version",
            getattr(self.pipfile.requires, "python_full_version", None),
        )

    @property
    def allow_prereleases(self) -> bool:
        assert self.pipfile is not None
        return self.pipfile.get("pipenv", {}).get("allow_prereleases", False)

    @classmethod
    def read_projectfile(cls, path: str | Path) -> ProjectFile:
        """Read the specified project file and provide an interface for
        writing/updating.

        :param Text path: Path to the target file.
        :return: A project file with the model and location for interaction
        :rtype: :class:`~project.ProjectFile`
        """
        pf = ProjectFile.read(path, PipfileLoader, invalid_ok=True)
        return pf

    @classmethod
    def load_projectfile(cls, path: str | Path, create: bool = False) -> ProjectFile:
        """..."""

        if not path:
            raise RuntimeError("Must pass a path to classmethod 'Pipfile.load'")
        if not isinstance(path, Path):
            path = Path(path).absolute()
        pipfile_path = path if path.is_file() else path.joinpath("Pipfile")
        project_path = pipfile_path.parent
        if not project_path.exists():
            raise RequirementError(f"{path} is not a valid project path!")
        elif (not pipfile_path.exists() or not pipfile_path.is_file()) and not create:
            raise RequirementError(f"{pipfile_path} is not a valid Pipfile")
        return cls.read_projectfile(pipfile_path)

    @classmethod
    def load(cls, path: str | Path, create: bool = False) -> LegacyPipfile:
        """..."""

        projectfile = cls.load_projectfile(path, create=create)
        return cls(
            projectfile=projectfile,
            pipfile=projectfile.model,
            path=Path(projectfile.location),
        )


# ============================================================================
# Initiative D — Pipfile subsystem of pipenv.project.Project (T_D.6)
# ============================================================================


class Pipfile:
    """``Pipfile`` subsystem of :class:`pipenv.project.Project`.

    Constructed with a back-reference to its owning ``Project``. Owns
    the previously-on-``Project`` mtime-invalidated ``parsed_pipfile``
    cache (``_parsed_pipfile_cache`` + ``_parsed_pipfile_mtime_ns``)
    and the ``_pipfile_location`` / ``_requirements_location`` /
    ``_pipfile_newlines`` lazy attributes.

    The cache is invalidated in :meth:`write_toml` whenever the on-disk
    Pipfile changes; external callers must route writes through
    :meth:`write_toml` rather than touching the cache directly.
    """

    def __init__(self, project):
        self._project = project
        self._name = None
        self._location = None
        self._requirements_location = None
        self._newlines = DEFAULT_NEWLINES
        self._parsed_cache = None
        self._parsed_mtime_ns = None
        self._expanded_cache = None
        self._optional_deps_cache = None
        self._install_names = {}
        # What the snapshot or a later write of pipenv left in the file.
        self._known_content = None
        self.guard_writes = False
        # Set when a failed command left an edit of somebody else in place.
        self.keeps_edit = False

    # ---- location / existence / name -------------------------------------

    @property
    def location(self) -> str:
        """Absolute path to the on-disk Pipfile.

        Honours ``PIPENV_PIPFILE``; otherwise walks parent directories
        up to ``PIPENV_MAX_DEPTH`` looking for a Pipfile, defaulting to
        ``"Pipfile"`` (relative to ``cwd``) if none is found. Cached
        after first access — once captured the location does not
        change within a process lifetime.
        """
        project = self._project
        if project.s.PIPENV_PIPFILE:
            return project.s.PIPENV_PIPFILE

        if self._location is None:
            from pipenv.environments import normalize_pipfile_path

            try:
                loc = find_pipfile(max_depth=project.s.PIPENV_MAX_DEPTH)
            except RuntimeError:
                loc = "Pipfile"
            self._location = normalize_pipfile_path(loc)
        return self._location

    @property
    def exists(self) -> bool:
        """``True`` if a Pipfile exists at :attr:`location`."""
        return Path(self.location).is_file()

    @property
    def name(self) -> str:
        """Parent-dir name of :attr:`location` (the project's slug)."""
        if self._name is None:
            self._name = Path(self.location).parent.name
        return self._name

    @property
    def project_directory(self) -> str:
        """Absolute parent directory of :attr:`location`."""
        return str(Path(self.location).parent.absolute())

    @property
    def required_python_version(self) -> str | None:
        """Reads ``[requires] python_full_version`` or ``python_version``.

        Returns ``None`` when the Pipfile does not exist or the version
        is the wildcard ``"*"``.
        """
        if self.exists:
            required = self.parsed.get("requires", {}).get("python_full_version")
            if not required:
                required = self.parsed.get("requires", {}).get("python_version")
            if required != "*":
                return required
        return None

    # ---- requirements.txt sibling ----------------------------------------

    @property
    def requirements_location(self) -> str | None:
        """Path to a sibling ``requirements.txt`` if one exists."""
        from pipenv.utils.shell import find_requirements

        if self._requirements_location is None:
            try:
                loc = find_requirements(max_depth=self._project.s.PIPENV_MAX_DEPTH)
            except RuntimeError:
                loc = None
            self._requirements_location = loc
        return self._requirements_location

    @property
    def requirements_exists(self) -> bool:
        """``True`` if a sibling ``requirements.txt`` exists."""
        return bool(self.requirements_location)

    # ---- parsing / reading -----------------------------------------------

    @property
    def parsed(self) -> tomlkit.toml_document.TOMLDocument | dict:
        """Parse the Pipfile into a tomlkit document, mtime-cached.

        Parsing tomlkit on every access is expensive (a single ``lock``
        call hit this 500+ times in a pre-cache benchmark). The parsed
        document is cached and refreshed when the file's mtime changes
        so external edits still take effect; writes from pipenv itself
        invalidate the cache via :meth:`write_toml`.
        """
        if not self.exists:
            return self._parse("")
        try:
            mtime_ns = os.stat(self.location).st_mtime_ns
        except OSError:
            mtime_ns = None
        if (
            self._parsed_cache is not None
            and mtime_ns is not None
            and self._parsed_mtime_ns == mtime_ns
        ):
            return self._parsed_cache
        contents = self.read()
        parsed = self._parse(contents)
        if Path(self.location).name == "pyproject.toml":
            from pipenv.utils.project_formats import read_manifest

            parsed = read_manifest(parsed)
        self._parsed_cache = parsed
        self._parsed_mtime_ns = mtime_ns
        self._expanded_cache = None
        self._optional_deps_cache = None
        return parsed

    @property
    def expanded(self) -> tomlkit.toml_document.TOMLDocument | dict:
        """:attr:`parsed`, with the packages of included groups (PEP 735).

        This is the view to lock and install. Edits have to use
        :attr:`parsed`: otherwise the included packages would be written
        into the group.
        """
        parsed = self.parsed
        if not self.exists or Path(self.location).name != "pyproject.toml":
            return parsed
        if self._expanded_cache is None:
            from pipenv.utils.project_formats import expand_includes

            self._expanded_cache = expand_includes(self._parse(self.read()))
        return self._expanded_cache

    def read(self) -> str:
        """Return raw Pipfile contents (empty string if absent).

        Side-effect: records the file's newline style in
        ``self._newlines`` for round-tripping via :meth:`write_toml`.
        """
        if not self.exists:
            return ""
        with open(self.location, encoding="utf-8-sig") as f:
            contents = f.read()
            self._newlines = preferred_newlines(f)
        return contents

    @staticmethod
    def _parse(contents: str):
        try:
            return tomlkit.parse(contents)
        except Exception:
            # We lose comments here, but it's for the best.
            # Fallback to toml parser, for large files.
            import tomllib as _toml

            return _toml.loads(contents)

    @property
    def is_empty(self) -> bool:
        """``True`` if the Pipfile is missing or empty on disk."""
        if not self.exists:
            return True
        if not self.read():
            return True
        return False

    # ---- section / category accessors ------------------------------------

    def get_section(self, section):
        """Returns the details from the named section of the Pipfile.

        A dependency group has the packages of the groups it includes, too.
        """
        return self.expanded.get(section, {})

    def get_optional_dependencies(self):
        """Return ``[project.optional-dependencies]`` with self-references expanded.

        Returns an empty dict for Pipfile projects or manifests without extras.
        """
        _ = self.parsed
        if not self.exists or Path(self.location).name != "pyproject.toml":
            return {}
        if self._optional_deps_cache is None:
            from pipenv.utils.project_formats import expand_optional_dependencies

            self._optional_deps_cache = expand_optional_dependencies(
                self._parse(self.read())
            )
        return self._optional_deps_cache

    def get_optional_dependency_names(self) -> list[str]:
        """Return declared optional-dependency extra names (canonicalized)."""
        if not self.exists or Path(self.location).name != "pyproject.toml":
            return []
        return list(self.get_optional_dependencies())

    def _get_included_categories(self):
        """Map each category to the categories it includes (PEP 735)."""
        if not self.exists or Path(self.location).name != "pyproject.toml":
            return {}
        from pipenv.utils.project_formats import included_categories

        return included_categories(self._parse(self.read()))

    def get_including_categories(self, categories):
        """Other categories that include one of ``categories`` (PEP 735)."""
        return [
            category
            for category, included in self._get_included_categories().items()
            if category not in categories and not set(categories).isdisjoint(included)
        ]

    def get_package_categories(self, for_lockfile=False):
        """Ensure we get only package categories and that the default
        packages section is first.
        """
        package_categories = [
            category
            for category in self.parsed
            if category not in NON_CATEGORY_SECTIONS
            and category not in {"packages", "dev-packages"}
        ]
        if for_lockfile:
            return ["default", "develop"] + package_categories
        else:
            return ["packages", "dev-packages"] + package_categories

    @property
    def package_names(self) -> dict[str, set[str]]:
        """Per-category canonicalized package names plus a ``combined`` set."""
        result = {}
        combined = set()
        for category in self.get_package_categories():
            packages = self.get_section(category)
            keys = get_canonical_names(packages.keys())
            combined |= keys
            result[category] = keys
        result["combined"] = combined
        return result

    @property
    def all_packages(self):
        """Flattened union of every package category in the Pipfile."""
        packages = {}
        for category in self.get_package_categories():
            packages.update(self.parsed.get(category, {}))
        return packages

    @property
    def packages(self):
        """Contents of the ``[packages]`` section."""
        return self.get_section("packages")

    @property
    def dev_packages(self):
        """Contents of the ``[dev-packages]`` section."""
        return self.get_section("dev-packages")

    def get_editable_packages(self, category):
        """Editable entries from the named category."""
        return {k: v for k, v in self.parsed.get(category, {}).items() if is_editable(v)}

    # ---- build-system metadata -------------------------------------------

    @property
    def build_requires(self) -> list[str]:
        """``[build-system] requires`` list (empty if absent).

        Returns build-system requirements declared in the Pipfile that
        must be installed before other packages can be resolved (e.g.
        custom setuptools wrappers used in setup.py).

        Example Pipfile::

            [build-system]
            requires = ["stwrapper", "setuptools>=40.8.0", "wheel"]
        """
        if not self.exists:
            return []
        build_system = self.parsed.get("build-system", {})
        return list(build_system.get("requires", []))

    # ---- scripts ---------------------------------------------------------

    def has_script(self, name: str) -> bool:
        """``True`` if ``[scripts]`` defines an entry with the given name."""
        try:
            return name in self.parsed["scripts"]
        except KeyError:
            return False

    def build_script(self, name: str, extra_args=None):
        """Return a ``Script`` for the named ``[scripts]`` entry."""
        # Lazy import to avoid pulling cmdparse at module-load time.
        from pipenv.cmdparse import Script

        try:
            script = Script.parse(self.parsed["scripts"][name])
        except KeyError:
            script = Script(name)
        if extra_args:
            script.extend(extra_args)
        return script

    # ---- proper-names DB (lives under the venv, owned conceptually here) -

    @property
    def proper_names(self) -> list[str]:
        """Read the proper-names DB file (one canonical name per line)."""
        with self._project.venv_locator.proper_names_db_path.open() as f:
            return f.read().splitlines()

    def register_proper_name(self, name: str) -> None:
        """Append a name to the proper-names DB."""
        with self._project.venv_locator.proper_names_db_path.open("a") as f:
            f.write(f"{name}\n")

    # ---- writer -----------------------------------------------------------

    def write_toml(self, data, path=None) -> None:
        """Writes ``data`` out as TOML to ``path`` (defaults to the Pipfile).

        When the written file IS the Pipfile, invalidates the
        ``parsed`` cache so the next read picks up the new contents.
        """
        if path is None:
            path = self.location
        if Path(path).name == "pyproject.toml" and Path(path) == Path(self.location):
            from pipenv.utils.locking import atomic_open_for_write
            from pipenv.utils.project_formats import write_manifest

            self._refuse_unknown_edit()
            document = tomlkit.parse(self.read())
            rendered = write_manifest(document, data, Path(path).parent)
            with atomic_open_for_write(
                path, encoding="utf-8", newline=self._newlines
            ) as f:
                f.write(rendered)
            if self.guard_writes:
                written = rendered.replace("\n", self._newlines)
                self._known_content = written.encode("utf-8")
            self._parsed_cache = self._parsed_mtime_ns = None
            return
        data = convert_toml_outline_tables(data, self._project)
        try:
            formatted_data = tomlkit.dumps(data).rstrip()
        except Exception:
            document = tomlkit.document()
            for category in self.get_package_categories():
                document[category] = tomlkit.table()
                # Convert things to inline tables — fancy :)
                for package in data.get(category, {}):
                    if hasattr(data[category][package], "keys"):
                        table = tomlkit.inline_table()
                        table.update(data[category][package])
                        document[category][package] = table
                    else:
                        document[category][package] = tomlkit.string(
                            data[category][package]
                        )
            formatted_data = tomlkit.dumps(document).rstrip()

        is_pipfile = Path(path).resolve() == Path(self.location).resolve()
        newlines = self._newlines if is_pipfile else DEFAULT_NEWLINES
        formatted_data = cleanup_toml(formatted_data)
        guarded = is_pipfile and self.guard_writes
        if guarded:
            expected = formatted_data.replace("\n", newlines).encode("utf-8")
            self._refuse_unknown_edit()
        try:
            with open(path, "w", encoding="utf-8", newline=newlines) as f:
                f.write(formatted_data)
        except BaseException:
            # A failed write can leave just a prefix on disk.
            if guarded:
                with contextlib.suppress(OSError):
                    partial = self._read_bytes()
                    if partial is not None and expected.startswith(partial):
                        self._known_content = partial
            raise
        if guarded:
            self._known_content = expected
        if is_pipfile:
            self._parsed_cache = None
            self._parsed_mtime_ns = None

    def snapshot(self) -> bytes | None:
        """Return the Pipfile's raw bytes (``None`` if it doesn't exist)."""
        self._known_content = self._read_bytes()
        return self._known_content

    def edited_since_snapshot(self) -> bool:
        """``True`` if something other than pipenv changed the file since."""
        return self._read_bytes() != self._known_content

    def _refuse_unknown_edit(self) -> None:
        if self.guard_writes and self.edited_since_snapshot():
            raise PipenvException("The Pipfile was edited before pipenv could write it.")

    @contextlib.contextmanager
    def guarded_write(self, content: bytes) -> Iterator[None]:
        """Let other code write ``content`` to the file in the block.

        Without this, such a write looks like an edit of somebody else, and a
        failed command does not undo it.
        """
        self._refuse_unknown_edit()
        yield
        self._known_content = content

    def _read_bytes(self) -> bytes | None:
        try:
            return Path(self.location).read_bytes()
        except FileNotFoundError:
            return None

    def restore(self, content: bytes | None) -> None:
        """Put back exactly what :meth:`snapshot` returned."""
        self._parsed_cache = None
        self._parsed_mtime_ns = None
        # Do not truncate a file that needs no change: the disk can be full.
        with contextlib.suppress(OSError):
            if self._read_bytes() == content:
                return
        if content is None:
            Path(self.location).unlink(missing_ok=True)
        elif Path(self.location).name == "pyproject.toml":
            from pipenv.utils.locking import atomic_open_for_write

            # It has more than the packages, so a failed write must not truncate it.
            with atomic_open_for_write(
                self.location, binary=True, replace_guard=self.guarded_write(content)
            ) as f:
                f.write(content)
        else:
            Path(self.location).write_bytes(content)

    # ---- key lookup / casing --------------------------------------------

    def get_package_name(self, package_name, category):
        """Return the Pipfile key (preserving casing) that matches a
        canonicalised package name, or the input name if absent.
        """
        section = self.parsed.get(category, {})
        normalized_name = canonicalize_name(package_name)
        for name in section:
            if canonicalize_name(name) == normalized_name:
                return name
        return package_name

    def get_entry(self, package_name, category):
        """Return the Pipfile entry for a package, regardless of casing."""
        name = self.get_package_name(package_name, category)
        return self.parsed.get(category, {}).get(name)

    @staticmethod
    def _category_comments(category):
        """Group standalone comments by the following package, or None for the footer.

        Capture these before tomlkit inserts a new key ahead of a subtable or
        moves a replaced package to the end of the section.
        """
        package_comments: dict[Any, list] = {}
        comments: list = []
        if isinstance(category, Table):
            for key, item in category.value.body:
                if key is not None:
                    if comments:
                        package_comments[key.key] = comments
                        comments = []
                elif isinstance(item, Comment):
                    comments.append((None, item))
        package_comments[None] = comments
        return package_comments

    def _sort_category(self, category, package_comments=None) -> Table:
        """Produce a sorted copy with each package's original comments."""
        if package_comments is None:
            package_comments = self._category_comments(category)

        table = tomlkit.table()
        if isinstance(category, Table):
            table.update(category.value)
        else:
            table.update(category)

        # A replacement can also change the spelling of the package key.
        replacements = {canonicalize_name(name): name for name in table}
        for name in list(package_comments):
            if name is not None and name not in table:
                replacement = replacements[canonicalize_name(name)]
                package_comments.setdefault(replacement, []).extend(
                    package_comments.pop(name)
                )

        # sort the table internally
        body: list = []
        for key, item in sorted(table._value._body, key=lambda t: t[0].key):
            body.extend(package_comments.get(key.key, ()))
            body.append((key, item))
        table._value._body[:] = body + package_comments[None]
        for index, (key, _) in enumerate(table._value._body):
            if key is None:
                continue
            assert isinstance(key, SingleKey)
            indices = table._value._map[key]
            if isinstance(indices, tuple):
                table._value._map[key] = (index,) + indices[1:]
            else:
                table._value._map[key] = index

        return table

    # ---- mutators -------------------------------------------------------

    def remove_package(self, package_name, category) -> bool:
        """Remove a package from the named category. Returns success."""
        p = self.parsed
        section = p.get(category, {})
        normalized_name = canonicalize_name(package_name)
        name = None
        for key in section:
            if canonicalize_name(key) == normalized_name:
                name = key
                break
        if name and name in section:
            del p[category][name]
            if self._project.settings.get("sort_pipfile"):
                p[category] = self._sort_category(p[category])
            self.write_toml(p)
            return True
        return False

    def reset_category(self, category) -> bool:
        """Wipe a category in the Pipfile (preserving its empty section)."""
        p = self.parsed
        if category in p:
            del p[category]
            p[category] = {}
            self.write_toml(p)
            return True
        return False

    def remove_packages(self, packages) -> None:
        """Remove every Pipfile entry matching the supplied package names."""
        parsed = self.parsed
        packages = {canonicalize_name(pkg) for pkg in packages}
        for category in self.get_package_categories():
            pipfile_section = parsed.get(category, {})
            pipfile_packages = {
                canonicalize_name(pkg_name) for pkg_name in pipfile_section
            }
            to_remove = packages & pipfile_packages
            for pkg in to_remove:
                pkg_name = self.get_package_name(pkg, category=category)
                if pkg_name:
                    del parsed[category][pkg_name]
        self.write_toml(parsed)

    def _entry_name(self, package, allow_build):
        # The update pass revisits each unnamed source with a new requirement.
        # Only install can start a build, never a lookup such as uninstall.
        link = package.link
        if link and not package.name:
            if link.url in self._install_names:
                return self._install_names[link.url]
            if allow_build:
                name = determine_package_name(package, allow_build=True)
                self._install_names[link.url] = name
                return name
        return determine_package_name(package)

    def generate_entry(
        self,
        package,
        pip_line,
        category=None,
        index_name=None,
        no_binary=False,
        pip_args=None,
        *,
        allow_build=False,
    ):
        """Build a Pipfile entry dict from an ``InstallRequirement`` and the
        raw pip-install line that produced it.
        """
        from pipenv.patched.pip._internal.req.req_install import InstallRequirement

        # Don't re-capitalize file URLs or VCSs.
        if not isinstance(package, InstallRequirement):
            package, req_name = expansive_install_req_from_line(package.strip())
        else:
            _, req_name = expansive_install_req_from_line(pip_line.strip())

        if req_name is None:
            req_name = self._entry_name(package, allow_build)
        path_specifier = determine_path_specifier(package)
        vcs_specifier = determine_vcs_specifier(package)
        name = self.get_package_name(req_name, category=category)
        normalized_name = pep423_name(req_name)

        extras = package.extras
        specifier = "*"
        if package.req and package.specifier:
            specifier = str(package.specifier)

        # Construct package requirement
        entry = {}
        if extras:
            entry["extras"] = sorted(extras)
        if path_specifier:
            editable = pip_line.startswith("-e")
            # Strip "-e" prefix to get the raw package reference from the install line.
            raw_ref = pip_line[2:].strip() if editable else pip_line.strip()
            if package.markers:
                raw_ref, _ = split_target_and_marker(raw_ref)
            raw_ref = raw_ref.strip('"').strip("'")
            # In "name[extra] @ file:///..." only the part after "@" is the reference.
            named_file_url = re.match(
                r"[\w.-]+\s*(?:\[[^\]]*\])?\s*@\s*(file:.*)", raw_ref
            )
            if named_file_url:
                raw_ref = named_file_url.group(1)
            # Use "file" for remote HTTP/HTTPS URLs and explicit file:// URLs;
            # use "path" for plain local filesystem paths (e.g. ".", "./lib").
            is_http_url = path_specifier.startswith(("http:", "https:"))
            is_file_url = raw_ref.startswith("file:")
            key = "file" if (is_http_url or is_file_url) else "path"
            if is_file_url:
                # Preserve the original file:// URL exactly as the user typed it.
                entry[key] = raw_ref
            else:
                # A local path is not percent-encoded.
                entry[key] = (
                    unquote(path_specifier) if is_http_url else str(path_specifier)
                )
                if editable:
                    entry[key] = normalize_editable_path_for_pip(entry[key])
            if editable:
                entry["editable"] = editable
        elif vcs_specifier:
            for vcs in VCS_LIST:
                if vcs in package.link.scheme:
                    if pip_line.startswith("-e"):
                        entry["editable"] = True
                        pip_line = pip_line.replace("-e ", "")
                    if "[" in pip_line and "]" in pip_line:
                        extras_section = pip_line.split("[")[1].split("]")[0]
                        entry["extras"] = sorted(
                            [extra.strip() for extra in extras_section.split(",")]
                        )
                    if "@ " in pip_line:
                        vcs_part = pip_line.split("@ ", 1)[1]
                    else:
                        vcs_part = pip_line
                    vcs_part = vcs_part.strip()
                    if package.markers:
                        vcs_part, _ = split_target_and_marker(vcs_part)
                    # When the host is an unexpanded environment variable
                    # (e.g. git+https://${GIT_REPO}@2.16), the revision lands in
                    # the parsed netloc rather than the path, so
                    # normalize_vcs_url() cannot see it. Split it here, before
                    # handing the URL over, otherwise the ref stays glued to
                    # the URL and git clone tries to fetch "...repo.git@2.16".
                    parsed_part = urlparse(vcs_part)
                    if "@" in parsed_part.netloc and not parsed_part.path:
                        prefix, _, suffix = vcs_part.rpartition("@")
                        # A revision is a literal tag/branch name, so it never
                        # contains an unexpanded ${VAR}; when the suffix is
                        # itself a variable it is the host, not a ref.
                        if (
                            suffix
                            and "$" not in suffix
                            and "://" not in suffix
                            and "/" not in suffix
                        ):
                            vcs_part = prefix
                            vcs_ref = suffix.split("#", 1)[0].strip()
                        else:
                            vcs_ref = ""
                    else:
                        vcs_ref = ""
                    vcs_url, path_ref = normalize_vcs_url(vcs_part)
                    vcs_ref = path_ref or vcs_ref
                    if vcs_ref:
                        entry["ref"] = vcs_ref.split("#", 1)[0].strip()
                    vcs_url = extract_vcs_url(vcs_url)
                    entry[vcs] = vcs_url

                    # Check and extract subdirectory fragment
                    if package.link.subdirectory_fragment:
                        entry["subdirectory"] = package.link.subdirectory_fragment
                    break
        else:
            entry["version"] = specifier

        if index_name:
            entry["index"] = index_name
        elif hasattr(package, "index"):
            entry["index"] = package.index

        # Include markers (e.g., sys_platform == 'win32') if present
        if package.markers:
            entry["markers"] = str(package.markers)

        # Store no_binary flag so pipenv re-applies --no-binary on future installs
        if no_binary:
            entry["no_binary"] = True

        if pip_args:
            entry["pip_args"] = list(pip_args)

        if len(entry) == 1 and "version" in entry:
            return name, normalized_name, specifier
        else:
            return name, normalized_name, entry

    def add_package(
        self,
        package,
        pip_line,
        dev=False,
        category=None,
        no_binary=False,
        pip_args=None,
    ):
        """Add a single package — generate entry + add to Pipfile."""
        category = category if category else "dev-packages" if dev else "packages"
        name, normalized_name, entry = self.generate_entry(
            package,
            pip_line,
            category=category,
            no_binary=no_binary,
            pip_args=pip_args,
            allow_build=True,
        )
        return self.add_entry(name, normalized_name, entry, category=category)

    @staticmethod
    def _move_comments(container, name, target):
        """Move the comments directly above ``name`` to directly above ``target``.

        Comments followed by a blank line stay: they may head a group of packages.
        """
        indices = container._map[SingleKey(name)]
        for end in indices if isinstance(indices, tuple) else (indices,):
            start = end
            while start and isinstance(container.body[start - 1][1], Comment):
                start -= 1
            first = container._map[SingleKey(target)]
            if not first < start < end:
                continue
            comments = container.body[start:end]
            container.body[first:end] = comments + container.body[first:start]
            for key, old in container._map.items():
                new = tuple(
                    index + len(comments) if first <= index < start else index
                    for index in (old if isinstance(old, tuple) else (old,))
                )
                container._map[key] = new if isinstance(old, tuple) else new[0]

    @staticmethod
    def _set_entry(document, category, normalized_name, entry):
        """Set a package, in place of its old entry under any spelling of the name.

        A new key goes to the end of the section, away from the comments above the
        old one and without the comment on its line.
        """
        section = document[category]
        canonical_name = canonicalize_name(normalized_name)
        old_names = [
            name for name in section.keys() if canonicalize_name(name) == canonical_name
        ]
        in_place = (
            old_names
            and isinstance(section, Table)
            and not isinstance(section[old_names[0]], (Table, AoT, OutOfOrderTableProxy))
        )
        for name in old_names[1:] if in_place else old_names:
            if in_place:
                Pipfile._move_comments(section.value, name, old_names[0])
            # A split section is a proxy, which is stale after a change.
            del document[category][name]
        if not in_place:
            document[category][normalized_name] = entry
            return
        if isinstance(entry, Mapping):
            value = tomlkit.inline_table()
            value.update(entry)
        else:
            value = tomlkit.item(entry)
        section.value._replace(old_names[0], normalized_name, value)
        # tomlkit renames the key in the document only, not in its dict views.
        for view in (section.value, section):
            dict.pop(view, old_names[0], None)
            dict.__setitem__(view, normalized_name, value)

    def add_entry(self, name, normalized_name, entry, category=None):
        """Write a prepared Pipfile entry to the named category."""
        # Read and append Pipfile.
        parsed_pipfile = self.parsed

        # Set empty group if it doesn't exist yet.
        if category not in parsed_pipfile:
            parsed_pipfile[category] = {}

        section = parsed_pipfile.get(category, {})
        sort = self._project.settings.get("sort_pipfile")
        comments = self._category_comments(section) if sort else None
        self._set_entry(parsed_pipfile, category, normalized_name, entry)

        if sort:
            parsed_pipfile[category] = self._sort_category(
                parsed_pipfile[category], comments
            )

        # Write Pipfile.
        self.write_toml(parsed_pipfile)
        return True, category, normalized_name

    def add_packages_batch(self, packages_data, dev=False, categories=None):
        """Add multiple packages to the Pipfile in a single write.

        Args:
            packages_data: List of ``(package, pip_line)`` tuples, or
                list of dicts with the pre-processed ``name``,
                ``normalized_name`` and ``entry`` keys.
            dev: When ``True`` and ``categories`` is unset, target
                ``dev-packages``.
            categories: Explicit categories to target.

        Returns:
            List of ``(newly_added, category, normalized_name)`` tuples
            — one per package processed.
        """
        if not packages_data:
            return []

        # Determine target categories
        if categories is None or (isinstance(categories, list) and not categories):
            categories = ["dev-packages" if dev else "packages"]
        elif isinstance(categories, str):
            categories = [categories]

        # Read Pipfile once
        parsed_pipfile = self.parsed
        results = []

        # Ensure all categories exist
        for category in categories:
            if category not in parsed_pipfile:
                parsed_pipfile[category] = {}

        comments = {}
        if self._project.settings.get("sort_pipfile"):
            comments = {
                category: self._category_comments(parsed_pipfile[category])
                for category in categories
            }

        # Process all packages
        for package_data in packages_data:
            if isinstance(package_data, tuple) and len(package_data) == 2:
                package, pip_line = package_data

                # Generate entry for this package
                name, normalized_name, entry = self.generate_entry(
                    package, pip_line, category=categories[0]
                )

                # Add to each specified category
                for category in categories:
                    self._set_entry(parsed_pipfile, category, normalized_name, entry)
                    results.append((True, category, normalized_name))

            elif isinstance(package_data, dict):
                # Handle pre-processed package data
                name = package_data.get("name")
                normalized_name = package_data.get("normalized_name")
                entry = package_data.get("entry")

                if name and normalized_name and entry:
                    for category in categories:
                        self._set_entry(parsed_pipfile, category, normalized_name, entry)
                        results.append((True, category, normalized_name))

        for category, package_comments in comments.items():
            parsed_pipfile[category] = self._sort_category(
                parsed_pipfile[category], package_comments
            )

        # Write Pipfile once at the end
        self.write_toml(parsed_pipfile)
        return results

    # ---- casing -----------------------------------------------------------

    def recase(self) -> None:
        """Walk packages/dev-packages and fix package name casing.

        Mode is read from the ``[pipenv] package_name_case`` Pipfile
        setting.  Three values are recognised:

        ``"off"`` (default, also when the key is absent or any falsy
        string): leave names as the user wrote them.

        ``"canonical"``: apply
        :func:`packaging.utils.canonicalize_name` to every entry — PEP 503
        normalization, fully offline.  Fast and deterministic.

        ``"pypi"``: legacy behaviour — issue one synchronous
        ``https://pypi.org/pypi/<name>/json`` probe per unknown name to
        learn the project's display capitalization (see
        :func:`pipenv.utils.internet.proper_case`).  Adds ~33 ms × N of
        sequential network latency on a fresh ``install -r``; pre-2026
        releases ran this unconditionally.

        The setting lives in the Pipfile rather than an environment
        variable because it is project-policy: every contributor on the
        project gets the same name-casing behaviour, instead of differing
        local defaults causing each ``pipenv install`` to bounce the
        Pipfile back and forth between commits.
        """
        mode = _normalize_package_name_case(
            self._project.settings.get("package_name_case")
        )
        if mode == "off":
            return
        if mode == "canonical":
            if self._apply_canonical_casing():
                self.write_toml(self.parsed)
            return
        # mode == "pypi"
        if self.ensure_proper_casing():
            self.write_toml(self.parsed)

    def _apply_canonical_casing(self) -> bool:
        """PEP 503 canonical normalization across ``packages`` and ``dev-packages``."""
        from pipenv.patched.pip._vendor.packaging.utils import canonicalize_name

        pfile = self.parsed
        changed = False
        for section_name in ("packages", "dev-packages"):
            section = pfile.get(section_name, {})
            for original in list(section.keys()):
                canonical = canonicalize_name(original)
                if canonical != original:
                    section[canonical] = section[original]
                    del section[original]
                    changed = True
        return changed

    def ensure_proper_casing(self) -> bool:
        """Apply proper-casing across ``packages`` and ``dev-packages``."""
        pfile = self.parsed
        casing_changed = self.proper_case_section(pfile.get("packages", {}))
        casing_changed |= self.proper_case_section(pfile.get("dev-packages", {}))
        return casing_changed

    def proper_case_section(self, section) -> bool:
        """Verify proper casing is retrieved, when available, for each
        dependency in the section.
        """
        changed_values = False
        unknown_names = [k for k in section if k not in set(self.proper_names)]
        # Replace each package with proper casing.
        for dep in unknown_names:
            try:
                # Get new casing for package name.
                new_casing = proper_case(dep)
            except OSError:
                # Unable to normalize package name.
                continue

            if new_casing != dep:
                changed_values = True
                self.register_proper_name(new_casing)
                # Replace old value with new value.
                old_value = section[dep]
                section[new_casing] = old_value
                del section[dep]
        return changed_values

    # ---- hash -------------------------------------------------------------

    def calculate_hash(self) -> str:
        """Compute a SHA-256 hash of the Pipfile that is stable regardless
        of package-name casing or separator style (PEP 503 / #4699).

        ``Sphinx`` and ``sphinx``, ``my_pkg`` and ``my-pkg``, etc. all
        hash to the same value so that minor edits to a Pipfile that
        don't change the resolved environment don't trigger
        unnecessary re-locks.

        The algorithm mirrors ``pipfile_models.Pipfile.get_hash()`` exactly,
        except every package-name key in ``[packages]``,
        ``[dev-packages]`` and any custom categories is replaced by its
        PEP 503 canonical form before serialisation. Returns an empty
        string when the Pipfile does not exist.
        """
        if not self.exists:
            return ""

        if Path(self.location).name == "pyproject.toml":
            from pipenv.utils.project_formats import (
                optional_dependency_refs,
                read_optional_dependencies,
            )

            raw = self.parsed
            doc = self._parse(self.read())
            includes = self._get_included_categories()
            optional_deps = read_optional_dependencies(doc)
            extra_refs = optional_dependency_refs(doc)
            if includes:
                raw = dict(raw)
                # An include counts even if it doesn't add a package.
                raw["_includes"] = {name: sorted(includes[name]) for name in includes}
            return self.hash_data(
                raw,
                optional_dependencies=optional_deps,
                optional_refs=extra_refs,
            )
        with open(self.location, encoding="utf-8-sig") as pf:
            raw = pipfile_models.Pipfile.load(pf)._data
        return self.hash_data(raw)

    @staticmethod
    def hash_data(raw, *, optional_dependencies=None, optional_refs=None):
        """Hash normalized dependency data, including a staged migration."""
        import hashlib
        import json

        from pipenv.patched.pip._vendor.packaging.utils import canonicalize_name

        def _normalize_section(section):
            """Return a new dict with all keys canonicalized (PEP 503)."""
            return {canonicalize_name(k): v for k, v in section.items()}

        data = {
            "_meta": {
                "sources": raw.get("source", {}),
                "requires": raw.get("requires", {}),
            },
            "default": _normalize_section(raw.get("packages", {})),
            "develop": _normalize_section(raw.get("dev-packages", {})),
        }
        for category, values in raw.items():
            if category in pipfile_models.HASH_EXCLUDED_SECTIONS:
                continue
            data[category] = _normalize_section(values)
        if optional_dependencies:
            data["_meta"]["optional_dependencies"] = {
                canonicalize_name(extra): _normalize_section(deps)
                for extra, deps in optional_dependencies.items()
            }
        if optional_refs:
            # Self-references count even when the referenced extra is empty.
            data["_meta"]["optional_refs"] = optional_refs

        content = json.dumps(data, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(content.encode("utf-8")).hexdigest()
