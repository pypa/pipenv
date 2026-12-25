"""Installed graph behavior shared by graph, update and outdated."""

import runpy
import sys
from email.message import Message
from types import SimpleNamespace

from pipenv.patched.pip._vendor.packaging.specifiers import SpecifierSet
from pipenv.utils.dependency_tree import PackageDAG


def _dist(name, requires=(), extras=(), version="1.0"):
    metadata = Message()
    metadata["Name"] = name
    for extra in extras:
        metadata["Provides-Extra"] = extra
    return SimpleNamespace(metadata=metadata, version=version, requires=requires)


def _tree(*dists):
    return PackageDAG.from_pkgs(dists, explicit_extras=True)


def test_importing_graph_worker_keeps_sys_path():
    before = sys.path.copy()
    runpy.run_module("pipenv.utils.dependency_tree.__main__")
    assert sys.path == before


def test_reverse_dependencies_direct_dependent_keeps_its_specifier():
    tree = _tree(
        _dist("protobuf"),
        _dist("google-api-core", ["protobuf>=3.19.5,<5.0.0.dev0"]),
    )

    deps = tree.dependents()

    ((dependent, spec),) = deps["protobuf"]
    assert dependent == "google-api-core"
    assert SpecifierSet(spec) == SpecifierSet(">=3.19.5,<5.0.0.dev0")
    assert "google-api-core" not in deps


def test_reverse_dependencies_include_transitive_dependents_as_any():
    tree = _tree(
        _dist("c"),
        _dist("b", ["c==1.0"]),
        _dist("a", ["b>=2"]),
    )

    deps = tree.dependents()

    assert {d for d, _ in deps["c"]} == {"b", "a"}
    specs = dict(deps["c"])
    assert specs["a"] == "Any"  # only transitive: b's spec says nothing about a
    assert SpecifierSet(specs["b"]) == SpecifierSet("==1.0")


def test_reverse_dependencies_ignore_uninstalled_extras_and_bad_requirements():
    tree = _tree(
        _dist("dep"),
        _dist(
            "pkg",
            [
                "dep",
                "missing>=1",
                'dep[extra]; extra == "test"',
                "not a requirement ???",
            ],
        ),
    )

    deps = tree.dependents()

    assert deps["dep"] == [("pkg", "Any")]
    assert "missing" not in deps


def test_reverse_dependencies_normalizes_names_and_survives_cycles():
    tree = _tree(
        _dist("Foo_Bar", ["baz"]),
        _dist("baz", ["foo-bar"]),
    )

    deps = tree.dependents()

    assert deps["foo-bar"] == [("baz", "Any")]
    assert deps["baz"] == [("foo-bar", "Any")]


def test_extras_follow_only_the_requesting_parent_in_both_directions():
    tree = _tree(
        _dist("client", ["library[tools]"]),
        _dist("other", ["library"]),
        _dist("Library", ['helper[cli]; extra == "tools"'], extras=["tools"]),
        _dist("helper", ['leaf; extra == "cli"'], extras=["cli"]),
        _dist("leaf"),
    )
    client, other = tree.nested()
    library = client["dependencies"][0]
    assert library["package_name"] == "Library"
    helper = library["dependencies"][0]
    assert helper["extra"] == "tools"
    assert helper["dependencies"][0]["extra"] == "cli"
    assert not other["dependencies"][0]["dependencies"]
    assert dict(tree.dependents()["leaf"]) == {
        "client": "Any",
        "library": "Any",
        "helper": "Any",
    }
    leaf = tree.reverse().nested()[0]
    library = leaf["dependencies"][0]["dependencies"][0]
    assert [d["key"] for d in library["dependencies"]] == ["client"]


def test_first_distribution_wins_and_inactive_markers_are_ignored():
    tree = _tree(
        _dist("Demo_Pkg", ["missing>=1", 'inactive; python_version < "2"']),
        _dist("demo-pkg", version="2.0"),
    )
    (item,) = tree.flat()
    assert item["package"]["installed_version"] == "1.0"
    assert item["dependencies"] == [
        {
            "key": "missing",
            "package_name": "missing",
            "installed_version": "?",
            "required_version": ">=1",
        }
    ]


def test_tree_stops_at_cycles_and_keeps_shared_children():
    tree = _tree(
        _dist("root", ["a", "b"]),
        _dist("a", ["b"]),
        _dist("b", ["a"]),
    )
    a, b = tree.nested()[0]["dependencies"]
    assert a["dependencies"][0]["key"] == "b"
    assert b["dependencies"][0]["key"] == "a"
    assert not a["dependencies"][0]["dependencies"]
    assert not b["dependencies"][0]["dependencies"]
