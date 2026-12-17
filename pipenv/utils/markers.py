import itertools
import operator
import re
from collections.abc import Mapping, Set
from dataclasses import dataclass, fields
from functools import reduce
from typing import Any, Iterator, List, Optional, Tuple, Type, Union

from pipenv.patched.pip._vendor.distlib.util import parse_marker
from pipenv.patched.pip._vendor.packaging.markers import InvalidMarker, Marker
from pipenv.patched.pip._vendor.packaging.specifiers import (
    Specifier,
    SpecifierSet,
)

MAX_VERSIONS = {1: 7, 2: 7, 3: 11, 4: 0}


class RequirementError(Exception):
    pass


@dataclass
class PipenvMarkers:
    os_name: Optional[str] = None
    sys_platform: Optional[str] = None
    platform_machine: Optional[str] = None
    platform_python_implementation: Optional[str] = None
    platform_release: Optional[str] = None
    platform_system: Optional[str] = None
    platform_version: Optional[str] = None
    python_version: Optional[str] = None
    python_full_version: Optional[str] = None
    implementation_name: Optional[str] = None
    implementation_version: Optional[str] = None

    @classmethod
    def make_marker(cls, marker_string):
        try:
            marker = Marker(marker_string)
        except InvalidMarker:
            raise RequirementError(
                f"Invalid requirement: Invalid marker {marker_string!r}"
            )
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
            # "and" binds tighter than "or", so group alternatives before joining.
            combined_marker = cls.make_marker(
                " and ".join(f"({m})" if " or " in m else m for m in sorted(markers))
            )
        except RequirementError:
            pass  # Keep the original marker set when combination is invalid.
        else:
            return combined_marker
        return None


def is_instance(item: Any, cls: Type) -> bool:
    return isinstance(item, cls) or item.__class__.__name__ == cls.__name__


def _tuplize_version(version: str) -> Tuple[Any, ...]:
    output: List[Any] = []
    for idx, part in enumerate(version.split(".")):
        if part == "*":
            break
        if idx in (0, 1):
            # Only convert the major and minor identifiers into integers (if present),
            # the patch identifier can include strings like 'b' marking a beta: ex 3.11.0b1
            output.append(int(part))
        else:
            output.append(part)
    return tuple(output)


def _format_version(version) -> str:
    if not isinstance(version, str):
        return ".".join(str(i) for i in version)
    return version


# Prefer [x,y) ranges.
REPLACE_RANGES = {">": ">=", "<=": "<"}


def _format_pyspec(specifier: Union[str, Specifier]) -> Specifier:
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
    return sorted(result, key=operator.itemgetter(1))


def _group_specifier_sets_by_op(specs: Union[Set[Specifier], SpecifierSet]) -> Iterator:
    specs = [_get_specs(x) for x in list(specs)]
    flattened = [
        ((op, len(version) > 2), version) for spec in specs for op, version in spec
    ]
    specs = sorted(flattened)
    grouping = itertools.groupby(specs, key=operator.itemgetter(0))
    return grouping


def expand_and_normalize_specifiers(specs: Union[str, SpecifierSet]) -> Optional[Set[Specifier]]:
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


def _expand_major_wildcard(spec: str) -> List[str]:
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
        _format_version(version)
        for version in sorted(version_set, key=_version_sort_key)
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
            "or": lambda x: _format_version(min(x)),
            "and": lambda x: _format_version(max(x)),
        },
        # we use inverse logic here so we will take the max value if we are
        # using OR but the min value if we are using AND
        ("<", "<="): {
            "or": lambda x: _format_version(max(x)),
            "and": lambda x: _format_version(min(x)),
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
        versions = sorted(dict.fromkeys(versions))  # remove duplicate entries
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


def _version_sort_key(value: Union[str, Tuple]) -> Tuple:
    value = _format_version(value)
    first = value.split(",")[0].strip()
    try:
        return (0, tuple(int(part) for part in first.split(".")), value)
    except ValueError:
        return (1, (), value)


def _ensure_marker(marker: Union[str, Marker]) -> Marker:
    if not is_instance(marker, Marker):
        return Marker(str(marker))
    return marker


def gen_marker(mkr: List[str]) -> Marker:
    m = Marker("python_version == '1'")
    m._markers.pop()
    m._markers.append(mkr)
    return m


def _strip_pyversion(elements):
    return _strip_marker_elem("python_version", elements)


def _strip_marker_elem(elem_name, elements):
    """Remove the supplied element from the marker.

    This is not a comprehensive implementation, but relies on an
    important characteristic of metadata generation: The element's
    operand is always associated with an "and" operator. This means that
    we can simply remove the operand and the "and" operator associated
    with it.
    """

    extra_indexes = []
    preceding_operators = ["and"] if elem_name == "extra" else ["and", "or"]
    for i, element in enumerate(elements):
        if isinstance(element, list):
            cancelled = _strip_marker_elem(elem_name, element)
            if cancelled:
                extra_indexes.append(i)
        elif isinstance(element, tuple) and element[0].value == elem_name:
            extra_indexes.append(i)
    for i in reversed(extra_indexes):
        del elements[i]
        if i > 0 and elements[i - 1] in preceding_operators:
            # Remove the "and" before it.
            del elements[i - 1]
        elif elements:
            # This shouldn't ever happen, but is included for completeness.
            # If there is not an "and" before this element, try to remove the
            # operator after it.
            del elements[0]
    return not elements


def _get_stripped_marker(marker, strip_func):
    """Build a new marker which is cleaned according to `strip_func`"""

    if not marker:
        return None
    marker = _ensure_marker(marker)
    elements = marker._markers
    strip_func(elements)
    if elements:
        return marker
    return None


def get_without_pyversion(marker):
    """Built a new marker without the `python_version` part.

    This could return `None` if the `python_version` section is the only
    section in the marker.
    """

    return _get_stripped_marker(marker, _strip_pyversion)


def _markers_collect_extras(markers, collection):
    # Optimization: the marker element is usually appended at the end.
    for el in reversed(markers):
        if isinstance(el, tuple) and el[0].value == "extra" and el[1].value == "==":
            collection.add(el[2].value)
        elif isinstance(el, list):
            _markers_collect_extras(el, collection)


def _markers_collect_pyversions(markers, collection):
    local_collection = []
    marker_format_str = "{0}"
    for el in reversed(markers):
        if isinstance(el, tuple) and el[0].value == "python_version":
            new_marker = str(gen_marker(el))
            local_collection.append(marker_format_str.format(new_marker))
        elif isinstance(el, list):
            _markers_collect_pyversions(el, local_collection)
    if local_collection:
        # local_collection = "{0}".format(" ".join(local_collection))
        collection.extend(local_collection)


def _markers_contains_key(markers, key):
    for element in reversed(markers):
        if isinstance(element, tuple) and element[0].value == key:
            return True
        elif isinstance(element, list) and _markers_contains_key(element, key):
            return True
    return False


def get_contained_pyversions(marker):
    """Collect all `python_version` operands from a marker."""

    collection = []
    if not marker:
        return set()
    marker = _ensure_marker(marker)
    # Collect the (Variable, Op, Value) tuples and string joiners from the marker
    _markers_collect_pyversions(marker._markers, collection)
    marker_str = " and ".join(sorted(collection))
    if not marker_str:
        return set()
    # Use the distlib dictionary parser to create a dictionary 'trie' which is a bit
    # easier to reason about
    marker_dict = parse_marker(marker_str)[0]
    version_set = set()
    pyversions, _ = parse_marker_dict(marker_dict)
    if isinstance(pyversions, set):
        version_set.update(pyversions)
    elif pyversions is not None:
        version_set.add(pyversions)
    # Each distinct element in the set was separated by an "and" operator in the marker
    # So we will need to reduce them with an intersection here rather than a union
    # in order to find the boundaries
    versions = set()
    if version_set:
        versions = reduce(lambda x, y: x & y, version_set)
    return versions


def _split_specifierset_str(specset_str: str, prefix: str = "==") -> Set[Specifier]:
    """Take a specifierset string and split it into a list to join for
    specifier sets.

    :param str specset_str: A string containing python versions, often comma separated
    :param str prefix: A prefix to use when generating the specifier set
    :return: A list of :class:`Specifier` instances generated with the provided prefix
    :rtype: Set[Specifier]
    """
    specifiers = set()
    if "," not in specset_str and " " in specset_str:
        values = [v.strip() for v in specset_str.split()]
    else:
        values = [v.strip() for v in specset_str.split(",")]
    for value in sorted(values):
        specifiers.add(Specifier(f"{prefix}{value}"))
    return specifiers


def _get_specifiers_from_markers(marker_item):
    """Given a marker item, get specifiers from the version marker.

    :param :class:`~packaging.markers.Marker` marker_sequence: A marker describing a version constraint
    :return: A set of specifiers corresponding to the marker constraint
    :rtype: Set[Specifier]
    """
    specifiers = set()
    if isinstance(marker_item, tuple):
        variable, op, value = marker_item
        if variable.value != "python_version":
            return specifiers
        if op.value == "in":
            specifiers.update(_split_specifierset_str(value.value, prefix="=="))
        elif op.value == "not in":
            specifiers.update(_split_specifierset_str(value.value, prefix="!="))
        else:
            specifiers.add(Specifier(f"{op.value}{value.value}"))
    elif isinstance(marker_item, list):
        parts = get_specset(marker_item)
        if parts:
            specifiers.update(parts)
    return specifiers


def get_specset(marker_list: List) -> Optional[SpecifierSet]:
    specset = set()
    for marker_parts in marker_list:
        if not isinstance(marker_parts, str):
            specset.update(_get_specifiers_from_markers(marker_parts))
    specifiers = SpecifierSet()
    specifiers._specs = frozenset(specset)
    return specifiers


def _marker_dict_to_str(node, top_level=False):
    """Serialize a distlib marker AST back to marker text.

    Compound nodes are parenthesized so the result can be embedded in a
    larger marker expression without changing its meaning. Python_version
    disjunctions are kept verbatim here instead of being reduced to a
    specifier set.
    """
    if not isinstance(node, Mapping):
        return str(node)
    inner = "{} {} {}".format(
        _marker_dict_to_str(node["lhs"]),
        node["op"],
        _marker_dict_to_str(node["rhs"]),
    )
    return inner if top_level else f"({inner})"


def _partition_marker_sides(marker_dict):
    """Split a parsed marker dict into its per-side (specs, markers) pairs.

    Mapping sides are parsed recursively; other sides are treated as raw
    marker text.  Returns ``[(side_specs, side_markers), (side_specs,
    side_markers)]`` for the ``lhs`` and ``rhs`` sides, in order.
    ``side_markers`` is a list of residual marker strings.
    """
    sides = []
    for side in (marker_dict["lhs"], marker_dict["rhs"]):
        side_specs = set()
        side_markers = []
        if isinstance(side, Mapping):
            merged_side_specs, merged_side_residual = parse_marker_dict(side)
            side_specs.update(merged_side_specs)
            if merged_side_residual:
                residual = str(merged_side_residual)
                # Keep "(a or b)" parenthesized when embedded in an
                # "and" context so precedence is preserved.
                if side.get("op") == "or":
                    residual = f"({residual})"
                side_markers.append(residual)
        else:
            marker = _ensure_marker(side)
            marker_parts = getattr(marker, "_markers", [])
            if marker_parts and marker_parts[0][0].value == "python_version":
                side_specs |= set(get_specset(marker_parts))
            else:
                side_markers.append(str(marker))
        sides.append((side_specs, side_markers))
    return sides


def _merge_side_specs(sides):
    """Union the per-side specifier sets from ``_partition_marker_sides``."""
    return set().union(*(specs for specs, _ in sides))


def parse_marker_dict(marker_dict):
    op = marker_dict["op"]
    lhs = marker_dict["lhs"]
    rhs = marker_dict["rhs"]
    finalized_marker = ""
    specset = SpecifierSet()
    # Essentially we will iterate over each side of the parsed marker if either one is
    # A mapping instance (i.e. a dictionary) and recursively parse and reduce the specset
    # Union the "and" specs, intersect the "or"s to find the most appropriate range
    if any(isinstance(side, Mapping) for side in (lhs, rhs)):
        sides = _partition_marker_sides(marker_dict)
        side_markers_list = [side_markers for _, side_markers in sides]
        if op == "and":
            # When we are "and"-ing things together, it probably makes the most sense
            # to reduce them here into a single PySpec instance
            specs = _merge_side_specs(sides)
            residuals = [m for markers in side_markers_list for m in markers]
            if not specs and not residuals:
                return specset, finalized_marker
            if residuals:
                finalized_marker = Marker(" and ".join(dict.fromkeys(residuals)))
            specset._specs = frozenset(specs)
            return specset, finalized_marker
        # An "or" cannot be reduced to a conjunctive specifier set, so the
        # whole subtree is kept as residual marker text instead of being
        # reduced to specifiers. That preserves arbitrary nesting, including
        # python_version constraints inside the disjunction.
        return specset, Marker(_marker_dict_to_str(marker_dict, top_level=True))
    else:
        # At the tip of the tree we are dealing with strings all around and they just need
        # to be smashed together
        if lhs == "python_version":
            marker = Marker("{lhs} {op} {rhs}".format(**marker_dict))
            marker_parts = getattr(marker, "_markers", [])
            _set = get_specset(marker_parts)
            if _set:
                specset._specs = frozenset(set(_set))
            return specset, finalized_marker
        # Other variables (sys_platform, python_full_version, ...) are kept
        # verbatim as residual marker text instead of being dropped.
        return specset, f"{lhs} {op} {rhs}"


def _contains_micro_version(version_string):
    return re.search(r"\d+\.\d+\.\d+", version_string) is not None


def merge_markers(m1: Marker, m2: Marker) -> Optional[Marker]:
    if not all((m1, m2)):
        return next(iter(v for v in (m1, m2) if v), None)
    _markers = [str(_ensure_marker(marker)) for marker in (m1, m2)]
    # normalize_marker_str only returns None for falsy input, filtered here.
    marker_str = " and ".join([normalize_marker_str(m) for m in _markers if m])  # type: ignore[misc]
    return _ensure_marker(normalize_marker_str(marker_str))


def _or_group_has_python_version(elements):
    """True when an ``or`` group in the marker tree contains a python_version
    constraint.

    Python constraints under a disjunction cannot be split into a
    conjunctive specifier set, so such markers must be kept verbatim instead
    of being reduced.
    """
    if "or" in elements and _markers_contains_key(elements, "python_version"):
        return True
    return any(
        isinstance(el, list) and _or_group_has_python_version(el)
        for el in elements
    )


def normalize_marker_str(marker) -> Optional[str]:
    marker_str = ""
    if not marker:
        return None
    if not is_instance(marker, Marker):
        marker = _ensure_marker(marker)
    if _or_group_has_python_version(marker._markers):
        # Disjunctive python_version constraints cannot be reduced to a
        # conjunctive specifier set; keep the marker verbatim.
        return str(marker).replace('"', "'")
    pyversion = get_contained_pyversions(marker)
    marker = get_without_pyversion(marker)
    if pyversion:
        parts = reduce_specifier_specs(pyversion)
        marker_str = " and ".join([format_pyversion(pv) for pv in parts])
    if marker:
        if marker_str:
            marker_str = f"{marker_str!s} and {marker!s}"
        else:
            marker_str = f"{marker!s}"
    return marker_str.replace('"', "'")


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
    remaining_specs = ",".join(
        clause for clause in clauses if clause not in major_exclusions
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
