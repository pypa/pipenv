"""``pipenv install -r`` keeps the ``git@`` user of editable VCS requirements."""

import pytest

from pipenv.project import Project
from pipenv.utils.dependencies import import_requirements


@pytest.mark.parametrize("prefix", ["", "-e "], ids=["plain", "editable"])
@pytest.mark.parametrize(
    "url, expected",
    [
        ("ssh://git@github.com/org/pkg.git", "ssh://git@github.com/org/pkg.git"),
        (
            "https://${PKG_TOKEN}@github.com/org/pkg.git",
            "https://${PKG_TOKEN}@github.com/org/pkg.git",
        ),
        ("https://s3cret@github.com/org/pkg.git", "https://****@github.com/org/pkg.git"),
        (
            "https://user:s3cret@github.com/org/pkg.git",
            "https://user:****@github.com/org/pkg.git",
        ),
    ],
)
def test_import_requirements_redacts_only_secrets(
    tmp_path, monkeypatch, prefix, url, expected
):
    monkeypatch.delenv("PKG_TOKEN", raising=False)
    monkeypatch.setenv("PIPENV_PIPFILE", str(tmp_path / "Pipfile"))
    (tmp_path / "Pipfile").write_text("[packages]\n")
    requirements = tmp_path / "requirements.txt"
    requirements.write_text(f"{prefix}git+{url}@1.0#egg=pkg\n")
    project = Project(chdir=False)

    import_requirements(project, r=str(requirements))

    entry = {"git": expected, "ref": "1.0"}
    if prefix:
        entry["editable"] = True
    assert project.pipfile.parsed["packages"]["pkg"] == entry
