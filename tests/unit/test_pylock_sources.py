import json
from types import SimpleNamespace

import pytest

from pipenv.project import Project
from pipenv.routines import install
from pipenv.routines.context import RoutineContext
from pipenv.utils.indexes import (
    get_project_index,
    get_source_list,
    prepare_pip_source_args,
)
from pipenv.utils.pylock import PylockFile

LOCAL_ENTRIES = {
    "localpkg": {"path": "./localpkg"},
    "editablepkg": {"editable": True, "path": "./editablepkg"},
    "gitpkg": {
        "git": "https://github.com/example/gitpkg.git",
        "ref": "4f2a9c1e7b3d5a8f0c6e2b9d1a7f3c5e8b0d2a4f",
    },
    "archivepkg": {
        "file": "https://example.com/archivepkg-1.0.tar.gz",
        "subdirectory": "packages/archivepkg",
        "hashes": ["sha256:" + "a" * 64],
    },
    "editablegitpkg": {
        "editable": True,
        "git": "https://github.com/example/editablegitpkg.git",
        "ref": "4f2a9c1e7b3d5a8f0c6e2b9d1a7f3c5e8b0d2a4f",
        "subdirectory": "src",
    },
}


def _pylock_from_lockfile(tmp_path, default):
    lockfile_path = tmp_path / "Pipfile.lock"
    lockfile_path.write_text(
        json.dumps(
            {
                "_meta": {
                    "sources": [
                        {
                            "name": "pypi",
                            "url": "https://pypi.org/simple",
                            "verify_ssl": True,
                        }
                    ],
                    "requires": {},
                },
                "default": default,
                "develop": {},
            }
        )
    )
    return PylockFile.from_lockfile(lockfile_path)


def _package(pylock, name):
    return next(package for package in pylock.packages if package["name"] == name)


def test_convert_package_indexes(tmp_path, monkeypatch):
    monkeypatch.setenv("INDEX_HOST", "private.example.com")
    sources = [
        {
            "name": "custom",
            "url": "https://mirror.example.com/simple",
            "verify_ssl": True,
        },
        {"name": "private", "url": "https://${INDEX_HOST}/simple", "verify_ssl": False},
    ]
    standalone_index = "https://standalone.example.com/simple/"
    pylock = PylockFile(
        tmp_path / "pylock.toml",
        {
            "packages": [
                {
                    "name": "privatepkg",
                    "version": "1.0",
                    "index": sources[1]["url"] + "/",
                },
                {"name": "standalonepkg", "version": "2.0", "index": standalone_index},
            ],
        },
    )

    lockfile = pylock.convert_to_pipenv_lockfile(fallback_sources=sources)

    converted_sources = lockfile["_meta"]["sources"]
    assert converted_sources[:2] == [
        sources[0],
        {**sources[1], "url": "https://private.example.com/simple"},
    ]
    assert lockfile["default"]["privatepkg"]["index"] == "private"
    assert converted_sources[2] == {
        "name": lockfile["default"]["standalonepkg"]["index"],
        "url": standalone_index,
        "verify_ssl": True,
    }


@pytest.mark.parametrize("ambiguous", [False, True])
def test_credential_free_index_matches_only_one_configured_endpoint(
    tmp_path, monkeypatch, ambiguous
):
    monkeypatch.setenv("INDEX_TOKEN", "placeholder")
    endpoint = "https://private.example.com/simple"
    source = {
        "name": "private",
        "url": "https://user:${INDEX_TOKEN}@private.example.com/simple",
        "verify_ssl": False,
    }
    sources = [source]
    if ambiguous:
        sources.append(
            {**source, "name": "second", "url": source["url"].replace("user:", "other:")}
        )
    pylock = PylockFile(
        tmp_path / "pylock.toml",
        {
            "packages": [{"name": "example", "version": "1.0", "index": endpoint + "/"}],
        },
    )

    lock = pylock.convert_to_pipenv_lockfile(fallback_sources=sources)
    name = lock["default"]["example"]["index"]
    chosen = next(source for source in lock["_meta"]["sources"] if source["name"] == name)

    if ambiguous:
        assert chosen["url"] == endpoint + "/"
        assert chosen["verify_ssl"] is True
    else:
        assert chosen == {
            **source,
            "url": "https://user:placeholder@private.example.com/simple",
        }


@pytest.mark.parametrize("use_flag", [False, True])
def test_pylock_applies_mirror_after_matching_the_recorded_index(
    tmp_path, monkeypatch, use_flag
):
    monkeypatch.setenv("PIPENV_PIPFILE", str(tmp_path / "Pipfile"))
    monkeypatch.setenv("PIPENV_PYPI_MIRROR", "https://env.example.com/simple")
    (tmp_path / "Pipfile").write_text(
        '[[source]]\nname = "pypi"\nurl = "https://pypi.org/simple"\nverify_ssl = true\n',
        encoding="utf-8",
    )
    PylockFile(
        tmp_path / "pylock.toml",
        {
            "lock-version": "1.0",
            "created-by": "test",
            "packages": [
                {"name": "example", "version": "1.0", "index": "https://pypi.org/simple/"}
            ],
        },
    ).write()

    project = Project(chdir=False)
    lock = project.lockfile.load_pylock(categories=["packages"])
    flag = "https://flag.example.com/simple" if use_flag else None
    sources = get_source_list(
        project, pypi_mirror=flag, lockfile_sources=lock["_meta"]["sources"]
    )

    assert lock["default"]["example"]["index"] == "pypi"
    assert sources == [
        {
            "name": "pypi",
            "url": flag or "https://env.example.com/simple",
            "verify_ssl": True,
        }
    ]


@pytest.mark.parametrize(
    ("category", "package"), [("packages", "six"), ("lint", "attrs")]
)
def test_install_search_uses_only_selected_pylock_indexes(
    tmp_path, monkeypatch, category, package
):
    monkeypatch.setenv("PIPENV_PIPFILE", str(tmp_path / "Pipfile"))
    configured_index = (tmp_path / "configured").as_uri()
    package_indexes = {name: (tmp_path / name).as_uri() for name in ("six", "attrs")}
    (tmp_path / "Pipfile").write_text(
        f'[[source]]\nname = "default"\nurl = "{configured_index}"\nverify_ssl = true\n'
        "[packages]\n[lint]\n[pipenv]\ninstall_search_all_sources = true\n"
        '[build-system]\nrequires = ["setuptools"]\n',
        encoding="utf-8",
    )
    pylock = PylockFile(
        tmp_path / "pylock.toml",
        {
            "lock-version": "1.0",
            "created-by": "test",
            "default-groups": ["default"],
            "dependency-groups": ["lint"],
            "packages": [
                {
                    "name": name,
                    "version": "1.0",
                    "index": package_indexes[name],
                    "marker": f"'{group}' in dependency_groups",
                }
                for name, group in [("six", "default"), ("attrs", "lint")]
            ],
        },
    )
    pylock.write()
    project = Project(chdir=False)
    project._environment = SimpleNamespace(is_satisfied=lambda dependency: False)
    seen = []
    build_sources = []

    def capture_install(project, ctx, dependencies, sources, procs, requirements_dir):
        seen.extend(sources)

    def capture_build_install(project, *, sources, **kwargs):
        build_sources.extend(sources)
        return []

    monkeypatch.setattr(install, "batch_install_iteration", capture_install)
    monkeypatch.setattr(install, "pip_install_deps", capture_build_install)
    ctx = RoutineContext.from_cli(categories=(category,), allow_global=True)
    install.do_install_dependencies(project, ctx, tmp_path)

    category_name = "default" if category == "packages" else category
    full_lock = project.lockfile.load_pylock()
    assert [source["url"] for source in build_sources] == [configured_index]
    assert [source["url"] for source in seen] == [
        configured_index,
        package_indexes[package],
    ]
    assert seen[1]["name"] == full_lock[category_name][package]["index"]


def test_from_lockfile_keeps_local_and_vcs_sources(tmp_path):
    pylock = _pylock_from_lockfile(tmp_path, LOCAL_ENTRIES)

    assert _package(pylock, "localpkg")["directory"] == {"path": "./localpkg"}
    assert _package(pylock, "editablepkg")["directory"] == {
        "path": "./editablepkg",
        "editable": True,
    }
    assert _package(pylock, "gitpkg")["vcs"] == {
        "type": "git",
        "url": "https://github.com/example/gitpkg.git",
        "commit-id": "4f2a9c1e7b3d5a8f0c6e2b9d1a7f3c5e8b0d2a4f",
    }
    assert "tool" not in _package(pylock, "gitpkg")
    # PEP 751 has no editable field for packages from a VCS.
    editable_vcs = _package(pylock, "editablegitpkg")
    assert "editable" not in editable_vcs["vcs"]
    assert editable_vcs["tool"] == {"pipenv": {"editable": True}}
    assert _package(pylock, "archivepkg")["archive"] == {
        "url": "https://example.com/archivepkg-1.0.tar.gz",
        "subdirectory": "packages/archivepkg",
        "hashes": {"sha256": "a" * 64},
    }
    # These packages don't come from the index, so they get no index or wheels
    for name in LOCAL_ENTRIES:
        assert "index" not in _package(pylock, name)
        assert "wheels" not in _package(pylock, name)


@pytest.mark.parametrize("name", list(LOCAL_ENTRIES))
def test_local_and_vcs_sources_round_trip_to_pipfile_lock(tmp_path, name):
    pylock = _pylock_from_lockfile(tmp_path, {name: LOCAL_ENTRIES[name]})
    pylock.write()

    lockfile = PylockFile.from_path(pylock.path).convert_to_pipenv_lockfile()

    expected = {
        key: value for key, value in LOCAL_ENTRIES[name].items() if key != "hashes"
    }
    entry = lockfile["default"][name]
    assert {key: value for key, value in entry.items() if key != "hashes"} == expected
    assert "version" not in entry


@pytest.mark.parametrize(
    "tool", ["pipenv = {editable = false}", 'pipenv = {editable = "yes"}', "other = {}"]
)
def test_convert_vcs_package_without_editable_flag(tmp_path, tool):
    path = tmp_path / "pylock.toml"
    path.write_text(
        """lock-version = "1.0"
created-by = "other"

[[packages]]
name = "gitpkg"
vcs = {type = "git", url = "https://example.com/gitpkg.git", commit-id = "abc"}

[packages.tool]
"""
        + tool
        + "\n",
        encoding="utf-8",
    )

    lockfile = PylockFile.from_path(path).convert_to_pipenv_lockfile()

    assert lockfile["default"]["gitpkg"] == {
        "git": "https://example.com/gitpkg.git",
        "ref": "abc",
    }


def test_convert_directory_package_from_another_tool(tmp_path):
    path = tmp_path / "pylock.toml"
    path.write_text(
        "lock-version = '1.0'\n"
        "created-by = 'test-tool'\n"
        "[[packages]]\n"
        "name = 'localpkg'\n"
        "version = '0.1.0'\n"
        "directory = { path = 'localpkg', editable = false }\n"
    )

    lockfile = PylockFile.from_path(path).convert_to_pipenv_lockfile()

    # A bare relative path would be read as a package name, so it gets "./"
    assert lockfile["default"]["localpkg"] == {"path": "./localpkg"}


def test_convert_relative_vcs_path_from_another_tool(tmp_path, monkeypatch):
    manifest_dir = tmp_path / "manifest"
    manifest_dir.mkdir()
    repository = manifest_dir / "local repo"
    repository.mkdir()
    commit_id = "4f2a9c1e7b3d5a8f0c6e2b9d1a7f3c5e8b0d2a4f"
    path = manifest_dir / "pylock.toml"
    path.write_text(
        "lock-version = '1.0'\n"
        "created-by = 'test-tool'\n"
        "[[packages]]\n"
        "name = 'gitpkg'\n"
        "[packages.vcs]\n"
        "type = 'git'\n"
        "path = 'local repo'\n"
        f"commit-id = '{commit_id}'\n"
        "subdirectory = 'packages/gitpkg'\n",
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)

    lockfile = PylockFile.from_path(path).convert_to_pipenv_lockfile()

    assert lockfile["default"]["gitpkg"] == {
        "git": repository.resolve().as_uri(),
        "ref": commit_id,
        "subdirectory": "packages/gitpkg",
    }


@pytest.fixture
def index_project(tmp_path, monkeypatch):
    monkeypatch.delenv("PIPENV_PYPI_MIRROR", raising=False)
    monkeypatch.setenv("PIPENV_PIPFILE", str(tmp_path / "Pipfile"))
    (tmp_path / "Pipfile").write_text(
        '[[source]]\nname = "pypi"\nurl = "https://pypi.org/simple"\nverify_ssl = true\n'
        '[[source]]\nname = "private"\nurl = "https://private.example:8443/simple"\n'
        "verify_ssl = true\n"
    )
    return Project(chdir=False)


def test_get_source_list_does_not_duplicate_sources(index_project):
    extra = "https://extra.example/simple"
    sources = get_source_list(
        index_project,
        index="pypi",
        extra_indexes=["private", "https://private.example:8443/simple", extra, extra],
    )
    assert [s["url"] for s in sources] == [
        "https://pypi.org/simple",
        "https://private.example:8443/simple",
        extra,
    ]


@pytest.mark.parametrize("trusted", ["private.example", "private.example:8443"])
def test_trust_configured_source_without_mutating_it(index_project, trusted):
    base = index_project.sources.all
    for index in ("private", base[1], base[1]["url"]):
        assert get_project_index(index_project, index, [trusted])["verify_ssl"] is False

    sources = get_source_list(
        index_project, lockfile_sources=base, trusted_hosts=[trusted]
    )
    assert sources[1]["verify_ssl"] is False
    assert base[1]["verify_ssl"] is True
    assert sources[0]["verify_ssl"] is True


@pytest.mark.parametrize("option", ["index", "extra_indexes"])
def test_trust_only_requested_port(index_project, option):
    url = "https://private.example:9443/simple"
    sources = get_source_list(
        index_project, trusted_hosts=["private.example:9443"], **{option: url}
    )
    assert sources[1]["verify_ssl"] is True
    assert sources[2]["verify_ssl"] is False
    assert prepare_pip_source_args(sources)[-2:] == [
        "--trusted-host",
        "private.example:9443",
    ]


def test_mirror_deduplication_and_trust_use_final_url(index_project):
    mirror = "https://mirror.example/simple"
    sources = get_source_list(
        index_project,
        pypi_mirror=mirror,
        extra_indexes=[mirror],
        trusted_hosts=["pypi.org"],
    )
    assert [s["url"] for s in sources] == [mirror, "https://private.example:8443/simple"]
    assert sources[0]["name"] == "pypi"
    assert sources[0]["verify_ssl"] is True

    trusted = get_source_list(
        index_project, pypi_mirror=mirror, trusted_hosts=["mirror.example"]
    )
    assert trusted[0]["verify_ssl"] is False


@pytest.mark.parametrize("search_all", [True, False])
def test_install_routes_after_mirror_collision(
    index_project, tmp_path, monkeypatch, search_all
):
    mirror = "https://private.example:8443/simple"
    if search_all:
        with (tmp_path / "Pipfile").open("a") as pipfile:
            pipfile.write("[pipenv]\ninstall_search_all_sources = true\n")
    monkeypatch.setenv("PIP_TRUSTED_HOSTS", "private.example:8443")
    index_project._environment = SimpleNamespace(is_satisfied=lambda dep: False)
    seen = []

    def capture(project, ctx, dependencies, sources, procs, requirements_dir):
        seen.extend(sources)

    monkeypatch.setattr(install, "batch_install_iteration", capture)
    install.batch_install(
        index_project,
        RoutineContext.from_cli(allow_global=True, skip_lock=True, pypi_mirror=mirror),
        [(SimpleNamespace(name="six", markers=None), "six")],
        {"six": {"index": "private"}},
        [],
        tmp_path,
    )
    expected_name = "pypi" if search_all else "private"
    assert seen == [{"name": expected_name, "url": mirror, "verify_ssl": False}]
