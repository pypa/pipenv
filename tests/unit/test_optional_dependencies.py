"""Tests for PEP 751 locking and selection of [project.optional-dependencies]."""

import sys
import tomllib
from unittest import mock

import pytest

from pipenv.exceptions import (
    DeployException,
    PipenvException,
    PipenvUsageError,
    ResolutionFailure,
)
from pipenv.patched.pip._vendor.packaging.pylock import Pylock as PackagingPylock
from pipenv.project import Project
from pipenv.resolver.schema import DistributionFile, LockedRequirement
from pipenv.routines.context import RoutineContext
from pipenv.routines.install import (
    _check_pylock_environment,
    do_install_dependencies,
    handle_lockfile,
)
from pipenv.routines.lock import do_lock
from pipenv.utils.locking import Lockfile
from pipenv.utils.project_formats import (
    OPTIONAL_DEPENDENCIES,
    combine_default_and_extras,
    expand_optional_dependencies,
    read_manifest,
    write_manifest,
)
from pipenv.utils.pylock import PylockFile
from pipenv.vendor import tomlkit

EXAMPLE = """\
[project]
name = "mypkg"
version = "0.1.0"
dependencies = ["six"]

[project.optional-dependencies]
cli = ["iniconfig"]
"""

SELF_REF_EXAMPLE = """\
[project]
name = "My_Pkg"
version = "0.1.0"
dependencies = ["six"]

[project.optional-dependencies]
cli = ["iniconfig"]
web = ["httpx>=0.27"]
all = ["my-pkg[cli,web]"]
"""

PY312 = {"python_version": "3.12", "python_full_version": "3.12.4"}


@pytest.fixture
def make_project(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("PIPENV_PIPFILE", raising=False)

    def make(source=EXAMPLE):
        (tmp_path / "pyproject.toml").write_text(source, encoding="utf-8")
        return Project(chdir=False)

    return make


def _requirements(tmp_path, data, category, environment=PY312):
    lock = Lockfile.from_data(str(tmp_path), data, meta_from_project=False)
    return {
        dep.name: line.split(" --hash=")[0]
        for dep, line in lock.get_requirements(categories=[category])
        if dep.markers is None or dep.markers.evaluate(environment=environment)
    }


def _fake_locked(name, version="1.0.0", markers=None):
    entry = {"version": f"=={version}"}
    if markers:
        entry["markers"] = markers
    return entry


# ---------------------------------------------------------------------------
# Manifest reading & self-reference expansion
# ---------------------------------------------------------------------------


def test_read_manifest_keeps_extras_separate_from_same_named_group(tmp_path):
    source = """\
[project]
name = "mypkg"
version = "0.1.0"
dependencies = ["six"]

[project.optional-dependencies]
cli = ["iniconfig"]

[dependency-groups]
cli = ["colorama"]
"""
    doc = tomlkit.parse(source)
    data = read_manifest(doc).unwrap()
    assert data["packages"] == {"six": "*"}
    assert data["cli"] == {"colorama": "*"}
    assert data[OPTIONAL_DEPENDENCIES] == {"cli": {"iniconfig": "*"}}

    # write_manifest preserves [project.optional-dependencies] and does not
    # copy it into [dependency-groups].
    data["packages"]["attrs"] = ">=25"
    rendered = write_manifest(doc, data, tmp_path)
    reparsed = tomlkit.parse(rendered)
    assert reparsed["project"]["optional-dependencies"]["cli"] == ["iniconfig"]
    assert reparsed["dependency-groups"]["cli"] == ["colorama"]
    assert OPTIONAL_DEPENDENCIES not in reparsed["dependency-groups"]


def test_optional_dependencies_not_treated_as_package_category(make_project):
    project = make_project()
    categories = project.pipfile.get_package_categories()
    assert OPTIONAL_DEPENDENCIES not in categories
    assert "cli" not in categories
    assert project.pipfile.get_optional_dependency_names() == ["cli"]


@pytest.mark.parametrize(
    "body",
    [
        '[project]\nname="a"\ndynamic=["optional-dependencies"]\n',
        '[project]\nname="a"\noptional-dependencies=["bad"]\n',
        '[project]\nname="a"\n[project.optional-dependencies]\ncli="six"\n',
        '[project]\nname="a"\n[project.optional-dependencies]\ncli=[{include-group="dev"}]\n',
        '[project]\nname="a"\n[project.optional-dependencies]\nmy_cli=[]\nmy-cli=[]\n',
        '[project]\nname="a"\n[project.optional-dependencies]\n"-bad"=[]\n',
        '[project]\nname="a"\n[project.optional-dependencies]\ncli=["six", "Six>=1"]\n',
    ],
)
def test_read_manifest_rejects_invalid_optional_dependencies(body):
    with pytest.raises(PipenvUsageError):
        read_manifest(tomlkit.parse(body))


def test_expand_self_references_single_split_nested_and_diamond():
    source = """\
[project]
name = "My_Pkg"
version = "0.1.0"

[project.optional-dependencies]
cli = ["iniconfig>=2"]
web = ["my-pkg[CLI]", "httpx"]
docs = ["sphinx"]
all = ["my_pkg[web]", "My.Pkg[docs,cli]"]
"""
    expanded = expand_optional_dependencies(tomlkit.parse(source))
    assert expanded["cli"] == {"iniconfig": ">=2"}
    assert expanded["web"] == {"iniconfig": ">=2", "httpx": "*"}
    assert expanded["docs"] == {"sphinx": "*"}
    assert expanded["all"] == {"iniconfig": ">=2", "httpx": "*", "sphinx": "*"}


def test_expand_self_reference_propagates_marker():
    source = """\
[project]
name = "mypkg"
version = "0.1.0"

[project.optional-dependencies]
cli = ["iniconfig"]
linux = ["mypkg[cli]; sys_platform == 'linux'"]
"""
    expanded = expand_optional_dependencies(tomlkit.parse(source))
    assert expanded["linux"] == {
        "iniconfig": {"version": "*", "markers": 'sys_platform == "linux"'}
    }


@pytest.mark.parametrize(
    "extras_toml, expected",
    [
        ('all = ["mypkg[nope]"]', "unknown extra 'nope'"),
        ('a = ["mypkg[a]"]', "cyclic self-reference"),
        ('a = ["mypkg[b]"]\nb = ["mypkg[a]"]', "cyclic self-reference"),
    ],
)
def test_expand_self_reference_errors(extras_toml, expected):
    source = (
        f'[project]\nname = "mypkg"\n[project.optional-dependencies]\n{extras_toml}\n'
    )
    with pytest.raises(PipenvUsageError, match=expected):
        expand_optional_dependencies(tomlkit.parse(source))


def test_combine_default_and_extras_merges_shared_and_reports_conflicts():
    combined = combine_default_and_extras(
        {"six": ">=1.15"},
        {"cli": {"six": "<=1.16.0", "iniconfig": "*"}},
    )
    assert combined == {"six": "<=1.16.0,>=1.15", "iniconfig": "*"}

    with pytest.raises(PipenvUsageError) as err:
        combine_default_and_extras(
            {},
            {"alpha": {"six": ">=2"}, "beta": {"six": "<2"}},
        )
    message = str(err.value)
    assert "six" in message
    assert "extra alpha" in message
    assert "extra beta" in message

    with pytest.raises(PipenvUsageError) as err:
        combine_default_and_extras(
            {"six": ">=2"},
            {"cli": {"six": "<2"}},
        )
    message = str(err.value)
    assert "default" in message
    assert "extra cli" in message


# ---------------------------------------------------------------------------
# Content hash staleness
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "replacement",
    [
        'cli = ["iniconfig>=2"]',
        'cli = ["iniconfig", "attrs"]',
        'cli = ["iniconfig"]\nweb = ["httpx"]',
        'cli = ["iniconfig"]\nempty = []',
        "cli = []",
    ],
)
def test_changing_an_extra_changes_the_content_hash(make_project, replacement):
    before = make_project(EXAMPLE).pipfile.calculate_hash()
    changed = EXAMPLE.replace('cli = ["iniconfig"]', replacement)
    assert changed != EXAMPLE
    assert make_project(changed).pipfile.calculate_hash() != before
    assert make_project(EXAMPLE).pipfile.calculate_hash() == before


def test_changing_self_reference_changes_hash_and_order_is_stable(make_project):
    base = make_project(SELF_REF_EXAMPLE).pipfile.calculate_hash()
    reordered = SELF_REF_EXAMPLE.replace("my-pkg[cli,web]", "my-pkg[web,cli]")
    assert make_project(reordered).pipfile.calculate_hash() == base

    narrowed = SELF_REF_EXAMPLE.replace("my-pkg[cli,web]", "my-pkg[cli]")
    assert make_project(narrowed).pipfile.calculate_hash() != base


# ---------------------------------------------------------------------------
# Locking, pylock.toml generation, conflict preservation, & pip interop
# ---------------------------------------------------------------------------


def test_lock_writes_pylock_extras_and_markers_and_pip_reads_it(
    make_project, monkeypatch, tmp_path
):
    project = make_project(SELF_REF_EXAMPLE)

    versions = {
        "six": "1.17.0",
        "iniconfig": "2.1.0",
        "httpx": "0.28.1",
    }

    def fake_resolve(packages, *, project, lockfile, **kwargs):
        resolved = {}
        for name in packages:
            ver = versions[name]
            digest = f"{name:0<64}".encode().hex()[:64]
            wheel_name = f"{name}-{ver}-py3-none-any.whl"
            project.lockfile.remember_resolver_files(
                LockedRequirement(
                    name=name,
                    version=f"=={ver}",
                    index="pypi",
                    hashes=(f"sha256:{digest}",),
                    files=(
                        DistributionFile(
                            name=wheel_name,
                            url=f"https://files.pythonhosted.org/packages/{wheel_name}",
                            hashes=(f"sha256:{digest}",),
                            index_url="https://pypi.org/simple/",
                        ),
                    ),
                )
            )
            resolved[name] = {
                "version": f"=={ver}",
                "index": "pypi",
                "hashes": [f"sha256:{digest}"],
            }
        lockfile["default"] = resolved

    monkeypatch.setattr("pipenv.utils.resolver.venv_resolve_deps", fake_resolve)
    monkeypatch.setattr(
        "pipenv.routines.install.install_build_system_packages", mock.Mock()
    )

    do_lock(project, RoutineContext.from_cli())

    pylock_path = tmp_path / "pylock.toml"
    assert pylock_path.is_file()
    pylock = PylockFile.from_path(pylock_path)
    pylock.validate()
    assert pylock.extras == ["all", "cli", "web"]

    by_name = {pkg["name"]: pkg for pkg in pylock.packages}
    assert by_name["six"]["marker"] == "'default' in dependency_groups"
    assert "'cli' in extras" in by_name["iniconfig"]["marker"]
    assert "'all' in extras" in by_name["iniconfig"]["marker"]
    assert "'web' in extras" in by_name["httpx"]["marker"]
    assert "'all' in extras" in by_name["httpx"]["marker"]

    # Default install gets only six; --extras cli adds iniconfig; --extras all gets all.
    no_extras = pylock.convert_to_pipenv_lockfile(
        environment=PY312, categories=["packages"]
    )
    assert _requirements(tmp_path, no_extras, "default") == {"six": "six==1.17.0"}

    cli_only = pylock.convert_to_pipenv_lockfile(
        environment=PY312, categories=["packages"], extras=["cli"]
    )
    assert _requirements(tmp_path, cli_only, "default") == {
        "six": "six==1.17.0",
        "iniconfig": "iniconfig==2.1.0",
    }

    all_extras = pylock.convert_to_pipenv_lockfile(
        environment=PY312, categories=["packages"], extras=["all"]
    )
    assert _requirements(tmp_path, all_extras, "default") == {
        "six": "six==1.17.0",
        "iniconfig": "iniconfig==2.1.0",
        "httpx": "httpx==0.28.1",
    }

    # Whole-lock conversion preserves _extras for round-trips without leaking
    # extras into default.
    whole = pylock.convert_to_pipenv_lockfile(environment=PY312)
    assert list(whole["default"]) == ["six"]
    assert sorted(whole["_extras"]) == ["all", "cli", "web"]
    assert list(whole["_extras"]["cli"]) == ["iniconfig"]
    assert sorted(whole["_extras"]["all"]) == ["httpx", "iniconfig"]

    # Vendored pip/packaging Pylock parser accepts the file and selects the
    # same packages with and without extras.
    parsed = PackagingPylock.from_dict(tomllib.loads(pylock_path.read_text("utf-8")))
    assert parsed.extras == ["all", "cli", "web"]
    default_selected = {
        pkg.name
        for pkg, _ in parsed.select(extras=(), dependency_groups=parsed.default_groups)
    }
    assert default_selected == {"six"}
    cli_selected = {
        pkg.name
        for pkg, _ in parsed.select(
            extras=("cli",), dependency_groups=parsed.default_groups
        )
    }
    assert cli_selected == {"six", "iniconfig"}
    all_selected = {
        pkg.name
        for pkg, _ in parsed.select(
            extras=("all",), dependency_groups=parsed.default_groups
        )
    }
    assert all_selected == {"six", "iniconfig", "httpx"}


def test_lock_shared_package_between_default_and_extra_gets_one_entry(
    make_project, monkeypatch, tmp_path
):
    source = """\
[project]
name = "mypkg"
version = "0.1.0"
dependencies = ["six>=1.15"]

[project.optional-dependencies]
cli = ["six<=1.16.0", "iniconfig"]
"""
    project = make_project(source)

    def fake_resolve(packages, *, lockfile, resolved_default_deps=None, **kwargs):
        version = (
            "1.16.0"
            if resolved_default_deps or "<=1.16.0" in str(packages.get("six", ""))
            else "1.17.0"
        )
        out = {}
        if "six" in packages:
            out["six"] = _fake_locked("six", version)
        if "iniconfig" in packages:
            out["iniconfig"] = _fake_locked("iniconfig", "2.1.0")
        lockfile["default"] = out

    monkeypatch.setattr("pipenv.utils.resolver.venv_resolve_deps", fake_resolve)
    monkeypatch.setattr(
        "pipenv.routines.install.install_build_system_packages", mock.Mock()
    )

    do_lock(project, RoutineContext.from_cli())

    pylock = PylockFile.from_path(tmp_path / "pylock.toml")
    six_entries = [pkg for pkg in pylock.packages if pkg["name"] == "six"]
    assert len(six_entries) == 1
    assert six_entries[0]["version"] == "1.16.0"
    assert "'default' in dependency_groups" in six_entries[0]["marker"]
    assert "'cli' in extras" in six_entries[0]["marker"]


def test_conflicting_extras_transitive_fails_with_both_names_and_preserves_lock(
    make_project, monkeypatch, tmp_path, capsys
):
    source = """\
[project]
name = "mypkg"
version = "0.1.0"
dependencies = ["six"]

[project.optional-dependencies]
alpha = ["pkg-a"]
beta = ["pkg-b"]
"""
    project = make_project(source)
    pylock_path = tmp_path / "pylock.toml"
    original = (
        "lock-version = '1.0'\n"
        "created-by = 'pipenv'\n"
        "[[packages]]\nname = 'six'\nversion = '1.16.0'\n"
    )
    pylock_path.write_text(original, encoding="utf-8")

    def fake_resolve(packages, *, lockfile, **kwargs):
        if "pkg-a" in packages and "pkg-b" in packages:
            raise ResolutionFailure("Conflict on transitive dep")
        lockfile["default"] = {name: _fake_locked(name) for name in packages}

    monkeypatch.setattr("pipenv.utils.resolver.venv_resolve_deps", fake_resolve)
    monkeypatch.setattr(
        "pipenv.routines.install.install_build_system_packages", mock.Mock()
    )

    with pytest.raises(SystemExit) as exc:
        do_lock(project, RoutineContext.from_cli())
    assert exc.value.code == 1
    stderr = capsys.readouterr().err
    assert "alpha" in stderr
    assert "beta" in stderr
    assert pylock_path.read_text(encoding="utf-8") == original


def test_direct_conflicting_extras_preserves_existing_lock(
    make_project, monkeypatch, tmp_path
):
    source = """\
[project]
name = "mypkg"
version = "0.1.0"
dependencies = []

[project.optional-dependencies]
alpha = ["six>=2"]
beta = ["six<2"]
"""
    project = make_project(source)
    pylock_path = tmp_path / "pylock.toml"
    original = "lock-version = '1.0'\ncreated-by = 'pipenv'\npackages = []\n"
    pylock_path.write_text(original, encoding="utf-8")
    monkeypatch.setattr(
        "pipenv.routines.install.install_build_system_packages", mock.Mock()
    )

    with pytest.raises(PipenvUsageError) as exc:
        do_lock(project, RoutineContext.from_cli())
    message = str(exc.value)
    assert "alpha" in message
    assert "beta" in message
    assert pylock_path.read_text(encoding="utf-8") == original


# ---------------------------------------------------------------------------
# Environment checks, --extras selection, --deploy, and clean
# ---------------------------------------------------------------------------


def test_unselected_extra_does_not_fail_environment_check(make_project, tmp_path):
    project = make_project()
    pylock = PylockFile(
        tmp_path / "pylock.toml",
        {
            "lock-version": "1.0",
            "created-by": "pipenv",
            "extras": ["cli"],
            "default-groups": ["default"],
            "packages": [
                {
                    "name": "six",
                    "version": "1.17.0",
                    "marker": "'default' in dependency_groups",
                },
                {
                    "name": "iniconfig",
                    "version": "2.1.0",
                    "marker": "'cli' in extras",
                    "requires-python": ">=99",
                },
            ],
        },
    )
    pylock.write()

    # Default install does not enable cli, so requires-python >=99 is skipped.
    _check_pylock_environment(project, ["packages"], allow_global=True)

    # Selecting cli checks its packages and raises.
    with pytest.raises(PipenvException, match="iniconfig"):
        _check_pylock_environment(
            project, ["packages"], allow_global=True, extras=("cli",)
        )


def test_do_install_dependencies_selects_and_validates_extras(
    make_project, monkeypatch, tmp_path
):
    project = make_project()
    pylock = PylockFile(
        tmp_path / "pylock.toml",
        {
            "lock-version": "1.0",
            "created-by": "pipenv",
            "extras": ["cli", "web"],
            "default-groups": ["default"],
            "packages": [
                {
                    "name": "six",
                    "version": "1.17.0",
                    "marker": "'default' in dependency_groups",
                },
                {
                    "name": "iniconfig",
                    "version": "2.1.0",
                    "marker": "'cli' in extras",
                },
                {
                    "name": "httpx",
                    "version": "0.28.1",
                    "marker": "'web' in extras",
                },
            ],
        },
    )
    pylock.write()

    installed = []

    def fake_batch(project, ctx, deps_list, *args, **kwargs):
        installed.append(sorted(dep.name for dep, _ in deps_list))

    monkeypatch.setattr(
        "pipenv.routines.install.install_build_system_packages", mock.Mock()
    )
    monkeypatch.setattr("pipenv.routines.install.batch_install", fake_batch)

    # Without --extras: only six
    do_install_dependencies(
        project, RoutineContext.from_cli(allow_global=True), str(tmp_path)
    )
    assert installed[-1] == ["six"]

    # With --extras cli: six and iniconfig
    do_install_dependencies(
        project,
        RoutineContext.from_cli(allow_global=True, extras="cli"),
        str(tmp_path),
    )
    assert installed[-1] == ["iniconfig", "six"]

    # With --extras cli,web: all three
    do_install_dependencies(
        project,
        RoutineContext.from_cli(allow_global=True, extras="cli,web"),
        str(tmp_path),
    )
    assert installed[-1] == ["httpx", "iniconfig", "six"]

    # Unknown extra fails cleanly
    with pytest.raises(PipenvUsageError, match="nope"):
        do_install_dependencies(
            project,
            RoutineContext.from_cli(allow_global=True, extras="nope"),
            str(tmp_path),
        )


def test_pylock_only_sync_selects_extras_and_rejects_unknown(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("PIPENV_PIPFILE", raising=False)
    pylock = PylockFile(
        tmp_path / "pylock.toml",
        {
            "lock-version": "1.0",
            "created-by": "pipenv",
            "extras": ["cli"],
            "default-groups": ["default"],
            "packages": [
                {
                    "name": "six",
                    "version": "1.17.0",
                    "marker": "'default' in dependency_groups",
                },
                {
                    "name": "iniconfig",
                    "version": "2.1.0",
                    "marker": "'cli' in extras",
                },
            ],
        },
    )
    pylock.write()
    project = Project(chdir=False)

    installed = []
    monkeypatch.setattr(
        "pipenv.routines.install.install_build_system_packages", mock.Mock()
    )
    monkeypatch.setattr(
        "pipenv.routines.install.batch_install",
        lambda project, ctx, deps_list, *a, **kw: installed.append(
            sorted(dep.name for dep, _ in deps_list)
        ),
    )

    do_install_dependencies(
        project, RoutineContext.from_cli(allow_global=True, extras="cli"), str(tmp_path)
    )
    assert installed[-1] == ["iniconfig", "six"]

    with pytest.raises(PipenvUsageError, match="missing"):
        do_install_dependencies(
            project,
            RoutineContext.from_cli(allow_global=True, extras="missing"),
            str(tmp_path),
        )


def test_deploy_detects_stale_extra(make_project, tmp_path):
    project = make_project(EXAMPLE)
    old_hash = project.pipfile.calculate_hash()
    (tmp_path / "pylock.toml").write_text(
        "lock-version = '1.0'\n"
        "created-by = 'pipenv'\n"
        "extras = ['cli']\n"
        "default-groups = ['default']\n\n"
        "[[packages]]\nname = 'six'\nversion = '1.17.0'\n"
        "marker = \"'default' in dependency_groups\"\n\n"
        "[tool.pipenv]\n"
        "generated_from = 'pyproject.toml'\n"
        f"pipfile_hash = '{old_hash}'\n",
        encoding="utf-8",
    )

    # Fresh lock passes handle_lockfile under --deploy --extras cli
    handle_lockfile(
        Project(chdir=False), RoutineContext.from_cli(deploy=True, extras="cli")
    )

    # Editing the extra invalidates the lock under --deploy
    (tmp_path / "pyproject.toml").write_text(
        EXAMPLE.replace('["iniconfig"]', '["iniconfig>=2"]'), encoding="utf-8"
    )
    with pytest.raises(DeployException):
        handle_lockfile(
            Project(chdir=False), RoutineContext.from_cli(deploy=True, extras="cli")
        )


def test_cmd_sync_forwards_extras_to_do_sync(monkeypatch, tmp_path):
    from pipenv.cli import cli

    monkeypatch.chdir(tmp_path)
    (tmp_path / "pyproject.toml").write_text(EXAMPLE, encoding="utf-8")
    captured = {}

    def fake_do_sync(project, ctx):
        captured["extras"] = ctx.package_selection.extras

    monkeypatch.setattr("pipenv.routines.sync.do_sync", fake_do_sync)
    monkeypatch.setattr(sys, "argv", ["pipenv", "sync", "--extras", "cli"])
    cli()
    assert captured["extras"] == "cli"


def test_pipfile_project_extras_unchanged(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("PIPENV_PIPFILE", raising=False)
    (tmp_path / "Pipfile").write_text("[packages]\nsix = '*'\n", encoding="utf-8")
    project = Project(chdir=False)
    # Pipfile projects do not treat --extras as pyproject optional-dependencies.
    from pipenv.routines.install import _resolve_selected_extras

    assert (
        _resolve_selected_extras(project, "custom", use_pylock=False, skip_lock=False)
        == ()
    )


def test_lock_extras_uses_cached_venv_resolve_deps_result(tmp_path, monkeypatch):
    """Identical expanded extras (e.g. ``all = ["demo[cli]"]``) survive cache hits."""
    from pipenv.routines.lock import _lock_default_and_extras

    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("PIPENV_PIPFILE", raising=False)
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "demo"\nversion = "0.1.0"\n'
        'dependencies = ["six==1.16.0"]\n\n'
        "[project.optional-dependencies]\n"
        'cli = ["idna==2.6"]\n'
        'all = ["demo[cli]"]\n',
        encoding="utf-8",
    )
    project = Project(chdir=False)
    extras_packages = project.pipfile.get_optional_dependencies()

    cache = {}

    def fake_venv_resolve_deps(
        deps,
        *,
        pipfile_category,
        lockfile,
        **kwargs,
    ):
        key = (pipfile_category, tuple(sorted(deps.items())))
        if key in cache:
            # Mirror venv_resolve_deps cache-hit path: mutate lockfile.get(...)
            # and return the prepared dict.
            target = lockfile.get("default", {})
            target.update(cache[key])
            return target
        resolved = {name: {"version": spec} for name, spec in deps.items()}
        cache[key] = resolved
        lockfile["default"] = dict(resolved)
        return lockfile["default"]

    monkeypatch.setattr("pipenv.utils.resolver.venv_resolve_deps", fake_venv_resolve_deps)
    lockfile = {}
    locked = _lock_default_and_extras(
        project,
        lockfile,
        extras_packages,
        clear=False,
        pre=False,
        system=False,
        pypi_mirror=None,
        extra_pip_args=None,
        resolver_backend=None,
        write=False,
        quiet=True,
    )

    assert locked is True
    assert lockfile["default"] == {"six": {"version": "==1.16.0"}}
    assert lockfile["_extras"]["cli"] == {"idna": {"version": "==2.6"}}
    assert lockfile["_extras"]["all"] == {"idna": {"version": "==2.6"}}
