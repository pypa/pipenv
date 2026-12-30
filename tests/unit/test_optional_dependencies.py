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
from pipenv.routines.context import ExecutionOptions, RoutineContext
from pipenv.routines.install import (
    _check_pylock_environment,
    do_install_dependencies,
    handle_lockfile,
)
from pipenv.routines.lock import do_lock
from pipenv.utils.locking import Lockfile
from pipenv.utils.project_formats import (
    combine_default_and_extras,
    expand_optional_dependencies,
    read_manifest,
    read_optional_dependencies,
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
    assert "_optional_dependencies" not in data
    assert read_optional_dependencies(doc) == {"cli": {"iniconfig": "*"}}

    # write_manifest preserves [project.optional-dependencies] and does not
    # copy it into [dependency-groups].
    data["packages"]["attrs"] = ">=25"
    rendered = write_manifest(doc, data, tmp_path)
    reparsed = tomlkit.parse(rendered)
    assert reparsed["project"]["optional-dependencies"]["cli"] == ["iniconfig"]
    assert reparsed["dependency-groups"]["cli"] == ["colorama"]
    assert "_optional_dependencies" not in reparsed["dependency-groups"]


def test_optional_dependencies_not_treated_as_package_category(make_project):
    project = make_project()
    categories = project.pipfile.get_package_categories()
    assert "_optional_dependencies" not in categories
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

    # Whole-lock conversion keeps default clean and does not inject a synthetic
    # _extras category; extras are read out of band via extras_lock_sections().
    whole = pylock.convert_to_pipenv_lockfile(environment=PY312)
    assert list(whole["default"]) == ["six"]
    assert "_extras" not in whole
    extras_sections = pylock.extras_lock_sections(environment=PY312)
    assert sorted(extras_sections) == ["all", "cli", "web"]
    assert list(extras_sections["cli"]) == ["iniconfig"]
    assert sorted(extras_sections["all"]) == ["httpx", "iniconfig"]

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
    assert "_extras" not in lockfile
    assert project.lockfile._extras_data == {
        "cli": {"idna": {"version": "==2.6"}},
        "all": {"idna": {"version": "==2.6"}},
    }


def _locked_dist(name, version, digest):
    wheel = f"{name.replace('-', '_')}-{version}-py3-none-any.whl"
    return LockedRequirement(
        name=name,
        version=f"=={version}",
        hashes=(f"sha256:{digest}",),
        index="pypi",
        files=(
            DistributionFile(
                name=wheel,
                url=f"https://files.pythonhosted.org/{wheel}",
                index_url="https://pypi.org/simple",
                hashes=(f"sha256:{digest}",),
            ),
        ),
    )


def _lock_entry_from_req(req):
    return {
        "version": req.version,
        "hashes": list(req.hashes),
        "index": req.index,
    }


def test_removing_last_extra_clears_stale_extras_from_pylock(make_project, monkeypatch):
    """Deleting the last [project.optional-dependencies] entry clears stale extras on relock."""
    project = make_project(
        '[project]\nname = "demo"\nversion = "0.1.0"\n'
        'dependencies = ["six==1.17.0"]\n\n'
        "[project.optional-dependencies]\n"
        'cli = ["iniconfig==2.1.0"]\n'
    )
    pkgs = {
        "six": _locked_dist("six", "1.17.0", "1" * 64),
        "iniconfig": _locked_dist("iniconfig", "2.1.0", "2" * 64),
    }

    def fake_resolve(deps, *, project, lockfile, pipfile_category="packages", **_kwargs):
        section = "default" if pipfile_category == "packages" else pipfile_category
        resolved = {}
        for name in deps:
            req = pkgs[name.lower()]
            project.lockfile.remember_resolver_files(req)
            resolved[req.name] = _lock_entry_from_req(req)
        lockfile[section] = resolved
        return resolved

    monkeypatch.setattr("pipenv.utils.resolver.venv_resolve_deps", fake_resolve)
    monkeypatch.setattr(
        "pipenv.routines.install.install_build_system_packages", lambda *a, **k: None
    )

    lock_ctx = RoutineContext(execution_options=ExecutionOptions(write=True, quiet=True))
    do_lock(project, lock_ctx)
    first = PylockFile.from_path(project.lockfile.pylock_output_path)
    assert first.extras == ["cli"]
    assert {p["name"] for p in first.packages} == {"six", "iniconfig"}

    # Remove the entire [project.optional-dependencies] table and relock.
    pyproject = project.pipfile.location
    with open(pyproject, "w", encoding="utf-8") as handle:
        handle.write(
            '[project]\nname = "demo"\nversion = "0.1.0"\n'
            'dependencies = ["six==1.17.0"]\n'
        )
    project = Project(chdir=False)
    do_lock(project, lock_ctx)

    second = PylockFile.from_path(project.lockfile.pylock_output_path)
    assert second.extras == []
    assert [p["name"] for p in second.packages] == ["six"]
    assert second.pipfile_hash == project.pipfile.calculate_hash()


@pytest.mark.parametrize("category", ["_extras", "_optional_dependencies"])
def test_pipfile_categories_do_not_collide_with_internal_extras(
    tmp_path, monkeypatch, category
):
    """User-defined Pipfile categories named [_extras] or [_optional_dependencies]
    are enumerated, hashed, locked into Pipfile.lock, and protected by clean."""
    import json

    from pipenv.routines.clean import remove_extraneous_packages

    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("PIPENV_PIPFILE", raising=False)
    (tmp_path / "Pipfile").write_text(
        '[[source]]\nurl = "https://pypi.org/simple"\nverify_ssl = true\nname = "pypi"\n\n'
        "[packages]\n\n"
        "[dev-packages]\n\n"
        f"[{category}]\n"
        'six = "==1.17.0"\n',
        encoding="utf-8",
    )
    project = Project(chdir=False)

    assert category in project.pipfile.get_package_categories()
    assert category in project.pipfile.get_package_categories(for_lockfile=True)
    pipfile_hash = project.pipfile.calculate_hash()
    assert len(pipfile_hash) == 64

    six_req = _locked_dist("six", "1.17.0", "1" * 64)

    def fake_resolve(deps, *, project, lockfile, pipfile_category="packages", **_kwargs):
        section = (
            "default"
            if pipfile_category == "packages"
            else "develop"
            if pipfile_category == "dev-packages"
            else pipfile_category
        )
        resolved = {}
        for name in deps:
            if name.lower() == "six":
                resolved["six"] = _lock_entry_from_req(six_req)
        lockfile[section] = resolved
        return resolved

    monkeypatch.setattr("pipenv.utils.resolver.venv_resolve_deps", fake_resolve)
    monkeypatch.setattr(
        "pipenv.routines.install.install_build_system_packages", lambda *a, **k: None
    )

    do_lock(
        project,
        RoutineContext(execution_options=ExecutionOptions(write=True, quiet=True)),
    )

    written = json.loads((tmp_path / "Pipfile.lock").read_text(encoding="utf-8"))
    assert category in written
    assert written[category]["six"]["version"] == "==1.17.0"

    # clean --dry-run must also protect packages from [_extras] / [_optional_dependencies].
    monkeypatch.setattr(
        type(project),
        "installed_package_names",
        property(lambda self: ["six", "orphan"]),
    )
    removed = []
    monkeypatch.setattr(
        "pipenv.routines.clean.console.print",
        lambda msg, *a, **k: removed.append(str(msg)),
    )
    failure = remove_extraneous_packages(project, dry_run=True, bare=False)
    assert failure is False
    assert "six" not in removed
    assert "orphan" in removed


def test_clean_protects_package_selected_by_subset_of_extras(tmp_path, monkeypatch):
    """A package marked ``'cli' in extras and 'web' not in extras`` is selectable
    under ``--extras cli`` and must not be flagged for removal by ``pipenv clean``."""
    from pipenv.routines.clean import remove_extraneous_packages

    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("PIPENV_PIPFILE", raising=False)
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "demo"\nversion = "0.1.0"\n'
        'dependencies = ["six==1.17.0"]\n\n'
        "[project.optional-dependencies]\n"
        'cli = ["idna==2.6"]\n'
        'web = ["httpx==0.28.1"]\n',
        encoding="utf-8",
    )
    host = "https://files.pythonhosted.org"
    h1, h2, h3 = "1" * 64, "2" * 64, "3" * 64
    pylock_path = tmp_path / "pylock.toml"
    pylock_path.write_text(
        'lock-version = "1.0"\n'
        'created-by = "pipenv"\n'
        'extras = ["cli", "web"]\n'
        'default-groups = ["default"]\n\n'
        "[[packages]]\n"
        'name = "six"\n'
        'version = "1.17.0"\n'
        "marker = \"'default' in dependency_groups\"\n"
        'index = "https://pypi.org/simple/"\n'
        f'wheels = [{{name = "six-1.17.0-py3-none-any.whl", '
        f'url = "{host}/six-1.17.0-py3-none-any.whl", hashes = {{sha256 = "{h1}"}}}}]\n\n'
        "[[packages]]\n"
        'name = "idna"\n'
        'version = "2.6"\n'
        "marker = \"'cli' in extras and 'web' not in extras\"\n"
        'index = "https://pypi.org/simple/"\n'
        f'wheels = [{{name = "idna-2.6-py3-none-any.whl", '
        f'url = "{host}/idna-2.6-py3-none-any.whl", hashes = {{sha256 = "{h2}"}}}}]\n\n'
        "[[packages]]\n"
        'name = "unreachable-extra"\n'
        'version = "1.0.0"\n'
        "marker = \"'undeclared' in extras\"\n"
        'index = "https://pypi.org/simple/"\n'
        f'wheels = [{{name = "unreachable_extra-1.0.0-py3-none-any.whl", '
        f'url = "{host}/unreachable_extra-1.0.0-py3-none-any.whl", '
        f'hashes = {{sha256 = "{h3}"}}}}]\n',
        encoding="utf-8",
    )

    pylock = PylockFile.from_path(pylock_path)
    selectable = pylock.group_selectable_package_names()
    assert "idna" in selectable
    assert "unreachable-extra" not in selectable

    project = Project(chdir=False)
    monkeypatch.setattr(
        project.lockfile,
        "_pylock_marker_environment",
        lambda: PY312,
    )
    monkeypatch.setattr(
        type(project),
        "installed_package_names",
        property(lambda self: ["six", "idna", "unreachable-extra", "orphan"]),
    )
    removed = []
    monkeypatch.setattr(
        "pipenv.routines.clean.console.print",
        lambda msg, *a, **k: removed.append(str(msg)),
    )
    failure = remove_extraneous_packages(project, dry_run=True, bare=False)
    assert failure is False
    assert "six" not in removed
    assert "idna" not in removed
    assert "unreachable-extra" in removed
    assert "orphan" in removed


def test_cli_sync_same_named_extra_and_dependency_group_stay_separate(
    tmp_path, monkeypatch
):
    """End-to-end CLI ``pipenv sync --extras cli`` installs only the ``cli`` extra,
    not the same-named ``cli`` dependency group."""
    from pipenv.cli import cli

    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("PIPENV_PIPFILE", raising=False)
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "demo"\nversion = "0.1.0"\n'
        'dependencies = ["six==1.17.0"]\n\n'
        "[project.optional-dependencies]\n"
        'cli = ["iniconfig==2.1.0"]\n\n'
        "[dependency-groups]\n"
        'cli = ["colorama==0.4.6"]\n',
        encoding="utf-8",
    )
    pkgs = {
        "six": _locked_dist("six", "1.17.0", "1" * 64),
        "iniconfig": _locked_dist("iniconfig", "2.1.0", "2" * 64),
        "colorama": _locked_dist("colorama", "0.4.6", "3" * 64),
    }

    def fake_resolve(deps, *, project, lockfile, pipfile_category="packages", **_kwargs):
        section = (
            "default"
            if pipfile_category == "packages"
            else "develop"
            if pipfile_category == "dev-packages"
            else pipfile_category
        )
        resolved = {}
        for name in deps:
            req = pkgs[name.lower()]
            project.lockfile.remember_resolver_files(req)
            resolved[req.name] = _lock_entry_from_req(req)
        lockfile[section] = resolved
        return resolved

    monkeypatch.setattr("pipenv.utils.resolver.venv_resolve_deps", fake_resolve)
    monkeypatch.setattr(
        "pipenv.routines.install.install_build_system_packages", lambda *a, **k: None
    )

    project = Project(chdir=False)
    do_lock(
        project,
        RoutineContext(execution_options=ExecutionOptions(write=True, quiet=True)),
    )

    installed = []
    monkeypatch.setattr("pipenv.routines.sync.ensure_project", lambda *a, **k: None)
    monkeypatch.setattr("pipenv.routines.install.ensure_project", lambda *a, **k: None)
    monkeypatch.setattr(
        "pipenv.routines.install.batch_install",
        lambda proj, ctx, deps_list, *a, **kw: installed.extend(
            dep.name for dep, _ in deps_list
        ),
    )

    monkeypatch.setattr(sys, "argv", ["pipenv", "sync", "--extras", "cli", "--bare"])
    assert cli() == 0
    assert set(installed) == {"six", "iniconfig"}
    assert "colorama" not in installed

    # Selecting the same-named dependency group installs only the group, not the extra.
    installed.clear()
    monkeypatch.setattr(sys, "argv", ["pipenv", "sync", "--categories", "cli", "--bare"])
    assert cli() == 0
    assert set(installed) == {"colorama"}
    assert "iniconfig" not in installed


@pytest.fixture
def locked_extras_project(tmp_path, monkeypatch):
    """A dual-lock project with offline artifact metadata for each pin."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("PIPENV_PIPFILE", raising=False)
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "demo"\nversion = "0.1.0"\n'
        'dependencies = ["six==1.17.0"]\n\n'
        "[project.optional-dependencies]\n"
        'cli = ["iniconfig==2.1.0"]\n\n'
        "[tool.pipenv]\n"
        'lock_format = "both"\n',
        encoding="utf-8",
    )
    pkgs = {
        "six": _locked_dist("six", "1.17.0", "1" * 64),
        "iniconfig": _locked_dist("iniconfig", "2.1.0", "2" * 64),
    }

    def fake_resolve(deps, *, project, lockfile, pipfile_category="packages", **_kwargs):
        section = "default" if pipfile_category == "packages" else pipfile_category
        resolved = {}
        for name in deps:
            req = pkgs[name.lower()]
            project.lockfile.remember_resolver_files(req)
            resolved[req.name] = _lock_entry_from_req(req)
        lockfile[section] = resolved
        return resolved

    monkeypatch.setattr("pipenv.utils.resolver.venv_resolve_deps", fake_resolve)
    monkeypatch.setattr(
        "pipenv.routines.install.install_build_system_packages", lambda *a, **k: None
    )

    def lock():
        do_lock(
            Project(chdir=False),
            RoutineContext(execution_options=ExecutionOptions(write=True, quiet=True)),
        )

    lock()
    return lock, pkgs


def test_pylock_generate_preserves_extras_and_rejects_missing(
    tmp_path, monkeypatch, locked_extras_project
):
    from pipenv.cli import cli

    assert (tmp_path / "Pipfile.lock").exists()
    pylock_path = tmp_path / "pylock.toml"
    assert PylockFile.from_path(pylock_path).extras == ["cli"]

    # Regenerating in place preserves extras and extra-only packages without network access.
    monkeypatch.setattr(sys, "argv", ["pipenv", "pylock", "--generate"])
    assert cli() == 0
    regenerated = PylockFile.from_path(pylock_path)
    regenerated.validate()
    assert regenerated.extras == ["cli"]
    assert {p["name"] for p in regenerated.packages} == {"six", "iniconfig"}
    assert regenerated.data["tool"]["pipenv"]["generated_from"] == "pyproject.toml"

    # Without an existing pylock.toml, Pipfile.lock alone cannot reconstruct extras.
    pylock_path.unlink()
    monkeypatch.setattr(sys, "argv", ["pipenv", "pylock", "--generate"])
    with pytest.raises(SystemExit) as exc:
        cli()
    assert exc.value.code == 1
    assert not pylock_path.exists()


def test_pylock_export_refreshes_extra_version_and_artifacts(
    tmp_path, monkeypatch, locked_extras_project
):
    from pipenv.cli import cli

    lock, pkgs = locked_extras_project
    output = tmp_path / "pylock.export.toml"
    monkeypatch.setattr(
        sys, "argv", ["pipenv", "pylock", "--generate", "-o", str(output)]
    )
    assert cli() == 0

    manifest = tmp_path / "pyproject.toml"
    manifest.write_text(manifest.read_text().replace("2.1.0", "2.2.0"))
    pkgs["iniconfig"] = _locked_dist("iniconfig", "2.2.0", "3" * 64)
    lock()
    assert cli() == 0

    source = PylockFile.from_path(tmp_path / "pylock.toml")
    exported = PylockFile.from_path(output)
    assert exported.pipfile_hash == source.pipfile_hash
    pin = next(p for p in exported.packages if p["name"] == "iniconfig")
    assert pin["version"] == "2.2.0"
    assert pin["wheels"] == next(
        p["wheels"] for p in source.packages if p["name"] == "iniconfig"
    )


@pytest.mark.parametrize(
    "changed", ["pyproject.toml", "Pipfile.lock", "pylock.toml", "missing"]
)
def test_pylock_export_refuses_stale_or_missing_inputs(
    tmp_path, monkeypatch, locked_extras_project, changed, capsys
):
    from pipenv.cli import cli

    output = tmp_path / "pylock.export.toml"
    source = tmp_path / "pylock.toml"
    original = source.read_bytes()
    output.write_bytes(original)
    path = tmp_path / changed
    if changed == "missing":
        source.unlink()
    elif changed == "pyproject.toml":
        path.write_text(path.read_text().replace("2.1.0", "2.2.0"))
    else:
        recorded = PylockFile.from_path(source).pipfile_hash
        path.write_text(path.read_text().replace(recorded, "stale"))
    monkeypatch.setattr(
        sys, "argv", ["pipenv", "pylock", "--generate", "-o", str(output)]
    )
    with pytest.raises(SystemExit) as exc:
        cli()
    assert exc.value.code == 1
    assert "pipenv lock" in " ".join(capsys.readouterr().err.split())
    assert output.read_bytes() == original
