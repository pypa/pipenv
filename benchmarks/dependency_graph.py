"""Run PYTHONPATH="$PWD" python benchmarks/dependency_graph.py from the checkout.

Use --snapshot FILE on both revisions and diff the JSON independently of timings.
Use --optimized only after direct parent lookup no longer expands nested paths.
"""

import argparse
import json
import statistics
import time
from email.message import Message
from importlib.metadata import PathDistribution, distributions
from pathlib import Path
from types import SimpleNamespace

from pipenv.environment import Environment
from pipenv.utils.dependency_tree import PackageDAG


def measure(label, run):
    run()
    samples = []
    for _ in range(7):
        start = time.perf_counter()
        result = run()
        samples.append((time.perf_counter() - start) * 1000)
    print(f"{label} median {statistics.median(samples):.3f} ms")
    return result


def installed_graph():
    paths = [d._path for d in distributions() if isinstance(d, PathDistribution)]

    def build():
        packages = (PathDistribution(path) for path in paths)
        return PackageDAG.from_pkgs(packages, explicit_extras=True)

    measure(f"Graph construction ({len(paths)} distributions)", build)

    # Count reads separately to keep instrumentation out of the timed runs.
    class CountedDistribution(PathDistribution):
        reads = 0

        def read_text(self, filename):
            if filename in {"METADATA", "PKG-INFO"}:
                CountedDistribution.reads += 1
            return super().read_text(filename)

    PackageDAG.from_pkgs((CountedDistribution(p) for p in paths), explicit_extras=True)
    print(f"Metadata reads per build: {CountedDistribution.reads}")
    return sorted((d.name, d.version) for d in map(PathDistribution, paths))


class FixtureEnvironment(Environment):
    def __init__(self, requirements):
        super().__init__()
        self.packages = []
        for name, requires in requirements.items():
            metadata = Message()
            metadata["Name"] = name
            metadata["Version"] = "1.0"
            if name == "lib":
                metadata["Provides-Extra"] = "foo"
            for req in requires:
                metadata["Requires-Dist"] = req
            self.packages.append(
                SimpleNamespace(metadata=metadata, version="1.0", requires=requires)
            )

    def get_installed_packages(self):
        return self.packages


def measure_parents(size):
    requirements = {}
    expected = {}
    previous = []
    for i in range(size // 2):
        layer = [f"a{i}", f"b{i}"]
        for name in layer:
            requirements[name] = previous
            expected[name] = set()
            for child in requirements[name]:
                expected[child].add(name)
        previous = layer
    env = FixtureEnvironment(requirements)
    result = measure(f"Reverse dependencies ({size} nodes)", env.reverse_dependencies)
    actual = {name: set(info["parents"]) for name, info in result.items()}
    wrong = sum(actual.get(name) != parents for name, parents in expected.items())
    print(f"  Nodes with incorrect direct parents: {wrong}")
    return actual == expected


def snapshot(requirements):
    env = FixtureEnvironment(requirements)
    graph = PackageDAG.from_pkgs(env.packages, explicit_extras=True)
    data = {
        "requirements": requirements,
        "dependents": graph.dependents(),
        "parents": env.reverse_dependencies(),
    }
    for direction, tree in (("forward", graph), ("reverse", graph.reverse())):
        data[direction] = {
            "flat": tree.flat(),
            "nested": tree.nested(),
            "ascii": list(tree.text(unicode_tree=False)),
            "unicode": list(tree.text(unicode_tree=True)),
        }
    return data


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--optimized", action="store_true", help="verify and add 56 nodes"
    )
    parser.add_argument(
        "--snapshot", type=Path, help="save package list and fixture data"
    )
    args = parser.parse_args()
    installed = installed_graph()
    sizes = (18, 24, 28, 56) if args.optimized else (18, 24, 28)
    for size in sizes:
        correct = measure_parents(size)
        if args.optimized and not correct:
            raise SystemExit("Incorrect direct parents. Stopping before larger graphs.")
    if args.snapshot:
        data = {
            "installed": installed,
            "chain": snapshot({"a": ["b"], "b": ["c<3"], "c": []}),
            "diamond": snapshot({"a": ["b", "c"], "b": ["d"], "c": ["d"], "d": []}),
            "cycle": snapshot({"a": ["b"], "b": ["a"], "c": []}),
            "extras": snapshot(
                {
                    "app": ["lib[foo]"],
                    "lib": ['dep>=1; extra == "foo"', 'dep<3; extra == "foo"'],
                    "dep": [],
                }
            ),
        }
        args.snapshot.write_text(
            json.dumps(data, default=sorted, sort_keys=True, indent=2) + "\n",
            encoding="utf-8",
        )


if __name__ == "__main__":
    main()
