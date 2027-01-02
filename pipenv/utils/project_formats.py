"""Project discovery and the mapping between standard TOML and Pipenv categories."""

import os
import re
from pathlib import Path

from pipenv.exceptions import PipenvUsageError
from pipenv.patched.pip._vendor.packaging.dependency_groups import (
    DependencyGroupInclude,
    DependencyGroupResolver,
)
from pipenv.patched.pip._vendor.packaging.requirements import (
    InvalidRequirement,
    Requirement,
)
from pipenv.patched.pip._vendor.packaging.utils import canonicalize_name
from pipenv.vendor import tomlkit

# Default dependency group for application manifests: pyproject.toml files
# carrying [dependency-groups] (and optionally [tool.*]) but no [project] or
# [build-system]. Such applications have no distribution metadata, so ordinary
# installs route here instead of to [project.dependencies]. The name must not
# be one of the reserved group names rejected by read_manifest().
APPLICATION_GROUP = "app"

# The keys that say where a direct reference comes from.
_SOURCE_KEYS = ("path", "file", "git", "hg", "svn", "bzr", "ref", "subdirectory")

_INCLUDE_KEY = "include-group"
_INCLUDE_NAME_RE = re.compile(r"[A-Za-z0-9]([A-Za-z0-9._-]*[A-Za-z0-9])?")


def _include_group_name(entry):
    """Validate a PEP 735 ``{include-group = "name"}`` entry.

    Returns the validated group name. Raises PipenvUsageError when the entry
    is not a valid include table at all (wrong keys, non-string or empty
    name, or a name outside the distribution-name charset).
    """
    keys = list(entry)
    if keys != [_INCLUDE_KEY]:
        raise PipenvUsageError(
            f"Dependency group entries must be requirement strings or "
            f'{{include-group = "name"}} tables; got keys {keys}.'
        )
    name = entry[_INCLUDE_KEY]
    if not isinstance(name, str) or not name:
        raise PipenvUsageError(
            "Dependency group include-group must be a non-empty string."
        )
    if not _INCLUDE_NAME_RE.fullmatch(name):
        raise PipenvUsageError(
            f"Invalid include-group name {name!r}: only ASCII letters, digits, "
            "'-', '.', '_' are allowed, with no leading or trailing separator."
        )
    return name


def is_application_manifest(path) -> bool:
    """True for application manifests (no ``[project]``, no ``[build-system]``).

    Unparseable manifests return False; the edit itself will surface the
    parse error through :func:`pipenv.utils.manifest_edits`.
    """
    import tomllib

    try:
        data = tomllib.loads(Path(path).read_text(encoding="utf-8-sig"))
    except Exception:
        return False
    if not isinstance(data, dict):
        return False
    return "project" not in data and "build-system" not in data


def manifest_in(directory):
    """Prefer a legacy checkout, even if it also has package/build metadata."""
    directory = Path(directory)
    legacy = directory / "Pipfile"
    standard = directory / "pyproject.toml"
    if os.path.isfile(legacy):
        return legacy
    if os.path.isfile(standard):
        import tomllib

        try:
            data = tomllib.loads(standard.read_text(encoding="utf-8-sig"))
        except ValueError as exc:
            raise PipenvUsageError(f"Invalid {standard}: {exc}") from exc
        if not isinstance(data.get("tool", {}), dict):
            raise PipenvUsageError("Expected a tool table in pyproject.toml.")
        if (
            "project" in data
            or "dependency-groups" in data
            or "pipenv" in data.get("tool", {})
        ):
            return standard
    return None


def default_manifest(directory):
    directory = Path(directory)
    # Never overwrite an unrelated tool configuration or strand a legacy lock.
    # setuptools prefers a [project] table to setup.py and setup.cfg, so a new
    # one would replace the package's real name, version and dependencies.
    if any(
        (directory / name).exists()
        for name in (
            "pyproject.toml",
            "setup.py",
            "setup.cfg",
            "Pipfile.lock",
            "requirements.txt",
        )
    ):
        return directory / "Pipfile"
    return directory / "pyproject.toml"


def default_lock_format(project):
    path = Path(project.pipfile.location)
    if path.name == "pyproject.toml":
        return "pylock"
    if not project.lockfile.exists and project.lockfile.pylock_exists:
        return "pylock"
    return "pipfile"


def _entry_from_requirement(req):
    from pipenv.utils.dependencies import _split_vcs_path_ref

    version = str(req.specifier) or "*"
    entry = {}
    if req.url:
        kind, _, url = req.url.partition("+")
        if kind in {"git", "hg", "svn", "bzr"}:
            url, _, fragment = url.partition("#")
            if fragment:
                if not fragment.startswith("subdirectory="):
                    raise PipenvUsageError(
                        "Unsupported VCS URL fragment in pyproject.toml"
                    )
                entry["subdirectory"] = fragment.split("=", 1)[1]
            # Like pip, look for the ref in the path only, not in the query.
            url, separator, query = url.partition("?")
            scheme, scheme_end, location = url.partition("://")
            host, slash, path = location.partition("/")
            path, ref = _split_vcs_path_ref(slash + path)
            if ref:
                entry["ref"] = ref
            entry[kind] = scheme + scheme_end + host + path + separator + query
        else:
            entry["file"] = req.url
    else:
        entry["version"] = version
    if req.extras:
        entry["extras"] = sorted(req.extras)
    if req.marker:
        entry["markers"] = str(req.marker)
    return req.name, version if set(entry) == {"version"} else entry


def _entry(line):
    if not isinstance(line, str):
        raise PipenvUsageError(
            "Dependency group entries must be requirement strings or "
            '{include-group = "name"} tables.'
        )
    try:
        req = Requirement(line)
    except InvalidRequirement as exc:
        raise PipenvUsageError(f"Invalid pyproject.toml requirement: {exc}") from exc
    return _entry_from_requirement(req)


def _project_canonical_name(doc):
    project = doc.get("project", {})
    if not isinstance(project, dict):
        return None
    name = project.get("name")
    if not isinstance(name, str) or not name.strip():
        return None
    return canonicalize_name(name)


def _parse_optional_extra(extra_name, lines, project_name):
    if not isinstance(lines, list):
        raise PipenvUsageError("Expected a list of pyproject.toml dependencies.")
    result = {}
    self_refs = []
    seen = set()
    for line in lines:
        if not isinstance(line, str):
            raise PipenvUsageError(
                "project.optional-dependencies must contain requirement strings."
            )
        try:
            req = Requirement(line)
        except InvalidRequirement as exc:
            raise PipenvUsageError(f"Invalid pyproject.toml requirement: {exc}") from exc
        if project_name and canonicalize_name(req.name) == project_name:
            targets = sorted(canonicalize_name(extra) for extra in req.extras)
            marker = str(req.marker) if req.marker else None
            self_refs.append((targets, marker))
            continue
        name, spec = _entry_from_requirement(req)
        key = canonicalize_name(name)
        if key in seen:
            raise PipenvUsageError(
                f"Multiple requirements for {name} in optional dependency extra "
                f"{extra_name}."
            )
        seen.add(key)
        result[name] = spec
    return result, self_refs


def _iter_optional_dependencies(doc):
    """Validate and yield ``(normalized_name, deps, self_refs)`` for each extra."""
    project = doc.get("project", {})
    if not isinstance(project, dict):
        return
    if "optional-dependencies" in project.get("dynamic", []):
        raise PipenvUsageError("Cannot lock dynamic project optional-dependencies.")
    optional_deps = project.get("optional-dependencies", {})
    if not isinstance(optional_deps, dict):
        raise PipenvUsageError("Expected a project.optional-dependencies table.")
    project_name = _project_canonical_name(doc)
    seen_extras = set()
    for name, lines in optional_deps.items():
        if not isinstance(name, str) or not _INCLUDE_NAME_RE.fullmatch(name):
            raise PipenvUsageError(
                f"Invalid optional dependency extra name {name!r}: only ASCII "
                "letters, digits, '-', '.', '_' are allowed, with no leading or "
                "trailing separator."
            )
        normalized = canonicalize_name(name)
        if normalized in seen_extras:
            raise PipenvUsageError(f"Duplicate optional dependency extra {name}.")
        seen_extras.add(normalized)
        deps, self_refs = _parse_optional_extra(name, lines, project_name)
        yield normalized, deps, self_refs


def _dependencies(lines, *, group=False):
    if not isinstance(lines, list):
        raise PipenvUsageError("Expected a list of pyproject.toml dependencies.")
    result = {}
    seen = set()
    for line in lines:
        if isinstance(line, dict):
            if not group:
                raise PipenvUsageError(
                    "project.dependencies must contain requirement strings."
                )
            # PEP 735 {include-group = "name"}: an edit of this group must not
            # see the packages of the other one. expand_includes() adds them
            # for locking. Invalid includes raise PipenvUsageError.
            _include_group_name(line)
            continue
        name, spec = _entry(line)
        key = canonicalize_name(name)
        if key in seen:
            raise PipenvUsageError(f"Multiple requirements for {name} in one group.")
        seen.add(key)
        result[name] = spec
    return result


def read_optional_dependencies(doc):
    """Return raw ``[project.optional-dependencies]`` entries keyed by canonical extra."""
    return {extra: deps for extra, deps, _ in _iter_optional_dependencies(doc)}


def read_manifest(doc):
    """Present standard dependencies to existing code.

    A group has only the packages it lists itself, so that it can be edited.
    See :func:`expand_includes` for the packages to lock and install.
    """
    project = doc.get("project", {})
    if not isinstance(project, dict) or not isinstance(
        doc.get("dependency-groups", {}), dict
    ):
        raise PipenvUsageError("Expected project and dependency-groups tables.")
    if "requires-python" in project:
        from pipenv.patched.pip._vendor.packaging.specifiers import (
            InvalidSpecifier,
            SpecifierSet,
        )

        try:
            SpecifierSet(project["requires-python"])
        except (InvalidSpecifier, TypeError) as exc:
            raise PipenvUsageError("Invalid project.requires-python") from exc
    if "dependencies" in project.get("dynamic", []):
        raise PipenvUsageError("Cannot lock dynamic project dependencies.")
    settings = doc.get("tool", {}).get("pipenv", {})
    if not isinstance(settings, dict):
        raise PipenvUsageError("Expected a tool.pipenv table.")
    tool = dict(settings)
    overrides = tool.pop("overrides", {})
    data = {
        "packages": _dependencies(project.get("dependencies", [])),
        "dev-packages": {},
    }
    # Validate [project.optional-dependencies] without inserting it into the
    # category mapping so it cannot collide with user-defined Pipfile categories.
    read_optional_dependencies(doc)
    seen_groups = set()
    for name, lines in doc.get("dependency-groups", {}).items():
        normalized = canonicalize_name(name)
        if normalized in seen_groups:
            raise PipenvUsageError(f"Duplicate dependency group {name}.")
        seen_groups.add(normalized)
        if normalized in {
            "packages",
            "dev-packages",
            "source",
            "requires",
            "scripts",
            "pipenv",
            "default",
            "develop",
            "build-system",
        }:
            raise PipenvUsageError(f"Reserved dependency group name: {name}")
        data["dev-packages" if normalized == "dev" else name] = _dependencies(
            lines, group=True
        )
    if not isinstance(overrides, dict):
        raise PipenvUsageError("Expected a tool.pipenv.overrides table.")
    for category, entries in overrides.items():
        if not isinstance(entries, dict):
            raise PipenvUsageError(f"Invalid overrides for {category}.")
        if category not in data:
            raise PipenvUsageError(f"Unknown dependency category {category}")
        for name, extra in entries.items():
            if not isinstance(extra, dict):
                raise PipenvUsageError(f"Invalid override for {name}.")
            if "path" in extra or _is_local_file(extra.get("file")):
                if name not in data[category]:
                    # A local path/file lives only in the overrides: it has
                    # no PEP 508 line in the group to merge into.
                    data[category][name] = extra
                    continue
                if "path" in extra:
                    raise PipenvUsageError(
                        f"Both a local path and dependency exist for {name}"
                    )
            if name not in data[category]:
                raise PipenvUsageError(f"Missing dependency for Pipenv override {name}")
            base = data[category][name]
            base = {"version": base} if isinstance(base, str) else dict(base)
            if any(key in extra for key in ("path", "file", "git", "svn", "hg", "bzr")):
                base.pop("version", None)
            data[category][name] = {**base, **extra}
    for key in ("source", "scripts", "requires"):
        if key in tool:
            data[key] = tool.pop(key)
    if tool:
        data["pipenv"] = tool
    if "requires-python" in project:
        spec = project["requires-python"]
        requires = data.setdefault("requires", {})
        if not requires or _python_spec(requires) != spec:
            data["requires"] = {"python_version": spec}
    if "build-system" in doc:
        data["build-system"] = doc["build-system"]
    result = tomlkit.document()
    result.update(data)
    return result


def included_categories(doc):
    """Map each category to the categories it includes (PEP 735).

    Nested includes count, too. Categories without includes are left out.
    Unknown groups and cycles raise PipenvUsageError.
    """
    from pipenv.utils.manifest_edits import _resolver_error_message

    groups = doc.get("dependency-groups", {})
    categories = {canonicalize_name(name): name for name in groups}
    if "dev" in categories:
        categories["dev"] = "dev-packages"
    resolver = DependencyGroupResolver(groups)
    result = {}
    for group, category in categories.items():
        try:
            resolver.resolve(group)
        except Exception as exc:  # ExceptionGroup and the underlying ValueErrors
            raise PipenvUsageError(
                f"Cannot resolve dependency group {group!r}: "
                f"{_resolver_error_message(exc)}"
            ) from exc
        included = {}
        remaining = [group]
        while remaining:
            for item in resolver.lookup(remaining.pop()):
                if not isinstance(item, DependencyGroupInclude):
                    continue
                name = canonicalize_name(item.include_group)
                if categories[name] not in included:
                    included[categories[name]] = None
                    remaining.append(name)
        if included:
            result[category] = list(included)
    return result


def expand_includes(doc):
    """Like :func:`read_manifest`, with the packages of all included groups.

    This is the view to lock and install. Never write it back: that would copy
    the included packages into the group.
    """
    data = read_manifest(doc)
    listed = data.unwrap()
    expanded = {}
    for category, included in included_categories(doc).items():
        packages = {}
        for source in (category, *included):
            for name, entry in listed[source].items():
                packages.setdefault(canonicalize_name(name), []).append(
                    (source, name, entry)
                )
        # The first one is the direct entry, if there is one: keep its spelling.
        expanded[category] = {
            found[0][1]: _combine_entries(found) for found in packages.values()
        }
    data.update(expanded)
    return data


def optional_dependency_refs(doc):
    """Return canonical self-references per extra for manifest content hashing."""
    refs = {}
    for extra, _deps, self_refs in _iter_optional_dependencies(doc):
        if not self_refs:
            continue
        encoded = [
            f"{target};{marker}" if marker else target
            for targets, marker in self_refs
            for target in targets or [""]
        ]
        refs[extra] = sorted(set(encoded))
    return refs


def _apply_extra_marker(entry, extra_marker):
    if not extra_marker:
        return entry
    spec = {"version": entry} if isinstance(entry, str) else dict(entry)
    existing = spec.get("markers")
    spec["markers"] = f"({extra_marker}) and ({existing})" if existing else extra_marker
    return spec


def expand_optional_dependencies(doc):
    """Return ``[project.optional-dependencies]`` with self-references expanded.

    Entries such as ``all = ["mypkg[cli,web]"]`` in project ``mypkg`` are
    expanded to the contents of those extras. Cycles and unknown extras raise
    :class:`PipenvUsageError`.
    """
    read_manifest(doc)
    direct = {}
    self_refs = {}
    for extra, deps, refs in _iter_optional_dependencies(doc):
        direct[extra] = deps
        self_refs[extra] = refs
    if not direct:
        return {}

    def collect(extra, stack):
        items = [(extra, name, entry) for name, entry in direct[extra].items()]
        for targets, ref_marker in self_refs[extra]:
            for target in targets:
                if target not in direct:
                    raise PipenvUsageError(
                        f"Cannot resolve optional dependency extra {extra!r}: "
                        f"unknown extra {target!r}."
                    )
                if target in stack:
                    cycle = [*stack[stack.index(target) :], target]
                    raise PipenvUsageError(
                        f"Cannot resolve optional dependency extra {extra!r}: "
                        f"cyclic self-reference ({' -> '.join(cycle)})."
                    )
                for source, name, entry in collect(target, [*stack, target]):
                    items.append((source, name, _apply_extra_marker(entry, ref_marker)))
        return items

    expanded = {}
    for extra in direct:
        packages = {}
        for source, name, entry in collect(extra, [extra]):
            packages.setdefault(canonicalize_name(name), []).append((source, name, entry))
        expanded[extra] = {
            found[0][1]: _combine_entries(found, label_kind="extra")
            for found in packages.values()
        }
    return expanded


def combine_default_and_extras(default_packages, extras_packages):
    """Combine default dependencies and all optional extras for joint resolution.

    Direct conflicts between extras (or between an extra and default) raise
    :class:`PipenvUsageError` naming the conflicting extras.
    """
    packages = {}
    for name, entry in (default_packages or {}).items():
        packages.setdefault(canonicalize_name(name), []).append(("default", name, entry))
    for extra, deps in (extras_packages or {}).items():
        for name, entry in deps.items():
            packages.setdefault(canonicalize_name(name), []).append((extra, name, entry))
    return {
        found[0][1]: _combine_entries(
            found, label_kind="extra", allow_narrower_markers=True
        )
        for found in packages.values()
    }


def _combine_entries(found, *, label_kind="group", allow_narrower_markers=False):
    """Combine the entries that several groups or extras have for the same package.

    A category locks one version of a package. So this version has to satisfy
    every group or extra, with the extras of all of them, wherever one of them
    needs it. The lock has one marker for all of that. Extras, URLs and index
    overrides must apply wherever the package is required.
    ``found`` is a list of ``(category, name, entry)``.
    """
    from pipenv.patched.pip._vendor.packaging.markers import Marker
    from pipenv.patched.pip._vendor.packaging.specifiers import SpecifierSet
    from pipenv.utils.dependencies import translate_markers

    if len(found) == 1:
        return found[0][2]
    versions = SpecifierSet()
    markers = {}
    extras = {}  # the markers each extra is wanted with
    sources = []
    source_markers = set()
    index_markers = set()
    combined = {}
    conflict = False
    for _category, _name, entry in found:
        spec = translate_markers({"version": entry} if isinstance(entry, str) else entry)
        version = spec.pop("version", "*")
        if version != "*":
            versions &= SpecifierSet(version)
        marker = spec.pop("markers", None)
        markers[marker] = None
        for extra in spec.pop("extras", ()):
            extras.setdefault(canonicalize_name(extra), set()).add(marker)
        source = {key: spec.pop(key) for key in _SOURCE_KEYS if key in spec}
        if source:
            source_markers.add(marker)
            if source not in sources:
                sources.append(source)
        if "index" in spec:
            index_markers.add(marker)
        # Whatever is left, such as an index, must not contradict another group.
        for key, value in spec.items():
            conflict |= combined.setdefault(key, value) != value
    reason = None
    if (
        conflict
        or len(sources) > 1
        or (sources and len(versions))
        or versions.is_unsatisfiable()
    ):
        if label_kind == "extra":
            reason = (
                "Pipenv locks one version of a package for the project and its "
                "optional dependencies."
            )
        else:
            reason = (
                "Pipenv locks one version of a package for a group and the groups it "
                "includes."
            )
    elif not allow_narrower_markers and any(
        wanted and None not in wanted and wanted != set(markers)
        for wanted in (source_markers, index_markers, *extras.values())
    ):
        reason = (
            "Pipenv locks one marker for a package, so an extra, URL or index "
            "cannot have a narrower one."
        )
    if reason:
        raise PipenvUsageError(_conflict_message(found, reason, label_kind=label_kind))
    if sources:
        combined.update(sources[0])
    else:
        combined["version"] = str(versions) or "*"
    if extras:
        combined["extras"] = sorted(extras)
    if None not in markers:
        marker = " or ".join(f"({marker})" for marker in markers)
        combined["markers"] = str(Marker(marker)).replace('"', "'")
    return combined["version"] if set(combined) == {"version"} else combined


def _conflict_message(found, reason, *, label_kind="group"):
    requirements = []
    for category, name, entry in found:
        line, extra = _render(name, entry)
        options = "".join(f", {key}={value!r}" for key, value in extra.items())
        if label_kind == "extra":
            origin = "default" if category == "default" else f"extra {category}"
        else:
            group = "dev" if category == "dev-packages" else category
            origin = f"group {group}"
        requirements.append(f"{line}{options} ({origin})")
    return (
        f"Cannot combine the requirements for {found[0][1]}: "
        f"{'; '.join(requirements)}. {reason}"
    )


def _python_spec(requires):
    if requires.get("python_full_version"):
        return "==" + requires["python_full_version"]
    version = requires.get("python_version", "")
    if version in ("", "*"):
        return ""
    return ">=" + version if version[0].isdigit() else version


def pop_vcs_url(spec):
    """Remove the VCS keys of a Pipfile entry and return them as one URL.

    An explicit ref replaces one in the URL, and the git SSH shorthand gets a
    scheme: in ``git+git@host:path@ref`` the ref cannot be told apart.
    """
    from pipenv.utils.dependencies import _vcs_url_with_ref, _vcs_url_with_subdirectory

    for vcs in ("git", "hg", "svn", "bzr"):
        if vcs in spec:
            url = _vcs_url_with_ref(vcs, spec.pop(vcs), spec.pop("ref", ""))
            url = _vcs_url_with_subdirectory(url, spec.pop("subdirectory", ""))
            return url if url.startswith(f"{vcs}+") else f"{vcs}+{url}"
    return None


def _is_local_file(value):
    """True for a ``file`` entry that is a local path, not a URL.

    A scheme needs at least two characters, so a Windows drive (``C:``)
    still counts as a path. A bare path cannot be a PEP 508 direct
    reference: ``basketcase @ .`` is not a valid requirement.
    """
    return isinstance(value, str) and not re.match(r"^[A-Za-z][A-Za-z0-9+.-]+:", value)


def _render(name, spec):
    from pipenv.utils.dependencies import requirement_from_pipfile

    if isinstance(spec, str):
        return requirement_from_pipfile(name, spec), {}
    # PEP 508 cannot encode editability, relative paths or per-package indexes.
    standard = {k: v for k, v in spec.items() if k in {"version", "extras", "markers"}}
    extra = {k: v for k, v in spec.items() if k not in standard}
    line = requirement_from_pipfile(name, standard)
    url = extra.pop("file", None)
    url = pop_vcs_url(extra) or url
    if url:
        suffix = (
            "[" + ",".join(standard["extras"]) + "]" if standard.get("extras") else ""
        )
        line = f"{name}{suffix} @ {url}"
        if standard.get("markers"):
            line += " ; " + standard["markers"]
    Requirement(line)
    return line, extra


def write_manifest(doc, data, directory):
    """Update only owned fields, retaining unrelated TOML tables and comments.

    Manifest classification (based on the ORIGINAL document, before edits):

    - fresh: ``doc`` is empty (e.g. the file did not exist) — a ``[project]``
      table with a directory-derived name and version "0.1.0" is synthesized.
    - package: ``[project]`` present — unchanged behavior
      (requirements go to ``[project.dependencies]``).
    - application: no ``[project]``, no ``[build-system]``, non-empty document
      (``[dependency-groups]`` and/or ``[tool.*]`` allowed) — ``[project]`` is
      never synthesized; the ``packages`` category routes to the default
      ``app`` group, ``dev-packages`` keeps the ``dev`` group, other
      categories map to their same-named groups.
    - half-configured: ``[build-system]`` present, ``[project]`` absent —
      refuses with an actionable error (defensive; manifest_in() already
      excludes such files from discovery).
    """
    if "project" not in doc:
        if "build-system" in doc:
            path = Path(directory) / "pyproject.toml"
            raise PipenvUsageError(
                f"{path} has a [build-system] table but no [project] table. "
                "Either run `pipenv init --package` to add a [project] table "
                "and keep the build system, or remove the [build-system] "
                "table to make it a dependency-group application."
            )
        if len(doc) == 0:
            # Fresh manifest: no file content yet — synthesize [project].
            name = re.sub(r"[^a-zA-Z0-9]+", "-", Path(directory).name).strip("-")
            doc["project"] = {"name": name or "application", "version": "0.1.0"}
        # Non-empty document without [project] and without [build-system]:
        # leave it an application (no distribution metadata).
    project = doc.get("project")
    groups = doc.setdefault("dependency-groups", {})
    tool = doc.setdefault("tool", {}).setdefault("pipenv", {})
    settings = {
        key: data[key] for key in ("source", "scripts", "requires") if key in data
    }
    if project is not None and "requires" not in tool:
        # read_manifest derives this table from requires-python. A copy of it here
        # would outlive a later change to requires-python.
        if settings.get("requires") == {"python_version": project.get("requires-python")}:
            del settings["requires"]
    for key, value in settings.items():
        if tool.get(key) != value:
            tool[key] = value
    for key, value in data.get("pipenv", {}).items():
        if tool.get(key) != value:
            tool[key] = value
    spec = _python_spec(data.get("requires", {}))
    if spec and project is not None and project.get("requires-python") != spec:
        project["requires-python"] = spec
    # read_manifest returns both an empty packages section and the app
    # group. Write that array just once, retaining comments and additions
    # made through the default packages section.
    if project is None and APPLICATION_GROUP in data and "packages" in data:
        data = dict(data)
        data[APPLICATION_GROUP] = {**data[APPLICATION_GROUP], **data.pop("packages")}
    overrides = {}
    for category, deps in data.items():
        if category == "dev":
            raise PipenvUsageError("Use dev-packages for the dev dependency group.")
        if category in {
            "source",
            "scripts",
            "requires",
            "pipenv",
            "build-system",
        }:
            continue
        if category == "packages":
            if project is not None:
                target, key = project, "dependencies"
            else:
                # Application manifest: route to the default app group.
                target, key = groups, APPLICATION_GROUP
        else:
            target = groups
            key = category
            if category == "dev-packages":
                key = next((g for g in groups if canonicalize_name(g) == "dev"), "dev")
        lines = []
        for name, entry in deps.items():
            # A bare name in project.dependencies would send other tools to
            # an index for a local package. Keep relative paths tool-local.
            if isinstance(entry, dict) and (
                "path" in entry or _is_local_file(entry.get("file"))
            ):
                overrides.setdefault(category, {})[name] = entry
                continue
            line, extra = _render(name, entry)
            lines.append(line)
            if extra:
                overrides.setdefault(category, {})[name] = extra
        if key not in target:
            target[key] = lines
        else:
            # Keep the original spelling, comments and layout of untouched entries.
            existing = target[key]
            wanted = {canonicalize_name(Requirement(line).name): line for line in lines}
            if len(wanted) != len(lines):
                raise PipenvUsageError(f"Duplicate dependency in {category}.")
            for i in reversed(range(len(existing))):
                entry = existing[i]
                if isinstance(entry, dict):
                    # PEP 735 include entries: keep them in place, byte-for-byte.
                    # Never call Requirement() on them. Invalid includes raise.
                    _include_group_name(entry)
                    continue
                old = Requirement(entry)
                replacement = wanted.pop(canonicalize_name(old.name), None)
                if replacement is None:
                    del existing[i]
                elif old != Requirement(replacement):
                    existing[i] = replacement
            existing.extend(wanted.values())
    if overrides:
        tool["overrides"] = overrides
    else:
        tool.pop("overrides", None)
    rendered = tomlkit.dumps(doc)
    read_manifest(tomlkit.parse(rendered))
    return rendered
