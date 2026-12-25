"""Check evidence before publication, then audit complete extended matrices."""

import argparse
import json
import os
import platform
import re
from pathlib import Path

from tests.parity import exceptions, report
from tests.parity.contract import BACKENDS, Difference, Outcome
from tests.parity.suite import discover
from tests.parity.targets import TARGETS

MATRIX = {
    (t.env["platform_system"], t.env["python_version"]) for t in TARGETS if t.id != "host"
}


def _read(directory, builder, host, minor, rules):
    path = directory / builder.id
    text = path.with_suffix(".json").read_text(encoding="utf-8")
    item = json.loads(text)
    # Canonical output excludes ignored duplicate keys, XML comments and raw logs.
    if text != json.dumps(item, sort_keys=True, indent=2) + "\n":
        raise ValueError("noncanonical JSON")
    expected = report.payload(builder, [Outcome(b, None) for b in BACKENDS], [], rules={})
    expected["host"] = host
    if not re.fullmatch(re.escape(minor) + r"\.\d+(?:(?:a|b|rc)\d+)?", item["python"]):
        raise ValueError("wrong Python")
    for key in ("python", "outcomes", "matched", "differences"):
        expected[key] = item[key]
    if expected != item or type(item["candidate"]) is not bool:
        raise ValueError("stale or invalid evidence")
    matched = item["matched"]
    allowed = {value for rule, value in rules.items() if rule.case == builder.id}
    if not isinstance(matched, list) or matched != sorted(set(matched) & allowed):
        raise ValueError("unknown exception")
    if not isinstance(item["differences"], list):
        raise ValueError("invalid differences")
    for diff in item["differences"]:
        if (
            set(diff) != set(Difference.__dataclass_fields__)
            or diff["case"] != builder.id
            or diff["backend"] not in (*BACKENDS, "pair")
            or any(report.safe(value) != value for value in diff.values())
        ):
            raise ValueError("unsafe difference")
    if path.with_suffix(".xml").read_bytes() != report.xml_bytes(item):
        raise ValueError("invalid JUnit evidence")
    return item


def check_job(directory, host, minor, suite, rules, *, allow_differences=False):
    builders = discover(suite)
    files = {f"{b.id}.{ext}" for b in builders for ext in ("json", "xml")}
    if {p.name for p in directory.iterdir()} != files or any(
        p.is_symlink() for p in directory.iterdir()
    ):
        raise ValueError("missing or extra evidence")
    records = [_read(directory, b, host, minor, rules) for b in builders]
    report.check_coverage([b.id for b in builders], records)
    failures = [r["case"] for r in records if r["differences"]]
    if failures and not allow_differences:
        raise ValueError("unresolved parity differences")
    return {match for r in records for match in r["matched"]}


def check_matrix(directory, attempt, rules):
    jobs = {f"parity-{host}-{minor}-{attempt}": (host, minor) for host, minor in MATRIX}
    if set(jobs) != {p.name for p in directory.iterdir()}:
        raise ValueError("incomplete matrix")
    matches = set()
    for job, (host, minor) in jobs.items():
        matches.update(check_job(directory / job, host, minor, "extended", rules))
    exceptions.audit(rules, matches)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--matrix", action="store_true")
    parser.add_argument("--allow-differences", action="store_true")
    args = parser.parse_args()
    try:
        directory = Path(os.environ["PARITY_REPORT_DIR"])
        rules = exceptions.load()
        if args.matrix:
            check_matrix(directory, os.environ["GITHUB_RUN_ATTEMPT"], rules)
        else:
            check_job(
                directory,
                os.getenv("PARITY_HOST", platform.system()),
                os.getenv("PARITY_PYTHON", ".".join(platform.python_version_tuple()[:2])),
                os.environ.get("PIPENV_PARITY_SUITE", "core"),
                rules,
                allow_differences=args.allow_differences,
            )
    except (ValueError, KeyError, OSError, TypeError, AttributeError):
        # Never include data-dependent exception messages in workflow output.
        raise SystemExit("Resolver parity evidence did not pass validation.") from None


if __name__ == "__main__":
    main()
