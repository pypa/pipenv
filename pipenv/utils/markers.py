import itertools
import operator
import re
from collections.abc import Iterator, Set
from dataclasses import dataclass, fields
from typing import Any

from pipenv.patched.pip._vendor.packaging.markers import InvalidMarker, Marker
from pipenv.patched.pip._vendor.packaging.specifiers import (
    InvalidSpecifier,
    Specifier,
    SpecifierSet,
)
from pipenv.patched.pip._vendor.packaging.version import InvalidVersion, Version

MAX_VERSIONS = {1: 7, 2: 7, 3: 11, 4: 0}


class RequirementError(Exception):
    pass


@dataclass
class PipenvMarkers:
    os_name: str | None = None
    sys_platform: str | None = None
    platform_machine: str | None = None
    platform_python_implementation: str | None = None
    platform_release: str | None = None
    platform_system: str | None = None
    platform_version: str | None = None
    python_version: str | None = None
    python_full_version: str | None = None
    implementation_name: str | None = None
    implementation_version: str | None = None

    @classmethod
    def make_marker(cls, marker_string):
        try:
            marker = Marker(marker_string)
        except InvalidMarker as exc:
            raise RequirementError(
                f"Invalid requirement: Invalid marker {marker_string!r}"
            ) from exc
        return marker

    @classmethod
    def from_pipfile(cls, name, pipfile):
        attr_fields = list(fields(cls))
        found_keys = [k.name for k in attr_fields if k.name in pipfile]
        marker_strings = [f"{k} {pipfile[k]}" for k in found_keys]
        if pipfile.get("markers"):
            marker_strings.append(pipfile.get("markers"))
        markers = set()
        for marker in marker_strings:
            markers.add(marker)
        combined_marker = None
        try:
            # "and" binds tighter than "or", so group every segment before
            # joining. Detecting alternatives by looking for " or " misses
            # spellings the marker grammar accepts, such as
            # "sys_platform=='linux'or platform_machine=='arm64'" or
            # tab-separated alternatives, and would silently widen the
            # combined constraint.
            combined_marker = cls.make_marker(
                " and ".join(f"({m})" for m in sorted(markers))
            )
        except RequirementError:
            pass  # Keep the original marker set when combination is invalid.
        else:
            return combined_marker
        return None


def is_instance(item: Any, cls: type) -> bool:
    return isinstance(item, cls) or item.__class__.__name__ == cls.__name__


def _tuplize_version(version: str) -> tuple[Any, ...]:
    output: list[Any] = []
    for idx, part in enumerate(version.split(".")):
        if part == "*":
            break
        if idx in (0, 1):
            # Only convert the major and minor identifiers into integers (if present),
            # the patch identifier can include strings like 'b' marking a beta: ex 3.11.0b1.
            # A pre-release suffix can also ride on the minor identifier
            # (ex 3.12rc1); keep its leading digits instead of crashing.
            match = re.match(r"\d+", part)
            output.append(int(match.group()) if match else part)
        else:
            output.append(part)
    return tuple(output)


def _format_version(version) -> str:
    if not isinstance(version, str):
        return ".".join(str(i) for i in version)
    return version


# Prefer [x,y) ranges.
REPLACE_RANGES = {">": ">=", "<=": "<"}


def _format_pyspec(specifier: str | Specifier) -> Specifier:
    if isinstance(specifier, str):
        if not specifier.startswith(tuple(Specifier._operators.keys())):
            specifier = f"=={specifier}"
        specifier = Specifier(specifier)
    version = getattr(specifier, "version", specifier).rstrip()
    if version:
        if version.startswith("*"):
            # don't parse invalid identifiers
            return specifier
        if version.endswith("*"):
            if version.endswith(".*"):
                version = version[:-2]
            version = version.rstrip("*")
            specifier = Specifier(f"{specifier.operator}{version}")
    try:
        parsed = Version(version)
    except InvalidVersion:
        parsed = None
    if parsed is not None and (
        parsed.is_prerelease or parsed.is_devrelease or parsed.is_postrelease
    ):
        # A pre/dev/post bound (ex >3.12rc1) can't be widened to a minor
        # range without changing which interpreters it admits.
        return specifier
    try:
        op = REPLACE_RANGES[specifier.operator]
    except KeyError:
        return specifier
    curr_tuple = _tuplize_version(version)
    if len(curr_tuple) > 2:
        # A micro-version bound can't be widened to a minor range: ">3.8.1"
        # still admits 3.8.2 and "<=3.10.4" still excludes 3.10.5.
        return specifier
    try:
        next_tuple = (curr_tuple[0], curr_tuple[1] + 1)
    except IndexError:
        next_tuple = (curr_tuple[0], 1)
    if (
        next_tuple[0] not in MAX_VERSIONS
        or not next_tuple[1] <= MAX_VERSIONS[next_tuple[0]]
    ):
        if (
            specifier.operator == "<"
            and next_tuple[0] in MAX_VERSIONS
            and curr_tuple[1] <= MAX_VERSIONS[next_tuple[0]]
        ):
            op = "<="
            next_tuple = (next_tuple[0], curr_tuple[1])
        else:
            return specifier
    specifier = Specifier(f"{op}{_format_version(next_tuple)}")
    return specifier


def _get_specs(specset):
    if specset is None:
        return []
    if is_instance(specset, Specifier):
        new_specset = SpecifierSet()
        specs = set()
        specs.add(specset)
        new_specset._specs = frozenset(specs)
        specset = new_specset
    if isinstance(specset, str):
        specset = SpecifierSet(specset)
    result = []
    for spec in set(specset):
        version = spec.version
        op = spec.operator
        if op in ("in", "not in"):
            versions = version.split(",")
            op = "==" if op == "in" else "!="
            result += [(op, _tuplize_version(ver.strip())) for ver in versions]
        else:
            result.append((spec.operator, _tuplize_version(spec.version)))
    return sorted(result, key=lambda item: _version_sort_key(item[1]))


def _group_specifier_sets_by_op(specs: Set[Specifier] | SpecifierSet) -> Iterator:
    specs = [_get_specs(x) for x in list(specs)]
    flattened = [
        ((op, len(version) > 2), version) for spec in specs for op, version in spec
    ]
    specs = sorted(flattened, key=lambda item: (item[0], _version_sort_key(item[1])))
    grouping = itertools.groupby(specs, key=operator.itemgetter(0))
    return grouping


def expand_and_normalize_specifiers(
    specs: str | SpecifierSet,
) -> Set[Specifier] | None:
    """Given a specifier set, a string, or an iterable, normalize the
    specifiers.

    .. note:: This function exists largely to deal with ``pyzmq`` which handles
        the ``requires_python`` specifier incorrectly, using ``3.7*`` rather than
        the correct form of ``3.7.*``.  This workaround can likely go away if
        we ever introduce enforcement for metadata standards on PyPI.

    :param Union[str, SpecifierSet] specs: Supplied specifiers to normalize
    :return: A new set of specifiers or specifierset
    :rtype: Union[Set[Specifier], :class:`~packaging.specifiers.SpecifierSet`]
    """
    if not specs:
        return None
    if isinstance(specs, set):
        return specs
    # when we aren't dealing with a string at all, we can normalize this as usual
    elif not isinstance(specs, str):
        return {
            _format_pyspec(expanded)
            for spec in specs
            for expanded in _expand_major_wildcard(str(spec))
        }
    spec_list = []
    for spec in specs.split(","):
        spec = spec.strip()
        expanded = _expand_major_wildcard(spec)
        if len(expanded) > 1:
            spec_list.extend(expanded)
            continue
        if spec.endswith(".*"):
            spec = spec[:-2]
        spec = spec.rstrip("*")
        spec_list.append(spec)
    return expand_and_normalize_specifiers(SpecifierSet(",".join(spec_list)))


def _expand_major_wildcard(spec: str) -> list[str]:
    """Turn a major-only ``==X.*`` into the range ``>=X.0`` and ``<X+1.0``.

    Dropping the wildcard, as is done for ``==3.7.*``, would leave ``==3``,
    and the marker ``python_version == "3"`` never matches an interpreter
    (``python_version`` is ``3.12``, not ``3``).  Every other specifier is
    returned unchanged.
    """
    match = re.fullmatch(r"==\s*(\d+)\.\*", spec.strip())
    if match is None:
        return [spec]
    major = int(match.group(1))
    return [f">={major}.0", f"<{major + 1}.0"]


def format_sorted_versions(version_set: Set[Any]) -> str:
    version_list = [
        _format_version(version) for version in sorted(version_set, key=_version_sort_key)
    ]
    version = ", ".join(version_list)
    return version


def reduce_specifier_specs(specs, joiner="or"):
    specs = expand_and_normalize_specifiers(specs)
    # for != operator we want to group by version
    # if all are consecutive, join as a list
    results = {}
    translation_map = {
        # if we are doing an or operation, we need to use the min for >=
        # this way OR(>=2.6, >=2.7, >=3.6) picks >=2.6
        # if we do an AND operation we need to use MAX to be more selective
        (">", ">="): {
            "or": lambda x: _format_version(min(x, key=_version_sort_key)),
            "and": lambda x: _format_version(max(x, key=_version_sort_key)),
        },
        # we use inverse logic here so we will take the max value if we are
        # using OR but the min value if we are using AND
        ("<", "<="): {
            "or": lambda x: _format_version(max(x, key=_version_sort_key)),
            "and": lambda x: _format_version(min(x, key=_version_sort_key)),
        },
        # leave these the same no matter what operator we use
        ("==", "~=", "==="): {
            "or": format_sorted_versions,
            "and": format_sorted_versions,
        },
    }
    # Alternative ``==`` versions become an ``in`` group, which
    # :func:`format_pyversion` renders as a parenthesized ``or`` of ``==``
    # clauses.  Multiple ``!=`` versions are emitted as separate clauses rather
    # than ``not in``: marker ``in``/``not in`` use string containment, so
    # ``'3.1' in '3.10, 3.11'`` would be true (see #6727).
    op_translations = {
        "==": lambda x: "in" if len(x) > 1 else "==",
    }
    translation_keys = list(translation_map.keys())
    for op_and_version_type, versions in _group_specifier_sets_by_op(tuple(specs or ())):
        op = op_and_version_type[0]
        versions = [version[1] for version in versions]
        versions = sorted(dict.fromkeys(versions), key=_version_sort_key)
        if op == "!=" or (op == "==" and joiner == "and"):
            for version in versions:
                value = _format_version(version)
                results[(op, value)] = value
            continue
        op_key = next(iter(k for k in translation_keys if op in k), None)
        version_value = versions
        if op_key is not None:
            version_value = translation_map[op_key][joiner](versions)
        if op in op_translations:
            op = op_translations[op](versions)
        results[(op, op_and_version_type[1])] = version_value
    return sorted(
        [(k[0], v) for k, v in results.items()],
        key=lambda item: _version_sort_key(item[1]),
    )


def _version_sort_key(value: str | tuple) -> tuple:
    value = _format_version(value)
    first = value.split(",")[0].strip()
    try:
        return (0, Version(first), value)
    except InvalidVersion:
        return (1, (), value)


def _contains_micro_version(version_string):
    return re.search(r"\d+\.\d+\.\d+", version_string) is not None


def marker_from_specifier(spec) -> Marker:
    if not any(spec.startswith(k) for k in Specifier._operators):
        if spec.strip().lower() in ["any", "<any>", "*"]:
            return None
        spec = f"=={spec}"
    elif spec.startswith("==") and spec.count("=") > 3:
        spec = "=={}".format(spec.lstrip("="))
    if not spec:
        return None
    # A major exclusion works as a PEP 440 wildcard in a version marker.
    # Keep it out of normalization, which would strip the wildcard to !=X.
    clauses = [clause.strip() for clause in spec.split(",")]
    major_exclusions = {
        clause for clause in clauses if re.fullmatch(r"!=\s*\d+\.\*", clause)
    }
    # A pre/dev/post bound on the minor version (ex >=3.12rc1, a valid
    # Requires-Python) must keep its suffix: reducing it through the
    # python_version path would crash on int("12rc1") or silently widen
    # the bound to the final release. Emit it against python_full_version,
    # which carries the suffix on pre-release interpreters.
    prerelease_segments = []
    prerelease_set = set()
    for clause in clauses:
        if clause in major_exclusions:
            continue
        try:
            parsed_spec = Specifier(clause)
            parsed_version = Version(parsed_spec.version)
        except (InvalidSpecifier, InvalidVersion):
            continue
        if len(parsed_version.release) <= 2 and (
            parsed_version.is_prerelease
            or parsed_version.is_devrelease
            or parsed_version.is_postrelease
        ):
            prerelease_set.add(clause)
            prerelease_segments.append(
                f"python_full_version {parsed_spec.operator} '{parsed_spec.version}'"
            )
    remaining_specs = ",".join(
        clause
        for clause in clauses
        if clause not in major_exclusions and clause not in prerelease_set
    )
    # The comma-separated clauses of a specifier must all hold, so bounds of
    # the same kind are reduced with "and" (the tightest one wins).
    marker_segments = [
        format_pyversion(marker_segment)
        for marker_segment in reduce_specifier_specs(remaining_specs, joiner="and")
    ]
    marker_segments.extend(
        format_pyversion(("!=", Specifier(clause).version))
        for clause in sorted(major_exclusions)
    )
    marker_segments.extend(prerelease_segments)
    marker_str = " and ".join(marker_segments).replace('"', "'")
    return Marker(marker_str)


def format_pyversion(parts):
    op, val = parts
    if op == "in":
        clauses = [format_pyversion(("==", v.strip())) for v in val.split(",")]
        return "({})".format(" or ".join(clauses))
    version_marker = (
        "python_full_version" if _contains_micro_version(val) else "python_version"
    )
    return f"{version_marker} {op} '{val}'"
