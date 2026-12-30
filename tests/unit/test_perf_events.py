"""The optional benchmark journal must remain private and non-disruptive."""

import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from types import SimpleNamespace

import pytest

from pipenv.utils import benchmark_events as events


@pytest.fixture
def journal(tmp_path, monkeypatch):
    if os.name != "posix":
        pytest.skip("Private benchmark journals require POSIX directory descriptors")
    root = tmp_path / "events"
    root.mkdir(mode=0o700)
    monkeypatch.setenv("PIPENV_BENCH_DIR", str(root))
    monkeypatch.setenv("PIPENV_BENCH_TRIAL", "abc123")
    return root


def _read(root):
    return [
        json.loads(line)
        for file in root.glob("*.jsonl")
        for line in file.read_text().splitlines()
    ]


def test_disabled_no_clock_or_output(monkeypatch, tmp_path):
    monkeypatch.setenv("PIPENV_BENCH_DIR", str(tmp_path))
    monkeypatch.delenv("PIPENV_BENCH_TRIAL", raising=False)
    monkeypatch.setattr(events, "_record", lambda *a: pytest.fail("unexpected span"))
    with events.span("pip") as fields:
        fields["count"] = 1
    monkeypatch.delenv("PIPENV_BENCH_DIR")
    with events.span("pip"):
        pass
    assert not _read(tmp_path)


def test_nested_and_cpu(journal, monkeypatch):
    snapshots = iter(SimpleNamespace(ru_utime=n, ru_stime=n / 2) for n in (1, 2, 4, 8))
    monkeypatch.setattr(events, "_usage", lambda: next(snapshots))
    with events.span("lock"):
        with events.span("resolve", backend="pure-python") as fields:
            fields.update(reason="success", count=2, digest="a" * 64, bytes=128)
    child, parent = _read(journal)
    assert child["parent"] == parent["span"]
    assert parent["parent"] is None
    assert parent["start_ns"] <= child["start_ns"] <= child["end_ns"] <= parent["end_ns"]
    assert child["child_user_s"] == 2 and child["child_system_s"] == 1
    assert parent["child_user_s"] == 7
    assert child["trial"] == "abc123" and child["version"] == 1
    assert child["count"] == 2 and child["backend"] == "pure-python"
    assert child["status"] == "ok"
    assert (journal / f"{os.getpid()}.jsonl").stat().st_mode & 0o777 == 0o600


def test_failure_preserves_exception_and_unknown_cpu(journal, monkeypatch):
    monkeypatch.setitem(sys.modules, "resource", None)
    with pytest.raises(subprocess.CalledProcessError):
        with events.span("pip"):
            raise subprocess.CalledProcessError(3, ["never-log-this"])
    with events.span("sync"):
        pass
    failed, following = _read(journal)
    assert "never-log-this" not in str(failed)
    assert failed["status"] == "error"
    assert failed["child_user_s"] is failed["child_system_s"] is None
    assert following["parent"] is None


def test_overlapping_threads(journal):
    barrier = Barrier(4)

    def work(i):
        with events.span("download", count=i):
            barrier.wait(timeout=10)

    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(work, range(4)))
    rows = _read(journal)
    assert sorted(row["count"] for row in rows) == list(range(4))
    assert len({row["span"] for row in rows}) == 4
    assert all(row["parent"] is None for row in rows)
    assert max(row["start_ns"] for row in rows) <= min(row["end_ns"] for row in rows)


@pytest.mark.skipif(not hasattr(os, "fork"), reason="requires fork")
def test_child_does_not_inherit_locked_journal(journal):
    # Fork in a single-threaded interpreter. Bound the child's lifetime
    # even if the inherited lock blocks forever.
    subprocess.run(
        [
            sys.executable,
            "-c",
            """
import os
import signal
from pipenv.utils import benchmark_events as events

with events._Journal.lock:
    pid = os.fork()
    if pid == 0:
        signal.alarm(5)
        with events.span("resolve"):
            pass
        os._exit(0)
    _, status = os.waitpid(pid, 0)
    assert status == 0, status
""",
        ],
        check=True,
        timeout=15,
    )
    assert [event["phase"] for event in _read(journal)] == ["resolve"]


def test_child_has_own_journal(journal):
    with events.span("lock"):
        subprocess.run(
            [
                sys.executable,
                "-c",
                "from pipenv.utils.benchmark_events import span\nwith span('resolve'): pass",
            ],
            check=True,
        )
    assert len(list(journal.glob("*.jsonl"))) == 2
    assert len({row["pid"] for row in _read(journal)}) == 2


@pytest.mark.parametrize(
    "fields",
    [
        {"backend": "https://user:password@example.org/pkg?token=123"},
        {"reason": "private_token"},
        {"digest": "/home/alice/secret"},
        {"count": "3\nprivate"},
        {"bytes": -2},
        {"count": True},
        {"reason": ["secret"]},
        {"secret": "pip"},
        {"status": "ok"},
    ],
)
def test_reject_unsafe_fields(journal, fields):
    with events.span("prefetch") as record:
        record.update(fields)
    assert not list(journal.iterdir())


def test_reject_unsafe_identifiers(journal, monkeypatch):
    with events.span("../secret"):
        pass
    monkeypatch.setenv("PIPENV_BENCH_TRIAL", "https://user:password@example.org")
    with events.span("prefetch"):
        pass
    assert not list(journal.iterdir())


def test_unsafe_sink_cannot_change_command_result(journal, tmp_path):
    journal.chmod(0o755)
    with events.span("pip"):
        pass
    assert not list(journal.iterdir())
    journal.chmod(0o700)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.write_text("unchanged")
    (journal / f"{os.getpid()}.jsonl").symlink_to(elsewhere)
    with pytest.raises(ValueError, match="original"):
        with events.span("pip"):
            raise ValueError("original")
    assert elsewhere.read_text() == "unchanged"
