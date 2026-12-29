"""Exercise the runner independently of the network and large fixture."""

import hashlib
import json
import os
import sys
from contextlib import nullcontext
from types import SimpleNamespace

import pytest

from benchmarks.performance import experiments, run


@pytest.fixture
def unlocked(monkeypatch):
    # Parallel pytest workers use private inputs and a fake workload.
    monkeypatch.setattr(run, "measurement_lock", nullcontext)


def paired(tmp_path, *extra):
    (tmp_path / "run.json").write_text("{}")
    return run.parse_args(
        [
            "paired",
            "--root",
            str(tmp_path),
            "--manifest",
            str(tmp_path / "run.json"),
            "--base",
            str(tmp_path / "base"),
            "--candidate",
            str(tmp_path / "candidate"),
            "--mode",
            "replay",
            "--backend",
            "pip",
            "--operation",
            "lock-cold",
            "--pairs",
            "2",
            *extra,
        ]
    )


def successful(*_):
    return {
        "valid": True,
        "elapsed_s": 1,
        "observed_backend": "pip",
        "identity": "equivalent",
    }


@pytest.mark.usefixtures("unlocked")
def test_alternation_and_complete_retries(tmp_path):
    args = paired(tmp_path)
    order = []

    def measure(args, arm, backend, operation):
        order.append(arm.name)
        if len(order) == 2:
            raise RuntimeError("reset failed")
        return successful()

    ops = SimpleNamespace(
        verify=lambda args: None, session=lambda args: nullcontext(), measure=measure
    )
    result = run.dispatch(args, ops)
    assert order == ["base", "candidate", "base", "candidate", "candidate", "base"]
    data = json.loads(
        (tmp_path / result["comparison"] / "pip-lock-cold.json").read_text()
    )
    assert data["summary"]["invalid"] == [
        {"pair": 0, "errors": {"candidate": "RuntimeError"}}
    ]
    assert data["summary"]["pairs"] == 2


@pytest.mark.parametrize(
    ("bad", "reason"),
    [
        ({"observed_backend": "uv"}, "wrong backend"),
        ({"timed_out": True}, "timeout"),
        ({"profiled": True}, "instrumented"),
        ({"resources": {"rss_bytes": 1}}, "instrumented"),
        ({"identity": None}, "missing inventory"),
        ({"identity": "different"}, "inventory mismatch"),
    ],
)
def test_invalid_samples_cannot_be_scored(tmp_path, bad, reason):
    def measure(args, arm, *_):
        return successful() | (bad if arm == args.candidate else {})

    result = run._contrast(paired(tmp_path), measure, "pip", "lock-cold")
    assert result["summary"]["pairs"] == 0
    assert result["summary"]["invalid"][0]["errors"]["candidate"] == reason


@pytest.mark.usefixtures("unlocked")
def test_live_rejects_replay(tmp_path):
    args = paired(tmp_path, "--mode", "live")
    args.index = object()
    with pytest.raises(ValueError, match="live"):
        run.dispatch(
            args,
            SimpleNamespace(verify=lambda args: None, session=lambda args: nullcontext()),
        )


@pytest.mark.parametrize("digest", ["", hashlib.sha256(b"stale").hexdigest()])
@pytest.mark.usefixtures("unlocked")
def test_manifest_failure_before_execution(tmp_path, digest):
    args = paired(tmp_path)
    args.manifest.write_text(json.dumps({"digest": digest}))

    def verify(args):
        if (
            json.loads(args.manifest.read_text())["digest"]
            != hashlib.sha256(b"actual").hexdigest()
        ):
            raise ValueError("invalid snapshot")

    with pytest.raises(ValueError, match="invalid snapshot"):
        run.dispatch(args, SimpleNamespace(verify=verify))
    assert not list(tmp_path.glob("paired-*"))


def test_runner_lock_is_exclusive():
    with (
        run.measurement_lock(),
        pytest.raises(RuntimeError, match="measurement lock"),
        run.measurement_lock(),
    ):
        pytest.fail("second measurement started")


def test_timeout(tmp_path):
    result = run.run_trial(
        [sys.executable, "-c", "import time;time.sleep(60)"],
        cwd=tmp_path,
        env=os.environ,
        timeout=0.1,
    )
    assert result["timed_out"]
    assert result["returncode"] != 0
    assert result["resources"] is None
    assert result["start_ns"] <= result["end_ns"]


@pytest.mark.parametrize("supported", [True, False])
def test_sampling(tmp_path, monkeypatch, supported):
    def sample(pid):
        if not supported:
            raise OSError
        return 4096

    monkeypatch.setattr(run, "_tree_rss", sample)
    (tmp_path / "file").write_bytes(b"1234")
    result = run.run_trial(
        [sys.executable, "-c", "print(42)"], cwd=tmp_path, env=os.environ, diagnostic=True
    )
    assert result["stdout"].strip() == "42"
    assert result["resources"]["rss_bytes"] == (4096 if supported else None)
    assert result["resources"]["project_bytes"] >= 4


@pytest.mark.parametrize(
    "argv",
    [
        ["capture", "--output-manifest", "run.json"],
        ["smoke", "--manifest", "run.json", "--arm", "base"],
        ["profile", "--manifest", "run.json", "--experiments", "E", "--arm", "combined"],
        ["compare", "--manifest", "run.json", "--experiments", "A,B"],
        [
            "compare",
            "--manifest",
            "run.json",
            "--experiments",
            "C",
            "--locks",
            "locks.json",
        ],
        [
            "compare",
            "--manifest",
            "run.json",
            "--experiments",
            "D",
            "--locks",
            "locks.json",
        ],
    ],
)
def test_commands(tmp_path, argv):
    args = run.parse_args([*argv, "--root", str(tmp_path)])
    assert args.command == argv[0]
    assert args.root == tmp_path


def test_missing_locks(tmp_path):
    with pytest.raises(SystemExit):
        run.parse_args(
            [
                "compare",
                "--root",
                str(tmp_path),
                "--manifest",
                "run.json",
                "--experiments",
                "C",
            ]
        )


def test_request_attribution_counts_each_transfer_once():
    events = [
        {"phase": "prefetch", "start_ns": 1, "end_ns": 5},
        {"phase": "pip", "start_ns": 4, "end_ns": 10},
    ]
    requests = [
        {"time_ns": 4, "kind": "artifact", "digest": "a" * 64, "bytes": 5},
        {"time_ns": 7, "kind": "artifact", "digest": "a" * 64, "bytes": 5},
        {"time_ns": 11, "kind": "metadata", "digest": "b" * 64, "bytes": 2},
    ]
    result = experiments._request_totals(requests, events)
    assert result["totals"] == {
        "prefetch:artifact": {"count": 1, "bytes": 5},
        "pip:artifact": {"count": 1, "bytes": 5},
        "other:metadata": {"count": 1, "bytes": 2},
    }
    assert result["artifacts"]["a" * 64] == {
        "prefetch": {"count": 1, "bytes": 5},
        "pip": {"count": 1, "bytes": 5},
    }


@pytest.mark.usefixtures("unlocked")
def test_reject_input_drift(tmp_path):
    args = paired(tmp_path)

    def measure(*_):
        args.manifest.write_text('{"changed": true}')
        return successful()

    ops = SimpleNamespace(
        verify=lambda args: None, session=lambda args: nullcontext(), measure=measure
    )
    with pytest.raises(ValueError, match="manifest changed"):
        run.dispatch(args, ops)
    assert not list(args.output.iterdir())
