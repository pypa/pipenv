"""A Pipfile entry for a path or URL must have the name of its package.

Otherwise the pip resolver could lock the version alone, and the install would
take that version from a package index instead of the path.
"""

from types import SimpleNamespace

import pytest

from pipenv.exceptions import ResolutionFailure
from pipenv.resolver.direct_refs import name_mismatch_message
from pipenv.utils.resolver import Resolver

URL = "file:///work/dep"


def _ireq(name, url, *, is_direct=True, source_url=None):
    return SimpleNamespace(
        name=name,
        link=SimpleNamespace(url=url) if url else None,
        is_direct=is_direct,
        cached_wheel_source_link=SimpleNamespace(url=source_url) if source_url else None,
    )


def _check(install_reqs, results, skipped=()):
    resolver = Resolver.__new__(Resolver)
    resolver.install_reqs = install_reqs
    resolver.results = results
    resolver.skipped = dict.fromkeys(skipped, "")
    resolver._check_direct_reference_names()


@pytest.mark.parametrize(
    "result",
    [
        _ireq("six", URL),
        _ireq("six", "file:///cache/six.whl", source_url=URL),
    ],
    ids=["direct", "cached-wheel"],
)
def test_path_with_another_name_fails(result):
    with pytest.raises(ResolutionFailure, match="'wrong' points to .* named 'six'"):
        _check({"wrong": _ireq(None, URL)}, [result])


def test_wheel_with_another_name_fails():
    with pytest.raises(ResolutionFailure, match="named 'six'"):
        _check({"wrong": _ireq("six", URL)}, [_ireq("six", URL)])


def test_index_package_does_not_stand_in_for_unmatched_path():
    index_six = _ireq("six", "https://pypi.org/six.whl", is_direct=False)
    with pytest.raises(ResolutionFailure, match="different name"):
        _check({"six": _ireq(None, URL)}, [index_six])


@pytest.mark.parametrize("key", ["my-pkg", "My_Pkg", "my.pkg"])
def test_equivalent_names_pass(key):
    _check({key: _ireq(None, URL)}, [_ireq("my-pkg", URL)])


def test_index_and_skipped_entries_are_not_checked():
    _check(
        {"requests": _ireq("requests", None), "other": _ireq(None, URL)},
        [],
        skipped=["other"],
    )


def test_message_omits_credentials():
    message = name_mismatch_message("wrong", "https://user:secret@host/a.zip", "six")
    assert "secret" not in message
    assert "https://host/a.zip" in message
