"""Tests for pipenv.utils.wheel_filename."""

import pytest

from pipenv.utils import wheel_filename
from pipenv.utils.wheel_filename import (
    canonical_dist_name,
    parse_sdist_filename,
    parse_wheel_filename,
)


def test_parse_wheel_filename_ok():
    info = parse_wheel_filename("Foo_Bar-1.2.3-py3-none-any.whl")
    assert info is not None
    assert info.name == "foo-bar"
    assert info.version == "1.2.3"
    assert info.build == ()
    assert len(info.tags) == 1


def test_parse_wheel_filename_with_build_tag():
    info = parse_wheel_filename("demo-1.0-2.demo_build-py3-none-any.whl")
    assert info is not None
    assert info.build == (2, ".demo_build")


def test_parse_wheel_filename_rejects_garbage():
    for bad in [
        "",
        "not-a-wheel.whl",
        "a-b-c-d-e-f-g.whl",
        "demo-1.0.tar.gz",
        "-1.0-py3-none-any.whl",
        "demo--1.0-py3-none-any.whl",
        "demo-not.a.version-py3-none-any.whl",
        "demo-1.0-py3-none-any.zip",
    ]:
        assert parse_wheel_filename(bad) is None


def test_parse_wheel_filename_non_string():
    assert parse_wheel_filename(None) is None
    assert parse_wheel_filename(123) is None


def test_parse_sdist_filename_ok():
    assert parse_sdist_filename("foo-1.2.3.tar.gz") == ("foo", "1.2.3")
    assert parse_sdist_filename("foo-1.2.3.zip") == ("foo", "1.2.3")
    assert parse_sdist_filename("My_Package-2.0.tar.gz") == ("my-package", "2.0")


def test_parse_sdist_filename_rejects_garbage():
    for bad in ["", "foo.tar.gz", "foo-bar.zip.tar.gz", "foo-1.0.tar.bz2", None, 42]:
        assert parse_sdist_filename(bad) is None


def test_canonical_dist_name():
    assert canonical_dist_name("Foo_Bar") == "foo-bar"
    assert canonical_dist_name("foo--bar__baz") == "foo-bar-baz"
    assert canonical_dist_name("demo") == "demo"


def test_parse_wheel_filename_matches_vendored_util():
    from pipenv.patched.pip._vendor.packaging.utils import (
        parse_wheel_filename as vendored,
    )

    name, version, build, tags = vendored("demo-1.0-py3-none-any.whl")
    info = parse_wheel_filename("demo-1.0-py3-none-any.whl")
    assert info.name == name
    assert info.version == str(version)
    assert info.build == build
    assert info.tags == tags


@pytest.mark.parametrize("filename", ["a-1-py3-none-any.whl", "demo_s-1.0.tar.gz"])
def test_no_exceptions_on_odd_inputs(filename):
    wheel_filename.parse_wheel_filename(filename)
    wheel_filename.parse_sdist_filename(filename)
