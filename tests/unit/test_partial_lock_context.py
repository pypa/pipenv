"""Partial locks must not certify changed direct dependency context."""

import pytest

from pipenv.project import Project
from pipenv.routines.update import get_stale_names


@pytest.mark.parametrize(
    "entry, pin",
    [
        ('{version = "*", extras = ["socks"]}', {"version": "==2.0"}),
        (
            '{git = "https://example.invalid/demo.git", ref = "new"}',
            {"git": "https://example.invalid/demo.git", "ref": "old"},
        ),
        (
            '{version = "*", markers = "python_version >= \'3\'"}',
            {"version": "==2.0", "markers": "python_version < '3'"},
        ),
    ],
)
def test_untouched_category_with_changed_context_stays_stale(
    tmp_path, monkeypatch, entry, pin
):
    (tmp_path / "Pipfile").write_text(
        f"[packages]\n[dev-packages]\ndemo = {entry}\n", encoding="utf-8"
    )
    monkeypatch.chdir(tmp_path)
    project = Project(chdir=False)
    lock = {"default": {}, "develop": {"demo": pin}}
    assert get_stale_names(project, lock, ["default"], manifest_changed=True) == ["demo"]
