import pytest

from pipenv.routines.pyproject_lock import _requirements


def test_pyproject_selection():
    data = {
        "project": {
            "dependencies": ["idna==3.10"],
            "optional-dependencies": {"my_extra": ["wheel"]},
        },
        "dependency-groups": {"dev": [{"include-group": "lint"}], "lint": ["ruff"]},
    }
    assert _requirements(data, ["dev"], ["my-extra"], False) == [
        "idna==3.10",
        "wheel",
        "ruff",
    ]
    assert _requirements(data, ["dev"], [], True) == ["ruff"]


@pytest.mark.parametrize(
    "project",
    [
        {"dynamic": ["dependencies"]},
        {"dependencies": "idna"},
        {"dependencies": ["--index-url https://example.org"]},
        {"requires-python": "<2", "dependencies": ["idna"]},
    ],
)
def test_reject_invalid_project(project):
    with pytest.raises(ValueError):
        _requirements({"project": project}, [], [], False)
