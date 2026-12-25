import json
import os
import subprocess
import sys
from dataclasses import asdict, replace
from datetime import date, timedelta
from pathlib import Path

import pytest

from tests.parity import exceptions
from tests.parity.contract import Difference, example
from tests.parity.report import payload


def test_exact_scope(tmp_path):
    item = Difference("markers", "linux", "default", "x", "markers", "a", "b")
    rule = dict(
        asdict(item),
        id="temporary",
        issue="https://github.com/pypa/pipenv/issues/6894",
        rationale="different spelling",
        deadline=str(date.today() + timedelta(days=7)),
    )
    path = tmp_path / "rules"
    path.write_text(json.dumps([rule]))
    rules = exceptions.load(path)
    changed = replace(item, actual="c")
    assert exceptions.apply([item, changed], rules) == ([changed], ["temporary"])
    exceptions.audit(rules, ["temporary"])
    with pytest.raises(ValueError):
        exceptions.audit(rules, [])
    for key, value in (
        ("deadline", "2000-01-01"),
        ("case", "*"),
        ("field", "index"),
        ("field", "hashes"),
        ("backend", "pip"),
        ("field", "marker_truth"),
    ):
        path.write_text(json.dumps([{**rule, key: value}]))
        with pytest.raises(ValueError):
            exceptions.load(path)


def test_backend_coverage():
    case, outcomes, _ = example()
    for incomplete in (outcomes[:1], outcomes[:1] * 2):
        with pytest.raises(ValueError):
            payload(case, incomplete, [])


def test_pytest_outputs_do_not_include_raw_diagnostics(tmp_path):
    script = tmp_path / "test_failure.py"
    script.write_text("""
import os
from pathlib import Path
from dataclasses import replace
import pytest
from tests.parity.contract import example
from tests.parity.report import fault, report, safe

@pytest.mark.parametrize("url", [os.environ["SYNTHETIC_URL"]], ids=safe)
def test_error(url):
    case, outcomes, _ = example()
    diff = replace(fault(case, "source"), actual=url, expected="failed: " + url)
    report(case, (replace(outcomes[0], failure=url), outcomes[1]), [diff], Path("reports"))
""")
    secret = "fake_password_912"
    env = dict(
        os.environ,
        SYNTHETIC_URL=f"https://user:{secret}@invalid",
        PYTHONPATH=str(Path(__file__).resolve().parents[2]),
    )
    result = subprocess.run(
        [sys.executable, "-m", "pytest", str(script), "-vv", "--junitxml=junit.xml"],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        check=False,
        timeout=60,
    )
    assert result.returncode == 1
    for output in (
        result.stdout,
        result.stderr,
        (tmp_path / "junit.xml").read_bytes(),
        (tmp_path / "reports/backtracking.json").read_bytes(),
        (tmp_path / "reports/backtracking.xml").read_bytes(),
    ):
        assert secret.encode() not in output


def test_missing_duplicate_skipped():
    from tests.parity.report import check_coverage

    case, outcomes, _ = example()
    record = payload(case, outcomes, [])
    check_coverage([case.id], [record])
    for records in ([], [record, record], [{**record, "outcomes": {"pip": "skipped"}}]):
        with pytest.raises(ValueError):
            check_coverage([case.id], records)


def test_digest_evidence_does_not_include_paths():
    from tests.parity.report import safe

    digest = "sha256:" + "a" * 64
    assert safe(str((digest,))) == digest
    assert safe(str((digest, "https://user:secret@invalid/"))).startswith("redacted-")
