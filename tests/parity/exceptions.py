"""Exact, time-limited exceptions for representational differences only."""

import json
import re
from datetime import date
from pathlib import Path

from tests.parity.contract import Difference

LEDGER = Path(__file__).with_suffix(".json")


def load(path=LEDGER):
    entries = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(entries, list):
        raise ValueError("expected exception array")
    rules = {}
    for entry in entries:
        fields = set(Difference.__dataclass_fields__)
        if (
            not isinstance(entry, dict)
            or set(entry) != fields | {"id", "issue", "rationale", "deadline"}
            or not all(isinstance(v, str) and v.strip() for v in entry.values())
            or not re.fullmatch("[a-z][a-z0-9_]*", entry["id"])
            or not re.fullmatch(
                r"https://github.com/pypa/pipenv/issues/[0-9]+", entry["issue"]
            )
            or date.fromisoformat(entry["deadline"]) <= date.today()
            or entry["backend"] != "pair"
            or entry["field"] != "markers"
            or entry["expected"] == entry["actual"]
            or any("*" in entry[k] for k in ("case", "target", "category", "package"))
        ):
            raise ValueError("unsafe or expired resolver exception")
        key = Difference(**{k: entry[k] for k in fields})
        if key in rules or entry["id"] in rules.values():
            raise ValueError("duplicate resolver exception")
        rules[key] = entry["id"]
    return rules


def apply(differences, rules):
    return (
        [d for d in differences if d not in rules],
        sorted({rules[d] for d in differences if d in rules}),
    )


def audit(rules, matched):
    if set(rules.values()) != set(matched):
        raise ValueError("unused or unknown resolver exception")
