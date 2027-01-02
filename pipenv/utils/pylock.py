"""
PEP 751 pylock.toml file handling utilities.

This module provides functionality for reading and parsing pylock.toml files
as specified in PEP 751 (A file format to record Python dependencies for
installation reproducibility).
"""

import copy
import datetime
import json
import os
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import (
    Any,
)
from urllib.parse import urljoin, urlsplit, urlunsplit

from pipenv.utils import err
from pipenv.utils.fileutils import path_to_url
from pipenv.utils.locking import atomic_open_for_write
from pipenv.vendor import tomlkit


class PylockError(Exception):
    """Base exception for pylock.toml related errors."""


class PylockVersionError(PylockError):
    """Raised when the lock-version is not supported."""


class PylockFormatError(PylockError):
    """Raised when the pylock.toml file format is invalid."""


class PylockEnvironmentError(PylockError):
    """Raised when the pylock.toml file does not apply to the target environment."""


class PylockGenerationError(PylockError):
    """Raised when a pylock.toml file cannot be generated from Pipfile.lock."""


# pylock.toml is read several times per command; warn about a newer minor
# lock-version once per file.
_warned_newer_lock_versions: set[Path] = set()


@dataclass
class PylockFile:
    """Represents a pylock.toml file as specified in PEP 751."""

    path: Path
    data: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_lockfile(
        cls,
        lockfile_path: str | Path,
        pylock_path: str | Path | None = None,
        dev_groups: list[str] | None = None,
        resolver_files: Mapping[Any, Sequence[Any]] | None = None,
        lockfile_data: Mapping[str, Any] | None = None,
        record_attestation_identities: bool = False,
        previous_pylock: "PylockFile | None" = None,
        extras_data: Mapping[str, Mapping[str, Any]] | None = None,
    ) -> "PylockFile":
        """Create a PylockFile from a Pipfile.lock file.

        Args:
            lockfile_path: Path to the Pipfile.lock file
            pylock_path: Path to save the pylock.toml file, defaults to pylock.toml in the same directory
            dev_groups: List of dependency group names for develop packages (default: ['dev'])
            resolver_files: Distribution files the resolver reported, keyed by
                :func:`resolver_files_key`. Packages they cover need no
                Simple API request; the rest are looked up as before.
            lockfile_data: Pipfile.lock content to convert instead of reading
                ``lockfile_path``, which then need not exist (GH-6910).
            record_attestation_identities: When True, fetch PEP 740 provenance
                documents from the index and record publisher identities under
                ``[[packages.attestation-identities]]`` (GH-7069). Off by default.
            previous_pylock: Existing lock file to preserve foreign attestation
                identities from and to diff identity changes against when relocking.
                Loaded from ``pylock_path`` automatically if present and not supplied.
            extras_data: Locked packages keyed by optional dependency group name.

        Returns:
            A PylockFile instance

        Raises:
            FileNotFoundError: If the Pipfile.lock file doesn't exist
            ValueError: If the Pipfile.lock file is invalid
        """
        if isinstance(lockfile_path, str):
            lockfile_path = Path(lockfile_path)

        if lockfile_data is None and not lockfile_path.exists():
            raise FileNotFoundError(f"Pipfile.lock not found: {lockfile_path}")

        if pylock_path is None:
            pylock_path = lockfile_path.parent / "pylock.toml"
        elif isinstance(pylock_path, str):
            pylock_path = Path(pylock_path)

        previous_pylock = _load_previous_pylock(pylock_path, previous_pylock)

        # Default dev groups
        if dev_groups is None:
            dev_groups = ["dev"]

        if lockfile_data is None:
            try:
                with open(lockfile_path, encoding="utf-8-sig") as f:
                    lockfile_data = json.load(f)
            except Exception as e:
                raise ValueError(f"Invalid Pipfile.lock file: {e}") from e

        from pipenv.patched.pip._vendor.packaging.utils import canonicalize_name

        # Group names are PEP 735 normalized; category names are not, so
        # record which category each group came from for the way back.
        dev_groups = list(dict.fromkeys(canonicalize_name(group) for group in dev_groups))
        category_groups = {"default": ["default"], "develop": dev_groups}
        group_categories = {"default": "default"}
        for section in dict.fromkeys(["develop", *lockfile_data]):
            if section in {"_meta", "default"}:
                continue
            groups = category_groups.setdefault(section, [canonicalize_name(section)])
            for group in groups:
                owner = group_categories.setdefault(group, section)
                if owner != section:
                    raise ValueError(
                        f"Pipfile.lock categories {owner!r} and {section!r} both "
                        f"map to the dependency group {group!r}; rename the "
                        "category or choose different --dev-groups"
                    )
        del group_categories["default"]

        normalized_extras: dict[str, Mapping[str, Any]] = {}
        if extras_data:
            for extra_name, extra_packages in extras_data.items():
                normalized_extra = canonicalize_name(extra_name)
                normalized_extras[normalized_extra] = extra_packages or {}

        # Create the basic pylock.toml structure.  ``environments`` and
        # ``extras`` are only written when they have content: an empty
        # ``environments`` list is specified but can never match, and
        # installers must reject that (PEP 751).
        pylock_data: dict[str, Any] = {
            "lock-version": "1.0",
            "dependency-groups": list(
                dict.fromkeys(
                    group
                    for section, groups in category_groups.items()
                    if section != "default"
                    for group in groups
                )
            ),
            "default-groups": ["default"],  # Default group for non-dev packages
            "created-by": "pipenv",
            "packages": [],
        }
        if normalized_extras:
            pylock_data["extras"] = list(normalized_extras)

        # Add Python version requirement if present
        meta = lockfile_data.get("_meta", {})
        requires = meta.get("requires", {})
        if requires.get("python_full_version"):
            pylock_data["requires-python"] = f"=={requires['python_full_version']}"
        elif "python_version" in requires:
            version = str(requires["python_version"])
            # A pylock import can store an entire specifier in python_version.
            has_operator = version.lstrip().startswith(("<", ">", "=", "!", "~"))
            pylock_data["requires-python"] = version if has_operator else f">={version}"

        # Extract sources and build index URL map
        sources = meta.get("sources", [])
        index_url_map = {}  # Map source name to URL
        source_map = {}
        default_index = "https://pypi.org/simple/"
        if sources:
            for source in sources:
                source_name = source.get("name", "")
                source_url = source.get("url", "")
                if source_name and source_url:
                    # Convert to simple API URL format
                    index_url_map[source_name] = source_url.rstrip("/") + "/"
                    source_map[source_name] = source
            # Use the first source as default
            if sources and sources[0].get("url"):
                default_index = sources[0]["url"].rstrip("/") + "/"

        # Guard every category, including default, so an unconditional shared
        # dependency can be recovered when installing a custom category alone.
        entries_by_name: dict[str, Any] = {}
        simple_provenance_cache: dict[tuple[str, str], dict[str, str]] = {}
        provenance_doc_cache: dict[str, list[dict[str, Any]]] = {}
        for section, groups in category_groups.items():
            group_marker = " or ".join(
                f"'{group}' in dependency_groups" for group in groups
            )
            _record_lockfile_packages(
                pylock_data["packages"],
                entries_by_name,
                lockfile_data.get(section, {}),
                group_marker,
                index_url_map=index_url_map,
                source_map=source_map,
                sources=sources,
                default_index=default_index,
                resolver_files=resolver_files,
                record_attestation_identities=record_attestation_identities,
                simple_provenance_cache=simple_provenance_cache,
                provenance_doc_cache=provenance_doc_cache,
            )

        for extra_name, packages in normalized_extras.items():
            _record_lockfile_packages(
                pylock_data["packages"],
                entries_by_name,
                packages,
                f"'{extra_name}' in extras",
                index_url_map=index_url_map,
                source_map=source_map,
                sources=sources,
                default_index=default_index,
                resolver_files=resolver_files,
                record_attestation_identities=record_attestation_identities,
                simple_provenance_cache=simple_provenance_cache,
                provenance_doc_cache=provenance_doc_cache,
            )

        _reconcile_previous_attestation_identities(
            previous_pylock,
            pylock_data["packages"],
            record_attestation_identities=record_attestation_identities,
        )

        # Add tool.pipenv section with metadata
        # TODO(T_F.8): surface ``[tool.pipenv] resolver = "..."`` here
        # so a pylock.toml-only project can pin a non-default resolver
        # backend (sign-off 2026-05-12 answer 1).  T_F.5 lays the
        # framework; populating this field is deferred to the uv-backend
        # follow-up initiative.
        tool_metadata: dict[str, Any] = {
            "generated_from": "Pipfile.lock",
            "generation_date": datetime.datetime.now(datetime.UTC).isoformat(),
            "categories": group_categories,
        }
        # Record the hash of the Pipfile this lock was generated from so
        # ``pipenv install --deploy`` can still detect a drifted Pipfile
        # when only ``pylock.toml`` is committed (GH-6879).
        pipfile_hash = meta.get("hash", {}).get("sha256")
        if pipfile_hash:
            tool_metadata["pipfile_hash"] = pipfile_hash
        pylock_data["tool"] = {"pipenv": tool_metadata}

        instance = cls(path=pylock_path, data=pylock_data)
        return instance

    @classmethod
    def from_path(cls, path: str | Path) -> "PylockFile":
        """Load a pylock.toml file from the given path.

        Args:
            path: Path to the pylock.toml file

        Returns:
            A PylockFile instance

        Raises:
            FileNotFoundError: If the file doesn't exist
            PylockFormatError: If the file is not a valid pylock.toml file
            PylockVersionError: If the lock-version is not supported
        """
        if isinstance(path, str):
            path = Path(path)

        if not path.exists():
            raise FileNotFoundError(f"Pylock file not found: {path}")

        try:
            with open(path, encoding="utf-8-sig") as f:
                content = f.read()
                data = tomlkit.parse(content)
                # Convert tomlkit objects to Python native types
                data_dict = {}
                for key, value in data.items():
                    if isinstance(
                        value,
                        (tomlkit.items.Table, tomlkit.items.AoT, tomlkit.items.Array),
                    ):
                        data_dict[key] = value.unwrap()
                    else:
                        data_dict[key] = value
        except Exception as e:
            raise PylockFormatError(f"Invalid pylock.toml file: {e}") from e

        # Validate lock-version
        lock_version = data_dict.get("lock-version")
        if lock_version is None or lock_version == "":
            raise PylockFormatError("Missing required field: lock-version")
        if not isinstance(lock_version, str):
            raise PylockVersionError(f"Invalid lock-version: {lock_version!r}")

        # Currently, we support version 1.0. PEP 751 requires an error for an
        # unsupported major version; a newer minor version is still readable,
        # so warn that keys it adds are ignored.
        major, _, minor = lock_version.partition(".")
        if not (major.isdigit() and minor.isdigit()):
            raise PylockVersionError(f"Invalid lock-version: {lock_version}")
        if int(major) != 1:
            raise PylockVersionError(
                f"Unsupported lock-version: {lock_version}. Only version 1.0 is supported."
            )
        if int(minor) > 0 and path.resolve() not in _warned_newer_lock_versions:
            _warned_newer_lock_versions.add(path.resolve())
            err.print(
                f"Warning: {path} has lock-version {lock_version}, "
                "newer than the 1.0 pipenv supports; keys added after 1.0 are "
                "ignored.",
                style="bold yellow",
                markup=False,
                emoji=False,
            )

        return cls(path=path, data=data_dict)

    def validation_errors(self) -> list[str]:
        """Return all PEP 751 structural violations in this lock file."""
        errors: list[str] = []

        lock_version = self.data.get("lock-version")
        if not isinstance(lock_version, str) or not re.fullmatch(r"1\.\d+", lock_version):
            errors.append(
                f"Unsupported or invalid lock-version {lock_version!r}; expected '1.0'"
            )

        if "created-by" not in self.data:
            errors.append("Missing required field: created-by")
        elif not isinstance(self.data.get("created-by"), str):
            errors.append("created-by must be a string")

        def validate_string_array(key: str) -> list[str]:
            array_errors, strings = _string_array_errors(self.data, key)
            errors.extend(array_errors)
            return strings

        requires_python = self.data.get("requires-python")
        if requires_python is not None and not isinstance(requires_python, str):
            errors.append("requires-python must be a string")

        validate_string_array("environments")
        validate_string_array("extras")
        dependency_groups = validate_string_array("dependency-groups")
        default_groups = validate_string_array("default-groups")
        repeated_groups = []
        for group in default_groups:
            if group in dependency_groups and group not in repeated_groups:
                repeated_groups.append(group)
        if repeated_groups:
            errors.append(
                "default-groups must not repeat dependency-groups entries: "
                + ", ".join(repr(group) for group in repeated_groups)
            )

        # ``sources`` is a pipenv extension conversion consumes, so a
        # malformed value must be reported here instead of being split
        # into characters or keys during conversion.
        if "sources" in self.data:
            errors.extend(_sources_validation_errors(self.data["sources"]))

        if "packages" not in self.data:
            errors.append("Missing required field: packages")
            packages: list[Any] = []
        elif not isinstance(self.data.get("packages"), list):
            errors.append("packages must be an array of tables")
            packages = []
        else:
            packages = self.data["packages"]

        for index, package in enumerate(packages):
            if not isinstance(package, dict):
                errors.append(f"packages[{index}]: package entry must be a table")
                continue
            errors.extend(self._package_validation_errors(index, package))

        return errors

    def _package_validation_errors(
        self, index: int, package: dict[str, Any]
    ) -> list[str]:
        errors: list[str] = []
        location = f"packages[{index}]"
        name = package.get("name")
        if not isinstance(name, str) or not name:
            errors.append(f"{location}: name is required")
            label = location
        else:
            label = f"{location} ({name})"

        errors.extend(
            _package_string_field_errors(
                label,
                package,
                ("version", "marker", "requires-python", "index"),
            )
        )

        index_url = package.get("index")
        if isinstance(index_url, str) and index_url and _is_malformed_url(index_url):
            # Do not echo the URL: it may carry credentials.
            errors.append(f"{label}: index is not a valid URL")

        direct_fields = [
            field
            for field in ("vcs", "directory", "archive")
            if field in package and package[field] is not None
        ]
        has_wheels = bool(package.get("wheels"))
        has_sdist = bool(package.get("sdist"))
        has_distribution = has_wheels or has_sdist

        if len(direct_fields) > 1:
            errors.append(f"{label}: vcs, directory, and archive are mutually exclusive")
        if direct_fields and has_distribution:
            errors.append(
                f"{label}: vcs, directory, and archive cannot be combined with "
                "wheels or sdist"
            )
        if not direct_fields and not has_distribution:
            if "index" in package:
                errors.append(
                    f"{label}: packages with an index must include wheels and/or sdist"
                )
            else:
                errors.append(
                    f"{label}: exactly one of vcs, directory, or archive must "
                    "be set when sdist and wheels are not set"
                )

        def check_string_fields(
            entry: dict[str, Any], entry_label: str, fields: Any
        ) -> None:
            errors.extend(
                f"{entry_label}.{field_name} must be a string"
                for field_name in fields
                if field_name in entry
                and entry[field_name] is not None
                and not isinstance(entry[field_name], str)
            )
            hashes = entry.get("hashes")
            if hashes is not None and not isinstance(hashes, dict):
                errors.append(f"{entry_label}.hashes must be a table")
            if isinstance(hashes, dict):
                errors.extend(
                    f"{entry_label}.hashes.{algorithm} must be a string"
                    for algorithm, value in hashes.items()
                    if not isinstance(value, str)
                )

        def check_required_location(
            entry: dict[str, Any], entry_label: str, fields: Any
        ) -> None:
            # A present-but-non-string value is already reported by
            # check_string_fields; only report a location that is absent,
            # None, or empty, which conversion cannot use at all.
            if not any(
                isinstance(entry.get(field_name), str) and entry[field_name]
                for field_name in fields
            ) and not any(
                entry.get(field_name) is not None
                and not isinstance(entry.get(field_name), str)
                for field_name in fields
            ):
                prefix, _, short_label = entry_label.rpartition(": ")
                joined = " or ".join(f"{short_label}.{f}" for f in fields)
                errors.append(f"{prefix}: {joined} is required")

        if "vcs" in package and package["vcs"] is not None:
            vcs = package["vcs"]
            if not isinstance(vcs, dict):
                errors.append(f"{label}: vcs must be a table")
            else:
                if (
                    "commit-id" not in vcs
                    or not isinstance(vcs["commit-id"], str)
                    or not vcs["commit-id"]
                ):
                    errors.append(f"{label}: vcs.commit-id is required")
                if not isinstance(vcs.get("type"), str) or not vcs["type"]:
                    if vcs.get("type") is None or isinstance(vcs.get("type"), str):
                        errors.append(f"{label}: vcs.type is required")
                check_required_location(vcs, f"{label}: vcs", ("url", "path"))
                check_string_fields(
                    vcs,
                    f"{label}: vcs",
                    ("type", "url", "path", "requested-revision", "subdirectory"),
                )

        if "directory" in package and package["directory"] is not None:
            directory = package["directory"]
            if not isinstance(directory, dict):
                errors.append(f"{label}: directory must be a table")
            else:
                if "version" in package:
                    errors.append(
                        f"{label}: version must not be set for directory entries"
                    )
                check_required_location(directory, f"{label}: directory", ("path",))
                editable = directory.get("editable")
                if editable is not None and not isinstance(editable, bool):
                    errors.append(f"{label}: directory.editable must be a boolean")
                check_string_fields(
                    directory, f"{label}: directory", ("path", "subdirectory")
                )

        if "archive" in package and package["archive"] is not None:
            archive = package["archive"]
            if not isinstance(archive, dict):
                errors.append(f"{label}: archive must be a table")
            else:
                if not self._has_at_least_one_hash(archive) and not (
                    archive.get("hashes") is not None
                    and not isinstance(archive.get("hashes"), dict)
                ):
                    errors.append(f"{label}: archive must include at least one hash")
                check_required_location(archive, f"{label}: archive", ("url", "path"))
                check_string_fields(
                    archive, f"{label}: archive", ("name", "url", "path", "subdirectory")
                )

        if "sdist" in package and package["sdist"] is not None:
            sdist = package["sdist"]
            if not isinstance(sdist, dict):
                errors.append(f"{label}: sdist must be a table")
            else:
                if not self._has_at_least_one_hash(sdist) and not (
                    sdist.get("hashes") is not None
                    and not isinstance(sdist.get("hashes"), dict)
                ):
                    errors.append(f"{label}: sdist must include at least one hash")
                check_string_fields(sdist, f"{label}: sdist", ("name", "url", "path"))

        if "wheels" in package and package["wheels"] is not None:
            wheels = package["wheels"]
            if not isinstance(wheels, list):
                errors.append(f"{label}: wheels must be an array of tables")
            else:
                for wheel_index, wheel in enumerate(wheels):
                    wheel_label = f"{label}: wheels[{wheel_index}]"
                    if not isinstance(wheel, dict):
                        errors.append(f"{wheel_label} must be a table")
                    else:
                        if not self._has_at_least_one_hash(wheel) and not (
                            wheel.get("hashes") is not None
                            and not isinstance(wheel.get("hashes"), dict)
                        ):
                            errors.append(f"{wheel_label} must include at least one hash")
                        check_string_fields(wheel, wheel_label, ("name", "url", "path"))

        errors.extend(
            f"{label}: {error}"
            for error in _attestation_identities_validation_errors(package)
        )

        errors.extend(
            f"{label}: {error}" for error in _tool_hashes_validation_errors(package)
        )
        return errors

    @staticmethod
    def _has_at_least_one_hash(entry: dict[str, Any]) -> bool:
        hashes = entry.get("hashes")
        return isinstance(hashes, dict) and bool(hashes)

    def validate(self) -> None:
        """Validate this lock file against PEP 751.

        Raises:
            PylockFormatError: If any structural violations are found, with
                every violation listed in the exception message.
        """
        errors = self.validation_errors()
        if errors:
            raise PylockFormatError("\n".join(errors))

    def raise_for_malformed_fields(self) -> None:
        """Reject malformed shapes in the fields install/sync read directly.

        The install/sync path reads extras and selects dependency
        groups before converting, without validating first, so this
        structural check must run before either of those reads --
        otherwise a malformed ``packages`` entry or group list crashes
        with ``AttributeError``/``TypeError`` instead of a format
        error naming the field. Narrower than :meth:`validate`: only
        the fields that path consumes are checked.

        Raises:
            PylockFormatError: If any consumed field is malformed,
                with every violation listed in the exception message.
        """
        errors = _conversion_field_errors(self.data)
        if errors:
            raise PylockFormatError("\n".join(errors))

    @classmethod
    def from_pyproject(
        cls,
        pyproject_path: str | Path,
        pylock_path: str | Path | None = None,
    ) -> "PylockFile":
        """Create a PylockFile skeleton from a pyproject.toml file.

        This reads the dependencies from pyproject.toml and creates a pylock.toml
        structure. Note: This does NOT resolve dependencies - it only reads
        the declared dependencies. Use a locker to resolve and populate full details.

        Args:
            pyproject_path: Path to the pyproject.toml file
            pylock_path: Path to save the pylock.toml file

        Returns:
            A PylockFile instance with declared dependencies (unresolved)

        Raises:
            FileNotFoundError: If the pyproject.toml file doesn't exist
            ValueError: If the pyproject.toml file is invalid
        """
        if isinstance(pyproject_path, str):
            pyproject_path = Path(pyproject_path)

        if not pyproject_path.exists():
            raise FileNotFoundError(f"pyproject.toml not found: {pyproject_path}")

        if pylock_path is None:
            pylock_path = pyproject_path.parent / "pylock.toml"
        elif isinstance(pylock_path, str):
            pylock_path = Path(pylock_path)

        try:
            with open(pyproject_path, encoding="utf-8-sig") as f:
                pyproject_data = tomlkit.parse(f.read())
        except Exception as e:
            raise ValueError(f"Invalid pyproject.toml file: {e}") from e

        # Extract project metadata (PEP 621)
        project = pyproject_data.get("project", {})
        project_name = project.get("name", "")
        requires_python = project.get("requires-python", "")

        # Create the basic pylock.toml structure
        pylock_data: dict[str, Any] = {
            "lock-version": "1.0",
            "environments": [],
            "created-by": "pipenv",
            "packages": [],
        }

        if requires_python:
            pylock_data["requires-python"] = requires_python

        # Extract dependencies from [project.dependencies] (PEP 621)
        dependencies = project.get("dependencies", [])

        # Extract optional dependencies for extras (PEP 621)
        optional_deps = project.get("optional-dependencies", {})
        extras = list(optional_deps.keys())
        if extras:
            pylock_data["extras"] = extras

        # Extract dependency groups (PEP 735)
        dependency_groups_data = pyproject_data.get("dependency-groups", {})
        dependency_groups = list(dependency_groups_data.keys())
        if dependency_groups:
            pylock_data["dependency-groups"] = dependency_groups

        # Default groups (main dependencies)
        pylock_data["default-groups"] = ["default"] if dependencies else []

        # Parse main dependencies
        for dep in dependencies:
            package = cls._parse_dependency_string(dep)
            if package:
                pylock_data["packages"].append(package)

        # Parse optional dependencies (extras)
        for extra_name, extra_deps in optional_deps.items():
            for dep in extra_deps:
                package = cls._parse_dependency_string(dep)
                if package:
                    # Add marker for extra
                    existing_marker = package.get("marker", "")
                    extra_marker = f"'{extra_name}' in extras"
                    if existing_marker:
                        package["marker"] = f"({extra_marker}) and ({existing_marker})"
                    else:
                        package["marker"] = extra_marker
                    pylock_data["packages"].append(package)

        # Resolve PEP 735 includes and share one entry across the groups that
        # select it, so selecting both an include and its parent is unambiguous.
        from pipenv.patched.pip._vendor.packaging.dependency_groups import (
            DependencyGroupResolver,
        )
        from pipenv.patched.pip._vendor.packaging.utils import canonicalize_name

        resolver = DependencyGroupResolver(dependency_groups_data)
        groups_by_package: dict[tuple[str, str], set[str]] = {}
        for group_name in dependency_groups:
            for requirement in resolver.resolve(group_name):
                name = canonicalize_name(requirement.name)
                marker = str(requirement.marker) if requirement.marker else ""
                groups_by_package.setdefault((name, marker), set()).add(group_name)

        for (name, marker), groups in groups_by_package.items():
            group_marker = " or ".join(
                f"'{group}' in dependency_groups" for group in sorted(groups)
            )
            if marker:
                group_marker = f"({group_marker}) and ({marker})"
            pylock_data["packages"].append({"name": name, "marker": group_marker})

        # Add tool.pipenv section with metadata
        pylock_data["tool"] = {
            "pipenv": {
                "generated_from": "pyproject.toml",
                "project_name": project_name,
                "generation_date": datetime.datetime.now(datetime.UTC).isoformat(),
            }
        }

        return cls(path=pylock_path, data=pylock_data)

    @staticmethod
    def _parse_dependency_string(dep_string: str) -> dict[str, Any] | None:
        """Parse a PEP 508 dependency string into a package dict.

        Args:
            dep_string: A PEP 508 dependency specifier (e.g., "requests>=2.28.0")

        Returns:
            A dict with 'name' and optionally 'marker', or None if parsing fails
        """
        if not dep_string or not isinstance(dep_string, str):
            return None

        try:
            # Use pip's requirement parser
            from pipenv.patched.pip._vendor.packaging.requirements import Requirement
            from pipenv.patched.pip._vendor.packaging.utils import canonicalize_name

            req = Requirement(dep_string)
            package: dict[str, Any] = {"name": canonicalize_name(req.name)}

            # Add marker if present
            if req.marker:
                package["marker"] = str(req.marker)

            return package
        except Exception:
            # Fallback: simple name extraction
            match = re.match(r"^([a-zA-Z0-9][-a-zA-Z0-9._]*)", dep_string)
            if match:
                return {"name": match.group(1).lower()}
            return None

    def write(self) -> bytes:
        """Write pylock.toml and return the published bytes.

        Raises:
            OSError: If there is an error writing the file
        """
        try:
            # Ensure all values are properly formatted for TOML
            # Create a deep copy of the data to avoid modifying the original
            data_copy: dict[str, Any] = {}
            for key, value in self.data.items():
                if isinstance(value, dict):
                    data_copy[key] = value.copy()
                elif isinstance(value, list):
                    data_copy[key] = value.copy()
                else:
                    data_copy[key] = value

            # Convert None values to empty strings or arrays
            for key in ["dependency-groups", "default-groups"]:
                if key in data_copy:
                    if data_copy[key] is None:
                        data_copy[key] = []

            # An empty ``environments`` list is "specified" but can never
            # match, so strict installers refuse the file; leave it out when
            # there is nothing to put in it.  ``extras`` gets the same
            # treatment.  Older files with empty lists are still readable.
            for key in ["environments", "extras"]:
                if key in data_copy and not data_copy[key]:
                    del data_copy[key]

            # Convert the data to a TOML document
            doc = tomlkit.document()

            # Add top-level keys in a specific order for readability
            for key in [
                "lock-version",
                "environments",
                "requires-python",
                "extras",
                "dependency-groups",
                "default-groups",
                "created-by",
            ]:
                if key in data_copy:
                    doc[key] = data_copy[key]

            # Add packages
            if "packages" in data_copy:
                doc["packages"] = tomlkit.aot()
                for package in data_copy["packages"]:
                    pkg_table = tomlkit.table()

                    # Add basic package info first for better readability
                    for key in ["name", "version", "marker", "requires-python"]:
                        if key in package:
                            pkg_table[key] = package[key]

                    # Add remaining keys except wheels, sdist, attestation-identities, and tool
                    for k, v in package.items():
                        if k not in {
                            "name",
                            "version",
                            "marker",
                            "requires-python",
                            "wheels",
                            "sdist",
                            "attestation-identities",
                            "tool",
                        }:
                            pkg_table[k] = v

                    # Add wheels as an array of tables with better formatting
                    if "wheels" in package:
                        wheels_array = tomlkit.array()
                        wheels_array.multiline(True)

                        for wheel in package["wheels"]:
                            wheel_table = tomlkit.inline_table()

                            # Add wheel properties in a specific order
                            for key in ["name", "upload-time", "url", "size"]:
                                if key in wheel:
                                    wheel_table[key] = wheel[key]

                            # Add hashes as a table
                            if "hashes" in wheel:
                                hashes_table = tomlkit.inline_table()
                                for hash_algo, hash_value in wheel["hashes"].items():
                                    hashes_table[hash_algo] = hash_value
                                wheel_table["hashes"] = hashes_table

                            wheels_array.append(wheel_table)

                        pkg_table["wheels"] = wheels_array

                    # Add sdist as a table
                    if "sdist" in package:
                        sdist_table = tomlkit.inline_table()

                        # Add sdist properties in a specific order
                        for key in ["name", "upload-time", "url", "size"]:
                            if key in package["sdist"]:
                                sdist_table[key] = package["sdist"][key]

                        # Add hashes as a table
                        if "hashes" in package["sdist"]:
                            hashes_table = tomlkit.inline_table()
                            for hash_algo, hash_value in package["sdist"][
                                "hashes"
                            ].items():
                                hashes_table[hash_algo] = hash_value
                            sdist_table["hashes"] = hashes_table

                        pkg_table["sdist"] = sdist_table

                    # Add attestation-identities as [[packages.attestation-identities]]
                    if package.get("attestation-identities"):
                        pkg_table["attestation-identities"] = _attestation_identities_aot(
                            package["attestation-identities"]
                        )

                    # Add per-package tool table last so subtables follow scalar keys
                    if "tool" in package:
                        pkg_table["tool"] = package["tool"]

                    doc["packages"].append(pkg_table)

            # Add tool section
            if "tool" in data_copy:
                tool_table = tomlkit.table()
                for tool_name, tool_data in data_copy["tool"].items():
                    tool_section = tomlkit.table()
                    for k, v in tool_data.items():
                        tool_section[k] = v
                    tool_table[tool_name] = tool_section
                doc["tool"] = tool_table

            # Write the document to the file with proper formatting
            with atomic_open_for_write(self.path, binary=True) as f:
                content = tomlkit.dumps(doc)
                # Ensure there's a blank line between package entries for readability
                content = content.replace("[[packages]]\n", "\n[[packages]]\n")
                output = content.replace("\n", os.linesep).encode("utf-8")
                f.write(output)
            return output

        except Exception as e:
            err.print(
                f"Error writing pylock.toml: {e}",
                style="bold red",
                markup=False,
                emoji=False,
            )
            raise OSError(f"Error writing pylock.toml: {e}") from e

    @property
    def lock_version(self) -> str:
        """Get the lock-version."""
        return self.data.get("lock-version", "")

    @property
    def environments(self) -> list[str]:
        """Get the environments list."""
        return self.data.get("environments", [])

    @property
    def requires_python(self) -> str | None:
        """Get the requires-python value."""
        return self.data.get("requires-python")

    @property
    def extras(self) -> list[str]:
        """Get the extras list."""
        return self.data.get("extras", [])

    @property
    def dependency_groups(self) -> list[str]:
        """Get the dependency-groups list."""
        return self.data.get("dependency-groups", [])

    @property
    def default_groups(self) -> list[str]:
        """Get the default-groups list."""
        return self.data.get("default-groups", [])

    @property
    def created_by(self) -> str:
        """Get the created-by value."""
        return self.data.get("created-by", "")

    @property
    def packages(self) -> list[dict[str, Any]]:
        """Get the packages list."""
        return self.data.get("packages", [])

    @property
    def tool(self) -> dict[str, Any]:
        """Get the tool table."""
        tool = self.data.get("tool", {})
        if not isinstance(tool, dict):
            raise PylockFormatError("The tool field must be a table")
        return tool

    @property
    def _pipenv_tool(self) -> dict[str, Any]:
        pipenv_tool = self.tool.get("pipenv", {})
        if not isinstance(pipenv_tool, dict):
            raise PylockFormatError("The tool.pipenv field must be a table")
        return pipenv_tool

    @property
    def pipfile_hash(self) -> str | None:
        """Return the Pipfile hash recorded when pipenv generated this file.

        ``pylock.toml`` has no ``_meta`` block, so pipenv stores the hash in
        ``[tool.pipenv]``. Files generated by older pipenv versions (or by
        other tools) have no hash, and ``None`` is returned.
        """
        pipfile_hash = self._pipenv_tool.get("pipfile_hash")
        if pipfile_hash is not None and not isinstance(pipfile_hash, str):
            raise PylockFormatError("The tool.pipenv.pipfile_hash field must be a string")
        return pipfile_hash or None

    def get_packages_for_environment(
        self,
        extras: set[str] | None = None,
        dependency_groups: set[str] | None = None,
        environment: dict[str, str] | None = None,
    ) -> list[dict[str, Any]]:
        """Get packages that should be installed for the given environment.

        Args:
            extras: Set of extras to include
            dependency_groups: Set of dependency groups to include
            environment: Marker variables that override the running
                interpreter's (e.g. the target virtualenv's Python version)

        Returns:
            List of package dictionaries that should be installed
        """
        from pipenv.patched.pip._vendor.packaging.markers import (
            InvalidMarker,
            Marker,
        )

        # Set up extras and dependency_groups for marker evaluation
        _extras = frozenset(extras) if extras is not None else frozenset()
        if dependency_groups is not None:
            _dependency_groups = frozenset(dependency_groups)
        else:
            if not isinstance(self.default_groups, list):
                raise PylockFormatError("default-groups must be an array of strings")
            for index, group in enumerate(self.default_groups):
                if not isinstance(group, str):
                    raise PylockFormatError(f"default-groups[{index}] must be a string")
            _dependency_groups = frozenset(self.default_groups)

        if not isinstance(self.packages, list):
            raise PylockFormatError("packages must be an array of tables")

        result = []

        for package in self.packages:
            if not isinstance(package, dict):
                raise PylockFormatError("package entry must be a table")
            # Check if the package has a marker
            marker_str = package.get("marker")
            if marker_str is not None and not isinstance(marker_str, str):
                raise PylockFormatError(
                    f"Package {package.get('name')!r}: marker must be a string"
                )
            if marker_str:
                try:
                    marker = Marker(marker_str)
                    # Evaluate the marker with the lock_file context
                    # which supports extras and dependency_groups as sets
                    marker_environment = {
                        **(environment or {}),
                        "extras": _extras,
                        "dependency_groups": _dependency_groups,
                    }
                    if not marker.evaluate(
                        environment=marker_environment, context="lock_file"
                    ):
                        # Marker does not match, skip this package
                        continue
                except InvalidMarker:
                    # If the marker is invalid, include the package anyway
                    # to be safe and let the installer handle it
                    pass

            result.append(package)

        return result

    def check_environment(
        self,
        extras: set[str] | None = None,
        dependency_groups: set[str] | None = None,
        environment: dict[str, str] | None = None,
    ) -> None:
        """Check that the lock applies to the environment being installed for.

        PEP 751 requires installers to raise an error when the top-level
        ``requires-python``, the ``environments`` list, or the
        ``requires-python`` of a package that would be installed excludes the
        environment.

        Args:
            extras: Set of extras to include
            dependency_groups: Set of dependency groups to include
            environment: Marker variables that override the running
                interpreter's (e.g. the target virtualenv's Python version)

        Raises:
            PylockEnvironmentError: If the lock doesn't apply to the environment
            PylockFormatError: If a ``requires-python`` or environment marker
                is invalid
        """
        from pipenv.patched.pip._vendor.packaging.markers import (
            InvalidMarker,
            Marker,
            default_environment,
        )
        from pipenv.patched.pip._vendor.packaging.specifiers import (
            InvalidSpecifier,
            SpecifierSet,
        )

        target_environment = {**default_environment(), **(environment or {})}
        python_version = target_environment["python_full_version"]

        def satisfies(requires_python: str) -> bool:
            try:
                specifier = SpecifierSet(requires_python)
            except InvalidSpecifier as exc:
                raise PylockFormatError(
                    f"Invalid requires-python: {requires_python!r}"
                ) from exc
            return specifier.contains(python_version, prereleases=True)

        if self.requires_python is not None and not isinstance(self.requires_python, str):
            raise PylockFormatError("requires-python must be a string")
        if self.requires_python and not satisfies(self.requires_python):
            raise PylockEnvironmentError(
                f"Python {python_version} does not satisfy the lock file's "
                f"requires-python {self.requires_python!r}"
            )

        if self.environments is not None and not isinstance(self.environments, list):
            raise PylockFormatError("environments must be an array of strings")
        for index, marker in enumerate(self.environments or []):
            if not isinstance(marker, str):
                raise PylockFormatError(f"environments[{index}] must be a string")
        if self.environments:
            try:
                markers = [Marker(marker) for marker in self.environments]
            except InvalidMarker as e:
                raise PylockFormatError(f"Invalid marker in environments: {e}") from e
            if not any(
                marker.evaluate(environment=target_environment) for marker in markers
            ):
                raise PylockEnvironmentError(
                    "The environment does not match any of the lock file's "
                    f"environments: {self.environments}"
                )

        seen = set()
        for package in self.get_packages_for_environment(
            extras=extras,
            dependency_groups=dependency_groups,
            environment=environment,
        ):
            raw_name = package.get("name", "")
            if not isinstance(raw_name, str):
                raise PylockFormatError("package name must be a string")
            name = raw_name.lower()
            if name in seen:
                raise PylockFormatError(
                    f"Package {name!r} has multiple entries that match the selected "
                    "groups and environment; they must narrow down to a single entry"
                )
            seen.add(name)
            requires_python = package.get("requires-python")
            if requires_python is not None and not isinstance(requires_python, str):
                raise PylockFormatError(
                    f"Package {package.get('name')!r}: requires-python must be a string"
                )
            if requires_python and not satisfies(requires_python):
                raise PylockEnvironmentError(
                    f"Python {python_version} does not satisfy the requires-python "
                    f"{requires_python!r} of package {package.get('name')!r}"
                )

    def _narrow_package_entries(
        self,
        environment: dict[str, str] | None = None,
        packages: list[dict[str, Any]] | None = None,
    ) -> list[dict[str, Any]]:
        """Narrow packages listed more than once to the entry for the environment.

        PEP 751 lets a lock list a package several times with different
        markers (e.g. one version per Python range), and requires all entries
        to narrow down to a single one at install time. Pipfile.lock holds one
        entry per name, so pick it here instead of keeping whichever comes last.

        Args:
            environment: Marker variables that override the running
                interpreter's (e.g. the target virtualenv's Python version)

        Returns:
            One package entry per name, in the order of their first entry

        Raises:
            PylockFormatError: If more than one entry for a name matches
        """
        from pipenv.patched.pip._vendor.packaging.markers import (
            InvalidMarker,
            Marker,
        )

        entries_by_name: dict[str, list[dict[str, Any]]] = {}
        for package in self.packages if packages is None else packages:
            name = package.get("name")
            if name:
                entries_by_name.setdefault(name.lower(), []).append(package)

        marker_environment = {
            **(environment or {}),
            "extras": frozenset(self.extras),
            "dependency_groups": frozenset(self.dependency_groups)
            | frozenset(self.default_groups),
        }

        def matches(package: dict[str, Any]) -> bool:
            marker = package.get("marker")
            if not marker:
                return True
            try:
                return Marker(marker).evaluate(
                    environment=marker_environment, context="lock_file"
                )
            except InvalidMarker:
                return True

        result = []
        for name, entries in entries_by_name.items():
            if len(entries) == 1:
                result.append(entries[0])
                continue
            matching = [package for package in entries if matches(package)]
            if len(matching) > 1:
                raise PylockFormatError(
                    f"Package {name!r} has {len(matching)} entries that match the "
                    "environment; they must narrow down to a single entry"
                )
            # With no match, keep an entry whose marker excludes the
            # environment, so the package is skipped like a single entry.
            result.append(matching[0] if matching else entries[0])
        return result

    def _category_groups(self, *, whole_lock=False) -> dict[str, set[str]]:
        """Map Pipfile.lock categories to normalized pylock dependency groups."""
        from pipenv.patched.pip._vendor.packaging.utils import canonicalize_name

        defaults = {canonicalize_name(group) for group in self.default_groups}
        categories = {"default": defaults, "develop": set()}
        names = {canonicalize_name(group): group for group in self.dependency_groups}
        # Accept older locks which omit the top-level dependency-groups list.
        for package in self.packages:
            for group in sorted(_marker_dependency_groups(package.get("marker"))):
                names.setdefault(group, group)
        # Pipenv records the category each group was exported from.
        recorded = self._pipenv_tool.get("categories", {})
        if not isinstance(recorded, dict):
            recorded = {}
        recorded = {
            canonicalize_name(group): category for group, category in recorded.items()
        }
        # A default application group remains selectable by its explicit name.
        for group in defaults & recorded.keys():
            category = recorded[group]
            if category != "default":
                categories.setdefault(category, set()).add(group)
                # Preserve one owner for upgrades and lock rewrites. Runtime
                # selections can still request either default or the named group.
                if whole_lock:
                    defaults.remove(group)
        for group, name in names.items():
            if group in defaults:
                continue
            category = recorded.get(group) or (
                "develop" if group in {"dev", "develop", "dev-packages"} else name
            )
            categories.setdefault(category, set()).add(group)
        return categories

    def categories(self) -> set[str]:
        """Return the Pipfile.lock category names this pylock maps to."""
        self.raise_for_malformed_fields()
        return set(self._category_groups())

    def groups_for_categories(self, categories: Iterable[str]) -> set[str]:
        """Translate an install's category selection without enabling other groups."""
        category_groups = self._category_groups()
        return set().union(
            *(
                category_groups.get(_lockfile_category(category), set())
                for category in categories
            )
        )

    def group_selectable_package_names(self) -> set[str]:
        """Return names selectable under some dependency-group or extra combination.

        Converting each category independently drops a package whose
        marker requires several groups together (``lint and docs``):
        no single category satisfies it. ``pipenv clean`` has no
        selected categories, so it protects every package some group
        or extra combination could select. Markers without a group or
        extra condition keep the ordinary per-category judgment and are
        excluded.
        """
        from pipenv.patched.pip._vendor.packaging.utils import canonicalize_name

        names = set()
        satisfiable = {}
        for package in self.packages:
            name = package.get("name")
            marker = package.get("marker")
            if not name or not (
                _marker_dependency_groups(marker) or _marker_extras(marker)
            ):
                continue
            if marker not in satisfiable:
                satisfiable[marker] = _group_condition_satisfiable(marker, self.extras)
            if satisfiable[marker]:
                names.add(canonicalize_name(name))
        return names

    def _packages_for_category(
        self, category, groups, selected_groups=None, selected_extras=None
    ):
        """Resolve group and extra conditions while retaining environment markers."""
        extras = set() if selected_extras is None else selected_extras
        result = []
        for package in self.packages:
            marker = package.get("marker")
            if category != "default" and not (_marker_dependency_groups(marker) & groups):
                continue
            if category == "default" and _project_marker(marker, groups, extras) is False:
                continue
            projected = _project_marker(
                marker,
                groups if selected_groups is None else selected_groups,
                extras,
            )
            if projected is False:
                continue
            entry = dict(package)
            if projected is True:
                entry.pop("marker", None)
            else:
                entry["marker"] = projected
            result.append(entry)
        return result

    def _packages_for_extra(self, extra):
        """Select packages belonging to a single optional-dependency extra."""
        result = []
        for package in self.packages:
            marker = package.get("marker")
            if extra not in _marker_extras(marker):
                continue
            projected = _project_marker(marker, set(), {extra})
            if projected is False:
                continue
            entry = dict(package)
            if projected is True:
                entry.pop("marker", None)
            else:
                entry["marker"] = projected
            result.append(entry)
        return result

    def convert_to_pipenv_lockfile(
        self,
        environment: dict[str, str] | None = None,
        categories: Iterable[str] | None = None,
        fallback_sources: list[dict[str, Any]] | None = None,
        extras: Iterable[str] | None = None,
    ) -> dict[str, Any]:
        """Convert the pylock.toml file to a Pipfile.lock format.

        Args:
            environment: Marker variables that override the running
                interpreter's, used to pick between entries of a package
                listed more than once
            categories: Optional install selection. Group expressions are
                evaluated against precisely this combination of categories.
                Otherwise each category is converted independently.
            fallback_sources: Pipfile sources for pylocks without a sources table.
            extras: Optional set/iterable of PEP 751 extras to enable.
                Defaults to no extras enabled.

        Returns:
            A dictionary in Pipfile.lock format
        """
        from pipenv.patched.pip._vendor.packaging.utils import canonicalize_name

        # Conversion runs without prior validation on the install/sync
        # path, so reject the malformed field shapes validation reports
        # for the fields conversion consumes, instead of crashing on
        # them or stringifying them into the Pipfile.lock entry.
        self.raise_for_malformed_fields()

        # Create the basic structure
        lockfile: dict[str, Any] = {
            "_meta": {
                "hash": {"sha256": ""},  # We don't have a hash in pylock.toml
                "pipfile-spec": 6,
                "requires": {},
                "sources": [],
            },
            "default": {},
            "develop": {},
        }

        # Add Python version requirement if present
        if self.requires_python:
            lockfile["_meta"]["requires"].update(
                _pipfile_requires_from_pylock(self.requires_python)
            )

        default_sources = fallback_sources or [
            {"name": "pypi", "url": "https://pypi.org/simple", "verify_ssl": True}
        ]
        sources, index_names, generated_sources = _pipenv_index_sources(
            self.data.get("sources", default_sources), self.packages
        )

        selected_extras = (
            {canonicalize_name(extra) for extra in extras}
            if extras is not None
            else set()
        )
        whole_lock = categories is None
        category_groups = self._category_groups(whole_lock=whole_lock)
        selected_groups = None
        if categories is not None:
            categories = [_lockfile_category(category) for category in categories]
            selected_groups = self.groups_for_categories(categories)
            category_groups = {
                category: category_groups.get(category, set()) for category in categories
            }

        selected_indexes = set()
        for category, groups in category_groups.items():
            lockfile[category] = {}
            packages = self._packages_for_category(
                category, groups, selected_groups, selected_extras
            )
            for package in self._narrow_package_entries(environment, packages=packages):
                entry = _pipfile_package(package, self.path.parent)
                index_name = index_names.get(package.get("index"))
                if index_name is not None:
                    entry["index"] = index_name
                    selected_indexes.add(index_name)
                lockfile[category][package["name"]] = entry

        if whole_lock and self.extras:
            for raw_extra in self.extras:
                extra = canonicalize_name(raw_extra)
                packages = self._packages_for_extra(extra)
                for package in self._narrow_package_entries(
                    environment, packages=packages
                ):
                    index_name = index_names.get(package.get("index"))
                    if index_name is not None:
                        selected_indexes.add(index_name)

        lockfile["_meta"]["sources"] = sources + [
            source
            for name, source in generated_sources.items()
            if name in selected_indexes
        ]
        return lockfile

    def extras_lock_sections(
        self,
        environment: dict[str, str] | None = None,
        fallback_sources: list[dict[str, Any]] | None = None,
    ) -> dict[str, dict[str, Any]]:
        """Return optional-dependency sections in Pipfile.lock entry shape.

        Kept separate from :meth:`convert_to_pipenv_lockfile` so locked extras
        cannot collide with user-defined Pipfile categories such as ``[_extras]``.
        """
        from pipenv.patched.pip._vendor.packaging.utils import canonicalize_name

        self.raise_for_malformed_fields()
        if not self.extras:
            return {}

        default_sources = fallback_sources or [
            {"name": "pypi", "url": "https://pypi.org/simple", "verify_ssl": True}
        ]
        _sources, index_names, _generated_sources = _pipenv_index_sources(
            self.data.get("sources", default_sources), self.packages
        )
        extras_sections: dict[str, dict[str, Any]] = {}
        for raw_extra in self.extras:
            extra = canonicalize_name(raw_extra)
            extras_sections[extra] = {}
            packages = self._packages_for_extra(extra)
            for package in self._narrow_package_entries(environment, packages=packages):
                entry = _pipfile_package(package, self.path.parent)
                index_name = index_names.get(package.get("index"))
                if index_name is not None:
                    entry["index"] = index_name
                extras_sections[extra][package["name"]] = entry
        return extras_sections

    def resolver_files_map(
        self,
        fallback_sources: list[dict[str, Any]] | None = None,
    ) -> dict[Any, tuple[Any, ...]]:
        """Extract cached ``DistributionFile`` tuples from this pylock's artifacts."""
        from pipenv.resolver.schema import DistributionFile

        self.raise_for_malformed_fields()
        default_sources = fallback_sources or [
            {"name": "pypi", "url": "https://pypi.org/simple", "verify_ssl": True}
        ]
        _sources, index_names, _generated_sources = _pipenv_index_sources(
            self.data.get("sources", default_sources), self.packages
        )
        files_map: dict[Any, tuple[Any, ...]] = {}
        for package in self.packages:
            if not isinstance(package, dict):
                continue
            name = package.get("name")
            version = package.get("version")
            index_url = package.get("index")
            if not (
                isinstance(name, str)
                and isinstance(version, str)
                and isinstance(index_url, str)
            ):
                continue
            artifacts = [
                wheel for wheel in package.get("wheels") or () if isinstance(wheel, dict)
            ]
            sdist = package.get("sdist")
            if isinstance(sdist, dict):
                artifacts.append(sdist)
            dist_files = []
            for item in artifacts:
                item_name = item.get("name")
                item_url = item.get("url")
                item_hashes = item.get("hashes")
                if not (
                    isinstance(item_name, str)
                    and isinstance(item_url, str)
                    and isinstance(item_hashes, dict)
                    and item_hashes
                ):
                    continue
                hashes = tuple(
                    f"{alg}:{digest}"
                    for alg, digest in item_hashes.items()
                    if isinstance(alg, str) and isinstance(digest, str)
                )
                if not hashes:
                    continue
                dist_files.append(
                    DistributionFile(
                        name=item_name,
                        url=item_url,
                        index_url=index_url,
                        hashes=hashes,
                    )
                )
            if not dist_files:
                continue
            index_name = index_names.get(index_url)
            key = resolver_files_key(name, f"=={version}", index_name)
            existing = files_map.get(key, ())
            files_map[key] = existing + tuple(dist_files)
        return files_map


def is_exact_version(version: Any) -> bool:
    """Whether a version is a pin, the only kind PEP 751 ``packages.version`` allows."""
    from pipenv.patched.pip._vendor.packaging.version import InvalidVersion, Version

    try:
        Version(str(version).removeprefix("=="))
    except InvalidVersion:
        return False
    return True


def _record_lockfile_packages(
    output_packages: list[dict[str, Any]],
    entries_by_name: dict[str, Any],
    packages: Mapping[str, Any],
    section_marker: str,
    *,
    index_url_map: Mapping[str, str],
    source_map: Mapping[str, Any],
    sources: Sequence[Any],
    default_index: str,
    resolver_files: Mapping[Any, Sequence[Any]] | None,
    record_attestation_identities: bool,
    simple_provenance_cache: dict[tuple[str, str], dict[str, str]],
    provenance_doc_cache: dict[str, list[dict[str, Any]]],
) -> None:
    """Append or merge Pipfile.lock entries for one group or extra into pylock."""
    from pipenv.patched.pip._vendor.packaging.utils import canonicalize_name

    def get_index_url(name):
        return index_url_map.get(name, default_index)

    for name, package_data in packages.items():
        marker = package_data.get("markers")
        marker = f"({section_marker}) and ({marker})" if marker else section_marker
        # Pipfile.lock keys keep dots; PEP 751 names must be normalized.
        normalized_name = canonicalize_name(name)
        version = package_data.get("version")
        source = _pylock_source_from_lockfile_entry(package_data)
        # Pipfile.lock records marker-excluded packages with their own
        # specifier (``*`` or a range) and no hashes. Without a version,
        # wheel, sdist or source location there is nothing PEP 751 can
        # record, and pip rejects the whole file. Leave the entry out and warn.
        is_pinned = is_exact_version(version)
        if not source and not is_pinned:
            markers = package_data.get("markers") or "none"
            err.print(
                f"Warning: Omitting {name!r} from pylock.toml "
                "because it has no pinned version or artifact "
                f"(markers: {markers}).",
                style="yellow",
                markup=False,
                emoji=False,
            )
            continue
        shared_entry = next(
            (
                entry
                for original, entry in entries_by_name.get(normalized_name, [])
                if _same_locked_package(original, package_data, get_index_url)
            ),
            None,
        )
        if shared_entry is not None:
            shared_entry["marker"] = f"({shared_entry['marker']}) or ({marker})"
            continue

        package: dict[str, Any] = {"name": normalized_name, "marker": marker}
        entries_by_name.setdefault(normalized_name, []).append((package_data, package))

        if is_pinned:
            package["version"] = version.removeprefix("==")

        # Packages from a local path, a VCS or a URL don't come from the
        # index: record where they come from (PEP 751 packages.directory,
        # packages.vcs, packages.archive) instead of an index and wheels.
        if source:
            package.update(source)
            output_packages.append(package)
            continue

        # Add package index URL (PEP 751 packages.index)
        # Use the index from package_data if specified, otherwise default
        package["index"] = get_index_url(package_data.get("index"))

        # A Pipfile.lock hash does not identify a filename or URL. Match
        # it against the actual files in the package's Simple API page.
        hashes = package_data.get("hashes", [])
        if hashes:
            source_info = source_map.get(package_data.get("index"))
            if source_info is None and sources:
                source_info = sources[0]
            provenance_urls: dict[str, str] | None = None
            files = _files_from_resolver(
                (resolver_files or {}).get(
                    resolver_files_key(name, version, package_data.get("index"))
                ),
                package["index"],
                hashes,
            )
            if files is None:
                files, provenance_urls = _lookup_lockfile_files(
                    name,
                    package["index"],
                    hashes,
                    source_info,
                    record_attestation_identities=record_attestation_identities,
                )
            files = _require_pylock_files(files, name, package["index"])
            wheels = [item for item in files if item["name"].endswith(".whl")]
            sdists = [item for item in files if not item["name"].endswith(".whl")]
            if wheels:
                package["wheels"] = wheels
            if sdists:
                package["sdist"] = sdists[0]

            # Keep hashes that could not be assigned to a real file for
            # Pipenv's round trip. They cannot be portable PEP 751 file
            # entries without an artifact identity.
            recorded_files = wheels + sdists[:1]
            matched = {
                f"{algorithm}:{digest}"
                for item in recorded_files
                for algorithm, digest in item["hashes"].items()
            }
            unmatched = sorted(set(hashes) - matched)
            if unmatched:
                package["tool"] = {"pipenv": {"hashes": unmatched}}

            _maybe_record_attestation_identities(
                package,
                name=normalized_name,
                recorded_files=recorded_files,
                source=source_info,
                record_attestation_identities=record_attestation_identities,
                provenance_urls=provenance_urls,
                simple_cache=simple_provenance_cache,
                provenance_cache=provenance_doc_cache,
            )

        output_packages.append(package)


def _index_url_key(url):
    parsed = urlsplit(url)
    return parsed._replace(path=parsed.path.rstrip("/")).geturl()


def _is_malformed_url(url: str) -> bool:
    try:
        parsed = urlsplit(url)
        # Accessing hostname surfaces invalid bracketed hosts that
        # urlsplit itself defers raising on. The port is left alone:
        # it may hold an unexpanded ``${VAR}`` placeholder.
        _ = parsed.hostname
    except ValueError:
        return True
    return False


def _string_array_errors(data: dict[str, Any], key: str) -> tuple[list[str], list[str]]:
    """Shared top-level string-array check for validation and conversion.

    Returns the violations and the string values found, so validation
    can keep using the well-formed entries.
    """
    if key not in data:
        return [], []
    values = data[key]
    if not isinstance(values, list):
        return [f"{key} must be an array of strings"], []
    errors = [
        f"{key}[{index}] must be a string"
        for index, value in enumerate(values)
        if not isinstance(value, str)
    ]
    return errors, [value for value in values if isinstance(value, str)]


def _package_string_field_errors(
    label: str, package: dict[str, Any], field_names: Any
) -> list[str]:
    """Shared package string-field check; a ``None`` field counts as absent."""
    errors = [
        f"{label}: {field_name} must be a string"
        for field_name in field_names
        if package.get(field_name) is not None
        and not isinstance(package[field_name], str)
    ]
    if "version" in field_names and package.get("version") == "":
        errors.append(f"{label}: version must not be empty")
    return errors


def _conversion_field_errors(data: dict[str, Any]) -> list[str]:
    """Malformed shapes in the fields direct conversion consumes.

    Mirrors ``validation_errors`` for those fields only: a ``None``
    package field counts as absent, as it does there. Fields
    conversion does not read (``created-by``, ``environments``, a
    package's ``dependencies``) stay validation's concern.
    """
    errors: list[str] = []
    requires_python = data.get("requires-python")
    if requires_python is not None and not isinstance(requires_python, str):
        errors.append("requires-python must be a string")
    for key in ("extras", "dependency-groups", "default-groups"):
        errors.extend(_string_array_errors(data, key)[0])
    packages = data.get("packages", [])
    if not isinstance(packages, list):
        errors.append("packages must be an array of tables")
        return errors
    for index, package in enumerate(packages):
        if not isinstance(package, dict):
            errors.append(f"packages[{index}]: package entry must be a table")
            continue
        name = package.get("name")
        if not isinstance(name, str) or not name:
            errors.append(f"packages[{index}]: name is required")
            label = f"packages[{index}]"
        else:
            label = f"packages[{index}] ({name})"
        errors.extend(_package_string_field_errors(label, package, ("version", "marker")))
        # Conversion picks the first direct source it finds and merges
        # distribution hashes into that entry, so ambiguous source
        # shapes validation rejects would otherwise silently drop a
        # source or pin the entry to the wrong artifact. A package
        # with no source, no distribution and no version would
        # convert to an unpinned ``*`` entry.
        direct_fields = [
            field
            for field in ("vcs", "directory", "archive")
            if package.get(field) is not None
        ]
        wheels = package.get("wheels")
        has_distribution = bool(wheels) or bool(package.get("sdist"))
        if len(direct_fields) > 1:
            errors.append(f"{label}: vcs, directory, and archive are mutually exclusive")
        if direct_fields and has_distribution:
            errors.append(
                f"{label}: vcs, directory, and archive cannot be combined with "
                "wheels or sdist"
            )
        if not direct_fields and not has_distribution and not package.get("version"):
            errors.append(
                f"{label}: exactly one of vcs, directory, or archive must "
                "be set when sdist and wheels are not set"
            )
        # Conversion copies these nested source fields into the entry
        # (``ref``/``subdirectory``), so a non-string value must be
        # rejected here rather than preserved as-is.
        for source, field_names in (
            ("vcs", ("commit-id", "requested-revision", "subdirectory")),
            ("directory", ("subdirectory",)),
            ("archive", ("subdirectory",)),
        ):
            entry = package.get(source)
            if isinstance(entry, dict):
                errors.extend(
                    f"{label}: {source}.{field_name} must be a string"
                    for field_name in field_names
                    if entry.get(field_name) is not None
                    and not isinstance(entry[field_name], str)
                )
        wheels = package.get("wheels")
        if wheels is not None and not isinstance(wheels, list):
            errors.append(f"{label}: wheels must be an array of tables")
    return errors


def _sources_validation_errors(sources: Any) -> list[str]:
    """Shared ``sources`` check for validation and direct conversion.

    Every entry needs a non-empty ``name`` and ``url``: downstream source
    handling reads both keys unconditionally, so a missing one otherwise
    surfaces as a ``KeyError`` long after conversion. An omitted or empty
    ``sources`` value stays valid. Malformed URLs are reported by
    position only, never echoed, as they may carry credentials.
    """
    if not isinstance(sources, list):
        return ["sources must be an array of tables"]
    errors: list[str] = []
    for source_index, source in enumerate(sources):
        if not isinstance(source, dict):
            errors.append(f"sources[{source_index}] must be a table")
            continue
        for field_name in ("name", "url"):
            value = source.get(field_name)
            if field_name in source and not isinstance(value, str):
                errors.append(f"sources[{source_index}].{field_name} must be a string")
            elif not value:
                errors.append(f"sources[{source_index}].{field_name} is required")
        url = source.get("url")
        if isinstance(url, str) and url and _is_malformed_url(url):
            errors.append(f"sources[{source_index}].url is not a valid URL")
    return errors


def _pipenv_index_sources(configured_sources, packages):
    from pipenv.utils.internet import _strip_credentials_from_url
    from pipenv.utils.shell import expand_url_credentials

    # Conversion runs without prior validation on the install/sync path,
    # so reject a malformed ``sources`` value here instead of iterating a
    # string into per-character sources or a table into its keys.
    source_errors = _sources_validation_errors(configured_sources)
    if source_errors:
        raise PylockFormatError("\n".join(source_errors))

    # Expand source credentials at read time, as Lockfile.load does (gh-6670).
    sources = []
    names_by_url = {}
    names_by_endpoint: dict[str, list[str]] = {}
    source_names = set()
    for source_index, source in enumerate(configured_sources):
        url = expand_url_credentials(source["url"])
        source = {**source, "url": url}
        if url:
            name = source["name"]
            try:
                names_by_url.setdefault(_index_url_key(url), name)
                endpoint, _ = _strip_credentials_from_url(url)
                if endpoint:
                    names_by_endpoint.setdefault(_index_url_key(endpoint), []).append(
                        name
                    )
            except ValueError:
                # Credential expansion can produce a malformed URL the
                # raw value did not show; report it without echoing it.
                raise PylockFormatError(
                    f"sources[{source_index}].url is not a valid URL"
                ) from None
            source_names.add(name)
        sources.append(source)

    # Allocate names from the full package list so category selection does not change them.
    index_names = {}
    generated_sources = {}
    next_index = len(sources)
    for package in packages:
        index = package.get("index")
        if index is not None and not isinstance(index, str):
            raise PylockFormatError(
                f"Package {package.get('name')!r}: index must be a string"
            )
        if not index or index in index_names:
            continue
        if _is_malformed_url(index):
            # Do not echo the URL: it may carry credentials.
            raise PylockFormatError(
                f"Package {package.get('name')!r}: index is not a valid URL"
            )
        url = expand_url_credentials(index)
        try:
            key = _index_url_key(url)
        except ValueError:
            raise PylockFormatError(
                f"Package {package.get('name')!r}: index is not a valid URL"
            ) from None
        source_name = names_by_url.get(key)
        if source_name is None:
            # An index URL without credentials can identify a single configured source.
            matching_names = names_by_endpoint.get(key, [])
            if len(matching_names) == 1:
                (source_name,) = matching_names
            else:
                while f"index-{next_index}" in source_names:
                    next_index += 1
                source_name = f"index-{next_index}"
                generated_sources[source_name] = {
                    "name": source_name,
                    "url": url,
                    "verify_ssl": True,
                }
                source_names.add(source_name)
                next_index += 1
            names_by_url[key] = source_name
        index_names[index] = source_name
    return sources, index_names, generated_sources


def _lockfile_category(category):
    return {"packages": "default", "dev-packages": "develop"}.get(category, category)


def _marker_set_values(marker: str | None, variable: str) -> set[str]:
    """Read set-membership names for ``variable`` from the marker grammar."""
    from pipenv.patched.pip._vendor.packaging.markers import (
        InvalidMarker,
        Marker,
        Value,
        Variable,
    )
    from pipenv.patched.pip._vendor.packaging.utils import canonicalize_name

    if not marker:
        return set()
    try:
        parsed = Marker(marker)
    except InvalidMarker:
        return set()

    def names(nodes):
        result = set()
        for node in nodes:
            if isinstance(node, list):
                result.update(names(node))
            elif isinstance(node, tuple) and any(
                isinstance(term, Variable) and term.value == variable for term in node
            ):
                result.update(
                    canonicalize_name(term.value)
                    for term in node
                    if isinstance(term, Value)
                )
        return result

    return names(parsed._markers)


def _marker_dependency_groups(marker: str | None) -> set[str]:
    """Read group names from the marker grammar, independent of whitespace."""
    return _marker_set_values(marker, "dependency_groups")


def _marker_extras(marker: str | None) -> set[str]:
    """Read extra names from the marker grammar, independent of whitespace."""
    return _marker_set_values(marker, "extras")


def _project_marker(marker, groups, extras):
    """Substitute lock-file-only conditions, retaining the PEP 508 expression.

    A boolean result means the whole expression is unconditional or excluded.
    In particular, an inactive group in an OR branch must become false, rather
    than being stripped as though every group had been selected.
    """
    from pipenv.patched.pip._vendor.packaging.markers import (
        InvalidMarker,
        Marker,
        Variable,
    )

    if not marker:
        return True
    try:
        parsed = Marker(marker)
    except InvalidMarker:
        return marker
    environment = {"dependency_groups": frozenset(groups), "extras": frozenset(extras)}

    def simplify(nodes):
        branches, terms = [], []
        for node in nodes + ["or"]:
            if node == "or":
                if not any(term is False for term in terms):
                    kept = [term for term in terms if term is not True]
                    if not kept:
                        return True
                    branch = []
                    for term in kept:
                        branch.extend(["and", term] if branch else [term])
                    branches.extend(["or", *branch] if branches else branch)
                terms = []
            elif node != "and":
                if isinstance(node, list):
                    node = simplify(node)
                elif any(
                    isinstance(term, Variable) and term.value in environment
                    for term in node
                ):
                    node = Marker._from_markers([node]).evaluate(
                        environment, context="lock_file"
                    )
                terms.append(node)
        return branches or False

    projected = simplify(parsed._markers)
    if isinstance(projected, bool):
        return projected
    if projected == parsed._markers:
        return marker
    return str(Marker._from_markers(projected))


# Evaluation budget for _group_condition_satisfiable. Past it the
# condition is treated as satisfiable, so cleanup protects the
# package instead of guessing that no group combination selects it.
_GROUP_SATISFIABILITY_BUDGET = 512


def _atom_dependency_groups(atom):
    """Group names one marker comparison mentions, if it is a group atom."""
    from pipenv.patched.pip._vendor.packaging.markers import Value, Variable
    from pipenv.patched.pip._vendor.packaging.utils import canonicalize_name

    if not any(
        isinstance(term, Variable) and term.value == "dependency_groups" for term in atom
    ):
        return None
    return {canonicalize_name(term.value) for term in atom if isinstance(term, Value)}


def _atom_extras(atom):
    """Extra names one marker comparison mentions, if it is an extras atom."""
    from pipenv.patched.pip._vendor.packaging.markers import Value, Variable
    from pipenv.patched.pip._vendor.packaging.utils import canonicalize_name

    if not any(isinstance(term, Variable) and term.value == "extras" for term in atom):
        return None
    return {canonicalize_name(term.value) for term in atom if isinstance(term, Value)}


def _group_condition_satisfiable(marker, extras):
    """Whether some dependency-group and extra subset satisfies the marker.

    Group and selectable-extra atoms are assigned one at a time and the marker
    is re-evaluated under the partial assignment, pruning branches that are
    already false under every completion. Conjunctions, disjunctions and
    negations (such as ``'cli' in extras and 'web' not in extras``) therefore
    resolve in a handful of evaluations instead of enumerating all subsets.
    Extras not declared in ``extras`` are fixed to unselected. Environment
    atoms count as satisfiable, matching ``_project_marker(...) is not False``:
    the projection keeps them, so a branch carrying only environment terms
    survives. If the evaluation budget runs out, the condition counts as
    satisfiable.
    """
    from pipenv.patched.pip._vendor.packaging.markers import (
        InvalidMarker,
        Marker,
    )
    from pipenv.patched.pip._vendor.packaging.utils import canonicalize_name

    try:
        parsed = Marker(marker)
    except InvalidMarker:
        return False
    groups = sorted(_marker_dependency_groups(marker))
    selectable_extras = {canonicalize_name(extra) for extra in extras}
    marker_extras = sorted(_marker_extras(marker) & selectable_extras)
    variables = [("group", group) for group in groups] + [
        ("extra", extra) for extra in marker_extras
    ]
    if not variables:
        return _project_marker(marker, set(), set()) is not False
    evaluations = 0

    def evaluate_atom(atom, assigned):
        atom_groups = _atom_dependency_groups(atom)
        if atom_groups is not None:
            if not all(("group", group) in assigned for group in atom_groups):
                return None
            operator = getattr(atom[1], "value", None) if len(atom) == 3 else None
            if operator not in ("in", "not in"):
                return None
            selected_groups = frozenset(
                name
                for (kind, name), value in assigned.items()
                if kind == "group" and value
            )
            environment = {"dependency_groups": selected_groups, "extras": frozenset()}
            return Marker._from_markers([atom]).evaluate(environment, context="lock_file")

        atom_extras = _atom_extras(atom)
        if atom_extras is not None:
            relevant_extras = atom_extras & selectable_extras
            if not all(("extra", extra) in assigned for extra in relevant_extras):
                return None
            operator = getattr(atom[1], "value", None) if len(atom) == 3 else None
            if operator not in ("in", "not in"):
                return None
            selected_extras = frozenset(
                name
                for (kind, name), value in assigned.items()
                if kind == "extra" and value
            )
            environment = {"dependency_groups": frozenset(), "extras": selected_extras}
            return Marker._from_markers([atom]).evaluate(environment, context="lock_file")

        return True

    def evaluate(nodes, assigned):
        branches, terms = [], []
        for node in nodes + ["or"]:
            if node == "or":
                if any(term is False for term in terms):
                    branches.append(False)
                elif all(term is True for term in terms):
                    branches.append(True)
                else:
                    branches.append(None)
                terms = []
            elif node != "and":
                terms.append(
                    evaluate(node, assigned)
                    if isinstance(node, list)
                    else evaluate_atom(node, assigned)
                )
        if any(branch is True for branch in branches):
            return True
        if all(branch is False for branch in branches):
            return False
        return None

    def search(assigned):
        nonlocal evaluations
        evaluations += 1
        if evaluations > _GROUP_SATISFIABILITY_BUDGET:
            return True
        result = evaluate(parsed._markers, assigned)
        if result is not None:
            return result
        unassigned = [var for var in variables if var not in assigned]
        if not unassigned:
            selected_groups = {
                name
                for (kind, name), value in assigned.items()
                if kind == "group" and value
            }
            selected_extras = {
                name
                for (kind, name), value in assigned.items()
                if kind == "extra" and value
            }
            return _project_marker(marker, selected_groups, selected_extras) is not False
        var = unassigned[0]
        return search({**assigned, var: True}) or search({**assigned, var: False})

    return search({})


def _checked_hashes(package, entry, field_label):
    """Return an entry's hashes table, rejecting a non-table value.

    Conversion runs without prior validation on the install/sync path,
    so a malformed ``hashes`` (an int, a ``"sha256:..."`` string, a
    list) must raise ``PylockFormatError`` here instead of crashing
    with ``TypeError`` or silently dropping the hashes.
    """
    if not isinstance(entry, dict):
        raise PylockFormatError(
            f"Package {package.get('name')!r}: {field_label} must be a table"
        )
    hashes = entry.get("hashes")
    if hashes is not None and not isinstance(hashes, dict):
        raise PylockFormatError(
            f"Package {package.get('name')!r}: {field_label}.hashes must be a table"
        )
    for algorithm, digest in (hashes or {}).items():
        if not isinstance(digest, str):
            raise PylockFormatError(
                f"Package {package.get('name')!r}: "
                f"{field_label}.hashes.{algorithm} must be a string"
            )
    return hashes or {}


def _tool_hashes_validation_errors(package) -> list[str]:
    """Shared ``tool.pipenv.hashes`` check for validation and conversion.

    The hashes are the pipenv extension conversion merges into the
    Pipfile.lock hash list, so a malformed value must be reported
    instead of splitting a string into per-character hashes or
    crashing on a non-table tool value. Other tools' tables and
    extra ``tool.pipenv`` keys are not pipenv's to check.
    """
    tool = package.get("tool")
    if tool is None:
        return []
    if not isinstance(tool, dict):
        return ["tool must be a table"]
    pipenv_tool = tool.get("pipenv")
    if pipenv_tool is None:
        return []
    if not isinstance(pipenv_tool, dict):
        return ["tool.pipenv must be a table"]
    hashes = pipenv_tool.get("hashes")
    if hashes is None:
        return []
    if not isinstance(hashes, list):
        return ["tool.pipenv.hashes must be an array of strings"]
    return [
        f"tool.pipenv.hashes[{index}] must be a string"
        for index, value in enumerate(hashes)
        if not isinstance(value, str)
    ]


def _checked_tool_hashes(package) -> list[str]:
    """Return a package's ``tool.pipenv.hashes``, rejecting malformed shapes.

    Conversion runs without prior validation on the install/sync path,
    so the same shapes validation reports must raise
    ``PylockFormatError`` here.
    """
    errors = _tool_hashes_validation_errors(package)
    if errors:
        raise PylockFormatError(
            "\n".join(f"Package {package.get('name')!r}: {error}" for error in errors)
        )
    tool = package.get("tool") or {}
    pipenv_tool = tool.get("pipenv") or {}
    return pipenv_tool.get("hashes") or []


def _pipfile_package(package, lock_directory):
    """Convert an already selected package, including its remaining marker."""
    # Create the package entry
    package_entry = _lockfile_source_from_pylock_package(package, lock_directory)

    # Add version if present, otherwise use wildcard for Pipfile.lock compatibility
    if package_entry:
        # Local, VCS and URL entries are pinned by their source, not a version
        pass
    elif package.get("version") is not None:
        package_entry["version"] = f"=={package['version']}"
    else:
        # No version in pylock.toml means any version is acceptable
        package_entry["version"] = "*"

    # Add hashes if present
    hashes: list[str] = []
    if package.get("wheels") is not None:
        for wheel_index, wheel in enumerate(package["wheels"]):
            wheel_hashes = _checked_hashes(package, wheel, f"wheels[{wheel_index}]")
            if "sha256" in wheel_hashes:
                hashes.append(f"sha256:{wheel_hashes['sha256']}")
    if package.get("sdist") is not None:
        sdist_hashes = _checked_hashes(package, package["sdist"], "sdist")
        if "sha256" in sdist_hashes:
            hashes.append(f"sha256:{sdist_hashes['sha256']}")
    hashes.extend(_checked_tool_hashes(package))
    if hashes:
        # The source mapping may already carry hashes (archive.hashes);
        # merge instead of overwriting them with the collected list.
        hashes.extend(package_entry.get("hashes") or [])
        package_entry["hashes"] = sorted(set(hashes))

    # Add marker if present
    if package.get("marker"):
        package_entry["markers"] = package["marker"]

    return package_entry


_REQUIRES_PYTHON_RE = re.compile(r"^\s*(>=|==)\s*(\d+(?:\.\d+)*)\s*$")


def _pipfile_requires_from_pylock(requires_python):
    """Map a pylock ``requires-python`` to the Pipfile.lock ``requires`` entry.

    This reverses what ``PylockFile.from_lockfile`` writes (``>=X.Y`` for
    ``python_version`` and ``==X.Y.Z`` for ``python_full_version``). Any other
    specifier is kept as ``python_version`` unchanged.
    """
    match = _REQUIRES_PYTHON_RE.match(requires_python)
    if match:
        operator, version = match.groups()
        if operator == ">=":
            return {"python_version": version}
        if version.count(".") >= 2:
            return {"python_full_version": version}
    return {"python_version": requires_python}


def _same_locked_package(default_data, develop_data, get_index_url) -> bool:
    """Whether pylock.toml gets the same content for two entries, ignoring markers.

    An entry read from that file names the index of a package, and never has
    extras, no_binary or pip_args. One that was just resolved can have them, and
    names the index only for a direct dependency.
    """
    if not isinstance(default_data, dict) or not isinstance(develop_data, dict):
        return False
    ignored = {"markers", "extras", "no_binary", "pip_args"}

    def get_artifact(data):
        artifact = {key: value for key, value in data.items() if key not in ignored}
        artifact["index"] = get_index_url(data.get("index"))
        return artifact

    return get_artifact(default_data) == get_artifact(develop_data)


def _simple_api_file_metadata(response) -> dict[str, dict[str, Any]]:
    """Read the PEP 700 per-file metadata that pip's ``Link`` does not keep.

    The JSON Simple API response carries ``size`` and ``upload-time`` for each
    file; PEP 751 says tools should record them when reasonably possible.
    ``Link`` carries ``upload_time`` but not ``size``, so the JSON body is
    parsed again here. Metadata is keyed by normalized SHA256 digest because
    filenames are not unique across indexes.
    """
    if "json" not in response.headers.get("Content-Type", "").lower():
        return {}
    try:
        payload = json.loads(response.content)
    except (TypeError, ValueError):
        return {}
    if not isinstance(payload, dict):
        return {}
    files = payload.get("files") or []
    if not isinstance(files, list):
        return {}
    metadata: dict[str, dict[str, Any]] = {}
    for file in files:
        if not isinstance(file, dict):
            continue
        hashes = file.get("hashes")
        if not isinstance(hashes, dict):
            continue
        digest = hashes.get("sha256")
        if not isinstance(digest, str) or not digest:
            continue
        entry = metadata.setdefault(digest.lower(), {})
        size = file.get("size")
        if isinstance(size, int) and not isinstance(size, bool):
            entry["size"] = size
        upload_time = file.get("upload-time")
        if isinstance(upload_time, str) and upload_time:
            try:
                entry["upload-time"] = _utc_datetime(upload_time)
            except ValueError:
                # A malformed timestamp should not break locking.
                pass
    return metadata


def _utc_datetime(value: str) -> datetime.datetime:
    """Parse an ISO 8601 timestamp and normalize it to UTC."""
    if value.endswith("Z"):
        value = value[:-1] + "+00:00"
    parsed = datetime.datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=datetime.UTC)
    return parsed.astimezone(datetime.UTC)


_PROVENANCE_ACCEPT = "application/vnd.pypi.integrity.v1+json, application/json"


def _load_previous_pylock(
    pylock_path: Path, previous_pylock: PylockFile | None
) -> PylockFile | None:
    if previous_pylock is not None or not pylock_path.is_file():
        return previous_pylock
    try:
        return PylockFile.from_path(pylock_path)
    except (PylockError, OSError):
        return None


def _lookup_lockfile_files(
    name: str,
    index_url: str,
    hashes: list[str],
    source_info: dict[str, Any] | None,
    *,
    record_attestation_identities: bool,
) -> tuple[list[dict[str, Any]], dict[str, str] | None]:
    if record_attestation_identities:
        provenance_urls: dict[str, str] = {}
        files = _files_for_lockfile_hashes(
            name,
            index_url,
            hashes,
            source_info,
            provenance_out=provenance_urls,
        )
        return files, provenance_urls
    return _files_for_lockfile_hashes(name, index_url, hashes, source_info), None


def _maybe_record_attestation_identities(
    package: dict[str, Any],
    *,
    name: str,
    recorded_files: list[dict[str, Any]],
    source: dict[str, Any] | None,
    record_attestation_identities: bool,
    provenance_urls: dict[str, str] | None,
    simple_cache: dict[tuple[str, str], dict[str, str]],
    provenance_cache: dict[str, list[dict[str, Any]]],
) -> None:
    if not record_attestation_identities:
        return
    identities = _fetch_package_attestation_identities(
        name=name,
        index_url=package["index"],
        recorded_files=recorded_files,
        source=source,
        provenance_urls=provenance_urls,
        simple_cache=simple_cache,
        provenance_cache=provenance_cache,
    )
    if identities:
        package["attestation-identities"] = identities


def _reconcile_previous_attestation_identities(
    previous_pylock: PylockFile | None,
    new_packages: list[dict[str, Any]],
    *,
    record_attestation_identities: bool,
) -> None:
    if previous_pylock is None:
        return
    _preserve_existing_attestation_identities(
        previous_pylock,
        new_packages,
        record_attestation_identities=record_attestation_identities,
    )
    _warn_attestation_identity_changes(
        previous_pylock,
        new_packages,
        record_attestation_identities=record_attestation_identities,
    )


def _attestation_identities_validation_errors(package: Mapping[str, Any]) -> list[str]:
    identities = package.get("attestation-identities")
    if identities is None:
        return []
    if not isinstance(identities, list):
        return ["attestation-identities must be an array of tables"]
    errors: list[str] = []
    for id_index, identity in enumerate(identities):
        id_label = f"attestation-identities[{id_index}]"
        if not isinstance(identity, dict):
            errors.append(f"{id_label} must be a table")
            continue
        kind = identity.get("kind")
        if not isinstance(kind, str) or not kind:
            errors.append(f"{id_label}.kind must be a non-empty string")
    return errors


def _attestation_identities_aot(identities: Sequence[Mapping[str, Any]]):
    identities_aot = tomlkit.aot()
    for identity in identities:
        id_table = tomlkit.table()
        if "kind" in identity:
            id_table["kind"] = identity["kind"]
        for id_key, id_value in identity.items():
            if id_key != "kind" and id_value is not None:
                id_table[id_key] = id_value
        identities_aot.append(id_table)
    return identities_aot


def _redact_url_for_output(url: str) -> str:
    """Strip userinfo, query and fragment before mentioning a URL in diagnostics."""
    try:
        parts = urlsplit(str(url))
        host = parts.hostname or ""
        if parts.port:
            host = f"{host}:{parts.port}"
        return urlunsplit((parts.scheme, host, parts.path, "", ""))
    except ValueError:
        return "<unparseable-url>"


_MAX_PROVENANCE_REDIRECTS = 5
_REDIRECT_STATUS_CODES = frozenset({301, 302, 303, 307, 308})


def _validate_provenance_url(url: Any, *, label: str) -> str:
    """Validate that *url* is a fully qualified HTTPS PEP 740 provenance URL.

    PEP 740 requires ``provenance`` locations in Simple API responses to be
    fully qualified URLs with a secure origin (no relative paths, no ``http://``,
    no ``file://``, and no malformed host, port, or control characters).
    """
    if not isinstance(url, str) or not url:
        raise PylockGenerationError(
            f"Invalid provenance URL for {label}: expected a non-empty HTTPS URL"
        )
    if any(ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F for ch in url):
        raise PylockGenerationError(
            f"Invalid provenance URL for {label}: {_redact_url_for_output(url)!r}"
        )
    try:
        parts = urlsplit(url)
        port = parts.port
        hostname = parts.hostname
    except ValueError as error:
        raise PylockGenerationError(
            f"Malformed provenance URL for {label}: {_redact_url_for_output(url)!r}"
        ) from error
    if port is not None and not 0 < port <= 65535:
        raise PylockGenerationError(
            f"Malformed provenance URL for {label}: {_redact_url_for_output(url)!r}"
        )
    if parts.scheme.lower() != "https" or not hostname:
        raise PylockGenerationError(
            f"Provenance URL for {label} must be a fully qualified HTTPS URL, "
            f"got {_redact_url_for_output(url)!r}"
        )
    return url


def _simple_api_provenance_urls(
    response, *, package_name: str, strict: bool = False
) -> dict[str, str]:
    """Extract PEP 740 provenance URLs from a PEP 691 JSON Simple API response.

    Returns a mapping keyed by ``sha256:<digest>`` and ``filename:<name>`` so
    locked files can be matched by digest first and filename as fallback.
    When ``strict`` is True, malformed JSON or a non-HTTPS/malformed provenance
    URL raises :class:`PylockGenerationError` instead of looking like "no attestation".
    """
    if "json" not in response.headers.get("Content-Type", "").lower():
        return {}
    try:
        payload = json.loads(response.content)
    except (TypeError, ValueError) as error:
        if strict:
            raise PylockGenerationError(
                f"Could not parse Simple API JSON for package {package_name!r} "
                f"while checking provenance: {error}"
            ) from error
        return {}
    if not isinstance(payload, dict):
        if strict:
            raise PylockGenerationError(
                f"Invalid Simple API JSON for package {package_name!r} "
                "while checking provenance: expected an object"
            )
        return {}
    files = payload.get("files")
    if files is None:
        return {}
    if not isinstance(files, list):
        if strict:
            raise PylockGenerationError(
                f"Invalid Simple API JSON for package {package_name!r} "
                "while checking provenance: 'files' must be a list"
            )
        return {}

    urls: dict[str, str] = {}
    for file in files:
        if not isinstance(file, dict):
            continue
        provenance = file.get("provenance")
        if provenance is None:
            continue
        try:
            validated = _validate_provenance_url(
                provenance, label=f"package {package_name!r}"
            )
        except PylockGenerationError:
            if strict:
                raise
            continue
        hashes = file.get("hashes")
        if isinstance(hashes, dict):
            digest = hashes.get("sha256")
            if isinstance(digest, str) and digest:
                urls[f"sha256:{digest.lower()}"] = validated
        filename = file.get("filename")
        if isinstance(filename, str) and filename:
            urls[f"filename:{filename}"] = validated
    return urls


def _clean_publisher_identity(publisher: Any, *, label: str) -> dict[str, Any]:
    """Validate and copy a PEP 740 publisher object for TOML serialization.

    Preserves ``kind`` and every non-null publisher key unchanged. Keys with
    ``None`` values are omitted because TOML has no null type.
    """
    if not isinstance(publisher, dict):
        raise PylockGenerationError(
            f"Invalid provenance document for {label}: publisher must be an object"
        )
    kind = publisher.get("kind")
    if not isinstance(kind, str) or not kind:
        raise PylockGenerationError(
            f"Invalid provenance document for {label}: publisher.kind must be a non-empty string"
        )

    def _strip_none(value: Any) -> Any:
        if isinstance(value, dict):
            return {k: _strip_none(v) for k, v in value.items() if v is not None}
        if isinstance(value, list):
            return [_strip_none(item) for item in value if item is not None]
        return value

    return _strip_none(publisher)


def _dedupe_identities(identities: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """Deduplicate attestation identity mappings while preserving order."""
    seen: set[str] = set()
    unique: list[dict[str, Any]] = []
    for identity in identities:
        key = json.dumps(identity, sort_keys=True, separators=(",", ":"))
        if key not in seen:
            seen.add(key)
            unique.append(copy.deepcopy(identity))
    return unique


def _fetch_simple_api_provenance_urls(
    name: str,
    index_url: str,
    source: dict[str, Any] | None,
    simple_cache: dict[tuple[str, str], dict[str, str]],
) -> dict[str, str]:
    """Fetch a package's Simple API JSON page to locate PEP 740 provenance URLs."""
    cache_key = (index_url, name)
    if cache_key in simple_cache:
        return simple_cache[cache_key]

    from pipenv.environments import Setting
    from pipenv.patched.pip._vendor.requests.exceptions import RequestException
    from pipenv.resolver.pep691 import SIMPLE_API_ACCEPT
    from pipenv.utils.internet import get_requests_session
    from pipenv.utils.shell import expand_url_credentials

    expanded_index = expand_url_credentials(index_url.rstrip("/") + "/")
    if urlsplit(expanded_index).scheme == "file":
        simple_cache[cache_key] = {}
        return {}

    settings = Setting()
    project_url = urljoin(expanded_index, name + "/")
    try:
        with get_requests_session(
            max_retries=settings.PIPENV_MAX_RETRIES,
            verify_ssl=source.get("verify_ssl", True) if source else True,
            source=expanded_index,
        ) as session:
            response = session.get(
                project_url,
                headers={"Accept": SIMPLE_API_ACCEPT},
                timeout=settings.PIPENV_REQUESTS_TIMEOUT,
            )
            response.raise_for_status()
            urls = _simple_api_provenance_urls(response, package_name=name, strict=True)
    except PylockGenerationError:
        raise
    except (RequestException, OSError) as error:
        raise PylockGenerationError(
            f"Could not fetch provenance metadata for package {name!r} "
            f"from index {_redact_url_for_output(index_url)!r}: {error}"
        ) from error

    simple_cache[cache_key] = urls
    return urls


def _fetch_provenance_document_identities(
    provenance_url: str,
    *,
    package_name: str,
    filename: str,
    index_url: str,
    source: dict[str, Any] | None,
    provenance_cache: dict[str, list[dict[str, Any]]],
) -> list[dict[str, Any]]:
    """Fetch one PEP 740 provenance document and extract its publisher dicts."""
    label = f"package {package_name!r} ({filename})"
    current_url = _validate_provenance_url(provenance_url, label=label)
    if current_url in provenance_cache:
        return provenance_cache[current_url]

    from pipenv.environments import Setting
    from pipenv.patched.pip._vendor.requests.exceptions import RequestException
    from pipenv.utils.internet import get_requests_session
    from pipenv.utils.shell import expand_url_credentials

    settings = Setting()
    try:
        with get_requests_session(
            max_retries=settings.PIPENV_MAX_RETRIES,
            verify_ssl=source.get("verify_ssl", True) if source else True,
            source=expand_url_credentials(index_url),
        ) as session:
            response = None
            for _ in range(_MAX_PROVENANCE_REDIRECTS + 1):
                current_url = _validate_provenance_url(current_url, label=label)
                response = session.get(
                    current_url,
                    headers={"Accept": _PROVENANCE_ACCEPT},
                    timeout=settings.PIPENV_REQUESTS_TIMEOUT,
                    allow_redirects=False,
                )
                status_code = getattr(response, "status_code", 200)
                headers = getattr(response, "headers", None) or {}
                location = headers.get("Location") or headers.get("location")
                if status_code in _REDIRECT_STATUS_CODES:
                    if not isinstance(location, str) or not location.strip():
                        raise PylockGenerationError(
                            f"Provenance redirect for {label} from "
                            f"{_redact_url_for_output(current_url)!r} is missing a "
                            "Location header"
                        )
                    current_url = _validate_provenance_url(
                        urljoin(current_url, location), label=label
                    )
                    continue
                break
            else:
                raise PylockGenerationError(
                    f"Too many redirects fetching provenance for {label} "
                    f"from {_redact_url_for_output(provenance_url)!r}"
                )
            assert response is not None
            final_url = getattr(response, "url", None)
            if isinstance(final_url, str) and final_url:
                _validate_provenance_url(final_url, label=label)
            response.raise_for_status()
            document = json.loads(response.content)
    except PylockGenerationError:
        raise
    except (RequestException, OSError) as error:
        raise PylockGenerationError(
            f"Could not fetch provenance for {label} "
            f"from {_redact_url_for_output(current_url)!r}: {error}"
        ) from error
    except (TypeError, ValueError) as error:
        raise PylockGenerationError(
            f"Invalid provenance JSON for {label} "
            f"from {_redact_url_for_output(current_url)!r}: {error}"
        ) from error

    if not isinstance(document, dict):
        raise PylockGenerationError(
            f"Invalid provenance document for {label}: expected a JSON object"
        )
    bundles = document.get("attestation_bundles")
    if not isinstance(bundles, list):
        raise PylockGenerationError(
            f"Invalid provenance document for {label}: "
            "missing or invalid 'attestation_bundles'"
        )

    identities: list[dict[str, Any]] = []
    for bundle in bundles:
        if not isinstance(bundle, dict):
            raise PylockGenerationError(
                f"Invalid provenance document for {label}: "
                "each attestation bundle must be an object"
            )
        identities.append(_clean_publisher_identity(bundle.get("publisher"), label=label))

    deduped = _dedupe_identities(identities)
    provenance_cache[provenance_url] = deduped
    return deduped


def _fetch_package_attestation_identities(
    *,
    name: str,
    index_url: str,
    recorded_files: list[dict[str, Any]],
    source: dict[str, Any] | None,
    provenance_urls: dict[str, str] | None,
    simple_cache: dict[tuple[str, str], dict[str, str]],
    provenance_cache: dict[str, list[dict[str, Any]]],
) -> list[dict[str, Any]]:
    """Collect PEP 740 publisher identities for a locked package's artifacts."""
    if not recorded_files:
        return []
    if provenance_urls is None:
        provenance_urls = _fetch_simple_api_provenance_urls(
            name, index_url, source, simple_cache
        )
    if not provenance_urls:
        return []

    collected: list[dict[str, Any]] = []
    for item in recorded_files:
        filename = item.get("name", "")
        sha256 = (item.get("hashes") or {}).get("sha256")
        prov_url = None
        if isinstance(sha256, str) and sha256:
            prov_url = provenance_urls.get(f"sha256:{sha256.lower()}")
        if prov_url is None and isinstance(filename, str) and filename:
            prov_url = provenance_urls.get(f"filename:{filename}")
        if not prov_url:
            continue
        collected.extend(
            _fetch_provenance_document_identities(
                prov_url,
                package_name=name,
                filename=filename or "<unknown>",
                index_url=index_url,
                source=source,
                provenance_cache=provenance_cache,
            )
        )
    return _dedupe_identities(collected)


def _package_artifact_hashes(package: Mapping[str, Any]) -> frozenset[str]:
    """Return normalized artifact SHA256 hashes recorded on a pylock package."""
    hashes: set[str] = set()
    for wheel in package.get("wheels") or ():
        if isinstance(wheel, dict):
            digest = (wheel.get("hashes") or {}).get("sha256")
            if isinstance(digest, str) and digest:
                hashes.add(digest.lower())
    sdist = package.get("sdist")
    if isinstance(sdist, dict):
        digest = (sdist.get("hashes") or {}).get("sha256")
        if isinstance(digest, str) and digest:
            hashes.add(digest.lower())
    archive = package.get("archive")
    if isinstance(archive, dict):
        digest = (archive.get("hashes") or {}).get("sha256")
        if isinstance(digest, str) and digest:
            hashes.add(digest.lower())
    return frozenset(hashes)


def _package_release_key(package: Mapping[str, Any]) -> tuple[Any, ...]:
    """Identify the pinned artifact/source of a package for identity preservation."""
    from pipenv.patched.pip._vendor.packaging.utils import canonicalize_name

    raw_name = package.get("name")
    name = canonicalize_name(raw_name) if isinstance(raw_name, str) and raw_name else ""
    version = package.get("version")
    hashes = _package_artifact_hashes(package)
    if hashes:
        return ("artifacts", name, version, hashes)
    for source_key in ("vcs", "directory", "archive"):
        source = package.get(source_key)
        if isinstance(source, dict):
            return (
                source_key,
                name,
                json.dumps(source, sort_keys=True, separators=(",", ":")),
            )
    return ("version", name, version)


def _valid_identities_from_package(package: Mapping[str, Any]) -> list[dict[str, Any]]:
    raw = package.get("attestation-identities")
    if not isinstance(raw, list):
        return []
    valid = [
        item
        for item in raw
        if isinstance(item, dict) and isinstance(item.get("kind"), str) and item["kind"]
    ]
    return _dedupe_identities(valid)


def _preserve_existing_attestation_identities(
    previous_pylock: PylockFile,
    new_packages: list[dict[str, Any]],
    *,
    record_attestation_identities: bool,
) -> None:
    """Preserve recorded attestation identities from an existing lock file.

    When recording is off (for example, when re-generating a lock originally
    written by another tool), any package pinned to the exact same release and
    artifact hashes keeps its existing ``attestation-identities``. Direct-source
    packages (which have no index provenance to fetch) also keep their existing
    identities when unchanged.
    """
    prev_by_key: dict[tuple[Any, ...], list[dict[str, Any]]] = {}
    for prev_pkg in previous_pylock.packages:
        if not isinstance(prev_pkg, dict):
            continue
        ids = _valid_identities_from_package(prev_pkg)
        if not ids:
            continue
        key = _package_release_key(prev_pkg)
        prev_by_key[key] = _dedupe_identities(prev_by_key.get(key, []) + ids)

    if not prev_by_key:
        return

    for pkg in new_packages:
        if pkg.get("attestation-identities"):
            continue
        is_direct = any(pkg.get(k) is not None for k in ("vcs", "directory", "archive"))
        if record_attestation_identities and not is_direct:
            continue
        preserved = prev_by_key.get(_package_release_key(pkg))
        if preserved:
            pkg["attestation-identities"] = copy.deepcopy(preserved)


def _format_identities_for_warning(identities: Sequence[Mapping[str, Any]]) -> str:
    """Format attestation identity tables concisely for relock diff warnings."""
    formatted: list[str] = []
    for identity in identities:
        parts = [f"kind={identity['kind']}"] if "kind" in identity else []
        parts.extend(
            f"{key}={identity[key]}" for key in sorted(k for k in identity if k != "kind")
        )
        formatted.append("{" + ", ".join(parts) + "}")
    return ", ".join(formatted)


def _identity_canonical_set(identities: Sequence[Mapping[str, Any]]) -> frozenset[str]:
    return frozenset(
        json.dumps(item, sort_keys=True, separators=(",", ":")) for item in identities
    )


def _warn_attestation_identity_changes(
    previous_pylock: PylockFile,
    new_packages: Sequence[Mapping[str, Any]],
    *,
    record_attestation_identities: bool,
) -> None:
    """Warn on stderr when relocking adds, removes, or changes publisher identities."""
    from pipenv.patched.pip._vendor.packaging.utils import canonicalize_name

    prev_by_name: dict[str, list[dict[str, Any]]] = {}
    for prev_pkg in previous_pylock.packages:
        if not isinstance(prev_pkg, dict):
            continue
        raw_name = prev_pkg.get("name")
        if not isinstance(raw_name, str) or not raw_name:
            continue
        name = canonicalize_name(raw_name)
        ids = _valid_identities_from_package(prev_pkg)
        prev_by_name[name] = _dedupe_identities(prev_by_name.get(name, []) + ids)

    new_by_name: dict[str, list[dict[str, Any]]] = {}
    for new_pkg in new_packages:
        raw_name = new_pkg.get("name")
        if not isinstance(raw_name, str) or not raw_name:
            continue
        name = canonicalize_name(raw_name)
        ids = _valid_identities_from_package(new_pkg)
        new_by_name[name] = _dedupe_identities(new_by_name.get(name, []) + ids)

    for name in sorted(set(prev_by_name) & set(new_by_name)):
        old_ids = prev_by_name[name]
        new_ids = new_by_name[name]
        if _identity_canonical_set(old_ids) == _identity_canonical_set(new_ids):
            continue
        if not old_ids and new_ids:
            if not record_attestation_identities:
                continue
            err.print(
                f"Warning: Attestation identities added for {name!r}: "
                f"{_format_identities_for_warning(new_ids)} "
                "(claimed by index; check signatures with 'pipenv attest').",
                style="bold yellow",
                markup=False,
                emoji=False,
            )
        elif old_ids and not new_ids:
            err.print(
                f"Warning: Attestation identities removed for {name!r}: "
                f"previously {_format_identities_for_warning(old_ids)}.",
                style="bold yellow",
                markup=False,
                emoji=False,
            )
        else:
            err.print(
                f"Warning: Attestation identities changed for {name!r}: "
                f"was {_format_identities_for_warning(old_ids)}, "
                f"now {_format_identities_for_warning(new_ids)} "
                "(claimed by index; check signatures with 'pipenv attest').",
                style="bold yellow",
                markup=False,
                emoji=False,
            )


def _files_for_lockfile_hashes(
    name, index_url, hashes, source=None, *, provenance_out=None
):
    """Find actual distribution files for hashes in a Pipfile.lock entry.

    The Simple API supplies file identities and hashes for both PyPI and
    private indexes. A hash with no matching index file cannot be represented
    as a PEP 751 wheel or sdist.
    """
    from pipenv.environments import Setting
    from pipenv.patched.pip._internal.index.collector import IndexContent, parse_links
    from pipenv.patched.pip._internal.utils.misc import remove_auth_from_url
    from pipenv.patched.pip._vendor.packaging.utils import canonicalize_name
    from pipenv.patched.pip._vendor.requests.exceptions import RequestException
    from pipenv.resolver.pep691 import SIMPLE_API_ACCEPT
    from pipenv.utils.internet import get_requests_session
    from pipenv.utils.shell import expand_url_credentials

    wanted = {value[7:].lower() for value in hashes if value.startswith("sha256:")}
    if not wanted:
        raise PylockGenerationError(
            f"No SHA256 hashes recorded for package {name!r}. Re-run pipenv lock."
        )

    settings = Setting()
    max_retries = settings.PIPENV_MAX_RETRIES
    timeout = settings.PIPENV_REQUESTS_TIMEOUT

    project_url = urljoin(
        expand_url_credentials(index_url.rstrip("/") + "/"),
        canonicalize_name(name) + "/",
    )
    if urlsplit(project_url).scheme == "file":
        # Local Simple indexes have no web server to resolve directory URLs.
        project_url = urljoin(project_url, "index.html")
    try:
        with get_requests_session(
            max_retries=max_retries,
            verify_ssl=source.get("verify_ssl", True) if source else True,
            source=expand_url_credentials(index_url),
        ) as session:
            response = session.get(
                project_url,
                headers={"Accept": SIMPLE_API_ACCEPT},
                timeout=timeout,
            )
            response.raise_for_status()
            page = IndexContent(
                response.content,
                response.headers.get("Content-Type", "text/html"),
                response.encoding,
                response.url,
                cache_link_parsing=False,
            )
            links = list(parse_links(page))
            file_metadata = _simple_api_file_metadata(response)
            if provenance_out is not None:
                provenance_out.update(
                    _simple_api_provenance_urls(
                        response, package_name=canonicalize_name(name), strict=True
                    )
                )
    except PylockGenerationError:
        raise
    except (RequestException, ValueError, OSError) as e:
        raise PylockGenerationError(
            f"Could not fetch distribution files for package {name!r} "
            f"from index {index_url!r}: {e}"
        ) from e

    files = []
    seen = set()
    for link in links:
        digest = link._hashes.get("sha256")
        if not digest or digest.lower() not in wanted:
            continue
        filename = link.filename
        if not filename.endswith(
            (".whl", ".tar.gz", ".zip", ".tar.bz2", ".tar.xz", ".tgz")
        ):
            continue
        if digest.lower() in seen:
            continue
        seen.add(digest.lower())
        entry = {
            "name": filename,
            "url": remove_auth_from_url(link.url_without_fragment),
            "hashes": {"sha256": digest.lower()},
        }
        entry.update(file_metadata.get(digest.lower(), {}))
        files.append(entry)
    return sorted(files, key=lambda item: item["name"])


def resolver_files_key(name, version, index):
    """Key for the resolver's distribution files of one locked package."""
    from pipenv.patched.pip._vendor.packaging.utils import canonicalize_name

    return (canonicalize_name(name), version, index)


# The file types ``_files_for_lockfile_hashes`` records.
_DISTRIBUTION_SUFFIXES = (".whl", ".tar.gz", ".zip", ".tar.bz2", ".tar.xz", ".tgz")


def _index_identity(url):
    """Compare index URLs the way the Simple API lookup would request them.

    Default ports (``:443``) and scheme or host case are not normalized: such a
    mismatch makes ``_files_from_resolver`` fall back to the lookup, which is
    the safe direction.
    """
    from pipenv.patched.pip._internal.utils.misc import remove_auth_from_url
    from pipenv.utils.shell import expand_url_credentials

    return remove_auth_from_url(expand_url_credentials(url or "")).rstrip("/")


def _files_from_resolver(supplied, index_url, hashes):
    """Build pylock file entries from the files the resolver reported.

    Produces what :func:`_files_for_lockfile_hashes` would read from the
    index page, without a request (GH-6909): only files listed on
    ``index_url``, matched by SHA256, one per digest, sorted by name, with
    the URL quoted and stripped of credentials and fragment, and the file
    named after the URL's last path segment, as pip's ``Link`` does. Returns
    ``None`` (fall back to the Simple API lookup) when nothing was supplied,
    the index is a local ``file://`` one (the lookup records no files there),
    or the supplied files do not cover every SHA256 hash in the Pipfile.lock
    entry.
    """
    if not supplied:
        return None
    from pipenv.patched.pip._internal.models.link import Link, _ensure_quoted_url
    from pipenv.patched.pip._internal.utils.misc import remove_auth_from_url

    wanted = {value[7:].lower() for value in hashes if value.startswith("sha256:")}
    expected_index = _index_identity(index_url)
    if urlsplit(expected_index).scheme == "file":
        return None
    files = []
    seen = set()
    for item in supplied:
        if _index_identity(item.index_url) != expected_index:
            continue
        digest = next(
            (value[7:].lower() for value in item.hashes if value.startswith("sha256:")),
            None,
        )
        if not digest or digest not in wanted:
            continue
        link = Link(_ensure_quoted_url(item.url))
        if not link.filename.endswith(_DISTRIBUTION_SUFFIXES):
            continue
        # Two files sharing one sha256 keep the first seen. That is resolver
        # (manifest) order here and page order in the lookup, so in that rare
        # case the recorded filename can differ.
        if digest in seen:
            continue
        seen.add(digest)
        entry = {
            "name": link.filename,
            "url": remove_auth_from_url(link.url_without_fragment),
            "hashes": {"sha256": digest},
        }
        if isinstance(item.size, int) and not isinstance(item.size, bool):
            entry["size"] = item.size
        if item.upload_time:
            try:
                entry["upload-time"] = _utc_datetime(item.upload_time)
            except (ValueError, TypeError, AttributeError):
                # Keep the verified file even if its optional timestamp is invalid.
                pass
        files.append(entry)
    if not wanted <= seen:
        return None
    return sorted(files, key=lambda item: item["name"])


def _require_pylock_files(files, name, index_url):
    if not files:
        raise PylockGenerationError(
            f"Could not find distribution files for package {name!r} "
            f"from index {index_url!r}. Re-run pipenv lock."
        )
    return files


VCS_TYPES = ("git", "hg", "svn", "bzr")
ARCHIVE_SUFFIXES = (".whl", ".zip", ".tar.gz", ".tgz", ".tar.bz2", ".tar.xz", ".tar")


def is_editable_vcs_package(package: dict[str, Any]) -> bool:
    """Whether a pylock VCS package has pipenv's ``tool.pipenv.editable`` flag.

    PEP 751 has an editable field for directories only.
    """
    if package.get("vcs") is None:
        return False
    tool = package.get("tool")
    pipenv_tool = tool.get("pipenv") if isinstance(tool, dict) else None
    return isinstance(pipenv_tool, dict) and pipenv_tool.get("editable") is True


def _pylock_source_from_lockfile_entry(package_data: dict[str, Any]) -> dict[str, Any]:
    """Map a Pipfile.lock path, VCS or file entry to PEP 751 package fields."""
    vcs_type = next((vcs for vcs in VCS_TYPES if vcs in package_data), None)
    if vcs_type:
        vcs = {"type": vcs_type, "url": package_data[vcs_type]}
        if package_data.get("ref"):
            vcs["commit-id"] = package_data["ref"]
        if package_data.get("subdirectory"):
            vcs["subdirectory"] = package_data["subdirectory"]
        source = {"vcs": vcs}
        if package_data.get("editable"):
            # PEP 751 has an editable field for directories only.
            source["tool"] = {"pipenv": {"editable": True}}
        return source

    if "path" not in package_data and "file" not in package_data:
        return {}

    location = package_data.get("path") or package_data["file"]
    if "file" in package_data or location.lower().endswith(ARCHIVE_SUFFIXES):
        archive = {"path" if "path" in package_data else "url": location}
        if package_data.get("subdirectory"):
            archive["subdirectory"] = package_data["subdirectory"]
        hashes = {
            algorithm: digest
            for algorithm, _, digest in (
                value.partition(":") for value in package_data.get("hashes", [])
            )
            if digest
        }
        if hashes:
            archive["hashes"] = hashes
        return {"archive": archive}

    directory = {"path": location}
    if package_data.get("editable"):
        directory["editable"] = True
    if package_data.get("subdirectory"):
        directory["subdirectory"] = package_data["subdirectory"]
    return {"directory": directory}


def _lockfile_path(path: str) -> str:
    """Return a pylock.toml path in the form Pipfile.lock uses for local paths.

    PEP 751 writes relative paths as plain ``localpkg``, which pipenv would
    read as a package name, so relative paths get a leading ``./``.
    """
    if Path(path).is_absolute() or path.startswith(("./", "../", ".\\", "..\\")):
        return path
    return f"./{path}"


def _lockfile_source_from_pylock_package(
    package: dict[str, Any], lock_directory: Path
) -> dict[str, Any]:
    """Map PEP 751 directory, VCS and archive fields to a Pipfile.lock entry."""
    if package.get("vcs") is not None:
        vcs = package["vcs"]
        if (
            not isinstance(vcs, dict)
            or not isinstance(vcs.get("type"), str)
            or not vcs["type"]
        ):
            raise PylockFormatError(
                f"Package {package.get('name')!r}: vcs.type is required"
            )
        if not any(
            isinstance(vcs.get(field_name), str) and vcs[field_name]
            for field_name in ("url", "path")
        ):
            raise PylockFormatError(
                f"Package {package.get('name')!r}: vcs.url or vcs.path is required"
            )
        for field_name in ("url", "path"):
            value = vcs.get(field_name)
            if value is not None and not isinstance(value, str):
                raise PylockFormatError(
                    f"Package {package.get('name')!r}: vcs.{field_name} must be a string"
                )
        url = vcs.get("url")
        if not url and vcs.get("path"):
            url = path_to_url(lock_directory / vcs["path"])
        entry = {vcs["type"]: url}
        ref = vcs.get("commit-id") or vcs.get("requested-revision")
        if ref:
            entry["ref"] = ref
        if vcs.get("subdirectory"):
            entry["subdirectory"] = vcs["subdirectory"]
        if is_editable_vcs_package(package):
            entry = {"editable": True, **entry}
        return entry

    if package.get("directory") is not None:
        directory = package["directory"]
        if (
            not isinstance(directory, dict)
            or not isinstance(directory.get("path"), str)
            or not directory["path"]
        ):
            raise PylockFormatError(
                f"Package {package.get('name')!r}: directory.path is required"
            )
        editable = directory.get("editable")
        if editable is not None and not isinstance(editable, bool):
            raise PylockFormatError(
                f"Package {package.get('name')!r}: directory.editable must be a boolean"
            )
        entry = {"path": _lockfile_path(directory["path"])}
        if directory.get("editable"):
            entry = {"editable": True, **entry}
        if directory.get("subdirectory"):
            entry["subdirectory"] = directory["subdirectory"]
        return entry

    if package.get("archive") is not None:
        archive = package["archive"]
        if not isinstance(archive, dict) or not any(
            isinstance(archive.get(field_name), str) and archive[field_name]
            for field_name in ("url", "path")
        ):
            raise PylockFormatError(
                f"Package {package.get('name')!r}: "
                "archive.url or archive.path is required"
            )
        for field_name in ("url", "path"):
            value = archive.get(field_name)
            if value is not None and not isinstance(value, str):
                raise PylockFormatError(
                    f"Package {package.get('name')!r}: "
                    f"archive.{field_name} must be a string"
                )
        _checked_hashes(package, archive, "archive")
        # An empty url must not shadow a usable path, as in the vcs branch.
        entry = (
            {"file": archive["url"]}
            if archive.get("url")
            else {"path": _lockfile_path(archive["path"])}
        )
        if archive.get("subdirectory"):
            entry["subdirectory"] = archive["subdirectory"]
        if archive.get("hashes"):
            entry["hashes"] = [
                f"{algorithm}:{digest}" for algorithm, digest in archive["hashes"].items()
            ]
        return entry

    return {}


def find_pylock_file(directory: str | Path | None = None) -> Path | None:
    """Find a pylock.toml file in the given directory.

    Args:
        directory: Directory to search in, defaults to current directory

    Returns:
        Path to the pylock.toml file if found, None otherwise
    """
    if directory is None:
        directory = os.getcwd()

    if isinstance(directory, str):
        directory = Path(directory)

    # First, look for pylock.toml
    pylock_path = directory / "pylock.toml"
    if pylock_path.exists():
        return pylock_path

    # Then, look for named pylock files (pylock.*.toml)
    for file in directory.glob("pylock.*.toml"):
        return file

    return None
