import re
import sys
from collections.abc import Mapping

from pipenv import exceptions
from pipenv.patched.pip._vendor.packaging.markers import (
    InvalidMarker,
    Marker,
    Op,
    Value,
    Variable,
)
from pipenv.patched.pip._vendor.packaging.specifiers import (
    InvalidSpecifier,
    SpecifierSet,
)
from pipenv.patched.pip._vendor.packaging.utils import canonicalize_name
from pipenv.utils.dependencies import (
    disjoint_platforms,
    get_lockfile_section_using_pipfile_category,
    get_pipfile_category_using_lockfile_section,
    parse_categories,
    quote_editable_line_for_requirements_file,
    requirement_from_lockfile,
    requirement_from_pipfile,
    translate_markers,
)
from pipenv.utils.indexes import get_insecure_source_host
from pipenv.utils.internet import create_mirror_source, replace_pypi_sources


def _brace_env_vars(url):
    """Normalise bare ``$VAR`` to ``${VAR}``: pip only expands the braced form (#5272)."""
    return re.sub(r"\$([A-Za-z_][A-Za-z0-9_]*)", r"${\1}", url)


def _print_trusted_host(source):
    """Print ``--trusted-host`` for a source with ``verify_ssl = false``.

    ``pipenv install`` passes it to pip for such sources, so the requirements
    file needs it as well for ``pip install -r`` to accept the index.
    """
    try:
        host_and_port = get_insecure_source_host(
            _brace_env_vars(source.get("url", "")),
            source.get("verify_ssl", True),
        )
    except Exception:
        return
    if host_and_port:
        print(f"--trusted-host {host_and_port}")


def _filter_pipfile_dependencies(locked_deps, pipfile_names):
    canonical_names = {canonicalize_name(name) for name in pipfile_names}
    return {
        name: spec
        for name, spec in locked_deps.items()
        if canonicalize_name(name) in canonical_names
    }


_PYTHON_MARKER_FIELDS = {"python_version", "python_full_version"}
# "~=" is deliberately absent: flipping it is not semantics-preserving
# ('3.12' ~= python_version is not python_version ~= '3.12'), so such
# clauses stay unanalyzable and category precedence applies.
_FLIPPED_OPS = {"<": ">", "<=": ">=", ">": "<", ">=": "<=", "==": "==", "!=": "!="}


def _python_marker_specifiers(entry):
    """Collect python_version specifiers from an AND-only marker.

    Returns a ``{field: [specifier, ...]}`` mapping, or ``None`` when the
    marker cannot be reasoned about safely (an ``or`` branch anywhere, an
    unsupported operator, or an unparseable marker). In an AND-only marker
    every clause must hold, so mutually exclusive bounds on one field make
    two markers disjoint regardless of their other clauses.
    """
    if not isinstance(entry, Mapping):
        return None
    try:
        marker = translate_markers(entry).get("markers", "")
    except (InvalidMarker, TypeError):
        return None
    if not marker:
        return None
    try:
        parsed = Marker(marker)
    except InvalidMarker:
        return None

    specifiers = {}

    def walk(nodes):
        for node in nodes:
            if node == "or":
                return False
            if node == "and":
                continue
            if isinstance(node, list):
                if not walk(node):
                    return False
                continue
            lhs, op, rhs = node
            if not isinstance(op, Op) or op.value not in _FLIPPED_OPS:
                # ``in``/``not in``/``===`` clauses cannot be folded into a
                # specifier set; stay conservative.
                if any(
                    isinstance(term, Variable) and term.value in _PYTHON_MARKER_FIELDS
                    for term in (lhs, rhs)
                ):
                    return False
                continue
            if isinstance(lhs, Variable) and lhs.value in _PYTHON_MARKER_FIELDS:
                if not isinstance(rhs, Value):
                    return False
                specifiers.setdefault(lhs.value, []).append(f"{op.value}{rhs.value}")
            elif isinstance(rhs, Variable) and rhs.value in _PYTHON_MARKER_FIELDS:
                if not isinstance(lhs, Value):
                    return False
                flipped = _FLIPPED_OPS[op.value]
                specifiers.setdefault(rhs.value, []).append(f"{flipped}{lhs.value}")
        return True

    # Marker._markers is a private attribute of the vendored packaging;
    # re-check this walk on vendor bumps.
    if not walk(parsed._markers) or not specifiers:
        return None
    return specifiers


def _disjoint_python_versions(left, right):
    """Whether two markers' Python bounds cannot hold at the same time.

    Only same-field bounds are compared (``python_version`` against
    ``python_version``, ``python_full_version`` against itself), and only
    for AND-only markers; anything else stays conservative and keeps the
    existing category precedence.
    """
    left_specs = _python_marker_specifiers(left)
    right_specs = _python_marker_specifiers(right)
    if left_specs is None or right_specs is None:
        return False
    for field in _PYTHON_MARKER_FIELDS & left_specs.keys() & right_specs.keys():
        try:
            combined = SpecifierSet(",".join(left_specs[field] + right_specs[field]))
        except InvalidSpecifier:
            return False
        if combined.is_unsatisfiable():
            return True
    return False


def _requirements_lines(sections, render, *, include_markers, **kwargs):
    """Apply project name precedence across categories, not within a category."""
    by_name = {}
    for index, section in enumerate(sections):
        for name, spec in section.items():
            line = render(name, spec, include_markers=include_markers, **kwargs)
            # Without markers (including editable lines), two pins can conflict.
            marked = spec if include_markers and not line.startswith("-e ") else None
            key = canonicalize_name(name)
            by_name[key] = [
                (origin, prior, text)
                for origin, prior, text in by_name.get(key, ())
                if origin == index
                or disjoint_platforms(prior, marked)
                or _disjoint_python_versions(prior, marked)
            ]
            by_name[key].append((index, marked, line))

    for entries in by_name.values():
        for _, _, line in entries:
            yield quote_editable_line_for_requirements_file(line)


def generate_requirements(
    project,
    dev=False,
    dev_only=False,
    include_hashes=False,
    include_markers=True,
    categories="",
    from_pipfile=False,
    no_lock=False,
    include_index=True,
    pypi_mirror=None,
):
    from pipenv.routines.manifest_routing import is_pyproject_backed
    from pipenv.utils.project_formats import APPLICATION_GROUP, is_application_manifest

    if (
        not categories
        and not dev_only
        and is_pyproject_backed(project)
        and is_application_manifest(project.pipfile.location)
        and APPLICATION_GROUP in project.pipfile.parsed
    ):
        categories = f"{APPLICATION_GROUP},develop" if dev else APPLICATION_GROUP

    # If --no-lock, generate from Pipfile directly without using lockfile versions
    if no_lock:
        _generate_requirements_from_pipfile(
            project=project,
            dev=dev,
            dev_only=dev_only,
            include_markers=include_markers,
            categories=categories,
            include_index=include_index,
            pypi_mirror=pypi_mirror,
        )
        return

    if not project.lockfile.any_exists:
        raise exceptions.LockfileNotFound("Pipfile.lock")

    if categories:
        selected_categories = parse_categories(categories)
    elif dev_only:
        selected_categories = ["develop"]
    elif dev:
        selected_categories = ["develop", "default"]
    else:
        selected_categories = ["default"]

    lockfile = project.lockfile.load_primary(categories=selected_categories)
    pipfile_package_names = project.pipfile.package_names

    # Print index URLs first (unless excluded).
    # We deliberately do NOT expand env vars here so that credentials stored
    # as ``${TOKEN}`` remain as templates that pip can expand itself (per
    # https://pip.pypa.io/en/stable/reference/requirements-file-format/#using-environment-variables).
    # We *do* normalise bare ``$VAR`` to ``${VAR}`` because pip only supports
    # the braced form (#5272).
    if include_index:
        sources = lockfile["_meta"]["sources"]
        if pypi_mirror:
            sources = replace_pypi_sources(
                sources, create_mirror_source(pypi_mirror, "pypi")
            )
        for i, package_index in enumerate(sources):
            prefix = "-i" if i == 0 else "--extra-index-url"
            print(f"{prefix} {_brace_env_vars(package_index['url'])}")
            _print_trusted_host(package_index)

    sections = []
    if categories:
        for category in selected_categories:
            lockfile_category = get_lockfile_section_using_pipfile_category(category)
            category_deps = lockfile.get(lockfile_category, {})
            if from_pipfile:
                # Use the specific category's package names, not combined
                # (keyed by Pipfile category, so map ``default``/``develop`` back)
                category_package_names = pipfile_package_names.get(
                    get_pipfile_category_using_lockfile_section(category),
                    set(),
                )
                category_deps = _filter_pipfile_dependencies(
                    category_deps, category_package_names
                )
            sections.append(category_deps)
    else:
        if dev or dev_only:
            dev_deps = lockfile["develop"]
            if from_pipfile:
                # Only use dev-packages names when filtering dev dependencies
                dev_package_names = pipfile_package_names.get("dev-packages", set())
                dev_deps = _filter_pipfile_dependencies(dev_deps, dev_package_names)
            sections.append(dev_deps)
        if not dev_only:
            default_deps = lockfile["default"]
            if from_pipfile:
                # Only use packages names when filtering default dependencies
                default_package_names = pipfile_package_names.get("packages", set())
                default_deps = _filter_pipfile_dependencies(
                    default_deps, default_package_names
                )
            sections.append(default_deps)

    for line in _requirements_lines(
        sections,
        requirement_from_lockfile,
        include_hashes=include_hashes,
        include_markers=include_markers,
    ):
        print(line)

    sys.exit(0)


def _generate_requirements_from_pipfile(
    project,
    dev=False,
    dev_only=False,
    include_markers=True,
    categories="",
    include_index=True,
    pypi_mirror=None,
):
    """Generate requirements directly from Pipfile using flexible version specifiers.

    This is useful for libraries that need looser version constraints than
    the strictly pinned versions in Pipfile.lock.
    """
    parsed_pipfile = project.pipfile.parsed

    # Print index URLs from Pipfile sources (unless excluded)
    if include_index:
        sources = parsed_pipfile.get("source", [])
        if pypi_mirror:
            sources = replace_pypi_sources(
                sources, create_mirror_source(pypi_mirror, "pypi")
            )
        for i, source in enumerate(sources):
            url = source.get("url", "")
            if url:
                prefix = "-i" if i == 0 else "--extra-index-url"
                print(f"{prefix} {_brace_env_vars(url)}")
                _print_trusted_host(source)

    sections = []
    if categories:
        for category in parse_categories(categories):
            category_deps = project.pipfile.get_section(
                get_pipfile_category_using_lockfile_section(category)
            )
            sections.append(category_deps)
    else:
        if dev or dev_only:
            dev_deps = project.pipfile.get_section("dev-packages")
            sections.append(dev_deps)
        if not dev_only:
            default_deps = project.pipfile.get_section("packages")
            sections.append(default_deps)

    for line in _requirements_lines(
        sections, requirement_from_pipfile, include_markers=include_markers
    ):
        print(line)

    sys.exit(0)
