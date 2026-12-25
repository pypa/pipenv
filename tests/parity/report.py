"""Emit structured evidence, never command output, raw locks or tracebacks."""

import hashlib
import json
import os
import platform
import re
import xml.etree.ElementTree as ET
from dataclasses import asdict

import pytest

from tests.parity import exceptions
from tests.parity.contract import BACKENDS, Difference


def safe(value):
    """Keep short scalar labels and pins. Fingerprint URLs and free text."""
    if re.fullmatch(
        r"[a-zA-Z0-9_.+=-]{1,96}|sha256:[0-9a-f]{64}(?:,sha256:[0-9a-f]{64})*", value
    ):
        return value
    if re.fullmatch(r"\('sha256:[0-9a-f]{64}'(?:, 'sha256:[0-9a-f]{64}')*,?\)", value):
        return ",".join(re.findall("sha256:[0-9a-f]{64}", value))
    if value == "()":
        return "empty"
    if value == "":
        return "none"
    return "redacted-" + hashlib.sha256(value.encode()).hexdigest()[:12]


def payload(case, outcomes, differences, *, rules=None):
    if tuple(o.backend for o in outcomes) != BACKENDS:
        raise ValueError("missing or duplicate backend")
    if rules is None:
        rules = exceptions.load()
    failures, matched = exceptions.apply(differences, rules)
    candidate = os.environ.get("PIPENV_PARITY_CANDIDATE") == "1"
    return {
        "case": case.id,
        "revision": safe(os.environ.get("PARITY_SHA", "local")),
        "run": safe(os.environ.get("PARITY_RUN", "local")),
        "candidate": candidate,
        "family": case.family,
        "host": platform.system(),
        "python": platform.python_version(),
        "outcomes": {
            o.backend: (
                o.failure
                if o.failure in {None, "artifact", "conflict", "timeout"}
                else "error"
            )
            for o in outcomes
        },
        "differences": [{k: safe(v) for k, v in asdict(d).items()} for d in failures],
        "matched": matched,
        "replay": (
            ("PIPENV_PARITY_CANDIDATE=1 " if candidate else "")
            + "PIPENV_PARITY_SUITE=extended python -m pytest "
            f"tests/integration/test_resolver_parity.py -k {case.id} -vv"
        ),
    }


def report(case, outcomes, differences, directory):
    record = payload(case, outcomes, differences)
    directory.mkdir(parents=True, exist_ok=True)
    encoded = json.dumps(record, sort_keys=True, indent=2)
    (directory / f"{case.id}.json").write_text(encoded + "\n", encoding="utf-8")
    (directory / f"{case.id}.xml").write_bytes(xml_bytes(record))
    if record["differences"]:
        pytest.fail(encoded, pytrace=False)


def xml_bytes(record):
    encoded = json.dumps(record, sort_keys=True, indent=2)
    failed = bool(record["differences"])
    suite = ET.Element(
        "testsuite", name="resolver-parity", tests="1", failures=str(int(failed))
    )
    test = ET.SubElement(suite, "testcase", name=record["case"], classname="parity")
    ET.SubElement(test, "failure" if failed else "system-out").text = encoded
    return ET.tostring(suite, encoding="utf-8")


def fault(case, field, backend="pair"):
    return Difference(case.id, "host", "all", "all", field, "success", "error", backend)


def check_coverage(expected, records):
    ids = [r["case"] for r in records]
    if len(ids) != len(set(ids)) or set(ids) != set(expected):
        raise ValueError("missing or duplicate parity case")
    for record in records:
        if set(record["outcomes"]) != set(BACKENDS) or any(
            value not in (None, "artifact", "conflict")
            for value in record["outcomes"].values()
        ):
            raise ValueError("invalid backend coverage")
