import json

import pytest

from tests.coverage_summary import summarize


def _report(directory, covered):
    directory.mkdir()
    data = {
        "covered_lines": covered,
        "missing_lines": 200 - covered,
        "num_statements": 200,
        "percent_covered": covered / 2,
    }
    (directory / "coverage.json").write_text(json.dumps({"totals": data}))
    (directory / "junit.xml").write_text(
        '<testsuites><testsuite tests="12" failures="0" errors="0" skipped="2"/></testsuites>'
    )
    return directory


def test_pr_coverage_summary(tmp_path, capsys):
    current = _report(tmp_path / "current", 160)
    base = _report(tmp_path / "base", 163)
    summarize(
        current,
        complete=True,
        compare=True,
        baseline=base,
        artifact_url="https://example.org/report",
    )
    summary = capsys.readouterr().out
    assert "](https://example.org/report)" in summary
    assert "10 passed" in summary
    assert "2 skipped" in summary
    assert "| PR merge | 160 | 40 | 200 | 80.00% |" in summary
    assert "| PR base | 163 | 37 | 200 | 81.50% |" in summary
    assert "-1.50 percentage points" in summary


@pytest.mark.parametrize(
    ("complete", "compare", "expected"),
    [
        (True, False, "Current"),
        (False, True, "Incomplete run"),
        (True, True, "Base coverage unavailable"),
    ],
)
def test_coverage_without_comparison(tmp_path, capsys, complete, compare, expected):
    current = _report(tmp_path / "current", 160)
    summarize(current, complete=complete, compare=compare)
    summary = capsys.readouterr().out
    assert expected in summary
    assert "percentage points" not in summary


def test_missing_reports(tmp_path, capsys):
    summarize(tmp_path, complete=False)
    assert "No coverage data" in capsys.readouterr().out
