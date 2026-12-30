"""Editable VCS lines round-trip through pip's requirements parser."""

from functools import partial

import pytest

from pipenv.patched.pip._internal.network.session import PipSession
from pipenv.patched.pip._internal.req import parse_requirements
from pipenv.patched.pip._internal.req.constructors import (
    install_req_from_parsed_requirement,
)
from pipenv.utils.dependencies import (
    dependency_as_pip_install_line,
    requirement_from_lockfile,
    requirement_from_pipfile,
)

install_line = partial(
    dependency_as_pip_install_line,
    include_hashes=False,
    include_markers=False,
    include_index=False,
    indexes=[],
)


@pytest.mark.parametrize(
    ("build_line", "url"),
    [
        pytest.param(install_line, "file:///repo/widget", id="install"),
        pytest.param(
            requirement_from_lockfile, "https://example.invalid/widget.git", id="lockfile"
        ),
        pytest.param(
            requirement_from_pipfile, "https://example.invalid/widget.git", id="pipfile"
        ),
    ],
)
@pytest.mark.parametrize("extras", [[], ["cli", "dev"]], ids=["plain", "extras"])
@pytest.mark.parametrize(
    ("fragment", "expected", "subdirectory"),
    [
        ("", "#egg=widget", None),
        ("#egg=widget", "#egg=widget", None),
        ("#subdirectory=src", "#subdirectory=src&egg=widget", "src"),
        ("#subdirectory=src&egg=widget", "#subdirectory=src&egg=widget", "src"),
    ],
    ids=["no-fragment", "egg-first", "add-egg", "keep-egg"],
)
def test_editable_vcs_egg_fragment(
    tmp_path, build_line, url, extras, fragment, expected, subdirectory
):
    spec = {"git": url + fragment, "editable": True}
    if extras:
        spec["extras"] = extras
    line = build_line("widget", spec)
    requirements = tmp_path / "requirements.txt"
    requirements.write_text(line + "\n", encoding="utf-8")
    with PipSession() as session:
        (parsed,) = parse_requirements(str(requirements), session=session)
    req = install_req_from_parsed_requirement(parsed)

    assert req.name == "widget"
    assert req.link.subdirectory_fragment == subdirectory
    assert req.extras == set(extras)
    extras_suffix = f"[{','.join(extras)}]" if extras else ""
    assert line == f"-e git+{url}{expected}{extras_suffix}"
