from email import message_from_bytes
from itertools import product
from zipfile import ZipFile

import pytest

from pipenv.patched.pip._vendor.packaging.requirements import Requirement
from tests.parity.cases_search import CASES


@pytest.mark.parametrize("builder", CASES, ids=lambda b: b.id)
def test_diamond(tmp_path, builder):
    case = builder(tmp_path)

    def metadata(name):
        for path in (tmp_path / "local" / name).glob("*.whl"):
            with ZipFile(path) as wheel:
                key = next(k for k in wheel.namelist() if k.endswith("/METADATA"))
                yield message_from_bytes(wheel.read(key))

    solutions = [
        (parent["Version"], leaf["Version"])
        for parent, sibling, leaf in product(
            *map(metadata, ("parent", "sibling", "leaf"))
        )
        if all(
            leaf["Version"] in Requirement(p["Requires-Dist"]).specifier
            for p in (parent, sibling)
        )
    ]
    if builder.family == "backtracking":
        assert solutions == [("1.0", "1.0")]
        assert len(case.pins) == 3
    else:
        assert not solutions and case.packages == ("leaf",)
        assert (case.previous is not None) == builder.id.endswith("_existing")
