from dataclasses import replace

import pytest

from tests.parity import suite
from tests.parity.contract import CORE, EXTENDED, example


def test_discovery():
    for selection, families in (("core", CORE), ("extended", EXTENDED)):
        builders = suite.discover(selection)
        assert {b.family for b in builders} == set(families)
        assert [b.id for b in builders] == sorted({b.id for b in builders})


@pytest.mark.parametrize("candidate", [True, False])
def test_drift_and_default_dispatch(tmp_path, monkeypatch, candidate):
    case, good, _ = example()
    seen = []

    def run(case, backend, root, **opts):
        seen.append(root.name)
        out = next(o for o in good if o.backend == backend)
        if opts.get("implicit"):
            return replace(out, dispatched=("pip",))
        if root.name.endswith("-cold"):
            return replace(out, lock=b"{}")
        return out

    monkeypatch.setattr(suite.runner, "run", run)
    if not candidate:
        case = replace(case, family="repeatability")
    _, errors = suite.exercise(case, tmp_path, extended=True, candidate=candidate)
    assert {e.field for e in errors} == ({"dispatch"} if candidate else {"cold"})
    assert len(seen) == (3 if candidate else 6)


def test_runner_error_still_collects_other_backend(monkeypatch, tmp_path):
    case, good, _ = example()

    def fail_first(case, backend, root):
        if backend == "pip":
            raise OSError("unavailable")
        return good[1]

    monkeypatch.setattr(suite.runner, "run", fail_first)
    outcomes, errors = suite.exercise(case, tmp_path, extended=False, candidate=False)
    assert outcomes[0].failure == "crash"
    assert outcomes[1] == good[1]
    assert errors
