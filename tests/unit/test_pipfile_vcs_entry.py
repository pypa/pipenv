"""Regression tests for VCS entry generation in ``Pipfile.generate_entry``.

``generate_entry`` splits the revision off a VCS line. Doing that with a plain
``rsplit("@", 1)`` breaks any URL that carries a user in its netloc, e.g.
``git+ssh://git@github.com/org/repo.git``: the host part was mistaken for the
revision and the recorded URL became ``ssh://git``. These tests pin the
netloc-aware behaviour.
"""

from __future__ import annotations

import pytest

from pipenv.patched.pip._internal.models.link import Link
from pipenv.patched.pip._internal.req.req_install import InstallRequirement
from pipenv.project import Project
from pipenv.utils.dependencies import expansive_install_req_from_line

PIPFILE_BARE = """\
[[source]]
url = "https://pypi.org/simple"
verify_ssl = true
name = "pypi"

[packages]

[dev-packages]
"""


@pytest.fixture
def project_bare(tmp_path, monkeypatch):
    pipfile = tmp_path / "Pipfile"
    pipfile.write_text(PIPFILE_BARE)
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("PIPENV_PIPFILE", raising=False)
    return Project(chdir=False)


@pytest.fixture
def entry_for(project_bare, monkeypatch):
    """Return a callable building the Pipfile entry for a VCS line.

    ``expansive_install_req_from_line`` is stubbed out so the tests stay
    offline: the real helper clones the repository to resolve a revision,
    which is irrelevant to the string handling under test.
    """
    import pipenv.utils.pipfile as pipfile_module

    def _fake_from_line(line):
        return InstallRequirement(
            req=None, comes_from=None, link=Link(line.strip())
        ), None

    monkeypatch.setattr(
        pipfile_module, "expansive_install_req_from_line", _fake_from_line
    )
    monkeypatch.setattr(pipfile_module, "determine_package_name", lambda package: "repo")

    def _build(line):
        _, _, entry = project_bare.pipfile.generate_entry(line, line, category="packages")
        return entry

    return _build


@pytest.mark.utils
@pytest.mark.parametrize(
    "line, expected_git",
    [
        ("git+ssh://git@github.com/org/repo.git", "ssh://git@github.com/org/repo.git"),
        (
            "git+ssh://git@github.com/org/repo.git@v1.2.3",
            "ssh://git@github.com/org/repo.git",
        ),
        (
            "git+https://github.com/org/repo.git",
            "https://github.com/org/repo.git",
        ),
        (
            "git+https://github.com/org/repo.git@feature/x",
            "https://github.com/org/repo.git",
        ),
    ],
)
def test_vcs_url_is_not_split_on_netloc_user(entry_for, line, expected_git):
    """A ``user@host`` netloc must never be read as a revision."""
    entry = entry_for(line)

    assert entry["git"] == expected_git


@pytest.mark.utils
@pytest.mark.parametrize(
    "line, expected_ref",
    [
        ("git+ssh://git@github.com/org/repo.git", None),
        ("git+ssh://git@github.com/org/repo.git@v1.2.3", "v1.2.3"),
        ("git+ssh://git@github.com/org/repo.git@main", "main"),
        ("git+https://github.com/org/repo.git@feature/x", "feature/x"),
        ("git+https://github.com/org/repo.git", None),
    ],
)
def test_vcs_ref_is_extracted_only_when_present(entry_for, line, expected_ref):
    entry = entry_for(line)

    assert entry.get("ref") == expected_ref


@pytest.mark.utils
def test_vcs_ref_strips_fragment(entry_for):
    entry = entry_for("git+ssh://git@github.com/org/repo.git@main#subdirectory=pkg")

    assert entry["ref"] == "main"
    assert entry["subdirectory"] == "pkg"


@pytest.mark.utils
@pytest.mark.parametrize(
    "line, expected_ref",
    [
        ("git+https://${GIT_REPO}@2.16", "2.16"),
        ("git+https://${GIT_USERNAME}:${GIT_PASSWORD}@${GIT_REPO}@2.16", "2.16"),
        ("git+https://${GIT_REPO}", None),
        ("git+https://${GIT_USERNAME}:${GIT_PASSWORD}@${GIT_REPO}", None),
    ],
)
def test_vcs_ref_split_when_host_is_unexpanded_env_var(entry_for, line, expected_ref):
    """With an unexpanded host, the revision lands in the netloc, not the path.

    ``normalize_vcs_url()`` only splits on an ``@`` inside the parsed path, so
    without this handling the ref stays glued to the URL and git clone tries to
    fetch ``.../adaptix.git@2.16/``.
    """
    entry = entry_for(line)

    assert entry.get("ref") == expected_ref
    # The revision must not remain in the recorded URL.
    if expected_ref:
        assert not entry["git"].endswith(f"@{expected_ref}")


WHEEL = "https://example.com/pkg-1.0-py3-none-any.whl"
GIT = "git+https://example.com/org/repo.git@v1"


@pytest.mark.utils
@pytest.mark.parametrize(
    "line, name, expected",
    [
        (f"pkg @ {WHEEL}", "pkg", {"file": WHEEL}),
        (f"pkg   @   {WHEEL}", "pkg", {"file": WHEEL}),
        (f"pkg@{WHEEL}", "pkg", {"file": WHEEL}),
        (f"My_Pkg @ {WHEEL}", "my-pkg", {"file": WHEEL}),
        (f"pkg[extra] @ {WHEEL}", "pkg", {"file": WHEEL, "extras": ["extra"]}),
        (f"pkg[extra]@{WHEEL}", "pkg", {"file": WHEEL, "extras": ["extra"]}),
        (f"pkg[extra]\t@ {WHEEL}", "pkg", {"file": WHEEL, "extras": ["extra"]}),
        (
            f"pkg[d,c,b,a] @ {WHEEL}",
            "pkg",
            {"file": WHEEL, "extras": ["a", "b", "c", "d"]},
        ),
        (
            f"pkg[extra] @ {WHEEL} ; python_version > '3'",
            "pkg",
            {
                "file": WHEEL,
                "extras": ["extra"],
                "markers": 'python_version > "3"',
            },
        ),
        (
            "pkg @ git+https://example.com/@scope/repo.git",
            "pkg",
            {"git": "https://example.com/@scope/repo.git"},
        ),
        (
            f"pkg @ {GIT}?user=me@example.com#subdirectory=src",
            "pkg",
            {
                "git": "https://example.com/org/repo.git?user=me@example.com",
                "ref": "v1",
                "subdirectory": "src",
            },
        ),
        (
            "pkg @ git+https://example.com/org/repo.git?project=one",
            "pkg",
            {"git": "https://example.com/org/repo.git?project=one"},
        ),
        ("pkg @ git+file:///tmp/repo.git@", "pkg", {"git": "file:///tmp/repo.git"}),
        (
            f"pkg @ {GIT}#subdirectory=packages/@scope/pkg",
            "pkg",
            {
                "git": "https://example.com/org/repo.git",
                "ref": "v1",
                "subdirectory": "packages/@scope/pkg",
            },
        ),
        (
            f"pkg [b, a] @ {GIT}",
            "pkg",
            {
                "git": "https://example.com/org/repo.git",
                "ref": "v1",
                "extras": ["a", "b"],
            },
        ),
        (
            f"-e pkg @ {GIT}",
            "pkg",
            {
                "git": "https://example.com/org/repo.git",
                "ref": "v1",
                "editable": True,
            },
        ),
        (
            f"pkg @ {GIT} ; python_version > '3'",
            "pkg",
            {
                "git": "https://example.com/org/repo.git",
                "ref": "v1",
                "markers": 'python_version > "3"',
            },
        ),
        (
            "pkg @ git+https://example.com/org/repo.git ; python_version > '3'",
            "pkg",
            {
                "git": "https://example.com/org/repo.git",
                "markers": 'python_version > "3"',
            },
        ),
        (
            f"-e pkg[extra] @ {GIT} ; python_version > '3'",
            "pkg",
            {
                "git": "https://example.com/org/repo.git",
                "ref": "v1",
                "extras": ["extra"],
                "editable": True,
                "markers": 'python_version > "3"',
            },
        ),
    ],
)
def test_direct_reference_uses_the_bare_name_as_key(project_bare, line, name, expected):
    """``pkg @ url`` was written as ``"pkg "`` and could not be removed again."""
    install_req, _ = expansive_install_req_from_line(line)
    pipfile = project_bare.pipfile
    pipfile.add_package(install_req, line)

    packages = pipfile.get_section("packages")
    assert {key: dict(value) for key, value in packages.items()} == {name: expected}

    assert pipfile.remove_package(name, category="packages")
    assert not pipfile.get_section("packages")


@pytest.mark.utils
@pytest.mark.parametrize("url", [WHEEL, GIT])
def test_direct_reference_keeps_extras_on_the_requirement(url):
    install_req, _ = expansive_install_req_from_line(f"pkg[b, a] @ {url}")

    assert set(install_req.extras) == {"a", "b"}
