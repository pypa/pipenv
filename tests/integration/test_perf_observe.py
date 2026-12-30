"""Run a controlled pipenv sync against wheel and source fixtures."""

import hashlib
import json
import subprocess
import sys

import pytest

from benchmarks.performance import observe, replay
from benchmarks.performance.sandbox import Sandbox
from tests.parity.sources import serve


def _seed(fixture, url, digest):
    source = {"name": "local", "url": url, "verify_ssl": False}
    lock = {
        "_meta": {
            "sources": [source],
            "requires": {},
            "pipfile-spec": 6,
            "hash": {"sha256": "a" * 64},
        },
        "default": {
            "demo": {"hashes": ["sha256:" + digest], "version": "==1.0", "index": "local"}
        },
        "develop": {},
    }
    (fixture / "Pipfile.lock").write_text(json.dumps(lock), encoding="utf-8")
    (fixture / "Pipfile").write_text(
        f'[[source]]\nname="local"\nurl="{url}"\nverify_ssl=false\n[packages]\ndemo="==1.0"\n',
        encoding="utf-8",
    )


def _sync(box, directory, index, warm=False):
    box.reset("install-warm" if warm else "install-cold")
    offset = len(index.requests)
    result = subprocess.run(
        [sys.executable, "-m", "pipenv", "sync"],
        cwd=box.project,
        env={**box.env, **observe.diagnostic_env(directory)},
        capture_output=True,
        check=False,
        timeout=90,
    )
    evidence = observe.collect(box, directory, index.requests[offset:])
    assert str(box.root) not in json.dumps(evidence)
    assert index.url not in json.dumps(evidence)
    return result.returncode, evidence


@pytest.mark.parametrize(
    ("source_only", "fail"), [(False, False), (True, False), (True, True)]
)
def test_observe_install(tmp_path, source_only, fail):
    fixture = observe.make_fixture(tmp_path / "index", source_only, fail)
    (artifact,) = (fixture / "packages").iterdir()
    digest = hashlib.sha256(artifact.read_bytes()).hexdigest()
    with (
        serve(fixture) as origin,
        replay.capture(tmp_path / "capture", origin=origin) as index,
        Sandbox(tmp_path / "trial", fixture, "pip") as box,
    ):
        _seed(fixture, index.url, digest)
        code, result = _sync(box, tmp_path / "cold", index)
        assert bool(code) == fail
        assert result["complete"] == (not fail)
        assert result["inventory"]["check_ok"]
        (selected,) = result["artifacts"]
        assert selected["digest"] == digest
        assert selected["filename"] == artifact.name
        assert selected["request_ids"]
        assert selected["build_count"] == int(source_only)
        if source_only:
            (build,) = result["builds"]
            assert build["status"] == ("error" if fail else "ok")
            assert build["duration_s"] >= 0
        if fail:
            assert "demo" not in result["inventory"]["packages"]
            return
        assert result["inventory"]["packages"]["demo"] == "1.0"
        assert selected["tags"] == ["py3", "none", "any"]
        if source_only:
            code, warm = _sync(box, tmp_path / "warm", index, warm=True)
            assert code == 0 and warm["complete"]
            assert not warm["builds"]
            assert warm["artifacts"][0]["cached"] is True
            assert warm["inventory"] == result["inventory"]
            assert not warm["artifacts"][0]["request_ids"]
        assert observe.inventory(box) == result["inventory"]
        assert not observe.collect(box, tmp_path / "missing", [])["complete"]
