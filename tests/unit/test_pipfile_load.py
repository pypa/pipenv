"""Characterization tests for :class:`PipfileLoader.load`.

These pin the current behaviour of the ``[[source]]`` handling in
``pipenv.utils.pipfile`` so the string-splice removal (todo-sweep T4) is
behaviour-preserving:

(a) a file with no ``[[source]]`` section and no leading newline gets the
    default PyPI source injected;
(b) same, when the file starts with leading blank lines;
(c) a file using the plural ``[[sources]]`` table keeps that table and gets
    the default ``[[source]]`` prepended (current behaviour, pinned - not
    "fixed");
(d) an already-conformant file (has ``[[source]]``) round-trips to exactly
    what ``tomlkit`` parses, and the file on disk is left untouched.
"""

import io

import pytest

from pipenv.utils.pipfile import PipfileLoader
from pipenv.vendor import tomlkit

NO_SOURCE_NO_LEADING_NEWLINE = '[packages]\nrequests = "*"\n'

NO_SOURCE_LEADING_BLANK_LINES = '\n\n[packages]\nrequests = "*"\n'

PLURAL_SOURCES = (
    "[[sources]]\n"
    'name = "custom"\n'
    'url = "https://example.com/simple"\n'
    "verify_ssl = false\n"
    "\n"
    "[packages]\n"
    'requests = "*"\n'
)

CONFORMANT = (
    "[[source]]\n"
    'name = "pypi"\n'
    'url = "https://pypi.org/simple"\n'
    "verify_ssl = true\n"
    "\n"
    "[packages]\n"
    'requests = "*"\n'
    "\n"
    "[dev-packages]\n"
)


def load_string(text):
    return PipfileLoader.load(io.StringIO(text))


@pytest.mark.utils
def test_missing_source_without_leading_newline():
    loader = load_string(NO_SOURCE_NO_LEADING_NEWLINE)
    data = loader._data
    assert data["source"][0]["name"] == "pypi"
    assert data["source"][0]["url"] == "https://pypi.org/simple"
    assert data["source"][0]["verify_ssl"] is True
    assert data["packages"]["requests"] == "*"
    assert "dev-packages" in data


@pytest.mark.utils
def test_missing_source_with_leading_blank_lines():
    loader = load_string(NO_SOURCE_LEADING_BLANK_LINES)
    data = loader._data
    assert data["source"][0]["name"] == "pypi"
    assert data["source"][0]["url"] == "https://pypi.org/simple"
    assert data["source"][0]["verify_ssl"] is True
    assert data["packages"]["requests"] == "*"
    assert "dev-packages" in data


@pytest.mark.utils
def test_plural_sources_pins_current_behaviour():
    loader = load_string(PLURAL_SOURCES)
    data = loader._data
    # The default source is prepended ...
    assert data["source"][0]["name"] == "pypi"
    assert data["source"][0]["url"] == "https://pypi.org/simple"
    assert data["source"][0]["verify_ssl"] is True
    # ... and the plural table is left untouched.
    assert data["sources"][0]["name"] == "custom"
    assert data["sources"][0]["url"] == "https://example.com/simple"
    assert data["sources"][0]["verify_ssl"] is False
    assert data["packages"]["requests"] == "*"


@pytest.mark.utils
def test_conformant_file_matches_tomlkit_parse_and_is_untouched(tmp_path):
    pipfile = tmp_path / "Pipfile"
    pipfile.write_text(CONFORMANT, encoding="utf-8")

    with pipfile.open(encoding="utf-8") as f:
        loader = PipfileLoader.load(f)

    assert pipfile.read_text(encoding="utf-8") == CONFORMANT
    assert loader._data == dict(tomlkit.loads(CONFORMANT))
