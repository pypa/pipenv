"""A diamond with one solution, then remove the only compatible parent."""

from functools import partial

from tests.parity.contract import Builder, Case, Pin
from tests.parity.sources import Index, digest


def _build(root, *, name, conflict=False, existing=False):
    index = Index(root)
    first = index.wheel("leaf", "1.0")
    index.wheel("leaf", "2.0")
    index.wheel("parent", "2.0", requires=["leaf>=2"])
    sibling = index.wheel("sibling", "1.0", requires=["leaf<2"])
    manifest = index.source + '[packages]\nparent="*"\nsibling="*"\n'
    if conflict:
        return Case(
            name,
            "unsatisfiable",
            manifest,
            failure="conflict",
            packages=("leaf",),
            previous=(
                b'{"_meta": {"pipfile-spec": 6}, "default": {}, "develop": {}}\r\n'
                if existing
                else None
            ),
        )
    parent = index.wheel("parent", "1.0", requires=["leaf>=1"])
    pins = tuple(
        Pin(pkg, "1.0", hashes=(digest(wheel),))
        for pkg, wheel in (("parent", parent), ("sibling", sibling), ("leaf", first))
    )
    return Case(
        name, "backtracking", manifest, pins, install=tuple((p.name, "1.0") for p in pins)
    )


CASES = (
    Builder("backtracking", "backtracking", partial(_build, name="backtracking")),
    *(
        Builder(
            name,
            "unsatisfiable",
            partial(_build, name=name, conflict=True, existing=existing),
        )
        for name, existing in (
            ("unsatisfiable_new", False),
            ("unsatisfiable_existing", True),
        )
    ),
)
