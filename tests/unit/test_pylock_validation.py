import sys

import pytest

from pipenv.utils.pylock import PylockFile, PylockFormatError


def _pylock(**overrides):
    data = {
        "lock-version": "1.0",
        "created-by": "test-tool",
        "packages": [],
    }
    data.update(overrides)
    return data


def _indexed_package(**overrides):
    package = {
        "name": "demo",
        "version": "1.0",
        "index": "https://pypi.org/simple/",
        "wheels": [
            {
                "name": "demo-1.0-py3-none-any.whl",
                "url": "https://example.org/demo-1.0-py3-none-any.whl",
                "hashes": {"sha256": "abc"},
            }
        ],
    }
    package.update(overrides)
    return package


def _errors(tmp_path, data):
    pylock = PylockFile(tmp_path / "pylock.toml", data)
    return pylock.validation_errors()


@pytest.mark.parametrize(
    "package",
    [
        _indexed_package(),
        {
            "name": "vcs-demo",
            "vcs": {
                "type": "git",
                "url": "https://example.org/demo.git",
                "commit-id": "abc123",
            },
        },
        {"name": "directory-demo", "directory": {"path": "./demo"}},
        {
            "name": "archive-demo",
            "archive": {
                "url": "https://example.org/demo.tar.gz",
                "hashes": {"sha256": "abc"},
            },
        },
        {
            "name": "sdist-demo",
            "sdist": {
                "url": "https://example.org/demo.tar.gz",
                "hashes": {"sha256": "abc"},
            },
        },
    ],
)
def test_validate_accepts_valid_packages(tmp_path, package):
    PylockFile(tmp_path / "pylock.toml", _pylock(packages=[package])).validate()


def test_validate_rejects_mutually_exclusive_direct_sources(tmp_path):
    package = {
        "name": "demo",
        "vcs": {
            "type": "git",
            "url": "https://example.org/demo.git",
            "commit-id": "abc123",
        },
        "directory": {"path": "./demo"},
    }
    errors = _errors(tmp_path, _pylock(packages=[package]))
    assert errors == [
        "packages[0] (demo): vcs, directory, and archive are mutually exclusive"
    ]


@pytest.mark.parametrize(
    "direct_field,direct_value,dist_field,dist_value",
    [
        (
            "directory",
            {"path": "./demo"},
            "wheels",
            [
                {
                    "name": "demo-1.0-py3-none-any.whl",
                    "url": "https://example.org/demo-1.0-py3-none-any.whl",
                    "hashes": {"sha256": "abc"},
                }
            ],
        ),
        (
            "vcs",
            {
                "type": "git",
                "url": "https://example.org/demo.git",
                "commit-id": "abc123",
            },
            "sdist",
            {
                "url": "https://example.org/demo-1.0.tar.gz",
                "hashes": {"sha256": "abc"},
            },
        ),
    ],
)
def test_validate_rejects_direct_source_with_distributions(
    tmp_path, direct_field, direct_value, dist_field, dist_value
):
    package = {"name": "demo", direct_field: direct_value, dist_field: dist_value}
    errors = _errors(tmp_path, _pylock(packages=[package]))
    assert errors == [
        (
            "packages[0] (demo): vcs, directory, and archive cannot be "
            "combined with wheels or sdist"
        )
    ]


def test_validate_rejects_indexed_package_without_distributions(tmp_path):
    package = {
        "name": "demo",
        "version": "1.0",
        "index": "https://pypi.org/simple/",
    }
    errors = _errors(tmp_path, _pylock(packages=[package]))
    assert errors == [
        "packages[0] (demo): packages with an index must include wheels and/or sdist"
    ]


@pytest.mark.parametrize(
    "package,expected",
    [
        (
            {
                "name": "demo",
                "vcs": {"type": "git", "url": "https://example.org/demo.git"},
            },
            "packages[0] (demo): vcs.commit-id is required",
        ),
        (
            {
                "name": "demo",
                "vcs": {
                    "type": "git",
                    "url": "https://example.org/demo.git",
                    "commit-id": "",
                },
            },
            "packages[0] (demo): vcs.commit-id is required",
        ),
    ],
)
def test_validate_requires_vcs_commit_id(tmp_path, package, expected):
    errors = _errors(tmp_path, _pylock(packages=[package]))
    assert errors == [expected]


@pytest.mark.parametrize(
    "package,expected",
    [
        (
            {
                "name": "demo",
                "version": "1.0",
                "directory": {"path": "./demo"},
            },
            "packages[0] (demo): version must not be set for directory entries",
        ),
        (
            {
                "name": "demo",
                "archive": {"url": "https://example.org/demo.tar.gz"},
            },
            "packages[0] (demo): archive must include at least one hash",
        ),
        (
            {
                "name": "demo",
                "sdist": {"url": "https://example.org/demo.tar.gz", "hashes": {}},
            },
            "packages[0] (demo): sdist must include at least one hash",
        ),
        (
            {
                "name": "demo",
                "wheels": [{"url": "https://example.org/demo-1.0.whl"}],
            },
            "packages[0] (demo): wheels[0] must include at least one hash",
        ),
    ],
)
def test_validate_requires_hashes_and_forbids_directory_version(
    tmp_path, package, expected
):
    errors = _errors(tmp_path, _pylock(packages=[package]))
    assert errors == [expected]


@pytest.mark.parametrize(
    "key", ["environments", "extras", "dependency-groups", "default-groups"]
)
@pytest.mark.parametrize(
    "value, problem",
    [
        ("docs", " must be an array of strings"),
        (["docs", 42], "[1] must be a string"),
    ],
    ids=["scalar", "non-string-item"],
)
def test_validate_rejects_invalid_string_arrays(tmp_path, key, value, problem):
    assert _errors(tmp_path, _pylock(**{key: value})) == [f"{key}{problem}"]


def test_validate_accepts_string_arrays(tmp_path):
    data = _pylock(
        **{
            "environments": ["sys_platform == 'linux'"],
            "extras": [],
            "dependency-groups": ["dev", "docs"],
            "default-groups": ["default"],
        }
    )
    assert _errors(tmp_path, data) == []


def test_validate_rejects_default_groups_repeated_in_dependency_groups(tmp_path):
    data = _pylock(
        **{
            "dependency-groups": ["dev", "docs"],
            "default-groups": ["docs", "default"],
        }
    )
    errors = _errors(tmp_path, data)
    assert errors == ["default-groups must not repeat dependency-groups entries: 'docs'"]


@pytest.mark.parametrize("lock_version", ["2.0", "1", "not-a-version"])
def test_validate_rejects_invalid_lock_version(tmp_path, lock_version):
    errors = _errors(tmp_path, _pylock(**{"lock-version": lock_version}))
    assert errors == [
        f"Unsupported or invalid lock-version {lock_version!r}; expected '1.0'"
    ]


def test_validate_reports_every_violation_with_package_index(tmp_path):
    packages = [
        {"name": "indexed", "version": "1.0", "index": "https://pypi.org/simple/"},
        {
            "name": "git-demo",
            "vcs": {"type": "git", "url": "https://example.org/demo.git"},
        },
    ]
    errors = _errors(tmp_path, _pylock(packages=packages))
    assert len(errors) == 2
    assert "packages[0]" in errors[0]
    assert "packages[1]" in errors[1]
    assert "must include wheels and/or sdist" in errors[0]
    assert "vcs.commit-id is required" in errors[1]


def test_validate_raises_format_error_listing_violations(tmp_path):
    package = {"name": "demo", "index": "https://pypi.org/simple/"}
    pylock = PylockFile(tmp_path / "pylock.toml", _pylock(packages=[package]))
    with pytest.raises(PylockFormatError) as excinfo:
        pylock.validate()
    assert "packages[0] (demo): packages with an index" in str(excinfo.value)


def test_cli_validate_rejects_invalid_groups_before_printing_success(
    tmp_path, monkeypatch, capsys
):
    from pipenv.cli.command import cli

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "argv", ["pipenv", "pylock", "--validate"])
    (tmp_path / "Pipfile").write_text("[packages]\n")
    (tmp_path / "pylock.toml").write_text(
        "lock-version = '1.0'\n"
        "created-by = 'test-tool'\n"
        "dependency-groups = ['dev', 42]\n"
        "default-groups = [false, 'default']\n"
        "packages = []\n"
    )

    with pytest.raises(SystemExit) as excinfo:
        cli()

    assert excinfo.value.code == 1
    captured = capsys.readouterr()
    assert "Valid pylock.toml" not in captured.out
    assert "dependency-groups[1] must be a string" in captured.err
    assert "default-groups[0] must be a string" in captured.err


def test_cli_validate_exits_nonzero_and_lists_every_problem(
    tmp_path, monkeypatch, capsys
):
    from pipenv.cli.command import cli

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "argv", ["pipenv", "pylock", "--validate"])
    (tmp_path / "Pipfile").write_text("[packages]\n")
    (tmp_path / "pylock.toml").write_text(
        "lock-version = '1.0'\n"
        "created-by = 'test-tool'\n"
        "[[packages]]\n"
        "name = 'indexed'\n"
        "index = 'https://pypi.org/simple/'\n"
        "[[packages]]\n"
        "name = 'git-demo'\n"
        "vcs = { type = 'git', url = 'https://example.org/demo.git' }\n"
    )

    with pytest.raises(SystemExit) as excinfo:
        cli()

    assert excinfo.value.code == 1
    captured = capsys.readouterr()
    output = captured.out + captured.err
    assert "packages[0] (indexed): packages with an index" in output
    assert "packages[1] (git-demo): vcs.commit-id is required" in output


def test_validate_rejects_non_string_requires_python(tmp_path):
    # ``requires-python = 3.11`` parses as a float; validation must reject
    # it instead of letting check_environment crash with a TypeError.
    errors = _errors(tmp_path, _pylock(**{"requires-python": 3.11}))
    assert errors == ["requires-python must be a string"]


@pytest.mark.parametrize(
    "field,value",
    [
        ("version", 2),
        ("marker", 123),
        ("requires-python", 3.11),
        ("index", 123),
    ],
)
def test_validate_rejects_non_string_package_fields(tmp_path, field, value):
    package = _indexed_package(**{field: value})
    errors = _errors(tmp_path, _pylock(packages=[package]))
    assert errors == [f"packages[0] (demo): {field} must be a string"]


@pytest.mark.parametrize(
    "package,expected",
    [
        (
            {
                "name": "demo",
                "vcs": {
                    "type": 1,
                    "url": "https://example.org/demo.git",
                    "commit-id": "abc",
                },
            },
            "packages[0] (demo): vcs.type must be a string",
        ),
        (
            {
                "name": "demo",
                "vcs": {"type": "git", "url": 1, "commit-id": "abc"},
            },
            "packages[0] (demo): vcs.url must be a string",
        ),
        (
            {
                "name": "demo",
                "vcs": {
                    "type": "git",
                    "url": "https://example.org/demo.git",
                    "commit-id": "abc",
                    "subdirectory": 1,
                },
            },
            "packages[0] (demo): vcs.subdirectory must be a string",
        ),
        (
            {"name": "demo", "directory": {"path": 1}},
            "packages[0] (demo): directory.path must be a string",
        ),
        (
            {
                "name": "demo",
                "vcs": {"type": "git", "path": 42, "commit-id": "abc"},
            },
            "packages[0] (demo): vcs.path must be a string",
        ),
        (
            {
                "name": "demo",
                "archive": {"path": 42, "hashes": {"sha256": "abc"}},
            },
            "packages[0] (demo): archive.path must be a string",
        ),
        (
            {
                "name": "demo",
                "sdist": {"path": 42, "hashes": {"sha256": "abc"}},
            },
            "packages[0] (demo): sdist.path must be a string",
        ),
        (
            _indexed_package(wheels=[{"path": 42, "hashes": {"sha256": "abc"}}]),
            "packages[0] (demo): wheels[0].path must be a string",
        ),
        (
            {
                "name": "demo",
                "archive": {"url": 1, "hashes": {"sha256": "abc"}},
            },
            "packages[0] (demo): archive.url must be a string",
        ),
        (
            {
                "name": "demo",
                "sdist": {
                    "name": 1,
                    "url": "https://example.org/demo.tar.gz",
                    "hashes": {"sha256": "abc"},
                },
            },
            "packages[0] (demo): sdist.name must be a string",
        ),
        (
            _indexed_package(
                wheels=[
                    {
                        "name": "demo-1.0-py3-none-any.whl",
                        "url": 1,
                        "hashes": {"sha256": "abc"},
                    }
                ]
            ),
            "packages[0] (demo): wheels[0].url must be a string",
        ),
        (
            {
                "name": "demo",
                "sdist": {
                    "url": "https://example.org/demo.tar.gz",
                    "hashes": {"sha256": 1},
                },
            },
            "packages[0] (demo): sdist.hashes.sha256 must be a string",
        ),
    ],
)
def test_validate_rejects_non_string_nested_package_fields(tmp_path, package, expected):
    errors = _errors(tmp_path, _pylock(packages=[package]))
    assert errors == [expected]


@pytest.mark.parametrize(
    "overrides,match",
    [
        ({"requires-python": 3.11}, "requires-python must be a string"),
        ({"environments": [312]}, r"environments\[0\] must be a string"),
        ({"environments": "python_version > '3'"}, "environments must be an array"),
        ({"default-groups": 1}, "default-groups must be an array of strings"),
        ({"default-groups": [{}]}, r"default-groups\[0\] must be a string"),
        (
            {"packages": [_indexed_package(**{"requires-python": 3.11})]},
            "requires-python must be a string",
        ),
        (
            {"packages": [_indexed_package(marker=123)]},
            "marker must be a string",
        ),
        (
            {"packages": [_indexed_package(name=123)]},
            "package name must be a string",
        ),
    ],
)
def test_check_environment_rejects_non_string_fields(tmp_path, overrides, match):
    # Install/sync call check_environment() without validating first, so
    # malformed values must raise PylockFormatError there, not TypeError.
    pylock = PylockFile(tmp_path / "pylock.toml", _pylock(**overrides))
    with pytest.raises(PylockFormatError, match=match):
        pylock.check_environment()


@pytest.mark.parametrize(
    "package,expected",
    [
        (
            {"name": "demo", "vcs": {"commit-id": "abc"}},
            [
                "packages[0] (demo): vcs.type is required",
                "packages[0] (demo): vcs.url or vcs.path is required",
            ],
        ),
        (
            {
                "name": "demo",
                "vcs": {
                    "type": "",
                    "url": "https://example.org/demo.git",
                    "commit-id": "abc",
                },
            },
            ["packages[0] (demo): vcs.type is required"],
        ),
        (
            {"name": "demo", "directory": {}},
            ["packages[0] (demo): directory.path is required"],
        ),
        (
            {"name": "demo", "directory": {"path": "./demo", "editable": "false"}},
            ["packages[0] (demo): directory.editable must be a boolean"],
        ),
        (
            {"name": "demo", "archive": {"hashes": {"sha256": "abc"}}},
            ["packages[0] (demo): archive.url or archive.path is required"],
        ),
        (
            {
                "name": "demo",
                "archive": {"url": "https://example.org/demo.tar.gz", "hashes": 1},
            },
            ["packages[0] (demo): archive.hashes must be a table"],
        ),
        (
            _indexed_package(
                wheels=[
                    {
                        "name": "demo-1.0-py3-none-any.whl",
                        "url": "https://example.org/demo-1.0-py3-none-any.whl",
                        "hashes": "sha256:abc",
                    }
                ]
            ),
            ["packages[0] (demo): wheels[0].hashes must be a table"],
        ),
    ],
)
def test_validate_requires_source_location_fields(tmp_path, package, expected):
    errors = _errors(tmp_path, _pylock(packages=[package]))
    assert errors == expected


@pytest.mark.parametrize(
    "package,match",
    [
        ({"name": "demo", "vcs": {"commit-id": "abc"}}, "vcs.type is required"),
        (
            {"name": "demo", "vcs": {"type": "git", "commit-id": "abc"}},
            r"vcs\.url or vcs\.path is required",
        ),
        ({"name": "demo", "directory": {}}, r"directory\.path is required"),
        (
            {"name": "demo", "directory": {"path": "./demo", "editable": "false"}},
            r"directory\.editable must be a boolean",
        ),
        (
            {"name": "demo", "archive": {"hashes": {"sha256": "abc"}}},
            r"archive\.url or archive\.path is required",
        ),
    ],
)
def test_convert_rejects_missing_source_location_fields(tmp_path, package, match):
    # Install/sync convert without validating first, so a missing source
    # location must raise PylockFormatError there, not KeyError.
    pylock = PylockFile(tmp_path / "pylock.toml", _pylock(packages=[package]))
    with pytest.raises(PylockFormatError, match=match):
        pylock.convert_to_pipenv_lockfile()


@pytest.mark.parametrize(
    "package,match",
    [
        (
            _indexed_package(
                wheels=[],
                sdist={
                    "name": "demo-1.0.tar.gz",
                    "url": "https://example.org/demo-1.0.tar.gz",
                    "hashes": 1,
                },
            ),
            r"sdist\.hashes must be a table",
        ),
        (
            _indexed_package(
                wheels=[
                    {
                        "name": "demo-1.0-py3-none-any.whl",
                        "url": "https://example.org/demo-1.0-py3-none-any.whl",
                        "hashes": "sha256:abc",
                    }
                ]
            ),
            r"wheels\[0\]\.hashes must be a table",
        ),
        (
            _indexed_package(
                wheels=[
                    {
                        "name": "demo-1.0-py3-none-any.whl",
                        "url": "https://example.org/demo-1.0-py3-none-any.whl",
                        "hashes": [],
                    }
                ]
            ),
            r"wheels\[0\]\.hashes must be a table",
        ),
    ],
)
def test_convert_rejects_non_table_wheel_and_sdist_hashes(tmp_path, package, match):
    # Direct conversion (no prior validation) must not crash with
    # TypeError or silently drop a malformed hashes value.
    pylock = PylockFile(tmp_path / "pylock.toml", _pylock(packages=[package]))
    with pytest.raises(PylockFormatError, match=match):
        pylock.convert_to_pipenv_lockfile()


@pytest.mark.parametrize(
    "package,match",
    [
        (_indexed_package(wheels=[1]), r"wheels\[0\] must be a table"),
        (_indexed_package(wheels=[], sdist=1), r"sdist must be a table"),
    ],
)
def test_convert_rejects_non_table_wheel_and_sdist_entries(tmp_path, package, match):
    # Direct conversion must not silently accept a non-table
    # distribution entry as if its hashes were absent.
    pylock = PylockFile(tmp_path / "pylock.toml", _pylock(packages=[package]))
    with pytest.raises(PylockFormatError, match=match):
        pylock.convert_to_pipenv_lockfile()


def test_convert_archive_empty_url_falls_back_to_path(tmp_path):
    package = {
        "name": "demo",
        "archive": {"url": "", "path": "demo.zip", "hashes": {"sha256": "abc"}},
    }
    pylock = PylockFile(tmp_path / "pylock.toml", _pylock(packages=[package]))
    lockfile = pylock.convert_to_pipenv_lockfile()
    assert lockfile["default"]["demo"] == {
        "path": "./demo.zip",
        "hashes": ["sha256:abc"],
    }


def test_convert_archive_and_tool_hashes_both_survive(tmp_path):
    # ``archive.hashes`` lands in the entry via the source mapping and
    # ``tool.pipenv.hashes`` is collected separately; assigning the
    # collected list must not overwrite the archive hashes.
    package = {
        "name": "demo",
        "archive": {"path": "demo.zip", "hashes": {"sha256": "abc"}},
        "tool": {"pipenv": {"hashes": ["sha512:def"]}},
    }
    pylock = PylockFile(tmp_path / "pylock.toml", _pylock(packages=[package]))
    lockfile = pylock.convert_to_pipenv_lockfile()
    assert lockfile["default"]["demo"] == {
        "path": "./demo.zip",
        "hashes": ["sha256:abc", "sha512:def"],
    }
    # A hash present in both places is deduplicated, not doubled.
    package["tool"]["pipenv"]["hashes"].append("sha256:abc")
    pylock = PylockFile(tmp_path / "pylock.toml", _pylock(packages=[package]))
    lockfile = pylock.convert_to_pipenv_lockfile()
    assert lockfile["default"]["demo"]["hashes"] == ["sha256:abc", "sha512:def"]


@pytest.mark.parametrize(
    "sources,expected",
    [
        (
            "https://pypi.org/simple",
            ["sources must be an array of tables"],
        ),
        (
            {"name": "pypi", "url": "https://pypi.org/simple"},
            ["sources must be an array of tables"],
        ),
        (
            ["https://pypi.org/simple"],
            ["sources[0] must be a table"],
        ),
        (
            [{"name": 1, "url": "https://pypi.org/simple"}],
            ["sources[0].name must be a string"],
        ),
        (
            [{"name": "pypi", "url": 123}],
            ["sources[0].url must be a string"],
        ),
        (
            [{"name": "demo"}],
            ["sources[0].url is required"],
        ),
        (
            [{"url": "https://pypi.org/simple"}],
            ["sources[0].name is required"],
        ),
        (
            [{"name": "", "url": "https://pypi.org/simple"}],
            ["sources[0].name is required"],
        ),
        (
            [{"name": "demo", "url": ""}],
            ["sources[0].url is required"],
        ),
        (
            [{"name": "demo", "url": "https://[bad/simple"}],
            ["sources[0].url is not a valid URL"],
        ),
    ],
)
def test_validate_rejects_malformed_sources(tmp_path, sources, expected):
    errors = _errors(tmp_path, _pylock(sources=sources, packages=[_indexed_package()]))
    assert errors == expected


@pytest.mark.parametrize(
    "sources,match",
    [
        ("https://pypi.org/simple", "sources must be an array of tables"),
        (
            {"name": "pypi", "url": "https://pypi.org/simple"},
            "sources must be an array of tables",
        ),
        (["https://pypi.org/simple"], r"sources\[0\] must be a table"),
        (
            [{"name": ["pypi"], "url": "https://pypi.org/simple"}],
            r"sources\[0\]\.name must be a string",
        ),
        (
            [{"name": "pypi", "url": 123}],
            r"sources\[0\]\.url must be a string",
        ),
        ([{"name": "demo"}], r"sources\[0\]\.url is required"),
        ([{"url": "https://pypi.org/simple"}], r"sources\[0\]\.name is required"),
        (
            [{"name": "", "url": "https://pypi.org/simple"}],
            r"sources\[0\]\.name is required",
        ),
        ([{"name": "demo", "url": ""}], r"sources\[0\]\.url is required"),
        (
            [{"name": "demo", "url": "https://[bad/simple"}],
            r"sources\[0\]\.url is not a valid URL",
        ),
    ],
)
def test_convert_rejects_malformed_sources(tmp_path, sources, match):
    # Direct conversion must not split a string ``sources`` value into
    # per-character sources, a table into its keys, or crash on a
    # non-string name/url.
    pylock = PylockFile(
        tmp_path / "pylock.toml",
        _pylock(sources=sources, packages=[_indexed_package()]),
    )
    with pytest.raises(PylockFormatError, match=match):
        pylock.convert_to_pipenv_lockfile()


@pytest.mark.parametrize("index", [123, ["https://pypi.org/simple/"]])
def test_convert_rejects_non_string_package_index(tmp_path, index):
    pylock = PylockFile(
        tmp_path / "pylock.toml",
        _pylock(packages=[_indexed_package(index=index)]),
    )
    with pytest.raises(PylockFormatError, match="index must be a string"):
        pylock.convert_to_pipenv_lockfile()


def test_validate_and_convert_reject_malformed_package_index_url(tmp_path):
    # The URL may carry credentials, so neither path may echo it.
    index = "https://user:secret@[bad/simple"
    data = _pylock(packages=[_indexed_package(index=index)])
    errors = _errors(tmp_path, data)
    assert errors == ["packages[0] (demo): index is not a valid URL"]
    assert "secret" not in errors[0]

    pylock = PylockFile(tmp_path / "pylock.toml", data)
    with pytest.raises(PylockFormatError, match="index is not a valid URL") as excinfo:
        pylock.convert_to_pipenv_lockfile()
    assert "secret" not in str(excinfo.value)


def test_omitted_and_empty_sources_stay_valid(tmp_path):
    assert _errors(tmp_path, _pylock(packages=[_indexed_package()])) == []
    assert _errors(tmp_path, _pylock(sources=[], packages=[_indexed_package()])) == []
    pylock = PylockFile(tmp_path / "pylock.toml", _pylock(sources=[], packages=[]))
    assert pylock.convert_to_pipenv_lockfile()["_meta"]["sources"] == []


@pytest.mark.parametrize(
    "tool,expected",
    [
        ("pipenv", ["packages[0] (demo): tool must be a table"]),
        ({"pipenv": "hashes"}, ["packages[0] (demo): tool.pipenv must be a table"]),
        (
            {"pipenv": {"hashes": "sha256:abc"}},
            ["packages[0] (demo): tool.pipenv.hashes must be an array of strings"],
        ),
        (
            {"pipenv": {"hashes": 42}},
            ["packages[0] (demo): tool.pipenv.hashes must be an array of strings"],
        ),
        (
            {"pipenv": {"hashes": ["sha256:abc", 42]}},
            ["packages[0] (demo): tool.pipenv.hashes[1] must be a string"],
        ),
        (
            {"pipenv": {"hashes": [["sha256:abc"]]}},
            ["packages[0] (demo): tool.pipenv.hashes[0] must be a string"],
        ),
    ],
)
def test_validate_rejects_malformed_package_tool_hashes(tmp_path, tool, expected):
    # ``tool.pipenv.hashes`` is the pipenv extension conversion merges
    # into the Pipfile.lock hash list, so a malformed value must be
    # reported here instead of corrupting that list during conversion.
    errors = _errors(tmp_path, _pylock(packages=[_indexed_package(tool=tool)]))
    assert errors == expected


@pytest.mark.parametrize(
    "tool,match",
    [
        ("pipenv", "tool must be a table"),
        ({"pipenv": "hashes"}, r"tool\.pipenv must be a table"),
        (
            {"pipenv": {"hashes": "sha256:abc"}},
            r"tool\.pipenv\.hashes must be an array of strings",
        ),
        (
            {"pipenv": {"hashes": 42}},
            r"tool\.pipenv\.hashes must be an array of strings",
        ),
        (
            {"pipenv": {"hashes": ["sha256:abc", 42]}},
            r"tool\.pipenv\.hashes\[1\] must be a string",
        ),
        (
            {"pipenv": {"hashes": [["sha256:abc"]]}},
            r"tool\.pipenv\.hashes\[0\] must be a string",
        ),
    ],
)
def test_convert_rejects_malformed_package_tool_hashes(tmp_path, tool, match):
    # Direct conversion must not split a string ``hashes`` value into
    # per-character hashes or crash on a non-table tool value.
    pylock = PylockFile(
        tmp_path / "pylock.toml", _pylock(packages=[_indexed_package(tool=tool)])
    )
    with pytest.raises(PylockFormatError, match=match):
        pylock.convert_to_pipenv_lockfile()


def test_valid_package_tool_hashes_stay_valid(tmp_path):
    for tool in (
        {"pipenv": {"hashes": []}},
        {"pipenv": {"hashes": ["sha256:def"], "other": True}},
        {"other-tool": {"hashes": "not pipenv's to check"}},
    ):
        data = _pylock(packages=[_indexed_package(tool=tool)])
        assert _errors(tmp_path, data) == []
    pylock = PylockFile(
        tmp_path / "pylock.toml",
        _pylock(packages=[_indexed_package(tool={"pipenv": {"hashes": ["sha256:def"]}})]),
    )
    converted = pylock.convert_to_pipenv_lockfile()
    assert converted["default"]["demo"]["hashes"] == ["sha256:abc", "sha256:def"]


@pytest.mark.parametrize(
    "overrides,match",
    [
        ({"packages": "demo"}, "packages must be an array of tables"),
        ({"packages": [1]}, r"packages\[0\]: package entry must be a table"),
        ({"requires-python": 1}, "requires-python must be a string"),
        ({"extras": "test"}, "extras must be an array of strings"),
        ({"dependency-groups": 1}, "dependency-groups must be an array of strings"),
        ({"default-groups": ["dev", 1]}, r"default-groups\[1\] must be a string"),
    ],
)
def test_convert_rejects_malformed_top_level_fields(tmp_path, overrides, match):
    # Direct conversion consumes these fields without validating first,
    # so a malformed value must raise PylockFormatError instead of
    # crashing or being split into per-character entries.
    data = _pylock(packages=[_indexed_package()])
    data.update(overrides)
    pylock = PylockFile(tmp_path / "pylock.toml", data)
    with pytest.raises(PylockFormatError, match=match):
        pylock.convert_to_pipenv_lockfile()


@pytest.mark.parametrize(
    "package,match",
    [
        (_indexed_package(name=1), r"packages\[0\]: name is required"),
        (_indexed_package(name=""), r"packages\[0\]: name is required"),
        (
            {key: value for key, value in _indexed_package().items() if key != "name"},
            r"packages\[0\]: name is required",
        ),
        (
            _indexed_package(version=1),
            r"packages\[0\] \(demo\): version must be a string",
        ),
        (_indexed_package(marker=1), r"packages\[0\] \(demo\): marker must be a string"),
        (
            _indexed_package(wheels=1),
            r"packages\[0\] \(demo\): wheels must be an array of tables",
        ),
        (
            _indexed_package(wheels=[{"name": "demo.whl", "hashes": {"sha256": 1}}]),
            r"wheels\[0\]\.hashes\.sha256 must be a string",
        ),
        (
            _indexed_package(
                wheels=[],
                sdist={"name": "demo.tar.gz", "hashes": {"sha256": 1}},
            ),
            r"sdist\.hashes\.sha256 must be a string",
        ),
        (
            {"name": "demo", "archive": {"path": "demo.zip", "hashes": {"sha256": 1}}},
            r"archive\.hashes\.sha256 must be a string",
        ),
    ],
)
def test_convert_rejects_malformed_package_fields(tmp_path, package, match):
    # The same shapes validation reports must not crash conversion with
    # TypeError/AttributeError, silently drop the package, or be
    # stringified into the Pipfile.lock entry (``==1``, ``sha256:1``).
    pylock = PylockFile(tmp_path / "pylock.toml", _pylock(packages=[package]))
    with pytest.raises(PylockFormatError, match=match):
        pylock.convert_to_pipenv_lockfile()


def test_convert_treats_none_package_fields_as_absent(tmp_path):
    # Validation treats a None field as absent; conversion must accept
    # the same shapes instead of crashing or writing ``==None``.
    package = _indexed_package(version=None, marker=None, sdist=None, archive=None)
    pylock = PylockFile(tmp_path / "pylock.toml", _pylock(packages=[package]))
    assert pylock.validation_errors() == []
    converted = pylock.convert_to_pipenv_lockfile()
    assert converted["default"]["demo"] == {
        "version": "*",
        "hashes": ["sha256:abc"],
        "index": "pypi",
    }
    package = {
        "name": "demo",
        "version": "1.0",
        "wheels": None,
        "vcs": None,
        "directory": None,
        "sdist": {"name": "demo.tar.gz", "hashes": {"sha256": "abc"}},
    }
    pylock = PylockFile(tmp_path / "pylock.toml", _pylock(packages=[package]))
    assert pylock.validation_errors() == []
    converted = pylock.convert_to_pipenv_lockfile()
    assert converted["default"]["demo"]["hashes"] == ["sha256:abc"]


@pytest.mark.parametrize(
    "package,match",
    [
        (
            {
                "name": "demo",
                "vcs": {
                    "type": "git",
                    "url": "https://example.org/demo.git",
                    "commit-id": 123,
                },
            },
            r"vcs\.commit-id must be a string",
        ),
        (
            {
                "name": "demo",
                "directory": {"path": "./demo", "subdirectory": 123},
            },
            r"directory\.subdirectory must be a string",
        ),
        (
            {
                "name": "demo",
                "archive": {
                    "path": "demo.zip",
                    "subdirectory": 123,
                    "hashes": {"sha256": "abc"},
                },
            },
            r"archive\.subdirectory must be a string",
        ),
    ],
)
def test_convert_rejects_non_string_nested_source_fields(tmp_path, package, match):
    # Conversion copies commit-id/subdirectory into the entry, so a
    # numeric value must be rejected instead of preserved as-is.
    pylock = PylockFile(tmp_path / "pylock.toml", _pylock(packages=[package]))
    with pytest.raises(PylockFormatError, match=match):
        pylock.convert_to_pipenv_lockfile()


@pytest.mark.parametrize(
    "overrides,match",
    [
        ({"packages": [1]}, r"packages\[0\]: package entry must be a table"),
        ({"dependency-groups": 1}, "dependency-groups must be an array of strings"),
        ({"extras": 1}, "extras must be an array of strings"),
        (
            {"packages": [_indexed_package(marker=1)]},
            r"packages\[0\] \(demo\): marker must be a string",
        ),
    ],
)
def test_raise_for_malformed_fields(tmp_path, overrides, match):
    # Install/sync run this before reading extras or selecting groups,
    # so these shapes fail with a format error instead of crashing there.
    data = _pylock(packages=[_indexed_package()])
    data.update(overrides)
    pylock = PylockFile(tmp_path / "pylock.toml", data)
    with pytest.raises(PylockFormatError, match=match):
        pylock.raise_for_malformed_fields()


@pytest.mark.parametrize(
    "package,match",
    [
        (
            {
                "name": "demo",
                "vcs": {
                    "type": "git",
                    "url": "https://example.org/demo.git",
                    "commit-id": "abc123",
                },
                "directory": {"path": "./demo"},
            },
            "vcs, directory, and archive are mutually exclusive",
        ),
        (
            _indexed_package(
                vcs={
                    "type": "git",
                    "url": "https://example.org/demo.git",
                    "commit-id": "abc123",
                }
            ),
            "cannot be combined with wheels or sdist",
        ),
        ({"name": "demo"}, "exactly one of vcs, directory, or archive"),
        ({"name": "demo", "version": None}, "exactly one of vcs"),
        (_indexed_package(version=""), "version must not be empty"),
        (
            {
                "name": "demo",
                "vcs": {
                    "type": "git",
                    "url": "https://example.org/demo.git",
                    "requested-revision": 123,
                },
            },
            r"vcs\.requested-revision must be a string",
        ),
    ],
)
def test_convert_rejects_ambiguous_package_sources(tmp_path, package, match):
    # Conversion picks the first direct source and merges distribution
    # hashes into it, so these shapes would silently drop a source,
    # pin the entry to the wrong artifact, or convert to an unpinned
    # ``*``/``==`` entry instead of failing with a format error.
    pylock = PylockFile(tmp_path / "pylock.toml", _pylock(packages=[package]))
    with pytest.raises(PylockFormatError, match=match):
        pylock.convert_to_pipenv_lockfile()


def test_validate_rejects_empty_version(tmp_path):
    errors = _errors(
        tmp_path, _pylock(packages=[_indexed_package(version="")])
    )
    assert errors == ["packages[0] (demo): version must not be empty"]
