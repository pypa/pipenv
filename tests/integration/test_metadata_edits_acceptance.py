"""Acceptance tests for Milestone 3 metadata and version edits.

These tests cover the end-to-end behaviour of the pyproject.toml authoring
flow: building wheels/sdists whose METADATA reflects manifest edits made by
pipenv, and the ``pipenv version`` command's write paths.

Network policy
--------------
Everything here runs without network access:

* No PyPI index is consulted anywhere. Requirement *edits* go through
  :func:`pipenv.utils.manifest_edits.add_requirement` — the exact function
  the ``pipenv install`` CLI routes to for the manifest write (covered
  end-to-end by ``tests/unit/test_install_selectors.py``) — rather than
  through ``pipenv install requests``, which would require resolving
  ``requests`` against an index. The test group/optional edits below are
  likewise made through that same entry point.
* Wheel and sdist builds use ``python -m build --no-isolation``; they use
  the setuptools already present in the environment and never fetch a
  build backend or any dependency.
* The ``uninstall --group`` test drives the real CLI (``pipenv.cli.cli``)
  in-process with the venv-touching plumbing (``ensure_project`` and
  ``_uninstall_from_environment``) stubbed out, exactly like the unit tests
  in ``test_install_selectors.py``; the manifest edit path itself runs
  unmocked.
* ``pipenv new`` / ``pipenv version`` are invoked as subprocesses
  (``sys.executable -m pipenv``) against a temporary directory; both are
  pure filesystem operations with no network access.
"""

import email.parser
import os
import shutil
import subprocess
import sys
import tarfile
import tomllib
import zipfile
from pathlib import Path

import pytest

from pipenv.utils.manifest_edits import EditTarget, add_requirement

_PIPENV_ENV = {
    "PIPENV_NOSPIN": "1",
    "PIPENV_DONT_USE_PYENV": "1",
    "CI": "1",
}


def _run_pipenv(args, cwd):
    """Run ``python -m pipenv ...``; never touches the network."""
    env = os.environ.copy()
    env.update(_PIPENV_ENV)
    return subprocess.run(
        [sys.executable, "-m", "pipenv", *args],
        cwd=str(cwd),
        env=env,
        capture_output=True,
        text=True,
        timeout=180,
        check=False,
    )


def _scaffold_library(parent, name="my-lib"):
    """Scaffold a fresh library project with the real CLI (offline)."""
    result = _run_pipenv(["new", name, "--yes"], cwd=parent)
    assert result.returncode == 0, f"pipenv new failed: {result.stdout}\n{result.stderr}"
    project = Path(parent) / name
    assert (project / "pyproject.toml").is_file()
    return project


def _build_dist(project):
    """Build wheel + sdist with --no-isolation (offline); return dist dir."""
    dist = project / "dist"
    shutil.rmtree(dist, ignore_errors=True)
    result = subprocess.run(
        [sys.executable, "-m", "build", "--no-isolation"],
        cwd=str(project),
        capture_output=True,
        text=True,
        timeout=600,
        check=False,
    )
    assert (
        result.returncode == 0
    ), f"python -m build failed:\n{result.stdout}\n{result.stderr}"
    assert dist.is_dir()
    return dist


def _read_artifact(dist_dir, suffix):
    path = next(dist_dir.glob(f"*{suffix}"))
    if suffix == ".whl":
        with zipfile.ZipFile(path) as zf:
            name = next(n for n in zf.namelist() if n.endswith(".dist-info/METADATA"))
            return zf.read(name).decode("utf-8"), path
    with tarfile.open(path) as tf:
        member = next(m for m in tf.getmembers() if m.name.endswith("PKG-INFO"))
        extracted = tf.extractfile(member)
        assert extracted is not None
        return extracted.read().decode("utf-8"), path


def _metadata(path):
    return email.parser.Parser().parsestr(path)


def _requires_dist(msg):
    return msg.get_all("Requires-Dist") or []


def _requirement_name(entry):
    return (
        entry.split(";", 1)[0]
        .split()[0]
        .split(">=")[0]
        .split("<")[0]
        .split("==")[0]
        .strip()
        .lower()
    )


def _project_version(project):
    with (project / "pyproject.toml").open("rb") as handle:
        return tomllib.load(handle)["project"]["version"]


# ---------------------------------------------------------------------------
# Cases 1 & 3: wheel/sdist metadata for a scaffolded library
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def requests_wheel_project(tmp_path_factory):
    """Scaffolded library with `requests` added to [project.dependencies].

    The edit goes through ``manifest_edits.add_requirement`` — the same
    function the CLI routes to — instead of ``pipenv install requests``,
    which would need a network index. Built once, shared by the two
    metadata assertions below.
    """
    tmp = tmp_path_factory.mktemp("acceptance-requests")
    project = _scaffold_library(tmp)
    add_requirement(project / "pyproject.toml", "requests", EditTarget("project", None))
    dist = _build_dist(project)
    return project, dist


def test_wheel_contains_runtime_requirement(requests_wheel_project):
    _, dist = requests_wheel_project
    metadata_text, wheel = _read_artifact(dist, ".whl")
    msg = _metadata(metadata_text)
    requirement_names = [_requirement_name(e) for e in _requires_dist(msg)]
    assert "requests" in requirement_names, (
        f"wheel {wheel.name} missing Requires-Dist: requests; "
        f"got {_requires_dist(msg)}"
    )


def test_test_group_dependency_absent_from_metadata(requests_wheel_project):
    _, dist = requests_wheel_project
    metadata_text, _ = _read_artifact(dist, ".whl")
    pkg_info_text, _ = _read_artifact(dist, ".tar.gz")
    wheel_msg = _metadata(metadata_text)
    sdist_msg = _metadata(pkg_info_text)
    # The scaffolded [dependency-groups] test = ["pytest"] must not leak
    # into any distribution metadata, neither as Requires-Dist nor as raw text.
    for label, msg, raw in (
        ("wheel METADATA", wheel_msg, metadata_text),
        ("sdist PKG-INFO", sdist_msg, pkg_info_text),
    ):
        names = [_requirement_name(e) for e in _requires_dist(msg)]
        assert "pytest" not in names, f"{label} leaks a pytest requirement: {names}"
        assert "pytest" not in raw.lower(), f"{label} leaks a pytest marker"


# ---------------------------------------------------------------------------
# Case 2: optional extra is present with the right marker
# ---------------------------------------------------------------------------


def test_optional_extra_present_in_wheel(tmp_path):
    project = _scaffold_library(tmp_path, "extra-lib")
    add_requirement(
        project / "pyproject.toml",
        "psycopg",
        EditTarget("optional", "postgres"),
    )
    dist = _build_dist(project)
    metadata_text, _ = _read_artifact(dist, ".whl")
    msg = _metadata(metadata_text)

    provides_extra = msg.get_all("Provides-Extra") or []
    assert (
        "postgres" in provides_extra
    ), f"Provides-Extra missing postgres: {provides_extra}"

    psycopg_entries = [
        entry for entry in _requires_dist(msg) if _requirement_name(entry) == "psycopg"
    ]
    assert psycopg_entries, "no Requires-Dist for psycopg"
    marker = None
    for entry in psycopg_entries:
        if ";" in entry:
            marker = entry.split(";", 1)[1].strip().replace("'", '"')
            break
    assert marker is not None, f"psycopg Requires-Dist has no marker: {psycopg_entries}"
    assert 'extra == "postgres"' in marker


# ---------------------------------------------------------------------------
# Case 3 handled above; Case 4: version transitions, verified by rebuilds
# ---------------------------------------------------------------------------


def test_version_bumps_survive_rebuild(tmp_path):
    project = _scaffold_library(tmp_path, "versioned-lib")

    result = _run_pipenv(["version", "1.2.3"], cwd=project)
    assert result.returncode == 0, result.stderr
    assert _project_version(project) == "1.2.3"

    for bump, expected in (("patch", "1.2.4"), ("minor", "1.3.0"), ("major", "2.0.0")):
        result = _run_pipenv(["version", bump], cwd=project)
        assert (
            result.returncode == 0
        ), f"pipenv version {bump} failed: {result.stdout}\n{result.stderr}"
        assert _project_version(project) == expected

        dist = _build_dist(project)
        metadata_text, wheel = _read_artifact(dist, ".whl")
        msg = _metadata(metadata_text)
        assert (
            msg["Version"] == expected
        ), f"wheel {wheel.name} reports Version {msg['Version']!r}, expected {expected}"


# ---------------------------------------------------------------------------
# Case 5: dynamic version is refused, file untouched
# ---------------------------------------------------------------------------

_DYNAMIC_PYPROJECT = """\
[build-system]
requires = ["setuptools>=68"]
build-backend = "setuptools.build_meta"

[project]
name = "dyndemo"
dynamic = ["version"]
requires-python = ">=3.9"
dependencies = []

[tool.setuptools.dynamic]
version = {attr = "dyndemo.__version__"}
"""

_DYNAMIC_INIT = '__version__ = "1.2.3"\n'


def test_dynamic_version_is_refused(tmp_path):
    project = tmp_path / "dyndemo"
    package = project / "src" / "dyndemo"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text(_DYNAMIC_INIT, encoding="utf-8")
    pyproject = project / "pyproject.toml"
    pyproject.write_text(_DYNAMIC_PYPROJECT, encoding="utf-8")
    before = pyproject.read_bytes()

    result = _run_pipenv(["version"], cwd=project)
    assert result.returncode == 0
    assert "dynamic" in result.stdout
    assert "setuptools" in result.stdout

    result = _run_pipenv(["version", "patch"], cwd=project)
    assert result.returncode == 2
    combined = result.stdout + result.stderr
    assert "provider: setuptools" in combined
    assert pyproject.read_bytes() == before

    # Explicit writes are refused too; the refusal must not touch the file.
    result = _run_pipenv(["version", "3.0.0"], cwd=project)
    assert result.returncode == 2
    assert pyproject.read_bytes() == before


# ---------------------------------------------------------------------------
# Case 6: explicit versions accepted; bump forms refused for pre-releases
# ---------------------------------------------------------------------------


def test_explicit_version_roundtrip_and_prerelease_refusal(tmp_path):
    project = _scaffold_library(tmp_path, "rc-lib")

    result = _run_pipenv(["version", "2.0.0rc1"], cwd=project)
    assert result.returncode == 0, result.stderr
    assert _project_version(project) == "2.0.0rc1"

    result = _run_pipenv(["version", "1.2.3rc1"], cwd=project)
    assert result.returncode == 0
    assert _project_version(project) == "1.2.3rc1"
    before = (project / "pyproject.toml").read_bytes()

    for bump in ("patch", "minor", "major"):
        result = _run_pipenv(["version", bump], cwd=project)
        assert result.returncode == 2, f"{bump} should be refused for 1.2.3rc1"
    assert (project / "pyproject.toml").read_bytes() == before


# ---------------------------------------------------------------------------
# Case 7: comment / [tool.*] bytes survive a --group edit
# ---------------------------------------------------------------------------

_DIFF_FIXTURE = """\
[build-system]
requires = ["setuptools>=68"]
build-backend = "setuptools.build_meta"

[project]
name = "diffdemo"
version = "0.1.0"
requires-python = ">=3.9"
dependencies = []

# keep me
[dependency-groups]
test = []

[tool.black]
line-length = 100
"""


@pytest.mark.parametrize("newline", ["\n", "\r\n"])
def test_group_edit_preserves_unrelated_bytes(tmp_path, monkeypatch, capsys, newline):
    """`pipenv install --group test pytest` edit must not disturb comments
    or [tool.*] tables. The pip-facing pipeline is stubbed out (no index is
    consulted); the manifest edit itself runs for real."""
    from pipenv.cli import cli

    pyproject = tmp_path / "pyproject.toml"
    pyproject.write_text(_DIFF_FIXTURE, encoding="utf-8", newline=newline)
    before = pyproject.read_bytes()

    monkeypatch.setattr("pipenv.routines.install.ensure_project", lambda *a, **k: None)
    monkeypatch.setattr("pipenv.routines.install.do_init", lambda *a, **k: None)
    monkeypatch.setattr(
        "pipenv.routines.install.do_install_dependencies", lambda *a, **k: None
    )
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        sys, "argv", ["pipenv", "install", "--group", "test", "pytest", "--skip-lock"]
    )
    with pytest.raises(SystemExit) as excinfo:
        cli()
    assert excinfo.value.code == 0
    capsys.readouterr()

    after = pyproject.read_bytes()
    keep_me_line = f"# keep me{newline}".encode()
    assert keep_me_line in after, "comment line above [dependency-groups] was lost"
    black_block = f"[tool.black]{newline}line-length = 100{newline}".encode()
    assert black_block in before and black_block in after
    # The whole [tool.black] section (from its header to EOF) is untouched.
    assert (
        before[before.index(b"[tool.black]") :] == after[after.index(b"[tool.black]") :]
    )
    doc = tomllib.loads(after.decode("utf-8"))
    assert doc["dependency-groups"]["test"] == ["pytest"]


# ---------------------------------------------------------------------------
# Case 8: include-group protection on uninstall
# ---------------------------------------------------------------------------

_INCLUDE_FIXTURE = """\
[build-system]
requires = ["setuptools>=68"]
build-backend = "setuptools.build_meta"

[project]
name = "includedemo"
version = "0.1.0"
requires-python = ">=3.9"
dependencies = []

[dependency-groups]
base = ["psycopg"]
test = [
    {include-group = "base"},
    "pytest",
]
"""


def _run_cli_uninstall(monkeypatch, argv):
    from pipenv.cli import cli

    monkeypatch.setattr("pipenv.routines.uninstall.ensure_project", lambda *a, **k: None)
    monkeypatch.setattr(
        "pipenv.routines.uninstall._uninstall_from_environment",
        lambda *a, **k: True,
    )
    monkeypatch.setattr(sys, "argv", ["pipenv", "uninstall", *argv])
    with pytest.raises(SystemExit) as excinfo:
        cli()
    return excinfo.value.code


def test_uninstall_group_respects_include_groups(tmp_path, monkeypatch, capsys):
    """Direct entries are removed; include-only requirements are refused.

    Drives the real CLI (``pipenv uninstall --group ...``); the venv-facing
    plumbing is stubbed, the manifest edit path is not.
    """
    pyproject = tmp_path / "pyproject.toml"
    pyproject.write_text(_INCLUDE_FIXTURE, encoding="utf-8")
    include_line = b'{include-group = "base"}'
    assert include_line in pyproject.read_bytes()
    monkeypatch.chdir(tmp_path)

    # 1. The direct entry (pytest) is removable; the include survives.
    code = _run_cli_uninstall(monkeypatch, ["--group", "test", "pytest"])
    capsys.readouterr()
    assert code == 0
    after = pyproject.read_bytes()
    assert include_line in after, "include-group line lost its exact bytes"
    doc = tomllib.loads(after.decode("utf-8"))
    assert doc["dependency-groups"]["test"] == [{"include-group": "base"}]

    # 2. psycopg is only provided via the include; refused with the
    #    owning group named, and the file is left untouched.
    before = pyproject.read_bytes()
    code = _run_cli_uninstall(monkeypatch, ["--group", "test", "psycopg"])
    err = capsys.readouterr().err
    assert code == 2
    assert "base" in err
    assert "include" in err
    assert pyproject.read_bytes() == before
