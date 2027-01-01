"""Tests for pipenv.utils.supply_chain."""

import json

import pytest

from pipenv.routines.audit_lock import locked_requirements
from pipenv.utils.supply_chain import (
    SupplyChainError,
    select_from_lockfile,
    select_inventory,
)
from pipenv.vendor import tomlkit

PY312 = {
    "python_version": "3.12",
    "python_full_version": "3.12.4",
    "os_name": "posix",
    "sys_platform": "linux",
    "platform_machine": "x86_64",
    "platform_system": "Linux",
    "platform_release": "6.5.0",
    "platform_version": "Linux",
    "platform_python_implementation": "CPython",
    "implementation_name": "cpython",
    "implementation_version": "3.12.4",
}
PY399 = {**PY312, "python_version": "3.99", "python_full_version": "3.99.0"}


def write_pylock(
    tmp_path,
    packages,
    *,
    dependency_groups=("default",),
    default_groups=("default",),
    requires_python=None,
    extras=None,
    name="pylock.toml",
):
    doc = tomlkit.document()
    doc["lock-version"] = "1.0"
    doc["created-by"] = "test"
    if requires_python is not None:
        doc["requires-python"] = requires_python
    if extras is not None:
        doc["extras"] = list(extras)
    if dependency_groups is not None:
        doc["dependency-groups"] = list(dependency_groups)
    doc["default-groups"] = list(default_groups)
    doc["packages"] = packages
    path = tmp_path / name
    path.write_text(tomlkit.dumps(doc), encoding="utf-8")
    return path


def write_pipfile_lock(tmp_path, lock, name="Pipfile.lock"):
    path = tmp_path / name
    path.write_text(json.dumps(lock), encoding="utf-8")
    return path


INDEX_PKG = {
    "name": "Six",
    "version": "1.11.0",
    "index": "https://pypi.org/simple",
    "wheels": [
        {
            "name": "six-1.11.0-py2.py3-none-any.whl",
            "url": "https://files.pythonhosted.org/six-1.11.0-py2.py3-none-any.whl",
            "hashes": {"sha256": "a" * 64, "sha512": "b" * 128},
        }
    ],
    "sdist": {
        "name": "six-1.11.0.tar.gz",
        "url": "https://files.pythonhosted.org/six-1.11.0.tar.gz",
        "hashes": {"sha256": "c" * 64, "sha512": "d" * 128},
    },
}


def test_pylock_index_package_hashes_are_preserved(tmp_path):
    path = write_pylock(tmp_path, [INDEX_PKG])
    inventory = select_inventory(lock_path=path, environment=PY312)
    assert len(inventory.entries) == 1
    entry = inventory.entries[0]
    assert entry.name == "six"
    assert entry.version == "1.11.0"
    assert entry.source_kind == "index"
    assert len(entry.wheels) == 1
    wheel = entry.wheels[0]
    # all recorded algorithms survive, not just sha256
    assert wheel.hashes == {"sha256": "a" * 64, "sha512": "b" * 128}
    assert entry.sdist is not None
    assert entry.sdist.hashes == {"sha256": "c" * 64, "sha512": "d" * 128}
    assert set(entry.hashes) == {"sha256", "sha512"}
    assert entry.unverifiable == []
    assert not inventory.has_gaps


def test_pylock_requires_python_mismatch_is_supply_chain_error(tmp_path):
    path = write_pylock(tmp_path, [dict(INDEX_PKG)], requires_python=">=3.99")
    with pytest.raises(SupplyChainError):
        select_inventory(lock_path=path, environment=PY312)


def test_pylock_package_requires_python_mismatch_is_supply_chain_error(tmp_path):
    package = dict(INDEX_PKG, **{"requires-python": ">=3.99"})
    path = write_pylock(tmp_path, [package])
    with pytest.raises(SupplyChainError):
        select_inventory(lock_path=path, environment=PY312)


def test_pylock_group_marker_selects_per_category(tmp_path):
    package = dict(INDEX_PKG, marker="'docs' in dependency_groups")
    path = write_pylock(
        tmp_path, [package], dependency_groups=["docs"], default_groups=["default"]
    )
    docs = select_inventory(lock_path=path, categories="docs", environment=PY312)
    assert [e.name for e in docs.entries] == ["six"]
    default = select_inventory(lock_path=path, categories="default", environment=PY312)
    assert default.entries == []


def test_pylock_default_selection_includes_all_groups(tmp_path):
    package = dict(INDEX_PKG, marker="'docs' in dependency_groups")
    path = write_pylock(
        tmp_path, [package], dependency_groups=["docs"], default_groups=["default"]
    )
    inventory = select_inventory(lock_path=path, environment=PY312)
    assert [e.name for e in inventory.entries] == ["six"]


def test_pylock_unknown_category_fails(tmp_path):
    package = dict(INDEX_PKG)
    path = write_pylock(tmp_path, [package], dependency_groups=["docs"])
    with pytest.raises(SupplyChainError) as exc:
        select_inventory(lock_path=path, categories="nope", environment=PY312)
    assert "Select at least one lock category" in str(exc.value)


def test_pylock_partially_unknown_category_fails(tmp_path):
    package = dict(INDEX_PKG)
    path = write_pylock(tmp_path, [package], dependency_groups=["docs"])
    with pytest.raises(SupplyChainError, match="Select at least one lock category"):
        select_inventory(lock_path=path, categories="docs,nope", environment=PY312)


def test_pylock_unknown_category_is_exit_2_family(tmp_path):
    package = dict(INDEX_PKG)
    path = write_pylock(tmp_path, [package], dependency_groups=["docs"])
    with pytest.raises(SupplyChainError):
        select_inventory(lock_path=path, categories="unknown", environment=PY312)


def test_pylock_environment_marker_excludes_entry(tmp_path):
    package = dict(INDEX_PKG, marker="python_version >= '3.99'")
    path = write_pylock(tmp_path, [package])
    inventory = select_inventory(lock_path=path, environment=PY312)
    assert inventory.entries == []


def test_pylock_unevaluatable_marker_is_unverifiable_not_dropped(tmp_path):
    package = dict(INDEX_PKG, marker="dependency_groups == 'x'")
    path = write_pylock(tmp_path, [package])
    inventory = select_inventory(lock_path=path, environment=PY312)
    assert [e.name for e in inventory.entries] == ["six"]
    assert inventory.entries[0].unverifiable == ["marker-unevaluatable"]
    assert inventory.has_gaps
    assert any("six" in line for line in inventory.gap_report())


def test_pylock_unevaluatable_marker_with_undefined_name(tmp_path):
    package = dict(INDEX_PKG, marker="undefined_var == 'x'")
    path = write_pylock(tmp_path, [package])
    inventory = select_inventory(lock_path=path, environment=PY312)
    assert [e.name for e in inventory.entries] == ["six"]
    assert "marker-unevaluatable" in inventory.entries[0].unverifiable


def test_pylock_entry_without_any_hashes_is_no_digest(tmp_path):
    package = dict(INDEX_PKG)
    package["wheels"] = [{"name": "six-1.11.0-py2.py3-none-any.whl"}]
    del package["sdist"]
    path = write_pylock(tmp_path, [package])
    inventory = select_inventory(lock_path=path, environment=PY312)
    assert "no-digest" in inventory.entries[0].unverifiable


def test_pylock_wheel_without_hashes_is_no_digest(tmp_path):
    package = dict(INDEX_PKG)
    package["wheels"] = [{"name": "six-1.11.0-py2.py3-none-any.whl"}]
    path = write_pylock(tmp_path, [package])
    inventory = select_inventory(lock_path=path, environment=PY312)
    assert "no-digest" in inventory.entries[0].unverifiable


def test_pylock_unsupported_digest_algorithm(tmp_path):
    package = dict(INDEX_PKG)
    package["wheels"] = [
        {
            "name": "six-1.11.0-py2.py3-none-any.whl",
            "hashes": {"md5": "abc123"},
        }
    ]
    path = write_pylock(tmp_path, [package])
    inventory = select_inventory(lock_path=path, environment=PY312)
    entry = inventory.entries[0]
    assert "unsupported-digest-md5" in entry.unverifiable
    assert "no-digest" not in entry.unverifiable
    # the unsupported digest is still recorded, not dropped
    assert entry.wheels[0].hashes["md5"] == "abc123"


def test_pylock_editable_entry_marked_and_skippable(tmp_path):
    directory = {
        "name": "local-pkg",
        "directory": {"path": "/src/local", "editable": True},
    }
    path = write_pylock(tmp_path, [dict(INDEX_PKG), directory])

    inventory = select_inventory(lock_path=path, environment=PY312)
    editable = [e for e in inventory.entries if e.name == "local-pkg"]
    assert editable[0].source_kind == "editable"
    assert "editable" in editable[0].unverifiable

    skipped = select_inventory(lock_path=path, environment=PY312, skip_editable=True)
    assert [e.name for e in skipped.entries] == ["six"]


@pytest.mark.parametrize("flag, editable", [(True, True), (False, False), ("yes", False)])
def test_pylock_editable_vcs_entry_marked_and_skippable(tmp_path, flag, editable):
    package = {
        "name": "gitpkg",
        "vcs": {
            "type": "git",
            "url": "https://example.com/gitpkg.git",
            "commit-id": "a" * 40,
        },
        "tool": {"pipenv": {"editable": flag}},
    }
    path = write_pylock(tmp_path, [dict(INDEX_PKG), package])

    inventory = select_inventory(lock_path=path, environment=PY312)
    entry = next(e for e in inventory.entries if e.name == "gitpkg")
    assert entry.source_kind == "vcs"
    assert entry.unverifiable == (["editable"] if editable else [])

    skipped = select_inventory(lock_path=path, environment=PY312, skip_editable=True)
    names = {e.name for e in skipped.entries}
    assert names == ({"six"} if editable else {"six", "gitpkg"})


def test_pylock_vcs_branch_ref_is_mutable(tmp_path):
    package = {
        "name": "gitpkg",
        "version": "1.0",
        "vcs": {
            "type": "git",
            "url": "https://example.com/repo.git",
            "commit-id": "main",
        },
    }
    path = write_pylock(tmp_path, [package])
    inventory = select_inventory(lock_path=path, environment=PY312)
    assert inventory.entries[0].source_kind == "vcs"
    assert "mutable-ref" in inventory.entries[0].unverifiable


def test_pylock_vcs_full_sha_is_immutable(tmp_path):
    package = {
        "name": "gitpkg",
        "version": "1.0",
        "vcs": {
            "type": "git",
            "url": "https://example.com/repo.git",
            "commit-id": "a" * 40,
        },
    }
    path = write_pylock(tmp_path, [package])
    inventory = select_inventory(lock_path=path, environment=PY312)
    assert inventory.entries[0].unverifiable == []


def test_pylock_vcs_sha256_ref_is_immutable(tmp_path):
    package = {
        "name": "hgpkg",
        "version": "1.0",
        "vcs": {
            "type": "hg",
            "url": "https://example.com/repo.hg",
            "commit-id": "b" * 64,
        },
    }
    path = write_pylock(tmp_path, [package])
    inventory = select_inventory(lock_path=path, environment=PY312)
    assert inventory.entries[0].unverifiable == []


def test_pylock_vcs_short_ref_is_mutable(tmp_path):
    package = {
        "name": "gitpkg",
        "version": "1.0",
        "vcs": {
            "type": "git",
            "url": "https://example.com/repo.git",
            "commit-id": "abc1234",
        },
    }
    path = write_pylock(tmp_path, [package])
    inventory = select_inventory(lock_path=path, environment=PY312)
    assert "mutable-ref" in inventory.entries[0].unverifiable


def test_pylock_url_archive_without_hashes_is_no_digest(tmp_path):
    package = {
        "name": "archivepkg",
        "version": "1.0",
        "archive": {"url": "https://example.com/pkg.tar.gz"},
    }
    path = write_pylock(tmp_path, [package])
    inventory = select_inventory(lock_path=path, environment=PY312)
    assert inventory.entries[0].source_kind == "url"
    assert "no-digest" in inventory.entries[0].unverifiable


def test_pylock_source_ref_strips_userinfo_and_query(tmp_path):
    package = {
        "name": "secret",
        "version": "1.0",
        "archive": {
            "url": "https://user:hunter2@example.com/pkg.tar.gz?token=hunter2",
            "hashes": {"sha256": "abc123"},
        },
    }
    path = write_pylock(tmp_path, [package])
    inventory = select_inventory(lock_path=path, environment=PY312)
    ref = inventory.entries[0].source_ref
    assert "hunter2" not in ref
    assert "user" not in ref
    assert "token" not in ref
    assert ref.startswith("https://example.com/")


def test_pylock_source_ref_keeps_ipv6_brackets(tmp_path):
    package = dict(INDEX_PKG, index="https://user:secret@[::1]:8443/simple?x=1")
    path = write_pylock(tmp_path, [package])
    inventory = select_inventory(lock_path=path, environment=PY312)
    assert inventory.entries[0].source_ref == "https://[::1]:8443/simple"


def test_pylock_canonical_name_duplicates_are_rejected(tmp_path):
    packages = [
        dict(INDEX_PKG, name="foo_bar", version="1.0"),
        dict(INDEX_PKG, name="foo-bar", version="2.0"),
    ]
    path = write_pylock(tmp_path, packages)
    with pytest.raises(SupplyChainError, match="multiple entries"):
        select_inventory(lock_path=path, environment=PY312)


def test_pylock_duplicate_digest_algorithm_case_keeps_usable_digest(tmp_path):
    package = {
        "name": "six",
        "version": "1.11.0",
        "index": "https://pypi.org/simple",
        "wheels": [
            {
                "name": "six-1.11.0-py2.py3-none-any.whl",
                "url": "https://files.pythonhosted.org/six-1.11.0-py2.py3-none-any.whl",
                "hashes": {"sha256": "not-hex", "SHA256": "a" * 64},
            }
        ],
    }
    path = write_pylock(tmp_path, [package])
    inventory = select_inventory(lock_path=path, environment=PY312)
    entry = inventory.entries[0]
    assert entry.wheels[0].hashes == {"sha256": "a" * 64}
    assert entry.hashes == {"sha256": ["a" * 64]}
    assert "invalid-digest-sha256" in entry.unverifiable


@pytest.mark.parametrize(
    "hashes",
    [
        {"sha256": "ab" * 32, "SHA256": "AB" * 32},
        {"SHA256": "AB" * 32, "sha256": "ab" * 32},
    ],
)
def test_pylock_equal_digests_differing_only_in_case_do_not_conflict(tmp_path, hashes):
    package = {
        "name": "six",
        "version": "1.11.0",
        "index": "https://pypi.org/simple",
        "wheels": [
            {
                "name": "six-1.11.0-py2.py3-none-any.whl",
                "url": "https://files.pythonhosted.org/six-1.11.0-py2.py3-none-any.whl",
                "hashes": hashes,
            }
        ],
    }
    path = write_pylock(tmp_path, [package])
    inventory = select_inventory(lock_path=path, environment=PY312)
    entry = inventory.entries[0]
    assert entry.wheels[0].hashes == {"sha256": "ab" * 32}
    assert "invalid-digest-sha256" not in entry.unverifiable


def test_pylock_genuinely_different_usable_digests_still_conflict(tmp_path):
    package = {
        "name": "six",
        "version": "1.11.0",
        "index": "https://pypi.org/simple",
        "wheels": [
            {
                "name": "six-1.11.0-py2.py3-none-any.whl",
                "url": "https://files.pythonhosted.org/six-1.11.0-py2.py3-none-any.whl",
                "hashes": {"sha256": "a" * 64, "SHA256": "B" * 64},
            }
        ],
    }
    path = write_pylock(tmp_path, [package])
    inventory = select_inventory(lock_path=path, environment=PY312)
    assert "invalid-digest-sha256" in inventory.entries[0].unverifiable


def test_pylock_entries_sorted_by_name_and_version(tmp_path):
    packages = [
        dict(INDEX_PKG, name="zeta", version="10.0", marker="python_version >= '3.0'"),
        dict(INDEX_PKG, name="beta", version="9.0", marker="python_version >= '3.0'"),
        dict(INDEX_PKG, name="alpha", version="1.0", marker="python_version >= '3.0'"),
    ]
    path = write_pylock(tmp_path, packages)
    inventory = select_inventory(lock_path=path, environment=PY312)
    assert [(e.name, e.version) for e in inventory.entries] == [
        ("alpha", "1.0"),
        ("beta", "9.0"),
        ("zeta", "10.0"),
    ]


def test_pylock_extras_gate(tmp_path):
    package = dict(INDEX_PKG, marker="'extra1' in extras")
    path = write_pylock(tmp_path, [package], extras=["extra1"])
    without = select_inventory(lock_path=path, environment=PY312)
    assert without.entries == []
    with_extras = select_inventory(lock_path=path, extras=["extra1"], environment=PY312)
    assert [e.name for e in with_extras.entries] == ["six"]


def test_pylock_unknown_extra_raises(tmp_path):
    package = dict(INDEX_PKG, marker="'cli' in extras")
    path = write_pylock(tmp_path, [package], extras=["cli"])
    with pytest.raises(SupplyChainError) as exc:
        select_inventory(lock_path=path, extras=["clii"], environment=PY312)
    message = str(exc.value)
    assert "Unknown extra(s): 'clii'." in message
    assert "Available extras in pylock.toml: cli." in message

    with pytest.raises(SupplyChainError) as exc:
        select_inventory(
            lock_path=path, extras=["Clii", "other", "Clii"], environment=PY312
        )
    assert str(exc.value).startswith("Unknown extra(s): 'Clii', 'other'.")


def test_pylock_mixed_known_and_unknown_extras_raises_only_unknown(tmp_path):
    package = dict(INDEX_PKG, marker="'cli' in extras")
    path = write_pylock(tmp_path, [package], extras=["cli"])
    with pytest.raises(SupplyChainError) as exc:
        select_inventory(lock_path=path, extras=["cli", "clii"], environment=PY312)
    message = str(exc.value)
    assert "Unknown extra(s): 'clii'." in message
    assert "'cli'" not in message


def test_pylock_unknown_extra_when_no_extras_defined(tmp_path):
    path = write_pylock(tmp_path, [dict(INDEX_PKG)])
    with pytest.raises(SupplyChainError) as exc:
        select_inventory(lock_path=path, extras=["clii"], environment=PY312)
    assert str(exc.value) == (
        "Unknown extra(s): 'clii'. No optional dependencies are defined in pylock.toml."
    )


def test_pylock_known_extra_normalizes_spelling(tmp_path):
    package = dict(INDEX_PKG, marker="'cli-tools' in extras")
    path = write_pylock(tmp_path, [package], extras=["cli-tools"])
    inventory = select_inventory(lock_path=path, extras=["CLI_Tools"], environment=PY312)
    assert [e.name for e in inventory.entries] == ["six"]


def test_pylock_malformed_extras_raises_format_error(tmp_path):
    path = tmp_path / "pylock.toml"
    path.write_text(
        'lock-version = "1.0"\n'
        'created-by = "test"\n'
        'extras = "cli"\n'
        'default-groups = ["default"]\n'
        "[[packages]]\n"
        'name = "six"\n'
        'version = "1.11.0"\n',
        encoding="utf-8",
    )
    with pytest.raises(SupplyChainError) as exc:
        select_inventory(lock_path=path, extras=["cli"], environment=PY312)
    message = str(exc.value)
    assert "extras" in message
    assert "Unknown extra" not in message


def test_pylock_unparseable_wheel_name_is_unverifiable(tmp_path):
    package = dict(INDEX_PKG)
    package["wheels"] = [{"name": "not-a-wheel-name", "hashes": {"sha256": "abc"}}]
    path = write_pylock(tmp_path, [package])
    inventory = select_inventory(lock_path=path, environment=PY312)
    assert "unparseable-filename" in inventory.entries[0].unverifiable


def test_pylock_gap_report_lists_entries(tmp_path):
    package = dict(INDEX_PKG, marker="dependency_groups == 'x'")
    path = write_pylock(tmp_path, [package])
    inventory = select_inventory(lock_path=path, environment=PY312)
    report = inventory.gap_report()
    assert any("six" in line and "marker-unevaluatable" in line for line in report)


def test_supply_chain_error_has_reason():
    err = SupplyChainError("some reason")
    assert err.reason == "some reason"
    assert str(err) == "some reason"


# ---------- Pipfile.lock selection ----------


def _pipfile_lock(tmp_path, default, develop=None, name="Pipfile.lock"):
    lock = {"_meta": {"sources": []}, "default": default, "develop": develop or {}}
    return write_pipfile_lock(tmp_path, lock, name=name)


def test_pipfile_lock_selection_preserves_sha512(tmp_path):
    path = _pipfile_lock(
        tmp_path,
        {"six": {"version": "==1.11.0", "hashes": ["sha512:aaa", "sha512:bbb"]}},
    )
    inventory = select_inventory(lock_path=path, environment=PY312)
    assert [e.name for e in inventory.entries] == ["six"]
    assert inventory.entries[0].hashes == {"sha512": ["aaa", "bbb"]}


def test_pipfile_lock_sha512_lines_round_trip():
    lock = {
        "default": {
            "six": {"version": "==1.11.0", "hashes": ["sha512:bbb", "sha512:aaa"]}
        }
    }
    lines, hashed = locked_requirements(lock, "", PY312, False, False)
    assert lines == ["six==1.11.0 --hash=sha512:aaa --hash=sha512:bbb"]
    assert hashed


def test_pipfile_lock_category_selection(tmp_path):
    path = _pipfile_lock(
        tmp_path,
        {"six": {"version": "==1.11.0", "hashes": ["sha256:abc"]}},
        {"pytest": {"version": "==9.0.0", "hashes": ["sha256:def"]}},
    )
    default = select_inventory(lock_path=path, environment=PY312, categories="default")
    assert [e.name for e in default.entries] == ["six"]
    develop = select_inventory(
        lock_path=path, categories="dev-packages", environment=PY312
    )
    assert [e.name for e in develop.entries] == ["pytest"]
    both = select_inventory(lock_path=path, environment=PY312)
    assert [e.name for e in both.entries] == ["pytest", "six"]


def test_pipfile_lock_unknown_category(tmp_path):
    path = _pipfile_lock(tmp_path, {"six": {"version": "==1.11.0"}})
    with pytest.raises(SupplyChainError, match="category"):
        select_inventory(lock_path=path, categories="nope", environment=PY312)


def test_pipfile_lock_missing_hashes_note(capsys):
    lock = {
        "default": {
            "one": {"version": "==1", "hashes": ["sha256:abc"]},
            "two": {"version": "==2"},
        }
    }
    lines, hashed = locked_requirements(lock, "", PY312, False, False)
    assert not hashed
    assert "no hashes" in capsys.readouterr().err
    assert lines == ["one==1", "two==2"]


def test_pipfile_lock_marker_env_selection(tmp_path):
    path = _pipfile_lock(
        tmp_path,
        {"six": {"version": "==1.11.0", "markers": "python_version >= '3.99'"}},
    )
    inventory = select_inventory(lock_path=path, environment=PY312)
    assert inventory.entries == []


def test_pipfile_lock_marker_unevaluatable_is_unverifiable_not_dropped(tmp_path):
    path = _pipfile_lock(
        tmp_path,
        {"six": {"version": "==1.11.0", "markers": "dependency_groups == 'x'"}},
    )
    inventory = select_inventory(lock_path=path, environment=PY312)
    assert [e.name for e in inventory.entries] == ["six"]
    assert "marker-unevaluatable" in inventory.entries[0].unverifiable


def test_pipfile_lock_editable_skipped_before_checks(tmp_path):
    path = _pipfile_lock(
        tmp_path,
        {
            "local": {"editable": True, "path": "."},
            "six": {"version": "==1.11.0", "hashes": ["sha256:abc"]},
        },
    )
    inventory = select_inventory(lock_path=path, environment=PY312, skip_editable=True)
    assert [e.name for e in inventory.entries] == ["six"]
    kept = select_inventory(lock_path=path, environment=PY312)
    editable = [e for e in kept.entries if e.name == "local"]
    assert editable and "editable" in editable[0].unverifiable


def test_pipfile_lock_no_digest_entry(tmp_path):
    path = _pipfile_lock(tmp_path, {"six": {"version": "==1.11.0"}})
    inventory = select_inventory(lock_path=path, environment=PY312)
    assert "no-digest" in inventory.entries[0].unverifiable


def test_pipfile_lock_vcs_ref_checks(tmp_path):
    for ref, expect_gap in [("main", True), ("abc1234", True), ("a" * 40, False)]:
        path = _pipfile_lock(
            tmp_path,
            {
                "six": {
                    "git": "https://example.com/repo.git",
                    "ref": ref,
                    "version": "==1.0",
                }
            },
        )
        inventory = select_inventory(lock_path=path, environment=PY312)
        entry = inventory.entries[0]
        assert entry.source_kind == "vcs"
        assert ("mutable-ref" in entry.unverifiable) is expect_gap


def test_pipfile_lock_source_ref_strips_credentials(tmp_path):
    path = _pipfile_lock(
        tmp_path,
        {
            "six": {
                "git": "https://user:hunter2@example.com/repo.git?token=hunter2",
                "ref": "a" * 40,
                "version": "==1.0",
            }
        },
    )
    inventory = select_inventory(lock_path=path, environment=PY312)
    ref = inventory.entries[0].source_ref
    assert "hunter2" not in ref
    assert "token" not in ref
    assert "@" not in ref


def test_select_from_lockfile_returns_inventory(tmp_path):
    lock = {"default": {"six": {"version": "==1.0", "hashes": ["sha256:abc"]}}}
    inventory = select_from_lockfile(lock, "", PY312, skip_editable=False)
    assert [e.name for e in inventory.entries] == ["six"]


# ---------- format detection ----------


def test_missing_lock_file_is_supply_chain_error(tmp_path):
    with pytest.raises(SupplyChainError):
        select_inventory(lock_path=tmp_path / "missing.toml", environment=PY312)


def test_directory_lock_path_is_supply_chain_error(tmp_path):
    with pytest.raises(SupplyChainError):
        select_inventory(lock_path=tmp_path, environment=PY312)


def test_dash_lock_path_is_supply_chain_error(tmp_path):
    with pytest.raises(SupplyChainError):
        select_inventory(lock_path="-", environment=PY312)


def test_extension_detection(tmp_path):
    # .toml is a pylock, .json/no extension is a Pipfile.lock, anything else sniffs
    toml_path = tmp_path / "lock.toml"
    toml_path.write_text(
        'lock-version = "1.0"\ncreated-by = "test"\n[[packages]]\nname = "six"\nversion = "1.0"\n'
    )
    inventory = select_inventory(lock_path=toml_path, environment=PY312)
    assert [e.name for e in inventory.entries] == ["six"]

    json_path = tmp_path / "lock.json"
    json_path.write_text('{"_meta": {}, "default": {"six": {"version": "==1.0"}}}')
    inventory = select_inventory(lock_path=json_path, environment=PY312)
    assert [e.name for e in inventory.entries] == ["six"]

    noext = tmp_path / "lock"
    noext.write_text('{"_meta": {}, "default": {"six": {"version": "==1.0"}}}')
    inventory = select_inventory(lock_path=noext, environment=PY312)
    assert [e.name for e in inventory.entries] == ["six"]

    sniff = tmp_path / "lock.txt"
    sniff.write_text('{"_meta": {}, "default": {"six": {"version": "==1.0"}}}')
    inventory = select_inventory(lock_path=sniff, environment=PY312)
    assert [e.name for e in inventory.entries] == ["six"]

    toml_sniffed = tmp_path / "lock.txt"  # overwritten: not json -> treat as toml
    toml_sniffed.write_text('lock-version = "1.0"\ncreated-by = "test"\n')
    inventory = select_inventory(lock_path=toml_sniffed, environment=PY312)
    assert inventory.entries == []


def test_require_hashes_raises(tmp_path):
    path = _pipfile_lock(tmp_path, {"six": {"version": "==1.11.0"}})
    with pytest.raises(ValueError, match="Missing locked hashes"):
        locked_requirements(
            json.loads(path.read_text()), "", PY312, False, require_hashes=True
        )


def test_supply_chain_error_exit_family(tmp_path):
    # SupplyChainError must be an Exception subclass usable for exit-2 mapping
    assert issubclass(SupplyChainError, Exception)


def test_select_inventory_without_environment_probes_current_interpreter(tmp_path):
    package = dict(INDEX_PKG)
    path = write_pylock(tmp_path, [package])
    inventory = select_inventory(lock_path=path)
    assert isinstance(inventory.target, dict)
    assert inventory.target.get("python_full_version")
    assert [e.name for e in inventory.entries] == ["six"]


def test_select_inventory_without_lock_path_and_project_fails():
    with pytest.raises(SupplyChainError):
        select_inventory()


def test_selected_and_skipped_groups_pylock(tmp_path):
    package = dict(INDEX_PKG, marker="'docs' in dependency_groups")
    path = write_pylock(
        tmp_path,
        [package],
        dependency_groups=["docs", "lint"],
        default_groups=["default"],
    )
    selective = select_inventory(lock_path=path, categories="docs", environment=PY312)
    assert selective.selected_groups == ["docs"]
    assert selective.skipped_groups == ["default", "lint"]
    full = select_inventory(lock_path=path, environment=PY312)
    assert full.skipped_groups == []
    assert full.selected_groups == ["default", "docs", "lint"]


def test_selected_groups_pipfile(tmp_path):
    path = _pipfile_lock(
        tmp_path,
        {"six": {"version": "==1.0", "hashes": ["sha256:abc"]}},
        {"pytest": {"version": "==9.0", "hashes": ["sha256:def"]}},
    )
    inventory = select_inventory(lock_path=path, categories="default", environment=PY312)
    assert inventory.selected_groups == ["default"]
    assert inventory.skipped_groups == ["develop"]


def test_project_interpreter_selects_markers_unless_overridden(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from pipenv.routines import sbom

    project = SimpleNamespace(
        pipfile=SimpleNamespace(exists=True),
        venv_locator=SimpleNamespace(exists=True, python=lambda: "project-python"),
    )
    path = write_pylock(tmp_path, [dict(INDEX_PKG, marker="python_version == '3.12'")])
    monkeypatch.setattr(
        sbom, "probe_environment", {"project-python": PY312, "other": PY399}.__getitem__
    )
    inventory, python = sbom.resolve_inventory(project, lockfile=path)
    assert python == "project-python"
    assert [entry.name for entry in inventory.entries] == ["six"]
    inventory, python = sbom.resolve_inventory(
        project, lockfile=path, target_python="other"
    )
    assert python == "other"
    assert not inventory.entries


def test_same_pin_different_sources_keep_separate_evidence(tmp_path):
    from pipenv.utils.policy import Policy, check_policy

    pin = {"version": "==1.0", "hashes": ["sha256:" + "a" * 64]}
    direct = {
        "version": "==1.0",
        "file": "https://user:pass@files.example.org/demo.whl?token=secret",
        "markers": "python_version >= '3'",
        "hashes": ["sha256:" + "b" * 64],
    }
    vcs = {"version": "==1.0", "git": "https://example.org/demo.git", "ref": "main"}
    lock = {
        "_meta": {"sources": [{"url": "https://pypi.org/simple"}]},
        "default": {"demo": pin},
        "develop": {"demo": direct},
        "docs": {"demo": vcs},
    }
    inventory = select_inventory(
        lock_path=write_pipfile_lock(tmp_path, lock), environment=PY312
    )
    entries = {e.source_kind: e for e in inventory.entries}
    assert entries["index"].categories == ["default"]
    assert entries["url"].source_ref == "https://files.example.org/demo.whl"
    assert entries["url"].markers == direct["markers"]
    assert entries["url"].hashes == {"sha256": ["b" * 64]}
    assert "mutable-ref" in entries["vcs"].unverifiable
    assert check_policy(
        [entries["url"]], Policy(allow_sources=["https://pypi.org/simple"])
    )


def test_project_extras_uses_pylock_when_both_locks_exist(tmp_path):
    from types import SimpleNamespace

    pipfile_lock = _pipfile_lock(
        tmp_path,
        {"requests": {"version": "==2.31.0", "hashes": ["sha256:" + "1" * 64]}},
    )
    extra_pkg = dict(INDEX_PKG, name="click", version="8.1.7", marker="'cli' in extras")
    pylock = write_pylock(
        tmp_path,
        [dict(INDEX_PKG, marker="'default' in dependency_groups"), extra_pkg],
        extras=["cli"],
    )
    project = SimpleNamespace(
        lockfile=SimpleNamespace(
            location=str(pipfile_lock),
            pylock_location=str(pylock),
            pylock_is_primary=False,
            uses_pylock=True,
        )
    )
    with_extras = select_inventory(project=project, extras=["cli"], environment=PY312)
    assert [e.name for e in with_extras.entries] == ["click", "six"]
    without_extras = select_inventory(project=project, environment=PY312)
    assert [e.name for e in without_extras.entries] == ["requests"]


def test_project_extras_rejects_pipfile_lock_when_pylock_unused(tmp_path):
    from types import SimpleNamespace

    pipfile_lock = _pipfile_lock(
        tmp_path,
        {"six": {"version": "==1.11.0", "hashes": ["sha256:" + "a" * 64]}},
    )
    pylock = write_pylock(
        tmp_path,
        [dict(INDEX_PKG, name="click", version="8.1.7", marker="'cli' in extras")],
        extras=["cli"],
    )
    project = SimpleNamespace(
        lockfile=SimpleNamespace(
            location=str(pipfile_lock),
            pylock_location=str(pylock),
            pylock_is_primary=False,
            uses_pylock=False,
        )
    )
    with pytest.raises(SupplyChainError) as exc:
        select_inventory(project=project, extras=["cli"], environment=PY312)
    message = str(exc.value)
    assert "Pipfile.lock" in message
    assert "cli" in message
    assert "pylock.toml" in message


def test_pipfile_lock_path_rejects_extras_but_allows_empty(tmp_path):
    path = _pipfile_lock(
        tmp_path,
        {"six": {"version": "==1.11.0", "hashes": ["sha256:" + "a" * 64]}},
    )
    with pytest.raises(SupplyChainError) as exc:
        select_inventory(lock_path=path, extras=["cli"], environment=PY312)
    message = str(exc.value)
    assert "Pipfile.lock" in message
    assert "cli" in message
    assert "pylock.toml" in message

    inventory = select_inventory(lock_path=path, extras=[], environment=PY312)
    assert [e.name for e in inventory.entries] == ["six"]
