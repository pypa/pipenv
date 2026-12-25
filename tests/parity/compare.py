"""Check the independent oracle before comparing the two lock projections."""

import json
import os
import tomllib
from dataclasses import fields, replace
from pathlib import Path

from pipenv.patched.pip._vendor.packaging.markers import Marker
from pipenv.patched.pip._vendor.packaging.utils import canonicalize_name
from tests.parity.contract import BACKENDS, Difference, Observation, Pin
from tests.parity.targets import TARGETS


def _location(value, root):
    if value and root:
        path = Path(root).absolute()
        for prefix in (path.as_uri(), path.as_posix(), str(path)):
            if value == prefix or value.startswith((prefix + "/", prefix + "\\")):
                return "<project>" + value[len(prefix) :].replace("\\", "/")
    return value


def _local_uri(value, root):
    """Map a checkout-relative lock entry back to the fixture's file URL."""
    if not value or not root or "://" in value:
        return value
    return Path(os.path.abspath(Path(root) / value)).as_uri()


def _normalize(pin, root):
    path, file = pin.path, pin.file
    if path and path.endswith(".whl") and not file:
        file, path = path, None
    return replace(
        pin,
        name=canonicalize_name(pin.name),
        hashes=None if pin.hashes is None else tuple(sorted(set(pin.hashes))),
        extras=None if pin.extras is None else tuple(sorted(set(pin.extras))),
        git=_location(pin.git, root),
        path=_location(_local_uri(path, root), root),
        file=_location(_local_uri(file, root), root),
    )


def _read(lock, outcome):
    pins = []
    for category, entries in lock.items():
        if category == "_meta":
            continue
        for name, data in entries.items():
            version = data.get("version")
            if version and version.startswith("=="):
                version = version[2:]
            pin = Pin(
                name,
                version,
                category,
                hashes=data.get("hashes", ()),
                extras=data.get("extras", ()),
                index=data.get("index"),
                markers=data.get("markers"),
                git=data.get("git"),
                ref=data.get("ref"),
                subdirectory=data.get("subdirectory"),
                path=data.get("path"),
                file=data.get("file"),
                editable=data.get("editable", False),
            )
            if pin.markers is not None:
                Marker(pin.markers)
            pins.append(_normalize(pin, outcome.root))
    return Observation(outcome.backend, tuple(pins))


def observe(outcome):
    """Expose original index labels even when a sole source can be inferred."""
    return _read(json.loads(outcome.lock), outcome)


def _by_key(pins, sources):
    indexed = {}
    for pin in pins:
        key = pin.category, pin.name
        if key in indexed:
            raise ValueError("duplicate normalized name")
        if not (pin.index or pin.file or pin.git or pin.path) and len(sources) == 1:
            pin = replace(pin, index=next(iter(sources)))
        indexed[key] = pin
    return indexed


def _sources(entries, root):
    return {
        entry["name"]: (
            _location(entry["url"].rstrip("/"), root),
            entry.get("verify_ssl", True),
        )
        for entry in entries
    }


def _differences(case, left, right, backend="pair"):
    """Only the independent oracle permits unspecified fields."""
    keys = left.keys() | right.keys() if backend == "pair" else left.keys()
    for category, name in sorted(keys):
        a, b = left.get((category, name)), right.get((category, name))
        if a is None or b is None:
            yield Difference(
                case.id,
                "all",
                category,
                name,
                "present",
                str(bool(a)),
                str(bool(b)),
                backend,
            )
            continue
        for field in fields(Pin):
            expected, actual = getattr(a, field.name), getattr(b, field.name)
            if expected == actual or (backend != "pair" and expected is None):
                continue
            yield Difference(
                case.id,
                "all",
                category,
                name,
                field.name,
                str(expected),
                str(actual),
                backend,
            )
            if field.name == "markers":
                for target in case.targets or TARGETS:
                    truth = [
                        not expr or Marker(expr).evaluate(dict(target.env))
                        for expr in (expected, actual)
                    ]
                    if truth[0] != truth[1]:
                        yield Difference(
                            case.id,
                            target.id,
                            category,
                            name,
                            "active",
                            str(truth[0]),
                            str(truth[1]),
                            backend,
                        )


def _compare(case, outcomes):
    errors = []
    locks = []
    for outcome in outcomes:

        def check(field, expected, actual, backend=outcome.backend):
            if expected != actual:
                errors.append(
                    Difference(
                        case.id,
                        "all",
                        "",
                        "",
                        field,
                        str(expected),
                        str(actual),
                        backend,
                    )
                )

        check("dispatch", {outcome.backend}, set(outcome.dispatched))
        check("failure", case.failure, outcome.failure)
        if case.failure:
            check(
                "packages",
                sorted(map(canonicalize_name, case.packages)),
                sorted(map(canonicalize_name, outcome.packages)),
            )
            check("lock_unchanged", True, outcome.lock == case.previous)
        if case.failure or outcome.failure:
            continue
        try:
            lock = json.loads(outcome.lock)
            sources = _sources(lock.get("_meta", {}).get("sources", []), outcome.root)
            declared = _sources(
                tomllib.loads(case.manifest).get("source", []), outcome.root
            )
            if declared:
                check("sources", declared, sources)
            pins = _by_key(_read(lock, outcome).pins, sources)
            expected = _by_key((_normalize(p, outcome.root) for p in case.pins), {})
            errors.extend(_differences(case, expected, pins, outcome.backend))
            for category, name in case.forbidden:
                if (category, canonicalize_name(name)) in pins:
                    errors.append(
                        Difference(
                            case.id,
                            "all",
                            category,
                            name,
                            "present",
                            "False",
                            "True",
                            outcome.backend,
                        )
                    )
            locks.append((pins, sources))
        except (ValueError, TypeError, AttributeError, KeyError):
            check("lock", "valid", "invalid")
    if len(locks) == 2:
        (left, a), (right, b) = locks
        if a != b:
            errors.append(Difference(case.id, "all", "", "", "sources", str(a), str(b)))
        try:
            errors.extend(_differences(case, left, right))
        except (ValueError, KeyError):
            errors.append(
                Difference(case.id, "all", "", "", "markers", "valid", "invalid")
            )
    return errors


def compare(case, outcomes):
    if sorted(o.backend for o in outcomes) != sorted(BACKENDS):
        return [Difference(case.id, "all", "", "", "backends", str(BACKENDS), "invalid")]
    return _compare(case, sorted(outcomes, key=lambda o: BACKENDS.index(o.backend)))


def replay(case, baseline, repeated):
    if baseline.backend != repeated.backend:
        return [
            Difference(
                case.id, "all", "", "", "backend", baseline.backend, repeated.backend
            )
        ]
    return _compare(case, [baseline, repeated])
