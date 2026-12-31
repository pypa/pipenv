"""``pipenv uninstall`` has to match lock keys by their normalized name."""

from unittest import mock

import pytest

from pipenv.routines import uninstall


@pytest.mark.parametrize("locked", ["dot.pkg", "dot-pkg", "Dot_Pkg"])
@pytest.mark.parametrize("resolved", ["dot.pkg", "dot-pkg"])
def test_other_spelling_in_the_lock_is_not_unused(monkeypatch, locked, resolved):
    monkeypatch.setattr(
        uninstall, "_installed_requirements", lambda *_, **__: {"dot-pkg": {"needed-dep"}}
    )
    lock = {locked: {}, "needed.dep": {}, "Old.Dep": {}}

    unused = uninstall._unused_dependencies(mock.Mock(), lock, {resolved: {}})

    # The keys of the lock are returned, as the caller deletes them.
    assert unused == ["Old.Dep"]
