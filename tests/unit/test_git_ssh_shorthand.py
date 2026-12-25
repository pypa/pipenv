"""Pipfile and lock entries may use the git SSH shorthand ``git@host:org/repo.git``.

pip only accepts ``git+ssh://``, and ``urlparse`` takes the shorthand for a path,
so the "@" after the user was mistaken for the start of a ref: the line became
``pkg @ git+git@v1`` without the host and the repository.
"""

import pytest

from pipenv.patched.pip._internal.req.constructors import (
    install_req_from_editable,
    install_req_from_line,
)
from pipenv.utils.dependencies import (
    dependency_as_pip_install_line,
    install_req_from_pipfile,
    requirement_from_lockfile,
    requirement_from_pipfile,
)

SHORTHAND = "git@example.test:org/repo.git"
EXPANDED = "git+ssh://git@example.test/org/repo.git"


def install_line(name, entry):
    return dependency_as_pip_install_line(name, entry, True, True, True, [])


def skip_lock_line(name, entry):
    return install_req_from_pipfile(name, entry)[2]


ALL = [
    requirement_from_pipfile,
    requirement_from_lockfile,
    install_line,
    skip_lock_line,
]


@pytest.mark.parametrize("convert", ALL)
@pytest.mark.parametrize("prefix", ["", "git+"])
@pytest.mark.parametrize(
    ("extra", "suffix"),
    [
        ({}, ""),
        ({"ref": "v1"}, "@v1"),
        ({"ref": "feature/x"}, "@feature/x"),
        ({"ref": "v1", "subdirectory": "src"}, "@v1#subdirectory=src"),
    ],
)
def test_shorthand_is_expanded(convert, prefix, extra, suffix):
    line = convert("pkg", {"git": prefix + SHORTHAND, **extra})
    assert line == f"pkg @ {EXPANDED}{suffix}"

    link = install_req_from_line(line).link
    assert link.is_vcs
    assert link.url == f"{EXPANDED}{suffix}"


@pytest.mark.parametrize("export", [requirement_from_pipfile, requirement_from_lockfile])
def test_editable_shorthand_is_expanded(export):
    line = export("pkg", {"git": SHORTHAND, "ref": "v1", "editable": True})
    assert line == f"-e {EXPANDED}@v1#egg=pkg"
    assert install_req_from_editable(line.removeprefix("-e ")).link.is_vcs


@pytest.mark.parametrize("export", [requirement_from_pipfile, requirement_from_lockfile])
def test_inline_ref_of_shorthand_is_replaced(export):
    entry = {"git": f"{SHORTHAND}@old", "ref": "v1"}
    assert export("pkg", entry) == f"pkg @ {EXPANDED}@v1"


@pytest.mark.parametrize("export", [requirement_from_pipfile, requirement_from_lockfile])
def test_environment_variables_in_shorthand_are_kept(export):
    entry = {"git": "git@${HOST}:${REPO}.git", "ref": "v1"}
    assert export("pkg", entry) == "pkg @ git+ssh://git@${HOST}/${REPO}.git@v1"


@pytest.mark.parametrize("convert", ALL)
@pytest.mark.parametrize(
    "url",
    [
        "https://user:pass@example.test/org/repo.git",
        "ssh://git@example.test:2222/org/repo.git",
        "file:///srv/git/repo.git",
    ],
)
def test_urls_with_a_scheme_are_unchanged(convert, url):
    assert convert("pkg", {"git": url, "ref": "v1"}) == f"pkg @ git+{url}@v1"
