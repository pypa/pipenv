"""Edit operations for pyproject.toml dependency manifests.

This module is a *library* used by the install/uninstall/upgrade routines
(T12) and by tests. It never wires itself into the CLI. All file mutations
go through the T3 engine (:func:`pipenv.utils.toml_edit.edit_toml`), so a
failure at any point leaves the file on disk byte-identical.

Manifest model
--------------
* **Package manifest**: ``[project]`` present. Targets:

  - ``EditTarget("project", None)`` → ``[project] dependencies``
  - ``EditTarget("group", "name")`` → ``[dependency-groups] name``
  - ``EditTarget("optional", "name")`` → ``[project.optional-dependencies] name``

* **Application manifest**: no ``[project]``, no ``[build-system]`` — only
  ``[dependency-groups]`` (and optionally ``[tool.*]``). Callers route the
  default target at ``APPLICATION_GROUP`` (``"app"``); an ``"optional"``
  target is refused ("applications have no extras; use --group") and a
  ``"project"`` target is refused.
* **Half-configured**: ``[build-system]`` present, ``[project]`` absent.
  Every operation is refused with :class:`EditRefusedError` naming the two
  remedies (``pipenv init --package`` or removing ``[build-system]``).

Dynamic dependencies
--------------------
A ``[project]`` table with ``"dependencies"`` in ``dynamic`` is refused for
edits to ``[project.dependencies]`` (and ``"optional-dependencies"`` is
refused for ``[project.optional-dependencies]``).

Includes (PEP 735)
------------------
``{include-group = "name"}`` entries in ``[dependency-groups]`` are never
edited, moved or dropped. When an operation needs to know whether a
requirement is provided by another group, the raw group mapping is resolved
with the vendored ``DependencyGroupResolver``. Refusals name the *owning*
group(s) — the groups whose direct listing of the requirement reaches the
target group via includes. Unresolvable includes (unknown group, cycle,
malformed entry) raise :class:`EditRefusedError`; the file is left untouched.

Include-provided copies of a requirement do not block ``add``/``upgrade``:
installing directly alongside an include is legal PEP 735, so a direct entry
is appended and the message notes the owning group(s). ``remove`` and the
remove half of ``upgrade`` refuse when the requirement is *only* provided
via includes.

``EditResult.diff`` carries the unified diff when ``preview=True`` (the file
is not written); otherwise it is empty. ``changed`` reports whether the
document would change, regardless of whether the file was written.
"""

import re
from pathlib import Path
from typing import Literal, NamedTuple

from pipenv.patched.pip._vendor.packaging.dependency_groups import DependencyGroupResolver
from pipenv.patched.pip._vendor.packaging.requirements import (
    InvalidRequirement,
    Requirement,
)
from pipenv.patched.pip._vendor.packaging.utils import canonicalize_name
from pipenv.utils.project_formats import _is_local_file
from pipenv.utils.toml_edit import edit_toml
from pipenv.vendor import tomlkit
from pipenv.vendor.tomlkit.items import InlineTable

__all__ = [
    "EditError",
    "EditRefusedError",
    "UnknownGroupError",
    "EditTarget",
    "EditResult",
    "add_requirement",
    "remove_requirement",
    "upgrade_requirement",
]


class EditError(Exception):
    """Base class for manifest edit errors."""


class EditRefusedError(EditError):
    """The requested edit is refused (dynamic deps, include-provided
    requirements, half-configured manifests, application extras)."""


class UnknownGroupError(EditRefusedError):
    """A group referenced by a PEP 735 include does not exist."""


class EditTarget(NamedTuple):
    """Where in the manifest an edit applies.

    ``kind`` is one of ``"project"``, ``"group"`` or ``"optional"``;
    ``name`` is the group/extra name for the latter two and ``None`` for
    ``"project"``.
    """

    kind: Literal["project", "group", "optional"]
    name: str | None = None


class EditResult(NamedTuple):
    changed: bool
    action: str  # "added" | "removed" | "upgraded" | "unchanged"
    message: str
    diff: str = ""


_GROUP_NAME_RE = re.compile(r"[A-Za-z0-9]([A-Za-z0-9._-]*[A-Za-z0-9])?")
_RESERVED_GROUP_NAMES = {
    "packages",
    "dev-packages",
    "source",
    "requires",
    "scripts",
    "pipenv",
    "default",
    "develop",
    "build-system",
}
_NORMAL_BREAK_RE = re.compile(r"[-_.]+")
_NAME_AT_START_RE = re.compile(r"^\s*([A-Za-z0-9]([A-Za-z0-9._-]*[A-Za-z0-9])?)")
_EXTRAS_RE = re.compile(r"\[([^\]]*)\]")


def _normalize_group_name(name):
    return _NORMAL_BREAK_RE.sub("-", name).lower()


def _validate_target(target):
    if target.kind not in ("project", "group", "optional"):
        raise EditError(f"unknown target kind: {target.kind!r}")
    if target.kind == "project":
        return
    name = target.name
    if not isinstance(name, str) or not name:
        raise EditError(f"{target.kind} target requires a name")
    if not _GROUP_NAME_RE.fullmatch(name):
        raise EditError(f"Invalid {target.kind} name {name!r}")
    if target.kind == "group" and (_normalize_group_name(name) in _RESERVED_GROUP_NAMES):
        raise EditError(f"Reserved dependency group name: {name!r}")


# -- requirement string helpers -------------------------------------------


def _split_marker(line):
    """Split a requirement line into (head, marker) at the first ``;`` that
    is not inside quotes. Marker text is stripped but otherwise verbatim.

    A direct URL ends at the first whitespace (PEP 508), so a ``;`` without
    whitespace before it is part of the URL."""
    if Requirement(line).url:
        head, *marker = re.split(r"\s+;", line.strip(), maxsplit=1)
        return head, marker[0].strip() if marker else None
    in_quote = False
    quote = ""
    for i, ch in enumerate(line):
        if in_quote:
            if ch == quote:
                in_quote = False
        elif ch in "'\"":
            in_quote = True
            quote = ch
        elif ch == ";":
            return line[:i].rstrip(), line[i + 1 :].strip()
    return line.strip(), None


def _extras_of(head):
    """Return the verbatim extras body (between brackets) in the head of a
    requirement line, or None when absent."""
    match = _NAME_AT_START_RE.match(head)
    if not match:
        return None
    rest = head[match.end() :].lstrip()
    if not rest.startswith("["):
        return None
    match = _EXTRAS_RE.match(rest)
    return match.group(1) if match else None


def _insert_extras(head, extras):
    match = _NAME_AT_START_RE.match(head)
    if not match:
        return head
    end = match.end()
    return f"{head[:end]}[{extras}]{head[end:]}"


def _build_requirement(new_line, old_line=None):
    """Combine a (new) requirement line with the marker/extras carried by the
    existing requirement, unless the new line sets them itself."""
    new_head, new_marker = _split_marker(new_line.strip())
    if old_line is not None:
        old_head, old_marker = _split_marker(old_line.strip())
        if _extras_of(new_head) is None:
            old_extras = _extras_of(old_head)
            if old_extras is not None:
                new_head = _insert_extras(new_head, old_extras)
        if new_marker is None and old_marker is not None:
            new_marker = old_marker
    if new_marker is not None:
        separator = " ; " if Requirement(new_head).url else "; "
        return f"{new_head}{separator}{new_marker}"
    return new_head


def _parse_requirement(line, what):
    try:
        return Requirement(line)
    except InvalidRequirement as exc:
        raise EditError(f"Invalid requirement {what}: {exc}") from exc


def _canonical_key(req):
    return (
        canonicalize_name(req.name),
        str(req.specifier),
        req.url,
        tuple(sorted(req.extras)),
        str(req.marker) if req.marker is not None else None,
    )


def _entry_name(entry):
    """Canonical name of a requirement-string entry, or None for includes."""
    if not isinstance(entry, str):
        return None
    try:
        return canonicalize_name(Requirement(entry).name)
    except InvalidRequirement:
        raise EditRefusedError(
            f"Invalid requirement in dependency list: {entry!r}"
        ) from None


# -- include (PEP 735) analysis ----------------------------------------------


def _raw_groups(doc):
    """Build the ``{group: [str | include-dict]}`` mapping the vendored
    resolver expects, straight from the raw document."""
    groups = doc.get("dependency-groups")
    if groups is None:
        return {}
    if not isinstance(groups, dict):
        raise EditError("[dependency-groups] must be a table")
    mapping = {}
    for key, value in groups.items():
        if not isinstance(value, list):
            raise EditError(f"Dependency group {key!r} must be a list of entries")
        entries = []
        for entry in value:
            if isinstance(entry, dict):
                keys = list(entry)
                if keys != ["include-group"]:
                    raise EditRefusedError(
                        f"Dependency group {key!r} has an invalid table entry with "
                        f'keys {keys}; expected {{include-group = "name"}}'
                    )
                name = entry["include-group"]
                if not isinstance(name, str) or not _GROUP_NAME_RE.fullmatch(name):
                    raise EditRefusedError(
                        f"Dependency group {key!r} has an invalid include-group "
                        f"name {name!r}"
                    )
                entries.append({"include-group": name})
            elif isinstance(entry, str):
                _parse_requirement(entry, f"in group {key!r}")
                entries.append(entry)
            else:
                raise EditRefusedError(
                    f"Dependency group {key!r} has an unsupported entry: {entry!r}"
                )
        mapping[str(key)] = entries
    return mapping


def _resolver_error_message(exc):
    subs = getattr(exc, "exceptions", None) or [exc]
    return "; ".join(str(sub) for sub in subs)


def _resolve_groups(mapping, target_group):
    """Resolve ``target_group``; return (direct, resolved, owners_fn).

    ``direct`` maps normalized group names to the canonical names listed
    there; ``resolved`` is the set of canonical names the target resolves to;
    ``owners_fn(name)`` returns the original group names whose direct listing
    of ``name`` is reachable from the target via includes.
    """
    try:
        resolver = DependencyGroupResolver(mapping)
        resolved = resolver.resolve(target_group)
    except Exception as exc:  # ExceptionGroup and the underlying ValueErrors
        message = _resolver_error_message(exc)
        raise UnknownGroupError(
            f"Cannot resolve dependency group {target_group!r}: {message}"
        ) from exc

    direct = {}
    edges = {}
    orig = {}
    for group, entries in mapping.items():
        norm = _normalize_group_name(group)
        orig[norm] = group
        names = set()
        includes = []
        for entry in entries:
            if isinstance(entry, dict):
                includes.append(_normalize_group_name(entry["include-group"]))
            else:
                names.add(canonicalize_name(Requirement(entry).name))
        direct[norm] = names
        edges[norm] = includes

    target_norm = _normalize_group_name(target_group)
    reachable = set()
    stack = list(edges.get(target_norm, ()))
    while stack:
        node = stack.pop()
        if node in reachable:
            continue
        reachable.add(node)
        stack.extend(edges.get(node, ()))

    resolved_names = {canonicalize_name(req.name) for req in resolved}

    def owners(name):
        return sorted(
            orig[norm]
            for norm, names in direct.items()
            if name in names and norm in reachable and norm != target_norm
        )

    return direct, resolved_names, owners


def _group_analysis(doc, target_group, canon):
    mapping = _raw_groups(doc)
    if target_group not in mapping:
        return None, set(), lambda name: []
    _direct, resolved, owners = _resolve_groups(mapping, target_group)
    return mapping, resolved, owners


# -- document classification & target location --------------------------------


def _classify(doc):
    project = doc.get("project")
    if project is not None and not isinstance(project, dict):
        raise EditError("[project] must be a table")
    if project is not None:
        return "package"
    if "build-system" in doc:
        raise EditRefusedError(
            "pyproject.toml has a [build-system] table but no [project] "
            "table. Either run `pipenv init --package` to add a [project] "
            "table and keep the build system, or remove the [build-system] "
            "table to make it a dependency-group application."
        )
    return "application"


def _check_dynamic(doc, field):
    project = doc.get("project") or {}
    dynamic = project.get("dynamic") or []
    if not isinstance(dynamic, list):
        raise EditError("[project].dynamic must be a list of strings")
    if field in dynamic:
        raise EditRefusedError(
            f"Cannot edit [project] {field}: it is listed in [project].dynamic. "
            f"Remove {field!r} from dynamic (and remove the build backend's "
            f"provider for it, if any) before editing, or manage {field} "
            f"outside the manifest."
        )


def _guard(doc, target):
    kind = _classify(doc)
    if target.kind == "project":
        if kind == "application":
            raise EditRefusedError(
                "Application manifests have no [project] table; use a "
                "dependency group (e.g. --group app) instead"
            )
        _check_dynamic(doc, "dependencies")
    elif target.kind == "optional":
        if kind == "application":
            raise EditRefusedError("Applications have no extras; use --group instead")
        _check_dynamic(doc, "optional-dependencies")


def _get_array(doc, target, create):
    """Return the array for the target, or None when absent and ``create`` is
    false. Creates missing tables/arrays when ``create`` is true."""
    if target.kind == "project":
        project = doc["project"]
        array = project.get("dependencies")
        if array is None:
            if not create:
                return None
            project["dependencies"] = []
            array = project["dependencies"]
        if not isinstance(array, list):
            raise EditError("[project] dependencies must be a list")
        return array
    if target.kind == "optional":
        project = doc["project"]
        extras = project.get("optional-dependencies")
        if extras is None:
            if not create:
                return None
            project["optional-dependencies"] = {}
            extras = project["optional-dependencies"]
        if not isinstance(extras, dict):
            raise EditError("[project.optional-dependencies] must be a table")
        array = extras.get(target.name)
        if array is None:
            if not create:
                return None
            extras[target.name] = []
            array = extras[target.name]
        if not isinstance(array, list):
            raise EditError(f"optional dependency group {target.name!r} must be a list")
        return array
    groups = doc.get("dependency-groups")
    if groups is None:
        if not create:
            return None
        doc["dependency-groups"] = {}
        groups = doc["dependency-groups"]
    if not isinstance(groups, dict):
        raise EditError("[dependency-groups] must be a table")
    array = groups.get(target.name)
    if array is None:
        if not create:
            return None
        groups[target.name] = []
        array = groups[target.name]
    if not isinstance(array, list):
        raise EditError(f"Dependency group {target.name!r} must be a list")
    return array


def _target_exists(doc, target):
    if target.kind == "project":
        project = doc.get("project")
        return isinstance(project, dict) and "dependencies" in project
    if target.kind == "optional":
        project = doc.get("project")
        extras = (
            project.get("optional-dependencies") if isinstance(project, dict) else None
        )
        return isinstance(extras, dict) and target.name in extras
    groups = doc.get("dependency-groups")
    return isinstance(groups, dict) and target.name in groups


def _direct_matches(array, canon):
    matches = []
    for index, entry in enumerate(array):
        if isinstance(entry, str) and _entry_name(entry) == canon:
            matches.append((index, entry))
    return matches


def _delete_indices(array, indices):
    for index in sorted(indices, reverse=True):
        del array[index]


def _override_category(target):
    """The table of ``tool.pipenv.overrides`` that read_manifest uses for a target."""
    if target.kind == "project":
        return "packages"
    return "dev-packages" if _normalize_group_name(target.name) == "dev" else target.name


def _checked_index(target, requirement, index, default_index):
    """Return the index to record. A direct URL does not come from one."""
    if not index or requirement.url:
        return None
    if target.kind == "optional":
        if index == default_index:
            return None
        raise EditRefusedError(
            f"Cannot record index {index!r} for {requirement.name!r}: Pipenv does "
            "not support an index for optional dependencies."
        )
    return index


def _record_index(doc, target, name, index, default_index):
    """Set the index of a dependency. Return whether the document changed.

    The default index is recorded only if it replaces another one.
    """
    category = _override_category(target)
    overrides = doc.get("tool", {}).get("pipenv", {}).get("overrides", {})
    recorded = overrides.get(category, {}).get(name, {}).get("index")
    if index == recorded or (index == default_index and not recorded):
        return False
    overrides = doc
    for key in ("tool", "pipenv", "overrides"):
        if key not in overrides:
            # An inline table cannot contain a regular one.
            overrides[key] = (
                tomlkit.inline_table()
                if isinstance(overrides, InlineTable)
                else tomlkit.table(is_super_table=True)
            )
        overrides = overrides[key]
    if category not in overrides:
        if isinstance(overrides, InlineTable):
            table = tomlkit.inline_table()
        else:
            table = tomlkit.table()
            table[name] = tomlkit.inline_table()
            table.add(tomlkit.nl())
        overrides[category] = table
    entry = overrides[category].setdefault(name, tomlkit.inline_table())
    entry["index"] = index
    return True


def _rename_override(doc, target, old, new):
    """Keep the override of a dependency whose name is now spelled differently."""
    overrides = doc.get("tool", {}).get("pipenv", {}).get("overrides", {})
    entries = overrides.get(_override_category(target), {})
    if target.kind == "optional" or old == new or old not in entries:
        return
    # A path override defines a standalone local dependency.
    if "path" in entries[old]:
        return
    override = entries.pop(old).unwrap()
    if new not in entries:
        # A fresh table: tomlkit misplaces one written with dotted keys.
        entry = tomlkit.inline_table()
        entry.update(override)
        entries[new] = entry


def _remove_overrides(doc, target, matches):
    """Mirror read_manifest's category and exact dependency spelling."""
    if target.kind == "optional":
        return
    category = _override_category(target)
    overrides = doc.get("tool", {}).get("pipenv", {}).get("overrides", {})
    entries = overrides.get(category)
    if not entries:
        return
    for _, line in matches:
        name = Requirement(line).name
        # A path override defines a standalone local dependency.
        if name in entries and "path" not in entries[name]:
            del entries[name]


def _standalone_local_overrides(doc, target, canon):
    """Names of standalone local dependencies in the target's override table.

    A local ``path``/``file`` dependency lives only in
    ``tool.pipenv.overrides`` (see read_manifest): it has no requirement
    line in the target array, so removal must find it here. A non-local
    ``file`` override is not standalone; it needs a dependency line.
    """
    if target.kind == "optional":
        return []
    overrides = doc.get("tool", {})
    for key in ("pipenv", "overrides"):
        overrides = overrides.get(key, {}) if isinstance(overrides, dict) else {}
    entries = overrides.get(_override_category(target)) if overrides else None
    if not isinstance(entries, dict):
        return []
    return [
        name
        for name, entry in entries.items()
        if canonicalize_name(name) == canon
        and isinstance(entry, dict)
        and ("path" in entry or _is_local_file(entry.get("file")))
    ]


def _delete_overrides(doc, target, names):
    entries = (
        doc.get("tool", {})
        .get("pipenv", {})
        .get("overrides", {})
        .get(_override_category(target), {})
    )
    for name in names:
        entries.pop(name, None)


def _location_desc(target):
    if target.kind == "project":
        return "[project] dependencies"
    if target.kind == "optional":
        return f"[project.optional-dependencies] {target.name}"
    return f"[dependency-groups] {target.name}"


# -- driver -----------------------------------------------------------------


def _apply(path, target, preview, work, guard=None):
    """Run ``work(doc)`` (which mutates ``doc`` and returns
    ``(changed, action, message)``) against the file, via edit_toml."""
    path = Path(path)
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        raise EditError(f"No such file: {path}") from None

    probe = tomlkit.parse(raw.decode("utf-8-sig"))
    _guard(probe, target)
    changed, action, message = work(probe)
    if not changed:
        return EditResult(False, action, message, "")

    holder = {}

    def mutate(doc):
        _guard(doc, target)
        _changed, holder["action"], holder["message"] = work(doc)

    diff = edit_toml(path, mutate, preview=preview, guard=guard)
    return EditResult(
        True,
        holder["action"],
        holder["message"],
        diff if preview else "",
    )


# -- public API ---------------------------------------------------------------


def add_requirement(
    path, requirement, target, *, index=None, default_index=None, preview=False
):
    """Add ``requirement`` to the target, creating the table/group if absent.

    An identical existing entry is a no-op. Same name with a different
    specifier replaces the existing entry in place (install semantics),
    carrying over any marker/extras the new requirement does not set.
    ``index`` names the package source to record for the requirement.
    ``default_index`` is recorded only if it replaces another one.
    """
    _validate_target(target)
    req = _parse_requirement(requirement, "given")
    canon = canonicalize_name(req.name)
    raw = requirement.strip()
    index = _checked_index(target, req, index, default_index)

    def work(doc):
        array = _get_array(doc, target, create=True)
        matches = _direct_matches(array, canon)
        if matches:
            position, old_raw = matches[0]
            candidate = _build_requirement(raw, old_raw)
            if _canonical_key(Requirement(candidate)) == _canonical_key(
                Requirement(old_raw)
            ):
                if index and _record_index(
                    doc,
                    target,
                    _parse_requirement(old_raw, "existing").name,
                    index,
                    default_index,
                ):
                    return True, "added", f"set index {index} for {old_raw}"
                return False, "unchanged", f"requirement already present: {old_raw}"
            _delete_indices(array, [i for i, _ in matches[1:]])
            array[position] = candidate
            old_name = _parse_requirement(old_raw, "existing").name
            _rename_override(doc, target, old_name, req.name)
            if index:
                _record_index(doc, target, req.name, index, default_index)
            return (
                True,
                "added",
                f"replaced {old_raw} with {candidate} in {_location_desc(target)}",
            )
        note = ""
        if target.kind == "group":
            mapping, _resolved, owners_fn = _group_analysis(doc, target.name, canon)
            if mapping is not None:
                owners = owners_fn(canon)
                if owners and canon in _resolved:
                    note = (
                        f"; note: also provided via include from group(s): "
                        f"{', '.join(owners)}"
                    )
        array.append(raw)
        if index:
            _record_index(doc, target, req.name, index, default_index)
        return True, "added", f"added {raw} to {_location_desc(target)}{note}"

    return _apply(path, target, preview, work)


def remove_requirement(path, requirement_or_name, target, *, preview=False):
    """Remove direct entries matching ``requirement_or_name`` (by name).

    Requirements provided only via PEP 735 includes are never removed; the
    edit is refused and the owning group(s) are named. A missing target
    group is a no-op. Include lines are never modified.
    """
    _validate_target(target)
    try:
        req = Requirement(requirement_or_name)
        canon = canonicalize_name(req.name)
    except InvalidRequirement as exc:
        raise EditError(
            f"Invalid requirement or name {requirement_or_name!r}: {exc}"
        ) from exc

    def work(doc):
        exists = _target_exists(doc, target)
        owners = None
        if target.kind == "group" and exists:
            _mapping, _resolved, owners_fn = _group_analysis(doc, target.name, canon)
            owners = owners_fn(canon)
        array = _get_array(doc, target, create=False) if exists else None
        matches = _direct_matches(array, canon) if array is not None else []
        # A standalone local dependency has no line in the array, even
        # when the array is empty or absent; it lives in the overrides.
        standalone = _standalone_local_overrides(doc, target, canon)
        if not matches and not standalone:
            if owners:
                raise EditRefusedError(
                    f"Cannot remove {requirement_or_name!r} from group "
                    f"{target.name!r}: the requirement is only provided via "
                    f"include; it is owned by group(s): {', '.join(owners)}. "
                    f"Edit the owning group instead."
                )
            if not exists:
                if target.kind == "project":
                    return False, "unchanged", "no [project] dependencies to remove"
                return (
                    False,
                    "unchanged",
                    f"{_location_desc(target)} is not present; nothing to remove",
                )
            return False, "unchanged", f"{requirement_or_name!r} not found"
        _remove_overrides(doc, target, matches)
        _delete_overrides(doc, target, standalone)
        if array is not None:
            _delete_indices(array, [i for i, _ in matches])
        removed = len(matches) or len(standalone)
        entry_word = "entry" if removed == 1 else "entries"
        if owners:
            message = (
                f"removed {removed} direct {entry_word} for "
                f"{requirement_or_name!r} from group {target.name!r}; "
                f"include-provided copies remain (owned by group(s): "
                f"{', '.join(owners)})"
            )
        else:
            message = f"removed {removed} {entry_word} for {requirement_or_name!r}"
        return True, "removed", message

    return _apply(path, target, preview, work)


def upgrade_requirement(
    path,
    name,
    requirement,
    target,
    *,
    index=None,
    default_index=None,
    preview=False,
    guard=None,
):
    """Upgrade ``name`` in place to ``requirement``.

    ``requirement`` may be ``None`` to keep the existing specifier (a no-op
    when the entry exists). When the name is absent, ``requirement`` (or the
    bare ``name``) is appended, mirroring install semantics. The remove half
    follows the same include rules as :func:`remove_requirement`. Markers and
    extras carried by the existing entry are preserved unless the new
    requirement sets them. ``index`` and ``default_index`` work as in
    :func:`add_requirement`, and ``guard`` as in
    :func:`~pipenv.utils.toml_edit.edit_toml`.
    """
    _validate_target(target)
    try:
        named = Requirement(name)
    except InvalidRequirement as exc:
        raise EditError(f"Invalid requirement name {name!r}: {exc}") from exc
    canon = canonicalize_name(named.name)
    new_raw = requirement.strip() if requirement is not None else None
    if new_raw is not None:
        named = _parse_requirement(new_raw, "given")
    index = _checked_index(target, named, index, default_index)

    def work(doc):
        exists = _target_exists(doc, target)
        owners = None
        if target.kind == "group" and exists:
            _mapping, _resolved, owners_fn = _group_analysis(doc, target.name, canon)
            owners = owners_fn(canon)
        array = _get_array(doc, target, create=True)
        matches = _direct_matches(array, canon)
        if not matches:
            if owners:
                raise EditRefusedError(
                    f"Cannot upgrade {name!r} in group {target.name!r}: it is "
                    f"only provided via include; the requirement is owned by "
                    f"group(s): {', '.join(owners)}. Edit the owning group "
                    f"instead."
                )
            new_line = new_raw if new_raw is not None else name
            array.append(new_line)
            if index:
                _record_index(
                    doc, target, Requirement(new_line).name, index, default_index
                )
            return True, "added", f"added {new_line} to {_location_desc(target)}"
        position, old_raw = matches[0]
        old_name = _parse_requirement(old_raw, "existing").name
        if new_raw is None:
            if index and _record_index(doc, target, old_name, index, default_index):
                return True, "upgraded", f"set index {index} for {old_raw}"
            return False, "unchanged", f"no new requirement specified for {name!r}"
        candidate = _build_requirement(new_raw, old_raw)
        if _canonical_key(Requirement(candidate)) == _canonical_key(Requirement(old_raw)):
            if index and _record_index(doc, target, old_name, index, default_index):
                return True, "upgraded", f"set index {index} for {old_raw}"
            return False, "unchanged", f"{old_raw} already satisfies {new_raw}"
        _delete_indices(array, [i for i, _ in matches[1:]])
        array[position] = candidate
        new_name = Requirement(candidate).name
        _rename_override(doc, target, old_name, new_name)
        if index:
            _record_index(doc, target, new_name, index, default_index)
        extra = ""
        if owners:
            extra = (
                f"; include-provided copies remain (owned by group(s): "
                f"{', '.join(owners)})"
            )
        return True, "upgraded", f"upgraded {old_raw} to {candidate}{extra}"

    return _apply(path, target, preview, work, guard)
