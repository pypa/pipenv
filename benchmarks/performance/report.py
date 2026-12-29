"""Aggregate protocol-1 records. This module never reads raw subprocess logs."""

from collections import defaultdict
from math import ceil, isfinite
from statistics import median

REGRESSION_RATIO = 1.05


def _union(intervals):
    end = total = 0
    for left, right in sorted(intervals):
        total += max(0, right - max(end, left))
        end = max(end, right)
    return total


def summarize_spans(events, *, bounds=None):
    """Union overlapping intervals. Keep child CPU deltas per span to avoid
    summing nested or concurrent observations of the same process.
    """
    grouped = defaultdict(list)
    seen = set()
    for event in events:
        identity = event["trial"], event["pid"], event["span"]
        if event["version"] != 1 or identity in seen:
            raise ValueError("duplicate span or unsupported schema")
        seen.add(identity)
        if not 0 <= event["start_ns"] <= event["end_ns"]:
            raise ValueError("invalid interval")
        grouped[event["trial"]].append(event)

    results = {}
    for trial in grouped.keys() | (bounds or {}).keys():
        phases = defaultdict(list)
        cpu = []
        failures = 0
        for event in grouped[trial]:
            phases[event["phase"]].append((event["start_ns"], event["end_ns"]))
            failures += event["status"] != "ok"
            cpu.append(
                {
                    key: event.get(key)
                    for key in ("pid", "span", "child_user_s", "child_system_s")
                }
            )
        intervals = [item for group in phases.values() for item in group]
        covered = _union(intervals)
        unassigned = None
        if bounds and trial in bounds:
            lo, hi = bounds[trial]
            if lo > hi or any(start < lo or end > hi for start, end in intervals):
                raise ValueError("event outside trial")
            unassigned = hi - lo - covered
        results[trial] = {
            "covered_ns": covered,
            "unassigned_ns": unassigned,
            "phase_ns": {key: _union(items) for key, items in phases.items()},
            "child_cpu": cpu,
            "failures": failures,
        }
    return results


def _stats(values):
    if not values:
        return None
    return {
        "median_s": median(values),
        "p90_s": sorted(values)[ceil(0.9 * len(values)) - 1],
    }


def paired_stats(rows):
    """Summarize one contrast. Retries must have distinct pair IDs."""
    pairs = defaultdict(dict)
    identity = None
    for row in rows:
        key = tuple(
            row.get(k) for k in ("operation", "backend", "fixture", "snapshot", "mode")
        )
        if identity is not None and key != identity:
            raise ValueError("mixed workloads")
        identity = key
        pair = pairs[row["pair"]]
        arm = row["arm"]
        if arm not in ("base", "candidate") or arm in pair:
            raise ValueError("duplicate or invalid arm")
        pair[arm] = row
    base, candidate, deltas, invalid = [], [], [], []
    for pair_id, arms in pairs.items():
        errors = {}
        for arm in ("base", "candidate"):
            row = arms.get(arm, {})
            value = row.get("elapsed_s")
            if not row:
                errors[arm] = "missing"
            elif row.get("valid") is not True or row.get("profiled"):
                errors[arm] = row.get("reason") or "invalid"
            elif type(value) not in (float, int) or not isfinite(value) or value < 0:
                errors[arm] = "invalid duration"
        if errors:
            invalid.append({"pair": pair_id, "errors": errors})
            continue
        base.append(arms["base"]["elapsed_s"])
        candidate.append(arms["candidate"]["elapsed_s"])
        deltas.append(candidate[-1] - base[-1])
    ratio = median(candidate) / median(base) if base and median(base) else None
    return {
        "pairs": len(base),
        "invalid": invalid,
        "base": _stats(base),
        "candidate": _stats(candidate),
        "delta": _stats(deltas),
        "ratio": ratio,
        "change_pct": (ratio - 1) * 100 if ratio is not None else None,
        "repeat": ratio > REGRESSION_RATIO if ratio is not None else None,
    }


def lock_summary(lock):
    """Keep source labels and allowed hashes distinct from installed evidence.

    Only use on the controlled public fixture. Do not carry source URLs,
    direct references or arbitrary lock metadata across the report boundary.
    """
    return [
        {
            "category": category,
            "name": name,
            "version": spec.get("version"),
            "marker": spec.get("markers"),
            "source": spec.get("index"),
            "allowed_hashes": sorted(spec.get("hashes", [])),
        }
        for category in sorted(lock)
        if category != "_meta"
        for name, spec in sorted(lock[category].items())
    ]
