"""Unit tests for :mod:`pipenv.utils.package_names` (T1)."""

import pytest

from pipenv.utils.package_names import (
    DistributionNameError,
    ImportNameError,
    derive_import_name,
    format_name_mapping,
    validate_distribution_name,
    validate_import_name,
)


class TestValidateDistributionName:
    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            ("my-library", "my-library"),
            ("my_library", "my-library"),
            ("my.library", "my-library"),
            ("my--library", "my-library"),
            ("my__library", "my-library"),
            ("my..library", "my-library"),
            ("a-b_c.d", "a-b-c-d"),
            ("My-Library", "my-library"),
            ("MY.LIBRARY", "my-library"),
            ("Mixed_Case-Name", "mixed-case-name"),
            ("foo", "foo"),
            ("7zip", "7zip"),
            ("a" * 214, "a" * 214),
        ],
    )
    def test_normalizes(self, raw, expected):
        assert validate_distribution_name(raw) == expected

    @pytest.mark.parametrize(
        "raw",
        [
            "",
            "   ",
            "-foo",
            "_foo",
            ".foo",
            "foo-",
            "foo_",
            "foo.",
            "--foo--",
            "..foo..",
            "__foo__",
            "foo bar",
            "foo/bar",
            "foo\\bar",
            "foo@bar",
            "foo!bar",
            "foo$bar",
            "foo:bar",
            "café",
            "café-bar",
            "foo\u00a0bar",
            "my\nlib",
        ],
    )
    def test_rejects_invalid(self, raw):
        with pytest.raises(DistributionNameError):
            validate_distribution_name(raw)

    def test_too_long_rejected(self):
        with pytest.raises(DistributionNameError, match="214"):
            validate_distribution_name("a" * 215)

    def test_exactly_214_chars_accepted(self):
        assert validate_distribution_name("a" * 214) == "a" * 214

    def test_error_message_mentions_reason(self):
        with pytest.raises(DistributionNameError, match="leading|trailing|separator"):
            validate_distribution_name("-foo")

    def test_error_message_for_bad_characters(self):
        with pytest.raises(DistributionNameError, match="character"):
            validate_distribution_name("foo bar")


class TestDeriveImportName:
    @pytest.mark.parametrize(
        ("dist", "expected"),
        [
            ("my-library", "my_library"),
            ("my_library", "my_library"),
            ("my.library", "my_library"),
            ("my--library", "my_library"),
            ("my..lib", "my_lib"),
            ("my--lib--extra", "my_lib_extra"),
            ("My-Library", "my_library"),
            ("MY_LIBRARY", "my_library"),
            ("requests", "requests"),
            ("-foo", "foo"),
            ("foo-", "foo"),
            (".foo.", "foo"),
            ("_internal", "internal"),
            ("internal_", "internal"),
            ("__internal__", "internal"),
            ("foo bar", "foo_bar"),
            ("foo/bar", "foo_bar"),
            ("café", "café"),
            ("café-bar", "café_bar"),
            ("Crème-Fraîche", "crème_fraîche"),
            ("a1b2", "a1b2"),
        ],
    )
    def test_derive(self, dist, expected):
        assert derive_import_name(dist) == expected

    @pytest.mark.parametrize(
        "dist",
        [
            "7zip",
            "9",
            "0day",
            "class",
            "import",
            "async",
            "Async",
            "CLASS",
            "---",
            "___",
            "...",
            "---",
            "123-abc",
            ".7zip",
        ],
    )
    def test_derive_rejected(self, dist):
        with pytest.raises(ImportNameError):
            derive_import_name(dist)

    def test_leading_digit_error_explains(self):
        with pytest.raises(ImportNameError, match="identifier"):
            derive_import_name("7zip")

    def test_keyword_error_explains(self):
        with pytest.raises(ImportNameError, match="keyword"):
            derive_import_name("class")

    def test_empty_after_strip_rejected(self):
        with pytest.raises(ImportNameError):
            derive_import_name("-_.")

    def test_ascii_result_for_ascii_input(self):
        assert derive_import_name("My-Cool-Lib") == "my_cool_lib"
        assert derive_import_name("My-Cool-Lib").isascii()


class TestValidateImportName:
    @pytest.mark.parametrize(
        "name",
        [
            "my_library",
            "mylibrary",
            "_internal",
            "café",
            "crème_fraîche",
            "a1",
            "_",
            "__private__",
            "list",
            "type",
            "open",
        ],
    )
    def test_valid(self, name):
        assert validate_import_name(name) == name

    @pytest.mark.parametrize(
        "name",
        [
            "",
            "7zip",
            "my-lib",
            "my.lib",
            "my lib",
            "class",
            "import",
            "async",
            "foo!bar",
        ],
    )
    def test_invalid(self, name):
        with pytest.raises(ImportNameError):
            validate_import_name(name)

    def test_keyword_error_explains(self):
        with pytest.raises(ImportNameError, match="keyword"):
            validate_import_name("class")

    def test_non_identifier_error_explains(self):
        with pytest.raises(ImportNameError, match="identifier"):
            validate_import_name("my-lib")

    def test_builtin_not_rejected(self):
        # PEP 8 ambiguity is out of scope; builtins are valid import names.
        assert validate_import_name("list") == "list"
        assert validate_import_name("dict") == "dict"


class TestRoundTrip:
    @pytest.mark.parametrize(
        "dist",
        [
            "my-library",
            "my_library",
            "my.library",
            "café",
            "crème-fraîche",
            "foo_bar_baz",
            "a1b2",
        ],
    )
    def test_derive_then_validate(self, dist):
        derived = derive_import_name(dist)
        assert validate_import_name(derived) == derived


class TestFormatNameMapping:
    def test_mapping_uses_unicode_arrow(self):
        assert (
            format_name_mapping("my-library", "my_library") == "my-library → my_library"
        )

    def test_mapping_passthrough(self):
        assert format_name_mapping("requests", "requests") == "requests → requests"
