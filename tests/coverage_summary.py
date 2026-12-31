"""Render the unit coverage job summary from pytest and coverage.py reports."""

import json
import os
import xml.etree.ElementTree as ET
from pathlib import Path


def totals(directory):
    return json.loads((directory / "coverage.json").read_bytes())["totals"]


def summarize(directory, *, complete, compare=False, baseline=None, artifact_url=None):
    print("## Unit test line coverage · Ubuntu / Python 3.12\n")
    junit = directory / "junit.xml"
    if junit.exists():
        suite = ET.parse(junit).find("testsuite")
        tests, failed, errors, skipped = (
            int(suite.attrib[key]) for key in ("tests", "failures", "errors", "skipped")
        )
        passed = tests - failed - errors - skipped
        print(
            f"**{passed:,} passed**, {failed:,} failed, {errors:,} errors, {skipped:,} skipped.\n"
        )
    if not complete:
        print("**Incomplete run.** Coverage may be partial. Comparison unavailable.\n")
    if not (directory / "coverage.json").exists():
        print("No coverage data was produced.")
        return

    current = totals(directory)
    print("| Revision | Covered | Missed | Executable | Coverage |")
    print("| --- | ---: | ---: | ---: | ---: |")

    def row(label, data):
        print(
            f"| {label} | {data['covered_lines']:,} | {data['missing_lines']:,} "
            f"| {data['num_statements']:,} | {data['percent_covered']:.2f}% |"
        )

    row("PR merge" if compare else "Current", current)
    if complete and compare:
        if baseline and (baseline / "coverage.json").exists():
            base = totals(baseline)
            row("PR base", base)
            delta = current["percent_covered"] - base["percent_covered"]
            print(f"\nCoverage change: **{delta:+.2f} percentage points**.")
        else:
            print("\nBase coverage unavailable. No comparison was made.")
    if artifact_url:
        print(
            f"\n[Download the coverage report]({artifact_url}) and open `html/index.html`."
        )
    print(
        "\nSelect a file in the HTML report "
        "to inspect missed lines. Vendored and patched code is excluded. "
        "Uncovered lines may run in integration tests or on other platforms."
    )


if __name__ == "__main__":
    summarize(
        Path("test-reports/unit-coverage"),
        artifact_url=os.environ.get("ARTIFACT_URL"),
        complete=os.environ["CURRENT"] == "success",
        compare=os.environ["GITHUB_EVENT_NAME"] == "pull_request",
        baseline=Path(os.environ["RUNNER_TEMP"]) / "base-report"
        if os.environ["BASELINE"] == "success"
        else None,
    )
