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


@pytest.mark.parametrize("convert", ALL)
@pytest.mark.parametrize("fragment", ["", "#subdirectory=src"])
def test_inline_ref_of_shorthand_is_replaced(convert, fragment):
    entry = {"git": f"{SHORTHAND}@old{fragment}", "ref": "v1"}
    assert convert("pkg", entry) == f"pkg @ {EXPANDED}@v1{fragment}"


@pytest.mark.parametrize("convert", ALL)
@pytest.mark.parametrize("inline_ref", ["", "@old", "@feature/old"])
def test_at_sign_starting_a_path_segment_is_not_a_ref(convert, inline_ref):
    url = "https://example.test/@scope/repo.git"
    line = convert("pkg", {"git": url + inline_ref, "ref": "v1"})
    assert line == f"pkg @ git+{url}@v1"


@pytest.mark.parametrize("convert", ALL)
@pytest.mark.parametrize("vcs", ["hg", "svn", "bzr"])
def test_other_backends_do_not_expand_git_shorthand(convert, vcs):
    assert convert("pkg", {vcs: SHORTHAND}) == f"pkg @ {vcs}+{SHORTHAND}"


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


def test_editable_prefixed_file_url_keeps_scheme_and_egg():
    entry = {"git": "git+file:///repo@old#egg=pkg", "editable": True, "ref": "v1"}
    assert install_line("pkg", entry) == "-e git+file:///repo@v1#egg=pkg"


# The user is optional in git's scp-like syntax: ``host:path`` is ssh too.
USERLESS = "example.test:org/repo.git"
USERLESS_EXPANDED = "git+ssh://example.test/~/org/repo.git"


@pytest.mark.parametrize("convert", ALL)
@pytest.mark.parametrize("prefix", ["", "git+"])
@pytest.mark.parametrize(
    ("extra", "suffix"),
    [
        ({}, ""),
        ({"ref": "v1"}, "@v1"),
        ({"ref": "v1", "subdirectory": "src"}, "@v1#subdirectory=src"),
    ],
)
def test_userless_shorthand_is_expanded(convert, prefix, extra, suffix):
    line = convert("pkg", {"git": prefix + USERLESS, **extra})
    assert line == f"pkg @ {USERLESS_EXPANDED}{suffix}"

    link = install_req_from_line(line).link
    assert link.is_vcs
    assert link.url == f"{USERLESS_EXPANDED}{suffix}"


@pytest.mark.parametrize("export", [requirement_from_pipfile, requirement_from_lockfile])
def test_editable_userless_shorthand_is_expanded(export):
    line = export("pkg", {"git": USERLESS, "ref": "v1", "editable": True})
    assert line == f"-e {USERLESS_EXPANDED}@v1#egg=pkg"
    assert install_req_from_editable(line.removeprefix("-e ")).link.is_vcs


@pytest.mark.parametrize("convert", ALL)
@pytest.mark.parametrize("shorthand", [SHORTHAND, USERLESS])
def test_absolute_shorthand_path_keeps_one_slash(convert, shorthand):
    host = shorthand.split(":", 1)[0]
    line = convert("pkg", {"git": f"{host}:/srv/repo.git", "ref": "v1"})
    assert line == f"pkg @ git+ssh://{host}/srv/repo.git@v1"


@pytest.mark.parametrize("convert", ALL)
def test_userless_relative_and_absolute_paths_stay_distinct(convert):
    # ``host:org/repo.git`` is home-relative, ``host:/org/repo.git`` is
    # absolute; git sends ``org/repo.git`` for the first and
    # ``/org/repo.git`` for the second, so the expanded URLs must differ.
    relative = convert("pkg", {"git": "example.test:org/repo.git", "ref": "v1"})
    absolute = convert("pkg", {"git": "example.test:/org/repo.git", "ref": "v1"})
    assert relative == "pkg @ git+ssh://example.test/~/org/repo.git@v1"
    assert absolute == "pkg @ git+ssh://example.test/org/repo.git@v1"


@pytest.mark.parametrize("export", [requirement_from_pipfile, requirement_from_lockfile])
def test_environment_variables_in_userless_shorthand_are_kept(export):
    entry = {"git": "${HOST}:${REPO}.git", "ref": "v1"}
    assert export("pkg", entry) == "pkg @ git+ssh://${HOST}/~/${REPO}.git@v1"


@pytest.mark.parametrize("convert", ALL)
def test_windows_drive_path_is_not_read_as_shorthand(convert):
    # A one-letter host without a user is a drive letter, not an ssh host.
    line = convert("pkg", {"git": "C:/srv/repo.git", "ref": "v1"})
    assert "ssh://" not in line


@pytest.mark.parametrize("convert", ALL)
@pytest.mark.parametrize(
    ("url", "expected"),
    [
        # The optional ``git+`` must not backtrack into the hostname and
        # bypass the one-letter drive guard.
        ("git+C:/srv/repo.git", "pkg @ git+c:/srv/repo.git@v1"),
        # A single-slash file URI is a local path, not an ssh host named
        # ``file``; it keeps the ``file:///`` form the previous code gave it.
        ("file:/srv/git/repo.git", "pkg @ git+file:///srv/git/repo.git@v1"),
        ("git+file:/srv/git/repo.git", "pkg @ git+file:///srv/git/repo.git@v1"),
    ],
)
def test_local_paths_are_not_read_as_shorthand(convert, url, expected):
    assert convert("pkg", {"git": url, "ref": "v1"}) == expected
