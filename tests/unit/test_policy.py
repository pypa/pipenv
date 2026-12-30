"""Tests for pipenv.utils.policy (T7: policy engine)."""

import pytest

from pipenv.utils.policy import (
    Policy,
    PolicyViolation,
    check_policy,
    load_policy,
)
from pipenv.utils.supply_chain import (
    ArtifactRef,
    InventoryEntry,
    SupplyChainError,
    select_inventory,
)
from pipenv.vendor import tomlkit

FULL_HEX_40 = "a" * 40
FULL_SHA256 = "b" * 64
MINIMAL_PIPFILE = """\
[[source]]
url = "https://pypi.org/simple"
verify_ssl = true
name = "pypi"

[packages]

[dev-packages]
"""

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


def make_entry(
    name="six",
    version="1.11.0",
    source_kind="index",
    source_ref="https://pypi.org/simple",
    hashes=None,
    wheels=None,
    sdist=None,
    unverifiable=(),
):
    entry = InventoryEntry(
        name=name,
        version=version,
        source_kind=source_kind,
        source_ref=source_ref,
        hashes=hashes if hashes is not None else {},
        wheels=wheels if wheels is not None else [],
        sdist=sdist,
        markers=None,
        categories=["default"],
        unverifiable=list(unverifiable),
    )
    return entry


def make_wheel(name="six-1.11.0-py2.py3-none-any.whl", hashes=None):
    return ArtifactRef(filename=name, url=None, hashes=hashes or {})


def make_sdist(name="six-1.11.0.tar.gz", hashes=None):
    return ArtifactRef(filename=name, url=None, hashes=hashes or {})


def write_pylock(tmp_path, packages, *, name="pylock.toml"):
    doc = tomlkit.document()
    doc["lock-version"] = "1.0"
    doc["created-by"] = "test"
    doc["dependency-groups"] = ["default"]
    doc["default-groups"] = ["default"]
    doc["packages"] = packages
    path = tmp_path / name
    path.write_text(tomlkit.dumps(doc), encoding="utf-8")
    return path


# ---------------------------------------------------------------------------
# check_policy: source allowlist
# ---------------------------------------------------------------------------


def test_allowlist_exact_host_match_allows():
    policy = Policy(allow_sources=["https://pypi.org/simple"])
    entries = [make_entry(source_ref="https://pypi.org/simple")]
    assert check_policy(entries, policy) == []


def test_allowlist_path_prefix_match_allows():
    policy = Policy(allow_sources=["https://pypi.org/simple"])
    entries = [make_entry(source_ref="https://pypi.org/simple/six/")]
    assert check_policy(entries, policy) == []


def test_allowlist_path_prefix_boundary_rejects_sibling():
    policy = Policy(allow_sources=["https://pypi.org/simple"])
    entries = [make_entry(source_ref="https://pypi.org/simplex/")]
    violations = check_policy(entries, policy)
    assert [v.kind for v in violations] == ["source-not-allowed"]


def test_allowlist_subdomain_matches_by_dot_boundary():
    policy = Policy(allow_sources=["https://pypi.org"])
    entries = [make_entry(source_ref="https://files.pypi.org/packages/x")]
    assert check_policy(entries, policy) == []


def test_allowlist_deep_subdomain_matches():
    policy = Policy(allow_sources=["https://pypi.org"])
    entries = [make_entry(source_ref="https://a.b.pypi.org/x")]
    assert check_policy(entries, policy) == []


def test_allowlist_lookalike_host_rejected():
    policy = Policy(allow_sources=["https://pypi.org"])
    for bad in ("https://notpypi.org/x", "https://pypi.org.evil.com/x"):
        violations = check_policy([make_entry(source_ref=bad)], policy)
        assert [v.kind for v in violations] == ["source-not-allowed"]


def test_allowlist_scheme_must_match():
    policy = Policy(allow_sources=["https://pypi.org"])
    entries = [make_entry(source_ref="http://pypi.org/simple")]
    violations = check_policy(entries, policy)
    assert [v.kind for v in violations] == ["source-not-allowed"]


def test_allowlist_host_match_is_case_insensitive():
    policy = Policy(allow_sources=["https://pypi.org"])
    entries = [make_entry(source_ref="HTTPS://PYPI.ORG/simple")]
    assert check_policy(entries, policy) == []


def test_allowlist_ignores_port_when_not_specified():
    policy = Policy(allow_sources=["https://pypi.org"])
    entries = [make_entry(source_ref="https://pypi.org:8443/simple")]
    assert check_policy(entries, policy) == []


def test_allowlist_explicit_port_must_match():
    policy = Policy(allow_sources=["https://pypi.org:8443"])
    assert (
        check_policy([make_entry(source_ref="https://pypi.org:8443/simple")], policy)
        == []
    )
    violations = check_policy(
        [make_entry(source_ref="https://pypi.org:9999/simple")], policy
    )
    assert [v.kind for v in violations] == ["source-not-allowed"]


def test_empty_allowlist_allows_everything():
    policy = Policy(allow_sources=[])
    entries = [make_entry(source_ref="https://evil.example.com/x")]
    assert check_policy(entries, policy) == []


def test_default_policy_allows_everything():
    entries = [make_entry(source_ref="https://evil.example.com/x")]
    assert check_policy(entries, Policy()) == []


def test_allowlist_git_plus_prefix_matches_base_scheme():
    policy = Policy(allow_sources=["https://github.com"])
    entries = [make_entry(source_kind="vcs", source_ref="git+https://github.com/x/y")]
    assert check_policy(entries, policy) == []


def test_allowlist_scp_style_git_matches_ssh_entry():
    policy = Policy(allow_sources=["ssh://github.com"])
    entries = [make_entry(source_kind="vcs", source_ref="git@github.com:x/y.git")]
    assert check_policy(entries, policy) == []


def test_allowlist_local_path_entries_are_exempt():
    policy = Policy(allow_sources=["https://pypi.org"])
    entries = [
        make_entry(source_kind="path", source_ref="/home/me/pkg"),
        make_entry(source_kind="editable", source_ref="/home/me/pkg"),
    ]
    assert check_policy(entries, policy) == []


def test_allowlist_index_entry_without_source_fails_closed():
    policy = Policy(allow_sources=["https://pypi.org"])
    entries = [make_entry(source_kind="index", source_ref="")]
    violations = check_policy(entries, policy)
    assert [v.kind for v in violations] == ["source-not-allowed"]


def test_allowlist_unparseable_vcs_source_fails_closed():
    policy = Policy(allow_sources=["https://github.com"])
    entries = [make_entry(source_kind="vcs", source_ref="not a url")]
    violations = check_policy(entries, policy)
    assert [v.kind for v in violations] == ["source-not-allowed"]


@pytest.mark.parametrize(
    "source_ref",
    [
        "https://pypi.org/simple/../evil",
        "https://pypi.org/simple/%2e%2e/evil",
        "https://pypi.org/simple/..%2fevil",
        "https://pypi.org/simple/%2e%2e%2fevil",
    ],
)
def test_allowlist_dot_segments_cannot_escape_path_prefix(source_ref):
    policy = Policy(allow_sources=["https://pypi.org/simple"])
    violations = check_policy([make_entry(source_ref=source_ref)], policy)
    assert [v.kind for v in violations] == ["source-not-allowed"]


@pytest.mark.parametrize(
    "source_ref",
    [
        "https://pypi.org/%73imple/six",
        "https://pypi.org/simple/./six",
        "https://pypi.org./simple/six",
        "https://[::1]:8443/simple/six",
    ],
)
def test_allowlist_normalizes_equivalent_sources(source_ref):
    allow = (
        "https://[::1]:8443/simple" if "::1" in source_ref else "https://pypi.org/simple"
    )
    policy = Policy(allow_sources=[allow])
    assert check_policy([make_entry(source_ref=source_ref)], policy) == []


def test_allowlist_violation_carries_entry_name_and_detail():
    policy = Policy(allow_sources=["https://pypi.org"])
    entries = [make_entry(name="six", source_ref="https://evil.example.com/simple")]
    (violation,) = check_policy(entries, policy)
    assert violation.name == "six"
    assert violation.kind == "source-not-allowed"
    assert violation.detail == (
        "source 'https://evil.example.com/simple' is not in the configured allow-source list"
    )


# ---------------------------------------------------------------------------
# check_policy: require-immutable-refs
# ---------------------------------------------------------------------------


def test_require_immutable_refs_flags_mutable_vcs_ref():
    policy = Policy(require_immutable_refs=True)
    entries = [make_entry(source_kind="vcs", unverifiable=["mutable-ref"])]
    violations = check_policy(entries, policy)
    assert [v.kind for v in violations] == ["mutable-ref"]


def test_require_immutable_refs_passes_full_sha():
    policy = Policy(require_immutable_refs=True)
    entries = [make_entry(source_kind="vcs", unverifiable=[])]
    assert check_policy(entries, policy) == []


def test_require_immutable_refs_off_by_default():
    entries = [make_entry(source_kind="vcs", unverifiable=["mutable-ref"])]
    assert check_policy(entries, Policy()) == []


def test_require_immutable_refs_ignores_non_vcs_entries():
    policy = Policy(require_immutable_refs=True)
    entries = [make_entry(source_kind="index", unverifiable=["mutable-ref"])]
    assert check_policy(entries, policy) == []


def _write_vcs_pylock(tmp_path, commit_id):
    package = {
        "name": "demo",
        "version": "1.0",
        "vcs": {
            "url": "https://github.com/demo/demo",
            "commit-id": commit_id,
        },
    }
    return write_pylock(tmp_path, [package])


def test_vcs_branch_ref_violates_immutable_refs(tmp_path):
    path = _write_vcs_pylock(tmp_path, "main")
    inventory = select_inventory(lock_path=path, environment=PY312)
    policy = Policy(require_immutable_refs=True)
    kinds = [v.kind for v in check_policy(inventory.entries, policy)]
    assert "mutable-ref" in kinds


def test_vcs_tag_ref_violates_immutable_refs(tmp_path):
    path = _write_vcs_pylock(tmp_path, "v1.2.3")
    inventory = select_inventory(lock_path=path, environment=PY312)
    policy = Policy(require_immutable_refs=True)
    kinds = [v.kind for v in check_policy(inventory.entries, policy)]
    assert "mutable-ref" in kinds


def test_vcs_missing_ref_violates_immutable_refs(tmp_path):
    package = {
        "name": "demo",
        "version": "1.0",
        "vcs": {"url": "https://github.com/demo/demo"},
    }
    path = write_pylock(tmp_path, [package])
    inventory = select_inventory(lock_path=path, environment=PY312)
    policy = Policy(require_immutable_refs=True)
    kinds = [v.kind for v in check_policy(inventory.entries, policy)]
    assert "mutable-ref" in kinds


def test_vcs_full_40_hex_ref_passes_immutable_refs(tmp_path):
    path = _write_vcs_pylock(tmp_path, FULL_HEX_40)
    inventory = select_inventory(lock_path=path, environment=PY312)
    policy = Policy(require_immutable_refs=True)
    assert check_policy(inventory.entries, policy) == []


def test_vcs_full_sha256_ref_passes_immutable_refs(tmp_path):
    path = _write_vcs_pylock(tmp_path, FULL_SHA256)
    inventory = select_inventory(lock_path=path, environment=PY312)
    policy = Policy(require_immutable_refs=True)
    assert check_policy(inventory.entries, policy) == []


# ---------------------------------------------------------------------------
# check_policy: require-hashes
# ---------------------------------------------------------------------------


def test_sha512_only_artifact_passes_hashes():
    policy = Policy(require_hashes=True)
    wheel = make_wheel(hashes={"sha512": "b" * 128})
    entries = [make_entry(wheels=[wheel])]
    assert check_policy(entries, policy) == []


def test_sha256_and_sha384_only_artifacts_pass_hashes():
    policy = Policy(require_hashes=True)
    wheel = make_wheel(hashes={"sha256": "a" * 64})
    sdist = make_sdist(hashes={"sha384": "c" * 96})
    entries = [make_entry(wheels=[wheel], sdist=sdist)]
    assert check_policy(entries, policy) == []


def test_blake2_only_artifact_fails_hashes():
    policy = Policy(require_hashes=True)
    wheel = make_wheel(hashes={"blake2b": "d" * 128})
    entries = [make_entry(wheels=[wheel])]
    violations = check_policy(entries, policy)
    assert [v.kind for v in violations] == ["missing-digest"]


def test_artifact_with_no_digests_fails_hashes():
    policy = Policy(require_hashes=True)
    entries = [make_entry(wheels=[make_wheel()])]
    violations = check_policy(entries, policy)
    assert [v.kind for v in violations] == ["missing-digest"]


def test_entry_with_zero_digests_fails_hashes():
    policy = Policy(require_hashes=True)
    entries = [make_entry()]
    violations = check_policy(entries, policy)
    assert [v.kind for v in violations] == ["missing-digest"]


def test_one_artifact_missing_digests_flags_only_that_artifact():
    policy = Policy(require_hashes=True)
    good = make_wheel(name="good.whl", hashes={"sha256": "a" * 64})
    bad = make_wheel(name="bad.whl", hashes={})
    entries = [make_entry(wheels=[good, bad])]
    violations = check_policy(entries, policy)
    assert len(violations) == 1
    assert violations[0].kind == "missing-digest"
    assert "bad.whl" in violations[0].detail


def test_sdist_missing_digests_fails_even_with_wheel_ok():
    policy = Policy(require_hashes=True)
    wheel = make_wheel(hashes={"sha256": "a" * 64})
    sdist = make_sdist(hashes={})
    entries = [make_entry(wheels=[wheel], sdist=sdist)]
    violations = check_policy(entries, policy)
    assert [v.kind for v in violations] == ["missing-digest"]


def test_entry_level_digests_pass_pipfile_lock_shape():
    policy = Policy(require_hashes=True)
    entries = [make_entry(hashes={"sha256": ["a" * 64]})]
    assert check_policy(entries, policy) == []


def test_entry_level_blake2_fails_pipfile_lock_shape():
    policy = Policy(require_hashes=True)
    entries = [make_entry(hashes={"blake2b": ["d" * 128]})]
    violations = check_policy(entries, policy)
    assert [v.kind for v in violations] == ["missing-digest"]


def test_entry_level_empty_digests_fail_pipfile_lock_shape():
    policy = Policy(require_hashes=True)
    entries = [make_entry(hashes={})]
    violations = check_policy(entries, policy)
    assert [v.kind for v in violations] == ["missing-digest"]


def test_non_hex_artifact_digest_fails_hashes():
    policy = Policy(require_hashes=True)
    wheel = make_wheel(hashes={"sha256": "not-hex"})
    entries = [make_entry(wheels=[wheel])]
    violations = check_policy(entries, policy)
    assert [v.kind for v in violations] == ["missing-digest"]


def test_require_hashes_off_by_default():
    entries = [make_entry()]
    assert check_policy(entries, Policy()) == []


def test_vcs_entry_without_digests_fails_require_hashes():
    policy = Policy(require_hashes=True)
    entries = [make_entry(source_kind="vcs", source_ref="https://github.com/x/y")]
    violations = check_policy(entries, policy)
    assert [v.kind for v in violations] == ["missing-digest"]


# ---------------------------------------------------------------------------
# check_policy: aggregation and defaults
# ---------------------------------------------------------------------------


def test_check_policy_collects_all_violations():
    policy = Policy(
        allow_sources=["https://pypi.org"],
        require_immutable_refs=True,
        require_hashes=True,
    )
    entries = [
        make_entry(name="bad-source", source_ref="https://evil.example.com/x"),
        make_entry(name="mutable", source_kind="vcs", unverifiable=["mutable-ref"]),
        make_entry(name="nodigest", wheels=[make_wheel(hashes={})]),
    ]
    violations = check_policy(entries, policy)
    assert ("bad-source", "source-not-allowed") in {(v.name, v.kind) for v in violations}
    assert ("mutable", "mutable-ref") in {(v.name, v.kind) for v in violations}
    assert ("nodigest", "missing-digest") in {(v.name, v.kind) for v in violations}
    # every selected entry is checked; nothing is fail-fast
    assert {v.name for v in violations} == {"bad-source", "mutable", "nodigest"}


def test_check_policy_empty_entries():
    policy = Policy(
        allow_sources=["https://pypi.org"],
        require_immutable_refs=True,
        require_hashes=True,
    )
    assert check_policy([], policy) == []


def test_check_policy_one_entry_multiple_violations():
    policy = Policy(allow_sources=["https://pypi.org"], require_hashes=True)
    entries = [make_entry(name="multi", source_ref="https://evil.example.com")]
    violations = check_policy(entries, policy)
    kinds = {v.kind for v in violations}
    assert kinds == {"source-not-allowed", "missing-digest"}


def test_policy_defaults_all_off():
    policy = Policy()
    assert policy.allow_sources == []
    assert policy.require_immutable_refs is False
    assert policy.require_hashes is False


def test_violation_str_representation():
    violation = PolicyViolation("six", "source-not-allowed", "nope")
    assert "six" in str(violation)
    assert "source-not-allowed" in str(violation)


# ---------------------------------------------------------------------------
# load_policy: config files
# ---------------------------------------------------------------------------

PIPFILE_TEMPLATE = """\
[[source]]
url = "https://pypi.org/simple"
verify_ssl = true
name = "pypi"

[packages]

[dev-packages]
{supply_chain}
"""


def _make_project(tmp_path, monkeypatch, pipfile=None, pyproject=None):
    if pipfile is not None:
        (tmp_path / "Pipfile").write_text(pipfile, encoding="utf-8")
    elif not (tmp_path / "Pipfile").exists():
        (tmp_path / "Pipfile").write_text(MINIMAL_PIPFILE, encoding="utf-8")
    if pyproject is not None:
        (tmp_path / "pyproject.toml").write_text(pyproject, encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    from pipenv.project import Project

    return Project(chdir=False)


def test_load_policy_pyproject_supply_chain(tmp_path, monkeypatch):
    pyproject = (
        "[tool.pipenv.supply-chain]\n"
        'allow-source = ["https://pypi.org/simple", "https://files.pythonhosted.org"]\n'
        "require-immutable-refs = true\n"
        "require-hashes = true\n"
    )
    project = _make_project(tmp_path, monkeypatch, pyproject=pyproject)
    policy = load_policy(project)
    assert policy.allow_sources == [
        "https://pypi.org/simple",
        "https://files.pythonhosted.org",
    ]
    assert policy.require_immutable_refs is True
    assert policy.require_hashes is True


def test_load_policy_pipfile_supply_chain(tmp_path, monkeypatch):
    pipfile = PIPFILE_TEMPLATE.format(
        supply_chain=(
            "[pipenv.supply-chain]\n"
            'allow-source = ["https://pypi.org"]\n'
            "require-immutable-refs = true\n"
            "require-hashes = true\n"
        )
    )
    project = _make_project(tmp_path, monkeypatch, pipfile=pipfile)
    policy = load_policy(project)
    assert policy.allow_sources == ["https://pypi.org"]
    assert policy.require_immutable_refs is True
    assert policy.require_hashes is True


def test_load_policy_pipfile_wins_over_pyproject(tmp_path, monkeypatch):
    pyproject = (
        '[tool.pipenv.supply-chain]\nallow-source = ["https://pyproject.example.com"]\n'
    )
    pipfile = PIPFILE_TEMPLATE.format(
        supply_chain='[pipenv.supply-chain]\nallow-source = ["https://pipfile.example.com"]\n'
    )
    project = _make_project(tmp_path, monkeypatch, pipfile=pipfile, pyproject=pyproject)
    policy = load_policy(project)
    assert policy.allow_sources == ["https://pipfile.example.com"]


def test_load_policy_cli_overrides_config(tmp_path, monkeypatch):
    pyproject = (
        "[tool.pipenv.supply-chain]\n"
        'allow-source = ["https://config.example.com"]\n'
        "require-immutable-refs = false\n"
        "require-hashes = false\n"
    )
    project = _make_project(tmp_path, monkeypatch, pyproject=pyproject)
    policy = load_policy(
        project,
        allow_source_cli=["https://cli.example.com"],
        require_immutable_refs_cli=True,
        require_hashes_cli=True,
    )
    assert policy.allow_sources == ["https://cli.example.com"]
    assert policy.require_immutable_refs is True
    assert policy.require_hashes is True


def test_load_policy_cli_none_falls_back_to_config(tmp_path, monkeypatch):
    pyproject = (
        "[tool.pipenv.supply-chain]\n"
        'allow-source = ["https://config.example.com"]\n'
        "require-hashes = true\n"
    )
    project = _make_project(tmp_path, monkeypatch, pyproject=pyproject)
    policy = load_policy(project, allow_source_cli=None, require_hashes_cli=None)
    assert policy.allow_sources == ["https://config.example.com"]
    assert policy.require_hashes is True


def test_load_policy_cli_explicit_empty_allowlist_overrides_config(tmp_path, monkeypatch):
    pyproject = (
        '[tool.pipenv.supply-chain]\nallow-source = ["https://config.example.com"]\n'
    )
    project = _make_project(tmp_path, monkeypatch, pyproject=pyproject)
    policy = load_policy(project, allow_source_cli=[])
    assert policy.allow_sources == []


def test_load_policy_no_project_no_config():
    policy = load_policy(None)
    assert policy.allow_sources == []
    assert policy.require_immutable_refs is False
    assert policy.require_hashes is False


def test_load_policy_no_project_cli_only():
    policy = load_policy(
        None, allow_source_cli=["https://pypi.org"], require_hashes_cli=True
    )
    assert policy.allow_sources == ["https://pypi.org"]
    assert policy.require_hashes is True


def test_load_policy_unknown_key_pyproject_errors(tmp_path, monkeypatch):
    pyproject = "[tool.pipenv.supply-chain]\nallow-sourcez = []\n"
    project = _make_project(tmp_path, monkeypatch, pyproject=pyproject)
    with pytest.raises(SupplyChainError) as excinfo:
        load_policy(project)
    message = str(excinfo.value)
    assert "allow-sourcez" in message
    assert "allow-source" in message
    assert "require-immutable-refs" in message
    assert "require-hashes" in message


def test_load_policy_unknown_key_pipfile_errors(tmp_path, monkeypatch):
    pipfile = PIPFILE_TEMPLATE.format(
        supply_chain="[pipenv.supply-chain]\nbogus-key = true\n"
    )
    project = _make_project(tmp_path, monkeypatch, pipfile=pipfile)
    with pytest.raises(SupplyChainError) as excinfo:
        load_policy(project)
    assert "bogus-key" in str(excinfo.value)


def test_load_policy_unknown_key_lists_valid_keys(tmp_path, monkeypatch):
    pyproject = "[tool.pipenv.supply-chain]\nnope = 1\n"
    project = _make_project(tmp_path, monkeypatch, pyproject=pyproject)
    with pytest.raises(SupplyChainError) as excinfo:
        load_policy(project)
    message = str(excinfo.value)
    assert "allow-source" in message
    assert "require-immutable-refs" in message
    assert "require-hashes" in message


def test_load_policy_allow_source_must_be_list(tmp_path, monkeypatch):
    pyproject = '[tool.pipenv.supply-chain]\nallow-source = "pypi.org"\n'
    project = _make_project(tmp_path, monkeypatch, pyproject=pyproject)
    with pytest.raises(SupplyChainError):
        load_policy(project)


def test_load_policy_allow_source_items_must_be_strings(tmp_path, monkeypatch):
    pyproject = (
        '[tool.pipenv.supply-chain]\nallow-source = ["https://ok.example.com", 42]\n'
    )
    project = _make_project(tmp_path, monkeypatch, pyproject=pyproject)
    with pytest.raises(SupplyChainError):
        load_policy(project)


def test_load_policy_allow_source_entry_needs_scheme(tmp_path, monkeypatch):
    pyproject = '[tool.pipenv.supply-chain]\nallow-source = ["pypi.org"]\n'
    project = _make_project(tmp_path, monkeypatch, pyproject=pyproject)
    with pytest.raises(SupplyChainError):
        load_policy(project)


def test_load_policy_bool_flags_must_be_bool(tmp_path, monkeypatch):
    pyproject = '[tool.pipenv.supply-chain]\nrequire-hashes = "yes"\n'
    project = _make_project(tmp_path, monkeypatch, pyproject=pyproject)
    with pytest.raises(SupplyChainError):
        load_policy(project)


def test_load_policy_immutable_refs_must_be_bool(tmp_path, monkeypatch):
    pyproject = "[tool.pipenv.supply-chain]\nrequire-immutable-refs = 1\n"
    project = _make_project(tmp_path, monkeypatch, pyproject=pyproject)
    with pytest.raises(SupplyChainError):
        load_policy(project)


def test_load_policy_supply_chain_not_a_table_pyproject(tmp_path, monkeypatch):
    pyproject = '[tool.pipenv]\nsupply-chain = "nope"\n'
    project = _make_project(tmp_path, monkeypatch, pyproject=pyproject)
    with pytest.raises(SupplyChainError):
        load_policy(project)


def test_load_policy_supply_chain_not_a_table_pipfile(tmp_path, monkeypatch):
    pipfile = MINIMAL_PIPFILE + '\n[pipenv]\nsupply-chain = "nope"\n'
    project = _make_project(tmp_path, monkeypatch, pipfile=pipfile)
    with pytest.raises(SupplyChainError):
        load_policy(project)


def test_load_policy_invalid_toml_pyproject(tmp_path, monkeypatch):
    project = _make_project(tmp_path, monkeypatch, pyproject="[tool.pipenv\n")
    with pytest.raises(SupplyChainError):
        load_policy(project)


def test_load_policy_empty_allow_source_entries_rejected(tmp_path, monkeypatch):
    pyproject = '[tool.pipenv.supply-chain]\nallow-source = ["  "]\n'
    project = _make_project(tmp_path, monkeypatch, pyproject=pyproject)
    with pytest.raises(SupplyChainError):
        load_policy(project)
