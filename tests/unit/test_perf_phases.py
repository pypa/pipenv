"""Check the benchmark spans across Pipenv and its resolver subprocess."""

import hashlib
import json
import os
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from benchmarks.performance.report import summarize_spans
from pipenv.utils import prefetch
from tests.parity.runner import environment
from tests.parity.sources import Index, serve

pytestmark = pytest.mark.skipif(os.name != "posix", reason="POSIX event journals")


@pytest.fixture
def journal(tmp_path, monkeypatch):
    directory = tmp_path / "events"
    directory.mkdir(mode=0o700)
    monkeypatch.setenv("PIPENV_BENCH_DIR", str(directory))
    monkeypatch.setenv("PIPENV_BENCH_TRIAL", "abc1")
    return directory


def _events(journal, trial="abc1"):
    rows = [
        json.loads(line)
        for path in journal.glob("*.jsonl")
        for line in path.read_text().splitlines()
    ]
    return [row for row in rows if row["trial"] == trial]


@pytest.fixture
def local_index(tmp_path):
    index = Index(tmp_path)
    index.wheel("demo", "1.0")
    with serve(index.path) as url:
        yield url


def test_local_import_and_sync(tmp_path, journal, local_index):
    (tmp_path / "Pipfile").write_text(
        f'[[source]]\nname="demo"\nurl="{local_index}"\nverify_ssl=false\n'
        '[packages]\n[pipenv]\nresolver_backend="pure-python"\n'
    )
    (tmp_path / "requirements.txt").write_text("demo==1.0\n")
    env = environment(tmp_path)

    def run(*args, trial=None):
        extra = (
            {"PIPENV_BENCH_DIR": str(journal), "PIPENV_BENCH_TRIAL": trial}
            if trial
            else {}
        )
        proc = subprocess.run(
            [sys.executable, "-m", "pipenv", *args],
            cwd=tmp_path,
            check=False,
            env={**env, **extra},
            capture_output=True,
            text=True,
            timeout=90,
        )
        assert proc.returncode == 0, proc.stderr
        return proc.stdout, proc.stderr

    run("install", "-r", "requirements.txt", trial="abc1")
    rows = _events(journal)
    summary = summarize_spans(rows)["abc1"]
    assert summary["failures"] == 0
    assert {
        "environment",
        "project",
        "import",
        "lock",
        "resolve",
        "write",
        "prefetch",
        "pip",
    } <= summary["phase_ns"].keys()
    assert sum(row["phase"] == "environment" for row in rows) == 1
    [dispatch] = [row for row in rows if row["phase"] == "resolve"]
    [lock] = [row for row in rows if row["phase"] == "lock"]
    assert dispatch["pid"] != lock["pid"]
    assert dispatch["backend"] == "pure-python"

    before = (tmp_path / "Pipfile.lock").read_bytes()
    assert run("sync", trial="abc2") == run("sync")
    assert (tmp_path / "Pipfile.lock").read_bytes() == before
    rows = _events(journal, "abc2")
    summary = summarize_spans(rows)["abc2"]
    assert summary["failures"] == 0
    assert "sync" in summary["phase_ns"]
    assert not {"environment", "resolve", "lock"} & summary["phase_ns"].keys()
    assert any(row.get("reason") == "reuse" for row in rows)


@pytest.mark.parametrize("match", [True, False])
def test_download_reports_verification(tmp_path, journal, match):
    digest = hashlib.sha256(b"demo").hexdigest()
    session = Mock()
    session.request.return_value = SimpleNamespace(data=b"demo", status=200)
    item = (
        "https://example.org/pkg?token=secret",
        "demo.whl",
        "sha256:" + (digest if match else "0" * 64),
    )
    assert prefetch._download_and_verify(session, item, tmp_path) is match
    [row] = _events(journal)
    assert row["digest"] == digest and row["bytes"] == 4
    assert row["reason"] == ("success" if match else "hash_mismatch")
    assert row["status"] == ("ok" if match else "error")
    assert "secret" not in str(row)


@pytest.mark.parametrize("timeout", [True, False])
def test_prefetch_fallback(tmp_path, journal, monkeypatch, timeout):
    project = Mock()
    project.s.PIPENV_CACHE_DIR = str(tmp_path)
    monkeypatch.setattr(
        "pipenv.utils.shell.project_python", lambda *a, **kw: sys.executable
    )
    if timeout:
        monkeypatch.setattr(
            prefetch.subprocess,
            "run",
            Mock(side_effect=subprocess.TimeoutExpired(["private"], 1)),
        )
    else:
        monkeypatch.setattr(
            prefetch, "_query_target_tags", lambda target: {("py3", "none", "any")}
        )
    result = prefetch.prefetch_wheels(
        project,
        [(SimpleNamespace(name="demo"), "demo==1.0")],
        {"demo": {"version": "==1.0", "hashes": ["sha256:abc"]}},
        [{"url": "https://example.org/simple"}],
    )
    assert result is None
    tags, result = _events(journal)
    assert tags["phase"] == "tags"
    if timeout:
        assert tags["reason"] == "timeout" and tags["status"] == "error"
        assert "private" not in str(tags)
        assert result["reason"] == "no_tags"
    else:
        assert tags["count"] == 1
        assert result["reason"] == "manifest_miss"
