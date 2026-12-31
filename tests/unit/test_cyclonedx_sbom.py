"""Tests for pipenv.utils.cyclonedx_sbom (CycloneDX SBOM emission)."""

import json
import os
import subprocess
import sys

import pytest
from cyclonedx.schema import OutputFormat, SchemaVersion
from cyclonedx.validation import make_schemabased_validator

from pipenv.utils.cyclonedx_sbom import SbomError, generate_sbom
from pipenv.utils.supply_chain import (
    ArtifactRef,
    Inventory,
    InventoryEntry,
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

CLEAN_INDEX_PKG = {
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

PYLOCK_INDEX_PKG = {
    "name": "Six",
    "version": "1.11.0",
    "index": "https://user:hunter2@pypi.example.com/simple/?token=hunter2",
    "wheels": [
        {
            "name": "six-1.11.0-py2.py3-none-any.whl",
            "url": "https://user:hunter2@files.example.com/six-1.11.0-py2.py3-none-any.whl?token=hunter2",
            "hashes": {"sha256": "a" * 64, "sha512": "b" * 128},
        }
    ],
    "sdist": {
        "name": "six-1.11.0.tar.gz",
        "url": "https://files.example.com/six-1.11.0.tar.gz",
        "hashes": {"sha256": "c" * 64, "sha1": "d" * 40},
    },
}


def write_pylock(tmp_path, packages, name="pylock.toml"):
    doc = tomlkit.document()
    doc["lock-version"] = "1.0"
    doc["created-by"] = "test"
    doc["default-groups"] = ["default"]
    doc["dependency-groups"] = ["default"]
    doc["packages"] = packages
    path = tmp_path / name
    path.write_text(tomlkit.dumps(doc), encoding="utf-8")
    return path


def write_pipfile_lock(tmp_path, lock, name="Pipfile.lock"):
    path = tmp_path / name
    path.write_text(json.dumps(lock), encoding="utf-8")
    return path


def make_entry(
    name="six",
    version="1.11.0",
    source_kind="index",
    source_ref="https://pypi.org/simple",
    hashes=None,
    unverifiable=(),
    wheels=(),
):
    return InventoryEntry(
        name=name,
        version=version,
        source_kind=source_kind,
        source_ref=source_ref,
        hashes=hashes if hashes is not None else {"sha256": ["a" * 64]},
        wheels=list(wheels),
        sdist=None,
        markers=None,
        categories=["default"],
        unverifiable=list(unverifiable),
    )


def make_inventory(entries):
    return Inventory(entries=list(entries), target=dict(PY312))


def validate_1_6(payload):
    validator = make_schemabased_validator(OutputFormat.JSON, SchemaVersion.V1_6)
    error = validator.validate_str(payload)
    assert error is None, f"schema validation failed: {error!s}"


def test_schema_validation_pylock_source(tmp_path):
    path = write_pylock(tmp_path, [PYLOCK_INDEX_PKG])
    inventory = select_inventory(lock_path=path, environment=PY312)
    payload = generate_sbom(inventory)
    validate_1_6(payload)


def test_schema_validation_legacy_pipfile_lock_source(tmp_path):
    lock = {
        "_meta": {"sources": [{"name": "pypi", "url": "https://pypi.org/simple"}]},
        "default": {
            "requests": {
                "version": "==2.31.0",
                "hashes": ["sha256:" + "e" * 64],
            }
        },
        "develop": {},
    }
    path = write_pipfile_lock(tmp_path, lock)
    inventory = select_inventory(lock_path=path, environment=PY312)
    payload = generate_sbom(inventory)
    validate_1_6(payload)


def test_schema_validation_empty_inventory():
    payload = generate_sbom(make_inventory([]))
    validate_1_6(payload)


def test_no_dependency_edges_emitted(tmp_path):
    path = write_pylock(tmp_path, [PYLOCK_INDEX_PKG])
    inventory = select_inventory(lock_path=path, environment=PY312)
    bom = json.loads(generate_sbom(inventory))
    assert "dependencies" not in bom


def test_component_shape_and_purl(tmp_path):
    path = write_pylock(tmp_path, [PYLOCK_INDEX_PKG])
    inventory = select_inventory(lock_path=path, environment=PY312)
    bom = json.loads(generate_sbom(inventory))
    [component] = bom["components"]
    assert component["type"] == "library"
    assert component["name"] == "six"
    assert component["version"] == "1.11.0"
    assert component["purl"] == "pkg:pypi/six@1.11.0"
    assert "licenses" not in component
    assert "description" not in component
    assert "externalReferences" not in component


def test_hashes_mapped_and_unsupported_algorithms_dropped(tmp_path):
    entry = make_entry(
        hashes={
            "sha256": ["1" * 64],
            "sha384": ["2" * 96],
            "sha512": ["3" * 128],
            "sha1": ["4" * 40],
            "md5": ["5" * 32],
        }
    )
    bom = json.loads(generate_sbom(make_inventory([entry])))
    [component] = bom["components"]
    algs = {h["alg"] for h in component["hashes"]}
    assert algs == {"SHA-256", "SHA-384", "SHA-512"}
    contents = {h["content"] for h in component["hashes"]}
    assert contents == {"1" * 64, "2" * 96, "3" * 128}


def test_gap_properties_emitted_when_unverifiable(tmp_path):
    entry = make_entry(unverifiable=["no-digest", "mutable-ref"])
    bom = json.loads(generate_sbom(make_inventory([entry])))
    [component] = bom["components"]
    props = {p["name"]: p["value"] for p in component["properties"]}
    assert props["pipenv:evidence"] == "no-digest,mutable-ref"
    meta_props = {p["name"]: p["value"] for p in bom["metadata"]["properties"]}
    assert meta_props["pipenv:evidence-gaps"] == "1"


def test_no_gaps_no_evidence_properties(tmp_path):
    entry = make_entry()
    bom = json.loads(generate_sbom(make_inventory([entry])))
    [component] = bom["components"]
    component_props = {p["name"] for p in component.get("properties", [])}
    assert "pipenv:evidence" not in component_props
    meta_props = {p["name"] for p in bom.get("metadata", {}).get("properties", [])}
    assert "pipenv:evidence-gaps" not in meta_props


def test_gap_count_counts_entries_with_gaps():
    entries = [
        make_entry(name="a", version="1.0", unverifiable=["no-digest"]),
        make_entry(
            name="b", version="2.0", unverifiable=["mutable-ref", "marker-unevaluatable"]
        ),
        make_entry(name="c", version="3.0"),
    ]
    bom = json.loads(generate_sbom(make_inventory(entries)))
    meta_props = {p["name"]: p["value"] for p in bom["metadata"]["properties"]}
    assert meta_props["pipenv:evidence-gaps"] == "2"


def test_strict_mode_raises_and_emits_nothing(tmp_path):
    no_artifacts = {
        k: v for k, v in CLEAN_INDEX_PKG.items() if k not in ("wheels", "sdist")
    }
    path = write_pylock(tmp_path, [no_artifacts])
    inventory = select_inventory(lock_path=path, environment=PY312)
    assert inventory.has_gaps
    with pytest.raises(SbomError):
        generate_sbom(inventory, strict=True)


def test_strict_mode_passes_when_no_gaps(tmp_path):
    path = write_pylock(tmp_path, [CLEAN_INDEX_PKG])
    inventory = select_inventory(lock_path=path, environment=PY312)
    assert not inventory.has_gaps
    payload = generate_sbom(inventory, strict=True)
    validate_1_6(payload)


def test_sentinel_credentials_and_paths_never_appear():
    secret_url = "https://user:hunter2@pypi.example.com/simple/?token=hunter2"
    wheel = ArtifactRef(
        filename="secret-1.0-py3-none-any.whl",
        url="https://user:hunter2@files.example.com/secret/secret-1.0-py3-none-any.whl?token=hunter2",
        hashes={"sha256": "f" * 64},
    )
    entry = make_entry(
        name="secret",
        version="1.0",
        source_kind="index",
        source_ref=secret_url,
        wheels=[wheel],
    )
    path_entry = make_entry(
        name="pathpkg",
        version="0.1",
        source_kind="path",
        source_ref="/home/someuser/secret/x.whl",
    )
    payload = generate_sbom(make_inventory([entry, path_entry]))
    assert "hunter2" not in payload
    assert "/home/" not in payload
    assert "user:hunter2" not in payload
    assert "token=" not in payload


def test_source_property_host_only_no_path():
    entry = make_entry(
        source_kind="index",
        source_ref="https://user:hunter2@pypi.example.com/simple/?token=hunter2",
    )
    bom = json.loads(generate_sbom(make_inventory([entry])))
    [component] = bom["components"]
    props = {p["name"]: p["value"] for p in component["properties"]}
    assert props["pipenv:source"] == "index pypi.example.com"


def test_source_property_path_uses_basename_only():
    entry = make_entry(source_kind="path", source_ref="/home/someuser/secret/x.whl")
    bom = json.loads(generate_sbom(make_inventory([entry])))
    [component] = bom["components"]
    props = {p["name"]: p["value"] for p in component["properties"]}
    assert props["pipenv:source"] == "path x.whl"


@pytest.mark.parametrize(
    ("source_ref", "expected"),
    [
        ("C:\\Users\\someuser\\secret\\x.whl", "path x.whl"),
        ("\\\\server\\share\\secret\\x.whl", "path x.whl"),
        ("C:\\Users\\someuser\\proj\\", "path proj"),
    ],
)
def test_source_property_windows_path_uses_basename_only(source_ref, expected):
    entry = make_entry(source_kind="path", source_ref=source_ref)
    payload = generate_sbom(make_inventory([entry]))
    assert "someuser" not in payload
    assert "secret" not in payload
    bom = json.loads(payload)
    [component] = bom["components"]
    props = {p["name"]: p["value"] for p in component["properties"]}
    assert props["pipenv:source"] == expected


def test_source_property_editable_and_vcs():
    editable = make_entry(
        name="ed", source_kind="editable", source_ref="/home/someuser/proj"
    )
    vcs = make_entry(
        name="vcs",
        source_kind="vcs",
        source_ref="https://github.com/example/pkg.git",
        unverifiable=["mutable-ref"],
    )
    bom = json.loads(generate_sbom(make_inventory([editable, vcs])))
    props = {
        c["name"]: {p["name"]: p["value"] for p in c["properties"]}
        for c in bom["components"]
    }
    assert props["ed"]["pipenv:source"] == "editable"
    assert props["vcs"]["pipenv:source"] == "vcs github.com"


def test_deterministic_output_bytes():
    inventory = make_inventory(
        [
            make_entry(name="alpha", version="1.0.0"),
            make_entry(name="beta", version="2.0.0", unverifiable=["no-digest"]),
        ]
    )
    first = generate_sbom(inventory)
    second = generate_sbom(inventory)
    assert first == second


def test_deterministic_output_across_hash_seeds():
    script = (
        "from pipenv.utils.cyclonedx_sbom import generate_sbom\n"
        "from pipenv.utils.supply_chain import ArtifactRef, Inventory, InventoryEntry\n"
        "e = InventoryEntry(name='pkg', version='1.0', source_kind='index',\n"
        "    source_ref='https://pypi.org/simple', hashes={'sha256': ['a' * 64]},\n"
        "    wheels=[], sdist=None, markers=None, categories=['default'],\n"
        "    unverifiable=['no-digest'])\n"
        "print(generate_sbom(Inventory(entries=[e], target={})), end='')\n"
    )
    env_base = dict(os.environ)
    outputs = []
    for seed in ("0", "1", "random"):
        env = dict(env_base, PYTHONHASHSEED=seed)
        result = subprocess.run(
            [sys.executable, "-c", script],
            capture_output=True,
            check=True,
            env=env,
            text=True,
        )
        outputs.append(result.stdout)
    assert outputs[0] == outputs[1] == outputs[2]


def test_pylock_fixture_end_to_end_round_trip(tmp_path):
    path = write_pylock(tmp_path, [PYLOCK_INDEX_PKG])
    inventory = select_inventory(lock_path=path, environment=PY312)
    payload = generate_sbom(inventory)
    validate_1_6(payload)
    assert "hunter2" not in payload


def test_requires_python_mismatch_propagates(tmp_path):
    from pipenv.utils.supply_chain import SupplyChainError

    pkg = dict(PYLOCK_INDEX_PKG)
    path = write_pylock(tmp_path, [pkg], name="pylock.toml")
    # pylock with requires-python that excludes the target interpreter
    doc = tomlkit.document()
    doc["lock-version"] = "1.0"
    doc["created-by"] = "test"
    doc["requires-python"] = ">=3.99"
    doc["default-groups"] = ["default"]
    doc["packages"] = [pkg]
    path.write_text(tomlkit.dumps(doc), encoding="utf-8")
    with pytest.raises(SupplyChainError):
        select_inventory(lock_path=path, environment=PY312)


def test_same_version_from_distinct_sources_has_unique_refs(tmp_path):
    pin = {"version": "==1.0", "hashes": ["sha256:" + "a" * 64]}
    lock = {
        "_meta": {"sources": [{"url": "https://pypi.org/simple"}]},
        "default": {"demo": pin},
        "develop": {"demo": {**pin, "file": "https://files.example.org/demo.whl"}},
    }
    inventory = select_inventory(
        lock_path=write_pipfile_lock(tmp_path, lock), environment=PY312
    )
    components = json.loads(generate_sbom(inventory))["components"]
    assert len({c["bom-ref"] for c in components}) == 2
    assert {
        p["value"]
        for c in components
        for p in c["properties"]
        if p["name"] == "pipenv:source"
    } == {"index pypi.org", "url files.example.org"}


def _setup_project_with_both_locks(tmp_path, monkeypatch):
    (tmp_path / "pyproject.toml").write_text(
        "[project]\n"
        'name = "demo"\n'
        'version = "0.1.0"\n'
        'dependencies = ["six"]\n'
        "\n"
        "[project.optional-dependencies]\n"
        'cli = ["click"]\n'
        "\n"
        "[tool.pipenv]\n"
        'lock_format = "both"\n',
        encoding="utf-8",
    )
    write_pipfile_lock(
        tmp_path,
        {
            "_meta": {"sources": [{"name": "pypi", "url": "https://pypi.org/simple"}]},
            "default": {
                "six": {
                    "version": "==1.11.0",
                    "hashes": ["sha256:" + "a" * 64],
                }
            },
            "develop": {},
        },
    )
    extra_pkg = {
        "name": "click",
        "version": "8.1.7",
        "index": "https://pypi.org/simple",
        "marker": "'cli' in extras",
        "wheels": [
            {
                "name": "click-8.1.7-py3-none-any.whl",
                "url": "https://files.pythonhosted.org/click-8.1.7-py3-none-any.whl",
                "hashes": {"sha256": "e" * 64},
            }
        ],
    }
    doc = tomlkit.document()
    doc["lock-version"] = "1.0"
    doc["created-by"] = "test"
    doc["default-groups"] = ["default"]
    doc["dependency-groups"] = []
    doc["extras"] = ["cli"]
    doc["packages"] = [
        dict(CLEAN_INDEX_PKG, marker="'default' in dependency_groups"),
        extra_pkg,
    ]
    (tmp_path / "pylock.toml").write_text(tomlkit.dumps(doc), encoding="utf-8")

    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("PIPENV_PIPFILE", raising=False)
    monkeypatch.delenv("PIPENV_LOCKFILE", raising=False)
    monkeypatch.setenv("PIPENV_IGNORE_VIRTUALENVS", "1")
    monkeypatch.setenv("PIPENV_DONT_LOAD_ENV", "1")


def test_sbom_command_extras_reads_pylock_when_lock_format_both(
    tmp_path, monkeypatch, capsys
):
    from pipenv.cli import cli

    _setup_project_with_both_locks(tmp_path, monkeypatch)
    monkeypatch.setattr(sys, "argv", ["pipenv", "sbom", "--extras", "cli"])

    assert cli() == 0
    payload = capsys.readouterr().out
    validate_1_6(payload)
    bom = json.loads(payload)
    assert {c["name"] for c in bom["components"]} == {"click", "six"}


def test_sbom_command_unknown_extra_exits_2(tmp_path, monkeypatch, capsys):
    from pipenv.cli import cli

    _setup_project_with_both_locks(tmp_path, monkeypatch)
    monkeypatch.setattr(sys, "argv", ["pipenv", "sbom", "--extras", "clii"])

    with pytest.raises(SystemExit) as exc:
        cli()
    assert exc.value.code == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    err = " ".join(captured.err.split())
    assert "Unknown extra(s): 'clii'" in err
    assert "Available extras in pylock.toml: cli." in err


def test_verify_command_extras_reads_pylock_when_lock_format_both(
    tmp_path, monkeypatch, capsys
):
    from pipenv.cli import cli

    _setup_project_with_both_locks(tmp_path, monkeypatch)
    wheelhouse = tmp_path / "wheels"
    wheelhouse.mkdir()
    monkeypatch.setattr(
        sys,
        "argv",
        ["pipenv", "verify", "--artifacts", str(wheelhouse), "--extras", "cli"],
    )

    with pytest.raises(SystemExit) as exc:
        cli()
    assert exc.value.code == 1
    statuses = {line.split(" (", 1)[0] for line in capsys.readouterr().err.splitlines()}
    assert "six==1.11.0: missing" in statuses
    assert "click==8.1.7: missing" in statuses


def test_verify_command_unknown_extra_exits_2(tmp_path, monkeypatch, capsys):
    from pipenv.cli import cli

    _setup_project_with_both_locks(tmp_path, monkeypatch)
    wheelhouse = tmp_path / "wheels"
    wheelhouse.mkdir()
    monkeypatch.setattr(
        sys,
        "argv",
        ["pipenv", "verify", "--artifacts", str(wheelhouse), "--extras", "clii"],
    )

    with pytest.raises(SystemExit) as exc:
        cli()
    assert exc.value.code == 2
    err = " ".join(capsys.readouterr().err.split())
    assert "Unknown extra(s): 'clii'" in err
    assert "Available extras in pylock.toml: cli." in err
