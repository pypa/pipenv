from dataclasses import replace

import pytest

from tests.parity.contract import Builder, Target, example, select


@pytest.mark.parametrize(
    "changes",
    [{"pins": ()}, {"failure": "oops"}, {"failure": "conflict"}, {"id": "../bad"}],
)
def test_invalid_cases(changes):
    with pytest.raises(ValueError):
        replace(example()[0], **changes)


def test_selection():
    case, good, bad = example()
    assert good[0].lock == good[1].lock and bad.failure
    b = Builder(case.id, case.family, lambda root: case)
    assert select([b], "core") == [b]
    with pytest.raises(ValueError):
        select([b, b], "extended")
    with pytest.raises(ValueError):
        Target("linux", {"sys_platform": "linux"})
