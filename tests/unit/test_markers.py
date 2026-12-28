import pytest

from pipenv.patched.pip._vendor.packaging.markers import Marker
from pipenv.utils.markers import (
    PipenvMarkers,
    marker_from_specifier,
    reduce_specifier_specs,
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
@pytest.mark.parametrize(
    "specifier,admitted,excluded",
    [
        (">=3.12rc1", "3.12.0rc1", "3.11.9"),
        ("<3.13a1", "3.12.9", "3.13.0a1"),
        ("==3.12rc1", "3.12.0rc1", "3.12.0"),
        ("!=3.12rc1", "3.12.0", "3.12.0rc1"),
        (">=3.9,<3.13a1", "3.12.0rc1", "3.13.0a1"),
    ],
)
def test_requires_python_prerelease_bounds_do_not_crash(specifier, admitted, excluded):
    # A pre-release bound on the minor version is a valid Requires-Python;
    # converting it used to crash on int("12rc1") and abort the lock.
    marker = marker_from_specifier(specifier)
    for full_version, expected in ((admitted, True), (excluded, False)):
        python_version = ".".join(full_version.split(".")[:2])
        python_version = "".join(
            char for char in python_version if char.isdigit() or char == "."
        )
        assert _evaluate(marker, python_version, full_version) is expected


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


@pytest.mark.utils
@pytest.mark.parametrize(
    "entry",
    [
        # Alternatives without spaces around "or" are valid marker grammar.
        {
            "version": "*",
            "python_version": ">= '3.12'",
            "markers": "sys_platform=='linux'or platform_machine=='arm64'",
        },
        # Tab-separated alternatives are valid marker grammar too.
        {
            "version": "*",
            "python_version": ">= '3.12'",
            "markers": "sys_platform == 'linux'\tor\tplatform_machine == 'arm64'",
        },
        # Alternatives can also ride on a shorthand marker key.
        {
            "version": "*",
            "python_version": ">= '3.12'",
            "sys_platform": "== 'linux'\tor\tsys_platform == 'darwin'",
        },
    ],
)
def test_shorthand_marker_keys_group_or_spellings(entry):
    marker = PipenvMarkers.from_pipfile("demo", entry)
    assert marker is not None
    env = {
        "python_version": "3.11",
        "sys_platform": "darwin",
        "platform_machine": "arm64",
    }
    # The python_version bound must apply to every alternative.
    assert marker.evaluate(env) is False
    assert marker.evaluate({**env, "python_version": "3.12"}) is True


@pytest.mark.utils
@pytest.mark.parametrize(
    ("specifier", "expected_marker", "admitted", "excluded"),
    [
        (">=3.10.2, >=3.10.10", 'python_full_version >= "3.10.10"', "3.10.10", "3.10.5"),
        ("<3.10.2, <3.10.10", 'python_full_version < "3.10.2"', "3.10.1", "3.10.5"),
        (
            ">=3.11.0, >=3.11.0rc1",
            'python_full_version >= "3.11.0"',
            "3.11.0",
            "3.11.0rc1",
        ),
        (
            "<3.11.0, <3.11.0rc1",
            'python_full_version < "3.11.0rc1"',
            "3.11.0b1",
            "3.11.0rc1",
        ),
    ],
)
def test_requires_python_micro_bounds_use_pep440_order(
    specifier, expected_marker, admitted, excluded
):
    marker = marker_from_specifier(specifier)
    assert str(marker) == expected_marker
    for full_version, expected in ((admitted, True), (excluded, False)):
        python_version = ".".join(full_version.split(".")[:2])
        assert _evaluate(marker, python_version, full_version) is expected


@pytest.mark.utils
def test_reduce_specifier_specs_or_uses_pep440_order():
    assert reduce_specifier_specs(">=3.10.2, >=3.10.10", joiner="or") == [
        (">=", "3.10.2")
    ]
    assert reduce_specifier_specs("<3.10.2, <3.10.10", joiner="or") == [("<", "3.10.10")]
