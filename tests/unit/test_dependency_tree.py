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


def test_cycle_and_self_loop_are_visible_without_changing_reverse_edges():
    packages = [
        _dist("Zoo", ["a-pkg>=1"]),
        _dist("A_Pkg", ["Zoo<2"]),
        _dist("solo", ["solo"]),
        _dist("independent"),
    ]
    for order in (packages, packages[::-1]):
        tree = _tree(*order)
        assert tree.dependents()["a-pkg"] == [("zoo", ">=1")]
        assert tree.dependents()["zoo"] == [("a-pkg", "<2")]
        for graph in (tree, tree.reverse()):
            assert len(graph.flat()) == 4
            roots = graph.nested()
            assert [r["key"] for r in roots] == ["a-pkg", "independent", "solo"]
            (child,) = roots[0]["dependencies"]
            assert child["key"] == "zoo"
            assert child["dependencies"] == roots[2]["dependencies"] == []
            for unicode_tree, prefix in ((True, "└── "), (False, "  - ")):
                lines = list(graph.text(unicode_tree=unicode_tree))
                assert lines[0] == "A_Pkg==1.0"
                assert lines[1].startswith(prefix + "Zoo")
                assert lines[2:] == ["independent==1.0", "solo==1.0"]


def test_linked_cycles_start_at_the_source_even_when_it_sorts_last():
    packages = [
        _dist("a", ["b"]),
        _dist("b", ["a"]),
        _dist("y", ["z"]),
        _dist("z", ["a", "y"]),
    ]
    for order in (packages, packages[::-1]):
        tree = _tree(*order)
        for graph, key in ((tree, "y"), (tree.reverse(), "a")):
            (root,) = graph.nested()
            assert root["key"] == key
            lines = list(graph.text(unicode_tree=True))
            assert len(lines) == 4
            assert {p["package"]["key"] for p in graph.flat()} == {"a", "b", "y", "z"}
            if graph is tree:
                assert all("├── " not in line for line in lines)


def test_cycle_activated_by_an_extra_is_visible_from_its_smallest_key():
    tree = _tree(_dist("a", ['z; extra == "foo"'], ["foo"]), _dist("z", ["a[foo]"]))
    (root,) = tree.nested()
    assert root["key"] == "a"
    assert root["dependencies"][0]["key"] == "z"


def test_rooted_cycle_and_shared_descendant_need_no_additional_roots():
    tree = _tree(
        _dist("root", ["a", "b"]),
        _dist("a", ["leaf"]),
        _dist("b", ["leaf"]),
        _dist("leaf", ["loop"]),
        _dist("loop", ["leaf"]),
    )
    (root,) = tree.nested()
    assert root["key"] == "root"
    assert [d["dependencies"][0]["key"] for d in root["dependencies"]] == ["leaf", "leaf"]


def test_active_extra_retains_each_distinct_constraint_for_requesting_parents():
    constraints = ['dep>=1; extra == "foo"', 'dep<3; extra == "foo"']
    for ordered in (constraints, constraints[::-1]):
        tree = _tree(
            _dist("app", ["lib[foo]"]),
            _dist("client", ["lib[foo]"]),
            _dist("other", ["lib"]),
            _dist(
                "lib",
                [
                    *ordered,
                    ordered[0],
                    'dep!=2; extra == "inactive"',
                    'missing; extra == "foo"',
                ],
                ["foo", "inactive"],
            ),
            _dist("dep"),
        )
        deps = tree.dependents()
        assert deps["dep"] == [
            ("app", "Any"),
            ("client", "Any"),
            ("lib", "<3"),
            ("lib", ">=1"),
        ]
        assert "missing" not in deps
        app, client, other = tree.nested()
        for parent in (app, client):
            children = parent["dependencies"][0]["dependencies"]
            assert sorted(d["required_version"] for d in children) == ["<3", ">=1"]
        assert not other["dependencies"][0]["dependencies"]


def test_same_target_with_different_nested_extras_expands_both_once():
    tree = _tree(
        _dist("app", ["lib[foo]"]),
        _dist("lib", ['dep[x]; extra == "foo"', 'dep[y]; extra == "foo"'], ["foo"]),
        _dist(
            "dep",
            ['left; extra == "x"', 'right; extra == "y"', 'lib[foo]; extra == "y"'],
            ["x", "y"],
        ),
        _dist("left"),
        _dist("right"),
    )
    deps = tree.dependents()
    assert (
        deps["left"] == deps["right"] == [("app", "Any"), ("dep", "Any"), ("lib", "Any")]
    )
    (app,) = tree.nested()
    branches = app["dependencies"][0]["dependencies"]
    assert sorted(d["dependencies"][0]["key"] for d in branches) == ["left", "right"]


def test_direct_parents_visit_each_edge_once_and_include_cycles():
    tree = _tree(
        _dist("root", ["a", "b"]),
        _dist("a", ["leaf<3"]),
        _dist("b", ["leaf>=1"]),
        _dist("leaf", ["a", "missing"]),
        _dist("isolated"),
    )
    visited = []

    def counted(edges):
        for edge in edges:
            visited.append(edge.key)
            yield edge

    tree.edges = {parent: counted(deps) for parent, deps in tree.edges.items()}
    direct = tree.direct_parents()
    assert sorted(visited) == ["a", "a", "b", "leaf", "leaf", "missing"]
    assert direct["leaf"]["parents"] == {"a", "b"}
    assert SpecifierSet(direct["leaf"]["required"]) == SpecifierSet(">=1,<3")
    assert direct["a"]["parents"] == {"root", "leaf"}
    assert direct["missing"]["parents"] == {"leaf"}
    assert direct["missing"]["installed"] == "?"
    assert not direct["isolated"]["parents"]
    assert direct["isolated"]["required"] == "1.0"


def test_direct_parents_retain_constraints_from_activated_extras():
    tree = _tree(
        _dist("app", ["lib[foo]"]),
        _dist("lib", ['dep<3; extra == "foo"', 'dep>=1; extra == "foo"'], ["foo"]),
        _dist("dep"),
    )
    direct = tree.direct_parents()
    assert direct["dep"]["parents"] == {"lib"}
    assert SpecifierSet(direct["dep"]["required"]) == SpecifierSet(">=1,<3")
    assert ("app", "Any") in tree.dependents()["dep"]


def test_read_distribution_metadata_once_per_build(tmp_path):
    from importlib.metadata import PathDistribution

    class CountedDistribution(PathDistribution):
        reads = 0

        def read_text(self, filename):
            if filename == "METADATA":
                self.reads += 1
            return super().read_text(filename)

    path = tmp_path / "lib-1.0.dist-info"
    path.mkdir()
    metadata = path / "METADATA"
    lib = CountedDistribution(path)
    inputs = (_dist("app", ["lib[foo]"]), lib, _dist("dep"))
    for reads, version in enumerate(("1.0", "2.0"), start=1):
        metadata.write_text(
            f"Name: lib\nVersion: {version}\nProvides-Extra: foo\n"
            f'Requires-Dist: dep>={version}; extra == "foo"\n'
        )
        graph = _tree(*inputs)
        (app,) = graph.nested()
        (library,) = app["dependencies"]
        assert library["installed_version"] == version
        assert library["dependencies"][0]["required_version"] == f">={version}"
        assert lib.reads == reads


def test_graph_reads_egg_info_requirements_and_skips_missing_names(tmp_path):
    from importlib.metadata import PathDistribution

    legacy = tmp_path / "legacy.egg-info"
    legacy.mkdir()
    (legacy / "PKG-INFO").write_text("Name: legacy\nVersion: 1.0\n")
    (legacy / "requires.txt").write_text("dep>=1\n")
    invalid = tmp_path / "invalid.dist-info"
    invalid.mkdir()
    (invalid / "METADATA").write_text("Version: 1.0\n")
    tree = _tree(
        PathDistribution(invalid),
        PathDistribution(legacy),
        _dist("legacy", version="2.0"),
        _dist("dep"),
    )
    (root,) = tree.nested()
    assert root["key"] == "legacy"
    assert root["installed_version"] == "1.0"
    assert tree.dependents() == {"dep": [("legacy", ">=1")]}


def test_duplicate_requires_dist_entries_are_one_edge():
    tree = _tree(
        _dist("app", ["dep>=1", "dep>=1", "Dep>=1", "dep<3"]),
        _dist("dep"),
    )

    # Identical copies (including a case-variant spelling) collapse to
    # one edge; the distinct bound stays a separate edge.
    (app,) = tree.nested()
    assert [d["required_version"] for d in app["dependencies"]] == [">=1", "<3"]
    assert (
        list(tree.text(unicode_tree=False)).count(
            "  - dep [required: >=1, installed: 1.0]"
        )
        == 1
    )
    flat_app = next(p for p in tree.flat() if p["package"]["key"] == "app")
    assert len(flat_app["dependencies"]) == 2
    reverse_dep = next(p for p in tree.reverse().flat() if p["package"]["key"] == "dep")
    assert len(reverse_dep["dependencies"]) == 2


def test_unconditional_edge_subsumes_identical_extra_copy():
    tree = _tree(
        _dist("app", ["lib[x]", "lib[y]", "lib"]),
        _dist(
            "lib",
            ["dep>=1", 'dep>=1; extra == "x"', 'dep>=1; extra == "y"'],
            ["x", "y"],
        ),
        _dist("dep"),
    )

    # The unconditional dep edge already shows under every lib request,
    # so the identical extra-activated copies add no duplicate rows.
    for parent in tree.nested():
        lib = parent["dependencies"][0]
        assert [d["key"] for d in lib["dependencies"]] == ["dep"]


def test_distinct_extras_each_reveal_the_same_dependency():
    tree = _tree(
        _dist("app", ["lib[x]"]),
        _dist("other", ["lib[y]"]),
        _dist(
            "lib",
            ['dep>=1; extra == "x"', 'dep>=1; extra == "y"'],
            ["x", "y"],
        ),
        _dist("dep"),
    )

    # Without an unconditional edge, each extra keeps its own copy so
    # requesting either extra alone still reveals dep.
    for parent in tree.nested():
        lib = parent["dependencies"][0]
        assert [d["key"] for d in lib["dependencies"]] == ["dep"]


def test_direct_parents_merge_missing_name_spellings():
    tree = _tree(
        _dist("app", ["Missing_Pkg>=1"]),
        _dist("other", ["missing-pkg<3"]),
    )

    direct = tree.direct_parents()

    assert direct["Missing_Pkg"] == {
        "installed": "?",
        "required": "<3,>=1",
        "parents": {"app", "other"},
    }
    assert "missing-pkg" not in direct
