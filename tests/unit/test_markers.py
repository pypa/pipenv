import pytest

from pipenv.patched.pip._vendor.packaging.markers import Marker
from pipenv.utils.markers import (
    PipenvMarkers,
    marker_from_specifier,
    merge_markers,
    normalize_marker_str,
)


def _evaluate(marker, python_version, python_full_version=None):
    return Marker(str(marker)).evaluate(
        {
            "python_version": python_version,
            "python_full_version": python_full_version or f"{python_version}.0",
        }
    )


@pytest.mark.utils
def test_requires_python_exclusions_do_not_use_string_containment():
    # colorama 0.4.6 Requires-Python (#6727)
    marker = marker_from_specifier(
        "!=3.0.*, !=3.1.*, !=3.2.*, !=3.3.*, !=3.4.*, !=3.5.*, !=3.6.*, >=2.7"
    )
    marker_str = str(marker)
    assert " in " not in marker_str
    assert marker_str == (
        'python_version >= "2.7" and python_version != "3.0" and '
        'python_version != "3.1" and python_version != "3.2" and '
        'python_version != "3.3" and python_version != "3.4" and '
        'python_version != "3.5" and python_version != "3.6"'
    )
    assert _evaluate(marker, "2.7")
    assert not _evaluate(marker, "3.1")
    assert _evaluate(marker, "3.10")
    assert _evaluate(marker, "3.11")


@pytest.mark.utils
def test_requires_python_exclusions_sort_by_version():
    marker = marker_from_specifier("!=3.10.*, !=3.9.*, !=3.2.*, >=2.7")
    assert str(marker) == (
        'python_version >= "2.7" and python_version != "3.2" and '
        'python_version != "3.9" and python_version != "3.10"'
    )
    assert not _evaluate(marker, "3.10")
    assert _evaluate(marker, "3.1")


@pytest.mark.utils
def test_requires_python_major_wildcard_matches_that_major():
    # better-profanity 0.7.0 Requires-Python (#6115)
    marker = marker_from_specifier("==3.*")
    assert str(marker) == 'python_version >= "3.0" and python_version < "4.0"'
    assert _evaluate(marker, "3.0")
    assert _evaluate(marker, "3.12")
    assert not _evaluate(marker, "2.7")
    assert not _evaluate(marker, "4.0")


@pytest.mark.utils
def test_requires_python_major_wildcard_with_lower_bound():
    marker = marker_from_specifier(">=3.6, ==3.*")
    assert str(marker) == 'python_version >= "3.6" and python_version < "4.0"'
    assert not _evaluate(marker, "3.5")
    assert _evaluate(marker, "3.6")
    assert _evaluate(marker, "3.13")


@pytest.mark.utils
def test_requires_python_bounds_must_all_hold():
    # Every comma-separated clause of Requires-Python applies, so the
    # tightest bound of each kind is the one that counts.
    marker = marker_from_specifier(">=3.6, >=3.8, <3.13, <3.12")
    assert str(marker) == 'python_version >= "3.8" and python_version < "3.12"'
    assert not _evaluate(marker, "3.7")
    assert _evaluate(marker, "3.8")
    assert _evaluate(marker, "3.11")
    assert not _evaluate(marker, "3.12")


@pytest.mark.utils
def test_requires_python_equalities_must_all_hold():
    marker = marker_from_specifier("==3.7, ==3.8")
    assert not _evaluate(marker, "3.7")
    assert not _evaluate(marker, "3.8")


@pytest.mark.utils
def test_requires_python_major_wildcard_excludes_that_major():
    marker = marker_from_specifier("!=3.*")
    assert _evaluate(marker, "2.7")
    assert not _evaluate(marker, "3.0")
    assert not _evaluate(marker, "3.12")
    assert _evaluate(marker, "4.0")


@pytest.mark.utils
def test_requires_python_major_wildcard_exclusion_with_lower_bound():
    marker = marker_from_specifier(">=2.7, !=3.*")
    assert not _evaluate(marker, "2.6")
    assert _evaluate(marker, "2.7")
    assert not _evaluate(marker, "3.12")
    assert _evaluate(marker, "4.0")


@pytest.mark.utils
@pytest.mark.parametrize(
    "specifier,admitted,excluded",
    [
        (">3.8.1", "3.8.2", "3.8.1"),
        ("<=3.10.4", "3.10.4", "3.10.5"),
    ],
)
def test_requires_python_micro_bounds_are_not_widened(specifier, admitted, excluded):
    # A bound with a micro version can't be rounded to a minor range:
    # ">3.8.1" is not ">=3.9", and "<=3.10.4" is not "<3.11".
    marker = marker_from_specifier(specifier)
    for full_version, expected in ((admitted, True), (excluded, False)):
        python_version = full_version.rsplit(".", 1)[0]
        assert _evaluate(marker, python_version, full_version) is expected


@pytest.mark.utils
def test_normalize_legacy_not_in_marker():
    marker_str = normalize_marker_str(
        "python_version not in '3.0, 3.1' and python_version >= '2.7'"
    )
    assert marker_str == (
        "python_version >= '2.7' and python_version != '3.0' and "
        "python_version != '3.1'"
    )
    assert not _evaluate(marker_str, "3.1")
    assert _evaluate(marker_str, "3.2")
    assert _evaluate(marker_str, "3.10")


@pytest.mark.utils
def test_normalize_multiple_equals_uses_or_group():
    marker_str = normalize_marker_str("python_version in '3.6, 3.7'")
    assert marker_str == "(python_version == '3.6' or python_version == '3.7')"
    assert _evaluate(marker_str, "3.7")
    assert not _evaluate(marker_str, "3.8")


@pytest.mark.utils
def test_normalize_multiple_equals_sorts_by_version():
    marker_str = normalize_marker_str("python_version in '3.10, 3.9'")
    assert marker_str == "(python_version == '3.9' or python_version == '3.10')"


@pytest.mark.utils
def test_merge_markers_keeps_individual_exclusions():
    merged = merge_markers(
        "python_version >= '3.7'",
        "python_version != '3.8' and sys_platform == 'linux'",
    )
    assert str(merged) == (
        'python_version >= "3.7" and python_version != "3.8" and '
        'sys_platform == "linux"'
    )


@pytest.mark.utils
@pytest.mark.parametrize(
    ("entry", "expected"),
    [
        (
            {"version": "*", "sys_platform": "== 'linux'"},
            'sys_platform == "linux"',
        ),
        (
            {"version": "*", "platform_machine": "== 'arm64'"},
            'platform_machine == "arm64"',
        ),
        (
            {
                "version": "*",
                "sys_platform": "== 'linux'",
                "platform_machine": "== 'arm64'",
            },
            'platform_machine == "arm64" and sys_platform == "linux"',
        ),
    ],
)
def test_shorthand_marker_keys_in_pipfile_entry(entry, expected):
    marker = PipenvMarkers.from_pipfile("demo", entry)
    assert marker is not None
    assert str(marker) == expected


@pytest.mark.utils
def test_shorthand_marker_keys_group_or_in_markers():
    entry = {
        "version": "*",
        "python_version": ">= '3.12'",
        "markers": "sys_platform == 'linux' or platform_machine == 'arm64'",
    }
    marker = PipenvMarkers.from_pipfile("demo", entry)
    assert marker is not None
    # "and" binds tighter than "or": the alternatives must stay grouped.
    env = {
        "python_version": "3.11",
        "sys_platform": "darwin",
        "platform_machine": "arm64",
    }
    assert marker.evaluate(env) is False
    assert marker.evaluate({**env, "python_version": "3.12"}) is True


def _spec_strs(specset):
    return sorted(str(spec) for spec in specset)


def _parse(marker_string):
    from pipenv.patched.pip._vendor.distlib.util import parse_marker

    return parse_marker(marker_string)[0]


def _marker_dict(marker_string):
    return _parse(marker_string)


@pytest.mark.utils
def test_parse_marker_dict_leaf_python_version_specifier():
    from pipenv.utils.markers import parse_marker_dict

    specs, marker = parse_marker_dict(_parse("python_version >= '3.6'"))
    assert str(specs) == ">=3.6"
    assert marker == ""


@pytest.mark.utils
def test_parse_marker_dict_leaf_python_version_in_list():
    from pipenv.utils.markers import parse_marker_dict

    specs, marker = parse_marker_dict(_parse("python_version in '3.6, 3.7'"))
    assert _spec_strs(specs) == ["==3.6", "==3.7"]
    assert marker == ""


@pytest.mark.utils
def test_parse_marker_dict_leaf_python_full_version_ignored():
    from pipenv.utils.markers import parse_marker_dict

    specs, marker = parse_marker_dict(_parse("python_full_version >= '3.6.1'"))
    assert str(specs) == ""
    # Non-python_version comparisons are kept as residual marker text.
    assert marker == "python_full_version >= '3.6.1'"


@pytest.mark.utils
def test_parse_marker_dict_leaf_non_python_specifier_ignored():
    from pipenv.utils.markers import parse_marker_dict

    specs, marker = parse_marker_dict(_parse("sys_platform == 'linux'"))
    assert str(specs) == ""
    # Non-python_version comparisons are kept as residual marker text.
    assert str(marker) == "sys_platform == 'linux'"


@pytest.mark.utils
def test_parse_marker_dict_and_unions_python_specs():
    from pipenv.utils.markers import parse_marker_dict

    specs, marker = parse_marker_dict(
        _parse("python_version >= '3.6' and python_version < '3.12'")
    )
    assert _spec_strs(specs) == ["<3.12", ">=3.6"]
    assert marker == ""


@pytest.mark.utils
def test_parse_marker_dict_and_unions_nested_mapping_specs():
    from pipenv.utils.markers import parse_marker_dict

    specs, marker = parse_marker_dict(
        _parse(
            "python_version >= '3.6' and (python_version < '3.12' and "
            "python_version != '3.8')"
        )
    )
    assert _spec_strs(specs) == ["!=3.8", "<3.12", ">=3.6"]
    assert marker == ""


@pytest.mark.utils
def test_parse_marker_dict_and_unions_exclusion_specs():
    from pipenv.utils.markers import parse_marker_dict

    specs, marker = parse_marker_dict(
        _parse("python_version in '3.6, 3.7' and python_version >= '2.7'")
    )
    assert _spec_strs(specs) == ["==3.6", "==3.7", ">=2.7"]
    assert marker == ""


@pytest.mark.utils
def test_parse_marker_dict_non_mapping_python_side_fast_path():
    from pipenv.utils.markers import parse_marker_dict

    # Hand-built dict: one side is a plain string instead of a mapping,
    # exercising the python_version fast-path branch.
    marker_dict = {
        "op": "and",
        "lhs": "python_version >= '3.6'",
        "rhs": {"op": "<", "lhs": "python_version", "rhs": "'3.12'"},
    }
    specs, marker = parse_marker_dict(marker_dict)
    assert _spec_strs(specs) == ["<3.12", ">=3.6"]
    assert marker == ""


@pytest.mark.utils
def test_parse_marker_dict_non_mapping_side_python_version_in_fast_path():
    from pipenv.utils.markers import parse_marker_dict

    marker_dict = {
        "op": "and",
        "lhs": "python_version in '3.6, 3.7'",
        "rhs": {"op": "<", "lhs": "python_version", "rhs": "'3.12'"},
    }
    specs, marker = parse_marker_dict(marker_dict)
    assert _spec_strs(specs) == ["<3.12", "==3.6", "==3.7"]
    assert marker == ""


@pytest.mark.utils
def test_parse_marker_dict_non_mapping_non_python_side_keeps_marker():
    from pipenv.utils.markers import parse_marker_dict

    marker_dict = {
        "op": "and",
        "lhs": "sys_platform == 'linux'",
        "rhs": {"op": "<", "lhs": "python_version", "rhs": "'3.12'"},
    }
    specs, marker = parse_marker_dict(marker_dict)
    assert str(specs) == "<3.12"
    assert str(marker) == 'sys_platform == "linux"'


def test_parse_marker_dict_or_branch_is_kept_as_residual():
    from pipenv.utils.markers import parse_marker_dict

    # An "or" cannot be reduced to a conjunctive specifier set; the whole
    # disjunction is kept verbatim as residual marker text.
    specs, marker = parse_marker_dict(
        _marker_dict("python_version >= '3.6' or python_version >= '3.8'")
    )
    assert _spec_strs(specs) == []
    assert str(marker) == 'python_version >= "3.6" or python_version >= "3.8"'


def test_parse_marker_dict_or_branch_python_or_non_python_leaf():
    from pipenv.utils.markers import parse_marker_dict

    # This raised TypeError before the fix: normalize_marker_str() was
    # called on the set of side markers instead of on individual markers.
    specs, marker = parse_marker_dict(
        _marker_dict("python_version >= '3.6' or sys_platform == 'linux'")
    )
    assert _spec_strs(specs) == []
    assert str(marker) == 'python_version >= "3.6" or sys_platform == "linux"'


def test_parse_marker_dict_or_branch_nested_residual_marker():
    from pipenv.utils.markers import parse_marker_dict

    specs, marker = parse_marker_dict(
        _marker_dict(
            "(sys_platform == 'linux' and python_version >= '3.6') "
            "or python_version >= '3.8'"
        )
    )
    assert _spec_strs(specs) == []
    assert (
        str(marker)
        == '(sys_platform == "linux" and python_version >= "3.6") '
        'or python_version >= "3.8"'
    )


def test_parse_marker_dict_or_branch_carries_handbuilt_residuals():
    from pipenv.utils.markers import parse_marker_dict

    marker_dict = {
        "op": "or",
        "lhs": "sys_platform == 'linux'",
        "rhs": {"op": ">=", "lhs": "python_version", "rhs": "'3.6'"},
    }
    specs, marker = parse_marker_dict(marker_dict)
    assert _spec_strs(specs) == []
    assert str(marker) == 'sys_platform == "linux" or python_version >= "3.6"'


def test_parse_marker_dict_and_branch_still_unions_specs():
    from pipenv.utils.markers import parse_marker_dict

    specs, marker = parse_marker_dict(
        _marker_dict("python_version >= '3.6' and python_version < '3.12'")
    )
    assert _spec_strs(specs) == ["<3.12", ">=3.6"]
    assert not marker


def test_parse_marker_dict_and_branch_keeps_parenthesized_or_residual():
    from pipenv.utils.markers import parse_marker_dict

    specs, marker = parse_marker_dict(
        _marker_dict(
            "sys_platform == 'linux' and "
            "(python_version >= '3.6' or python_version >= '3.8')"
        )
    )
    assert _spec_strs(specs) == []
    assert str(marker) == (
        'sys_platform == "linux" and '
        '(python_version >= "3.6" or python_version >= "3.8")'
    )


def test_parse_marker_dict_non_python_leaf_kept_as_residual():
    from pipenv.utils.markers import parse_marker_dict

    specs, marker = parse_marker_dict(
        _marker_dict("sys_platform == 'linux' and python_version >= '3.6'")
    )
    assert _spec_strs(specs) == [">=3.6"]
    assert str(marker) == 'sys_platform == "linux"'


def test_parse_marker_dict_python_full_version_leaf_kept_as_residual():
    from pipenv.utils.markers import parse_marker_dict

    specs, marker = parse_marker_dict(_marker_dict("python_full_version >= '3.6.1'"))
    assert _spec_strs(specs) == []
    assert str(marker) == "python_full_version >= '3.6.1'"


def test_normalize_marker_str_or_python_kept_verbatim():
    from pipenv.utils.markers import normalize_marker_str

    assert (
        normalize_marker_str("python_version >= '3.6' or sys_platform == 'linux'")
        == "python_version >= '3.6' or sys_platform == 'linux'"
    )
    assert (
        normalize_marker_str("python_version >= '3.6' or python_version >= '3.8'")
        == "python_version >= '3.6' or python_version >= '3.8'"
    )


def test_normalize_marker_str_and_still_normalized():
    from pipenv.utils.markers import normalize_marker_str

    assert (
        normalize_marker_str("sys_platform == 'linux' and python_version >= '3.6'")
        == "python_version >= '3.6' and sys_platform == 'linux'"
    )

