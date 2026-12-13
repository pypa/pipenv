import json

import pytest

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
}


def _pylock_from_lockfile(tmp_path, default):
    lockfile_path = tmp_path / "Pipfile.lock"
    lockfile_path.write_text(
        json.dumps(
            {
                "_meta": {
                    "sources": [
                        {"name": "pypi", "url": "https://pypi.org/simple", "verify_ssl": True}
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
        {"name": "custom", "url": "https://mirror.example.com/simple", "verify_ssl": True},
        {"name": "private", "url": "https://${INDEX_HOST}/simple", "verify_ssl": False},
    ]
    standalone_index = "https://standalone.example.com/simple/"
    pylock = PylockFile(tmp_path / "pylock.toml", {
        "packages": [
            {"name": "privatepkg", "version": "1.0", "index": sources[1]["url"] + "/"},
            {"name": "standalonepkg", "version": "2.0", "index": standalone_index},
        ],
    })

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

    expected = {key: value for key, value in LOCAL_ENTRIES[name].items() if key != "hashes"}
    entry = lockfile["default"][name]
    assert {key: value for key, value in entry.items() if key != "hashes"} == expected
    assert "version" not in entry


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
