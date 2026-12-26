import json
from dataclasses import replace

import pytest

from tests.parity.compare import compare, observe, replay
from tests.parity.contract import Pin, example
from tests.parity.targets import TARGETS


def _lock(outcome, **attrs):
    entry = {"version": "==1", **attrs}
    return replace(outcome, lock=json.dumps({"default": {"leaf": entry}}).encode())


@pytest.mark.parametrize(
    "field,value",
    [
        ("hashes", ["sha256:bad"]),
        ("version", "==1+local"),
        ("index", "wrong"),
        ("ref", "wrong"),
        ("subdirectory", "sub"),
        ("editable", True),
        ("extras", ["test"]),
        ("file", "file:///different.whl"),
    ],
)
def test_changed_pin(field, value):
    case, (pip, pure), _ = example()
    changed = _lock(pure, **{field: value})
    assert field in {d.field for d in compare(case, [pip, changed])}
    assert replay(case, pure, changed)
    assert not replay(case, pure, pure)


def test_absent_lost_group_and_forbidden():
    case, (pip, pure), _ = example()
    assert compare(case, [pip, replace(pure, lock=b"{}")])
    moved = replace(pure, lock=pure.lock.replace(b"default", b"docs"))
    diffs = compare(case, [pip, moved])
    assert {d.category for d in diffs} == {"docs", "default"}
    assert compare(replace(case, forbidden=(("default", "Leaf"),)), [pip, pure])


def test_equal_but_wrong():
    case, outcomes, _ = example()
    for pin in [
        Pin("leaf", "2"),
        Pin("leaf", hashes=("sha256:good",)),
        Pin("leaf", index="private"),
    ]:
        differences = compare(replace(case, pins=(pin,)), outcomes)
        assert {d.backend for d in differences} == {"pip", "pure-python"}


def test_marker_expression_and_truth():
    case, (pip, pure), _ = example()
    conditional = _lock(
        pure, markers="sys_platform == 'win32' and python_version < '3.13'"
    )
    differences = compare(case, [pip, conditional])
    excluded = {d.target for d in differences if d.field == "active"}
    assert {"win32-3.13", "darwin-3.11", "linux-3.15"} <= excluded
    assert "win32-3.12" not in excluded
    always = _lock(pure, markers="python_version >= '3.0'")
    assert [d.field for d in compare(case, [pip, always])] == ["markers"]
    assert len(TARGETS) == 16


def test_relocation_and_unordered_data(tmp_path):
    case, outcomes, _ = example()
    case = replace(case, pins=(Pin("a-demo", "1"),))
    observed = []
    for outcome, name, order in zip(
        outcomes, ["A_Demo", "a-demo"], [["a", "b"], ["b", "a"]], strict=True
    ):
        root = tmp_path / outcome.backend
        entry = {
            "version": "==1",
            "path": str(root / "demo"),
            "extras": order,
            "hashes": order,
        }
        observed.append(
            replace(
                outcome,
                root=str(root),
                lock=json.dumps({"default": {name: entry}}).encode(),
            )
        )
    assert not compare(case, observed)


def test_sole_source_and_changed_origin():
    case, (pip, pure), _ = example()

    def source(outcome, url):
        lock = json.loads(outcome.lock)
        lock["_meta"] = {"sources": [{"name": "local", "url": url}]}
        return replace(outcome, lock=json.dumps(lock).encode())

    left = source(pip, "file:///index")
    right = source(_lock(pure, index="local"), "file:///index/")
    assert not compare(case, [left, right])
    assert observe(left).pins[0].index is None
    assert observe(right).pins[0].index == "local"
    assert compare(case, [left, source(right, "file:///other")])


@pytest.mark.parametrize("previous", [None, b"original"])
def test_failure_identity_and_publication(previous):
    case, outcomes, _ = example()
    case = replace(
        case, pins=(), failure="conflict", packages=("leaf",), previous=previous
    )
    a, b = [
        replace(o, failure="conflict", packages=("leaf",), lock=previous)
        for o in outcomes
    ]
    assert not compare(case, [a, b])
    for changed in [
        outcomes[1],
        replace(b, failure="artifact"),
        replace(b, packages=("other",)),
        replace(b, lock=b"modified"),
    ]:
        assert compare(case, [a, changed])
    assert compare(case, [replace(a, failure="crash"), replace(b, failure="timeout")])


def test_incomplete_evidence():
    case, (pip, pure), _ = example()
    for bad in [
        pip,
        replace(pure, dispatched=()),
        replace(pure, dispatched=("pure-python", "pip")),
        replace(pure, lock=None),
        replace(pure, lock=b"broken"),
    ]:
        assert compare(case, [pip, bad])


def test_relative_wheel_origin_and_incomplete_hashes(tmp_path):
    case, (pip, pure), _ = example()
    wheel = tmp_path / "shared dir" / "demo.whl"
    case = replace(case, pins=(Pin("leaf", file=wheel.as_uri(), hashes=("sha256:ok",)),))
    left = _lock(replace(pip, root=str(tmp_path / "pip")), file="../shared dir/demo.whl")
    right = _lock(
        replace(pure, root=str(tmp_path / "pure")), path=str(wheel), hashes=["sha256:ok"]
    )
    assert {d.field for d in compare(case, [left, right])} == {"hashes"}
    wrong = replace(left, lock=left.lock.replace(b"demo.whl", b"wrong.whl"))
    assert "file" in {d.field for d in compare(case, [wrong, right])}
