"""Private worker for graph and update, run by the project's interpreter."""

import argparse
import json
import sys
from importlib.metadata import distributions
from pathlib import Path


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--reverse", action="store_true")
    parser.add_argument("--dependents", action="store_true")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--json-tree", action="store_true")
    parser.add_argument("--encoding", default="utf-8")
    args = parser.parse_args()

    # Capture the project paths before making Pipenv's own installation visible.
    paths = sys.path.copy()
    if sys.prefix != sys.base_prefix:
        paths = [p for p in paths if Path(p).is_relative_to(sys.prefix)]
    sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
    from pipenv.utils.dependency_tree import PackageDAG

    tree = PackageDAG.from_pkgs(distributions(path=paths), explicit_extras=True)
    if args.dependents:
        print(json.dumps(tree.dependents()))
        return
    if args.reverse:
        tree = tree.reverse()
    if args.json or args.json_tree:
        print(json.dumps(tree.flat() if args.json else tree.nested(), indent=4))
    else:
        print("\n".join(tree.text(args.encoding)))


if __name__ == "__main__":
    main()
