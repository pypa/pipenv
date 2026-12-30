import pytest

from benchmarks.performance.report import lock_summary, paired_stats, summarize_spans


def test_overlapping():
    events = [
        {
            "version": 1,
            "pid": 1,
            "trial": "a",
            "phase": phase,
            "span": i,
            "status": "error" if i == 2 else "ok",
            "start_ns": left,
            "end_ns": r,
        }
        for i, (phase, left, r) in enumerate(
            [("lock", 1, 8), ("resolve", 2, 7), ("resolve", 6, 9)]
        )
    ]
    s = summarize_spans(events, bounds={"a": (0, 10), "b": (0, 4)})
    assert s["a"]["covered_ns"] == 8
    assert s["a"]["phase_ns"] == {"lock": 7, "resolve": 7}
    assert s["a"]["unassigned_ns"] == 2
    assert s["a"]["failures"] == 1
    assert s["a"]["child_cpu"][0]["child_user_s"] is None
    assert s["b"]["unassigned_ns"] == 4
    with pytest.raises(ValueError, match="duplicate"):
        summarize_spans(events + events)
    with pytest.raises(ValueError, match="outside"):
        summarize_spans(events, bounds={"a": (0, 8)})


def pair(i, a, b):
    return [
        {"pair": i, "arm": arm, "elapsed_s": v, "valid": True}
        for arm, v in zip(("base", "candidate"), (a, b), strict=True)
    ]


def test_stats():
    rows = [r for i in range(1, 11) for r in pair(i, i, 2 * i)]
    rows += pair(11, 1, 2)[:1] + pair(12, 2, 100)
    rows[-1].update(valid=False, reason="timeout")
    stats = paired_stats(rows)
    assert stats["base"] == {"median_s": 5.5, "p90_s": 9}
    assert stats["candidate"]["median_s"] == 11
    assert stats["delta"]["median_s"] == stats["base"]["median_s"]
    assert stats["repeat"] and stats["pairs"] == 10
    assert stats["invalid"] == [
        {"pair": 11, "errors": {"candidate": "missing"}},
        {"pair": 12, "errors": {"candidate": "timeout"}},
    ]
    assert not paired_stats(pair(1, 100, 105))["repeat"]
    assert paired_stats(pair(1, 0, 1))["change_pct"] is None
    assert paired_stats(pair(1, 1, float("nan")))["pairs"] == 0
    with pytest.raises(ValueError, match="duplicate"):
        paired_stats(rows + rows)
    rows[0]["fixture"] = "different"
    with pytest.raises(ValueError, match="mixed"):
        paired_stats(rows)


def test_allowed_hashes_are_not_downloads():
    lock = {
        "_meta": {"sources": [{"url": "PRIVATE"}]},
        "default": {
            "demo": {
                "hashes": ["b", "a"],
                "index": "public",
                "version": "==1",
                "markers": "os_name == 'posix'",
            }
        },
    }
    assert lock_summary(lock) == [
        {
            "category": "default",
            "name": "demo",
            "source": "public",
            "version": "==1",
            "marker": "os_name == 'posix'",
            "allowed_hashes": ["a", "b"],
        }
    ]
