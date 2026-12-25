import json
from dataclasses import asdict

import pytest

from tests.parity import check_reports as gate
from tests.parity import report
from tests.parity.contract import BACKENDS, Difference, Outcome
from tests.parity.suite import discover


def _write(directory, item):
    stem = directory / item["case"]
    stem.with_suffix(".json").write_text(
        json.dumps(item, sort_keys=True, indent=2) + "\n", encoding="utf-8"
    )
    stem.with_suffix(".xml").write_bytes(report.xml_bytes(item))


def _job(directory, host="Linux", minor="3.12", suite="core"):
    outcomes = [Outcome(b, None) for b in BACKENDS]
    directory.mkdir(exist_ok=True)
    for builder in discover(suite):
        item = report.payload(builder, outcomes, [], rules={})
        item.update(host=host, python=minor + ".0")
        _write(directory, item)


def _read(directory):
    return json.loads((directory / "backtracking.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize(
    "field,value",
    [
        ("run", "another_run"),
        ("revision", "wrong_sha"),
        ("host", "Darwin"),
        ("python", "3.13.1"),
        ("outcomes", {"pip": None}),
        ("outcomes", {"pip": None, "pure-python": "skipped"}),
        ("replay", "https://user:password@invalid"),
        ("extra", "raw output"),
    ],
)
def test_invalid_or_stale_evidence(tmp_path, field, value):
    _job(tmp_path)
    _write(tmp_path, {**_read(tmp_path), field: value})
    with pytest.raises(ValueError):
        gate.check_job(tmp_path, "Linux", "3.12", "core", {}, allow_differences=True)


@pytest.mark.parametrize("damage", ["missing", "extra", "truncated", "unsafe_xml"])
def test_incomplete_job(tmp_path, damage):
    _job(tmp_path)
    path = tmp_path / "backtracking.xml"
    if damage == "missing":
        path.unlink()
    elif damage == "extra":
        (tmp_path / "duplicate.xml").write_bytes(path.read_bytes())
    elif damage == "truncated":
        path.with_suffix(".json").write_text("{")
    else:
        path.write_bytes(path.read_bytes() + b"<!-- secret -->")
    with pytest.raises(ValueError):
        gate.check_job(tmp_path, "Linux", "3.12", "core", {})


def test_calibration_still_checks_redaction(tmp_path, monkeypatch, capsys):
    _job(tmp_path)
    item = _read(tmp_path)
    change = Difference("backtracking", "host", "default", "leaf", "version", "1", "2")
    item["differences"] = [asdict(change)]
    _write(tmp_path, item)
    gate.check_job(tmp_path, "Linux", "3.12", "core", {}, allow_differences=True)
    with pytest.raises(ValueError):
        gate.check_job(tmp_path, "Linux", "3.12", "core", {})
    item["differences"][0]["actual"] = "https://test:secret@example.invalid"
    _write(tmp_path, item)
    monkeypatch.setenv("PARITY_REPORT_DIR", str(tmp_path))
    monkeypatch.setenv("PARITY_HOST", "Linux")
    monkeypatch.setenv("PARITY_PYTHON", "3.12")
    monkeypatch.setenv("PIPENV_PARITY_SUITE", "core")
    monkeypatch.setattr("sys.argv", ["check_reports", "--allow-differences"])
    with pytest.raises(SystemExit) as error:
        gate.main()
    assert "secret" not in str(error.value)
    assert not any(capsys.readouterr())


def test_only_full_matrix_audits_unused_exceptions(tmp_path, monkeypatch):
    monkeypatch.setenv("PIPENV_PARITY_CANDIDATE", "1")
    monkeypatch.setenv("PARITY_RUN", "123-2")
    rule = Difference("backtracking", "all", "default", "leaf", "markers", "a", "b")
    rules = {rule: "spelling"}
    for host, minor in gate.MATRIX:
        _job(tmp_path / f"parity-{host}-{minor}-2", host, minor, "extended")
    linux = tmp_path / "parity-Linux-3.12-2"
    assert gate.check_job(linux, "Linux", "3.12", "extended", rules) == set()
    with pytest.raises(ValueError, match="unused"):
        gate.check_matrix(tmp_path, "2", rules)
    windows = tmp_path / "parity-Windows-3.12-2"
    _write(windows, {**_read(windows), "matched": ["spelling"]})
    gate.check_matrix(tmp_path, "2", rules)
    linux.rename(tmp_path / "stale")
    with pytest.raises(ValueError, match="incomplete"):
        gate.check_matrix(tmp_path, "2", rules)
