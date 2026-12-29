"""Count pip artifact requests when a verified wheel was prefetched."""

import hashlib
import os
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from benchmarks.performance import observe, replay
from pipenv.patched.pip._internal.utils.misc import get_runnable_pip
from pipenv.resolver.candidate import Candidate, Hash
from pipenv.resolver.manifest_cache import ParsedManifestCache
from pipenv.utils.prefetch import prefetch_wheels
from tests.parity.sources import serve


def test_pip_reuses_prefetched_hashed_wheel(tmp_path, monkeypatch, request):
    fixture = observe.make_fixture(tmp_path / "index")
    wheel = next((fixture / "packages").glob("*.whl"))
    digest = hashlib.sha256(wheel.read_bytes()).hexdigest()
    cache_root = tmp_path / "cache"
    project = MagicMock()
    project.s.PIPENV_CACHE_DIR = str(cache_root)
    monkeypatch.setattr(
        "pipenv.utils.shell.project_python", lambda *args, **kwargs: sys.executable
    )

    with (
        serve(fixture) as origin,
        replay.capture(tmp_path / "snapshot", origin=origin) as index,
    ):
        ParsedManifestCache(cache_root / "pipenv-manifests").put(
            index.url,
            "demo",
            [
                Candidate.from_filename(
                    wheel.name,
                    name="demo",
                    version="1.0",
                    url=f"{index.base}/packages/{wheel.name}",
                    hashes=frozenset({Hash("sha256", digest)}),
                    requires_python=None,
                    yanked=False,
                    yanked_reason=None,
                    upload_time=None,
                )
            ],
            etag=None,
        )
        dep = MagicMock()
        dep.name = "demo"
        find_links = prefetch_wheels(
            project,
            [(dep, "demo==1.0")],
            {"demo": {"version": "==1.0", "hashes": [f"sha256:{digest}"]}},
            [{"name": "local", "url": index.url}],
        )
        assert find_links is not None
        request.addfinalizer(lambda: shutil.rmtree(find_links, ignore_errors=True))
        assert (Path(find_links) / "simple" / "demo" / "index.html").is_file()
        assert sum(r["kind"] == "artifact" for r in index.requests) == 1

        requirement = tmp_path / "requirements.txt"
        requirement.write_text(f"demo==1.0 --hash=sha256:{digest}\n")
        offset = len(index.requests)
        env = {**os.environ, "PIP_CONFIG_FILE": os.devnull}
        proc = subprocess.run(
            [
                sys.executable,
                get_runnable_pip(),
                "install",
                "--no-deps",
                "--no-input",
                "--no-cache-dir",
                "--disable-pip-version-check",
                "--ignore-installed",
                "--target",
                str(tmp_path / "target"),
                "--index-url",
                index.url,
                "--extra-index-url",
                (Path(find_links) / "simple").as_uri(),
                "-r",
                str(requirement),
            ],
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        assert proc.returncode == 0, proc.stderr
        assert (tmp_path / "target" / "demo.py").exists()
        assert sum(r["kind"] == "artifact" for r in index.requests[offset:]) == 0

        # A usable verified wheel still installs if the remote index is down.
        offline = [*proc.args]
        offline[offline.index("--target") + 1] = str(tmp_path / "offline")
        offline[offline.index("--index-url") + 1] = "http://127.0.0.1:1/simple/"
        offline_result = subprocess.run(
            offline,
            env={**env, "PIP_RETRIES": "0", "PIP_TIMEOUT": "1"},
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        assert offline_result.returncode == 0, offline_result.stderr
        assert (tmp_path / "offline" / "demo.py").exists()


@pytest.mark.parametrize("source_only", [False, True])
def test_prefetch_fallback_keeps_index_install(tmp_path, monkeypatch, source_only):
    fixture = observe.make_fixture(tmp_path / "index", source_only=source_only)
    artifact = next((fixture / "packages").iterdir())
    digest = hashlib.sha256(artifact.read_bytes()).hexdigest()
    cache_root = tmp_path / "cache"
    project = MagicMock()
    project.s.PIPENV_CACHE_DIR = str(cache_root)
    monkeypatch.setattr(
        "pipenv.utils.shell.project_python", lambda *args, **kwargs: sys.executable
    )

    class BadSession:
        def request(self, *args, **kwargs):
            return SimpleNamespace(status=200, data=b"wrong digest")

        def clear(self):
            pass

    if not source_only:
        monkeypatch.setattr(
            "pipenv.patched.pip._vendor.urllib3.PoolManager",
            lambda **kwargs: BadSession(),
        )

    with (
        serve(fixture) as origin,
        replay.capture(tmp_path / "snapshot", origin=origin) as index,
    ):
        ParsedManifestCache(cache_root / "pipenv-manifests").put(
            index.url,
            "demo",
            [
                Candidate.from_filename(
                    artifact.name,
                    name="demo",
                    version="1.0",
                    url=f"{index.base}/packages/{artifact.name}",
                    hashes=frozenset({Hash("sha256", digest)}),
                    requires_python=None,
                    yanked=False,
                    yanked_reason=None,
                    upload_time=None,
                )
            ],
            etag=None,
        )
        dep = MagicMock()
        dep.name = "demo"
        assert (
            prefetch_wheels(
                project,
                [(dep, "demo==1.0")],
                {"demo": {"version": "==1.0", "hashes": [f"sha256:{digest}"]}},
                [{"name": "local", "url": index.url}],
            )
            is None
        )

        requirement = tmp_path / "requirements.txt"
        requirement.write_text(f"demo==1.0 --hash=sha256:{digest}\n")
        offset = len(index.requests)
        proc = subprocess.run(
            [
                sys.executable,
                get_runnable_pip(),
                "install",
                "--no-deps",
                "--no-input",
                "--no-cache-dir",
                "--disable-pip-version-check",
                "--ignore-installed",
                "--target",
                str(tmp_path / "target"),
                "--index-url",
                index.url,
                "-r",
                str(requirement),
            ],
            env={**os.environ, "PIP_CONFIG_FILE": os.devnull},
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        assert proc.returncode == 0, proc.stderr
        assert (tmp_path / "target" / "demo.py").exists()
        assert sum(r["kind"] == "artifact" for r in index.requests[offset:]) == 1
