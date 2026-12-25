"""Regression: `pipenv --python 3.11` must prefer CPython over PyPy on version ties.

`_find_python_for_specifier` sorts candidates by `version_sort`, whose leading
`company_sort` element only helps when `company` is populated (registry/py-launcher
discoveries). PATH-found interpreters carry `company=None`, so without an explicit
tiebreaker PyPy 3.11 can outrank CPython 3.11 (issue #6944).
"""

import pipenv.vendor.pythonfinder as pythonfinder
from pipenv.vendor.pythonfinder.models.python_info import PythonInfo


class _FakeFinder:
    """Stands in for pythonfinder.Finder; returns a canned version list."""

    def __init__(self, versions):
        self._versions = versions

    def find_all_python_versions(self):
        return self._versions


def _cpython(ver):
    major, minor = (int(x) for x in ver.split(".")[:2])
    return PythonInfo(
        path=f"/usr/bin/python{ver}", version_str=ver, major=major, minor=minor, patch=0
    )


def _pypy(ver):
    major, minor = (int(x) for x in ver.split(".")[:2])
    return PythonInfo(
        path="/opt/pypy3.11/bin/pypy3.11",
        version_str=ver,
        major=major,
        minor=minor,
        patch=0,
        company="PyPy",
    )


def _patch_finder(monkeypatch, versions):
    monkeypatch.setattr(
        pythonfinder, "Finder", lambda **kw: _FakeFinder(versions), raising=True
    )


def test_version_tie_prefers_cpython(monkeypatch):
    # Listing order puts PyPy first, the pre-fix stable-sort behaviour.
    _patch_finder(monkeypatch, [_pypy("3.11.0"), _cpython("3.11.0")])
    from pipenv.utils.virtualenv import _find_python_for_specifier

    assert _find_python_for_specifier("==3.11") == "/usr/bin/python3.11.0"


def test_version_dominates_implementation(monkeypatch):
    # A newer PyPy must still beat an older CPython.
    _patch_finder(monkeypatch, [_cpython("3.10.0"), _pypy("3.11.0")])
    from pipenv.utils.virtualenv import _find_python_for_specifier

    assert _find_python_for_specifier(">=3.10") == "/opt/pypy3.11/bin/pypy3.11"


def test_pypy_only_still_found(monkeypatch):
    _patch_finder(monkeypatch, [_pypy("3.11.0")])
    from pipenv.utils.virtualenv import _find_python_for_specifier

    assert _find_python_for_specifier("==3.11") == "/opt/pypy3.11/bin/pypy3.11"
