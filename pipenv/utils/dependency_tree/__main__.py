"""Private worker for graph and update, run by the project's interpreter."""

import argparse
import json
import sys
from importlib.metadata import distributions
from pathlib import Path


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "mode", choices=("ascii", "unicode", "json", "json-tree", "dependents")
    )
    parser.add_argument("--reverse", action="store_true")
    parser.add_argument("--root-extras", type=json.loads)
    args = parser.parse_args()

    # Capture the project paths before making Pipenv's own installation visible.
    paths = sys.path.copy()
    if sys.prefix != sys.base_prefix:
        paths = [p for p in paths if Path(p).is_relative_to(sys.prefix)]
    sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
    from pipenv.utils.dependency_tree import PackageDAG

    tree = PackageDAG.from_pkgs(
        distributions(path=paths), explicit_extras=True, root_extras=args.root_extras
    )
    if args.mode == "dependents":
        print(json.dumps(tree.dependents()))
        return
    if args.reverse:
        tree = tree.reverse()
    if args.mode in {"json", "json-tree"}:
        print(json.dumps(tree.flat() if args.mode == "json" else tree.nested(), indent=4))
    else:
        print("\n".join(tree.text(unicode_tree=args.mode == "unicode")))


if __name__ == "__main__":
    main()
