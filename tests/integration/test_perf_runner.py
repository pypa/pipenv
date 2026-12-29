"""Verify frozen inputs before running a performance trial."""

import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from benchmarks.performance import experiments, replay


def test_manifest_detects_fixture_and_arm_changes(tmp_path, monkeypatch):
    private = tmp_path / "private"
    private.mkdir()
    arm = tmp_path / "arm"
    monkeypatch.setattr(
        experiments.subprocess,
        "check_output",
        lambda *args, **kwargs: str(arm / "source.py"),
    )
    (arm / ".venv" / "bin").mkdir(parents=True)
    (arm / ".venv" / "bin" / "python").touch()
    (arm / "source.py").write_text("GOOD")
    fixture = private / "fixture"
    fixture.mkdir()
    (fixture / "Pipfile").write_text("[packages]\n")
    with replay.capture(private / "snapshot", origin="http://127.0.0.1:1"):
        pass
    data = {
        "version": 1,
        "arms": {str(arm): experiments._arm_digest(arm)},
        "fixtures": {"reference": experiments._fixture_record(fixture)},
        "snapshot": {
            "path": str(private / "snapshot"),
            "digest": replay.snapshot_digest(private / "snapshot"),
        },
    }
    manifest = private / "run.json"
    manifest.write_text(json.dumps(data))
    args = SimpleNamespace(root=private, manifest=manifest, arm=arm)
    assert experiments.verify(args) == data
    (fixture / "Pipfile").write_text("CHANGED")
    with pytest.raises(ValueError, match="fixture changed"):
        experiments.verify(args)
    (fixture / "Pipfile").write_text("[packages]\n")
    (arm / "source.py").write_text("CHANGED")
    with pytest.raises(ValueError, match="arm changed"):
        experiments.verify(args)


@pytest.mark.skipif(os.name != "posix", reason="phase events require POSIX")
def test_standalone_benchmark_collects_phase_events(tmp_path, monkeypatch):
    import shutil
    import subprocess
    import sys

    root = Path(__file__).parents[2]
    work = tmp_path / "benchmarks"
    work.mkdir()
    for name in ("benchmark.py", "Pipfile", "requirements.txt"):
        shutil.copy(root / "benchmarks" / name, work)
    (work / "performance").symlink_to(root / "benchmarks/performance")
    (tmp_path / "pipenv").symlink_to(root / "pipenv")

    # Emit a real span without resolving the public fixture or contacting an index.
    cli = work / "pipenv"
    cli.write_text(
        "#!/usr/bin/env python3\n"
        "import sys\n"
        "sys.path.insert(0, '..')\n"
        "from pipenv.utils.benchmark_events import span\n"
        "with span('import'):\n"
        "    print('pipenv test')\n"
    )
    cli.chmod(0o755)
    monkeypatch.setenv("PATH", str(work) + os.pathsep + os.environ["PATH"])
    monkeypatch.setenv("PIPENV_BENCHMARK_DIAGNOSTICS", "1")
    # The CI runner starts before the checkout is installed.
    subprocess.run(
        [sys.executable, "-I", "-S", "benchmark.py", "import"], cwd=work, check=True
    )
    payload = json.loads((work / "performance-diagnostics.json").read_text())
    (record,) = payload["records"]
    assert record["result"] == "ok"
    assert record["events"] == 1
    (summary,) = record["spans"].values()
    assert "import" in summary["phase_ns"]


def test_benchmark_failure_keeps_sanitized_diagnostics(tmp_path, monkeypatch):
    import subprocess
    import sys

    from benchmarks.benchmark import PipenvBenchmark

    (tmp_path / "requirements.txt").write_bytes(
        (Path(__file__).parents[2] / "benchmarks" / "requirements.txt").read_bytes()
    )
    monkeypatch.setenv("PIPENV_BENCHMARK_DIAGNOSTICS", "1")
    bench = PipenvBenchmark(tmp_path, output_json=tmp_path / "results.json")
    monkeypatch.setattr(bench, "get_pipenv_version", lambda: "test")
    with pytest.raises(subprocess.CalledProcessError):
        bench.run_timed_command(
            [sys.executable, "-c", "raise SystemExit(2)"], "import.txt"
        )
    bench.write_json_results()
    payload = json.loads((tmp_path / "performance-diagnostics.json").read_text())
    assert payload["version"] == 1
    assert payload["records"] == [
        {
            "operation": "import",
            "iteration": 1,
            "result": "failed",
            "events": None,
            "spans": {},
        }
    ]
    assert str(tmp_path) not in json.dumps(payload)


def test_benchmark_upload_omits_local_command_paths(tmp_path, monkeypatch):
    from benchmarks.benchmark import PipenvBenchmark, TimingRecord

    monkeypatch.setenv("PIPENV_BENCHMARK_DIAGNOSTICS", "1")
    bench = PipenvBenchmark(tmp_path, output_json=tmp_path / "results.json")
    monkeypatch.setattr(bench, "get_pipenv_version", lambda: "test")
    bench.records.append(
        TimingRecord(
            stat="tooling",
            iteration=1,
            command=[str(tmp_path / "private-python"), "-e", str(tmp_path)],
            elapsed_time=1.0,
            system=0.0,
            user=0.0,
            cpu_percent=0.0,
            max_rss=0,
            inputs=0,
            outputs=0,
            returncode=0,
            profile=str(tmp_path / "private.prof"),
        )
    )
    bench.write_json_results()
    payload = json.loads((tmp_path / "results.json").read_text())
    assert payload["records"][0]["command"] == ["benchmark", "tooling"]
    assert payload["records"][0]["profile"] is None
    assert str(tmp_path) not in json.dumps(payload)


def test_benchmark_timeout_keeps_sanitized_diagnostics(tmp_path, monkeypatch):
    import subprocess
    import sys

    from benchmarks.benchmark import PipenvBenchmark

    (tmp_path / "requirements.txt").write_bytes(
        (Path(__file__).parents[2] / "benchmarks" / "requirements.txt").read_bytes()
    )
    monkeypatch.setenv("PIPENV_BENCHMARK_DIAGNOSTICS", "1")
    bench = PipenvBenchmark(tmp_path, output_json=tmp_path / "results.json")
    monkeypatch.setattr(bench, "get_pipenv_version", lambda: "test")
    with pytest.raises(subprocess.TimeoutExpired):
        bench.run_timed_command(
            [sys.executable, "-c", "import time; time.sleep(2)"],
            "import.txt",
            timeout=0.05,
        )
    bench.write_json_results()
    payload = json.loads((tmp_path / "performance-diagnostics.json").read_text())
    assert payload["records"][0]["result"] == "timeout"
    assert str(tmp_path) not in json.dumps(payload)
    assert str(tmp_path) not in (tmp_path / "results.json").read_text()


def test_diagnostics_reject_unapproved_requirements(tmp_path, monkeypatch):
    import sys

    from benchmarks.benchmark import PipenvBenchmark

    (tmp_path / "requirements.txt").write_text("demo==1\n")
    monkeypatch.setenv("PIPENV_BENCHMARK_DIAGNOSTICS", "1")
    bench = PipenvBenchmark(tmp_path, output_json=tmp_path / "results.json")
    with pytest.raises(ValueError, match="unapproved diagnostic requirements"):
        bench.run_timed_command(
            [sys.executable, "-c", "raise SystemExit(2)"], "import.txt"
        )
    assert not (tmp_path / "timings" / "events").exists()


def test_diagnostics_accept_crlf_requirements_fixture(tmp_path):
    from benchmarks.benchmark import approved_diagnostic_requirements

    source = (Path(__file__).parents[2] / "benchmarks" / "requirements.txt").read_bytes()
    fixture = tmp_path / "requirements.txt"
    fixture.write_bytes(source.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n"))
    assert approved_diagnostic_requirements(fixture)
    fixture.write_bytes(fixture.read_bytes() + b"other==1\r\n")
    assert not approved_diagnostic_requirements(fixture)


def test_diagnostics_accept_only_checked_pipfile(tmp_path):
    from benchmarks.benchmark import approved_diagnostic_pipfile

    path = tmp_path / "Pipfile"
    path.write_bytes((Path(__file__).parents[2] / "benchmarks" / "Pipfile").read_bytes())
    assert approved_diagnostic_pipfile(path)
    path.write_text(path.read_text() + '\n[pipenv]\nresolver_backend = "uv"\n')
    assert approved_diagnostic_pipfile(path)
    path.write_text(path.read_text() + '\n[packages]\nsecret = "*"\n')
    assert not approved_diagnostic_pipfile(path)


def test_live_inputs_use_public_index_without_changing_frozen_fixtures(tmp_path):
    old = "http://127.0.0.1:12345/simple/"
    snapshot = tmp_path / "snapshot"
    snapshot.mkdir()
    (snapshot / "index.json").write_text(
        json.dumps({"origin": "https://pypi.org", "url": old})
    )
    fixtures = {}
    for name in ("reference", "populated", "seed-pure-python", "seed-uv", "seed-pip"):
        fixture = tmp_path / name
        fixture.mkdir()
        (fixture / "Pipfile").write_text(
            f'[[source]]\nname="pypi"\nurl="{old}"\nverify_ssl = false\n'
        )
        (fixture / "Pipfile.lock").write_text(
            json.dumps(
                {
                    "_meta": {"hash": {"sha256": "old"}},
                    "url": old,
                    "verify_ssl": False,
                }
            )
        )
        fixtures[name] = experiments._fixture_record(fixture)
    directory = tmp_path / "live"
    directory.mkdir()
    result = experiments._live_fixtures(
        {"snapshot": {"path": str(snapshot)}, "fixtures": fixtures}, directory
    )
    for path in result.values():
        assert old not in (path / "Pipfile").read_text()
        assert "https://pypi.org/simple" in (path / "Pipfile.lock").read_text()
        assert "verify_ssl = true" in (path / "Pipfile").read_text()
        assert json.loads((path / "Pipfile.lock").read_text())["verify_ssl"] is True
        assert (
            json.loads((path / "Pipfile.lock").read_text())["_meta"]["hash"]["sha256"]
            != "old"
        )
    assert old in (tmp_path / "reference" / "Pipfile").read_text()
