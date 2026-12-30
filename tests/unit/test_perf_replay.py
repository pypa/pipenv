"""Exercise real HTTP clients against loopback only."""

import hashlib
import json
import subprocess
import sys
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener

import pytest

from benchmarks.performance import replay

JSON = "application/vnd.pypi.simple.v1+json"
WHEEL = b"demo wheel"
METADATA = b"metadata"


@pytest.fixture(autouse=True)
def local_only(monkeypatch):
    import socket

    real_getaddrinfo = socket.getaddrinfo

    def guarded(host, *args, **kwargs):
        if host != "127.0.0.1":
            raise AssertionError("external DNS denied")
        return real_getaddrinfo(host, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", guarded)


class _Source(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        if self.path == "/simple/Demo/":
            self.send_response(301)
            self.send_header("Location", "/simple/demo/")
            self.end_headers()
            return
        if self.path == "/simple/demo/":
            wheel = f"http://127.0.0.1:{self.server.server_port}/packages/demo.whl"
            if self.headers["Accept"] == JSON:
                body = json.dumps({"files": [{"url": wheel}]}).encode()
            else:
                body = f'<a href="{wheel}">demo</a>'.encode()
        elif self.path == "/simple/other/":
            self.send_response(302)
            self.send_header("Location", "https://other.invalid/demo")
            self.end_headers()
            return
        else:
            body = WHEEL if self.path.endswith(".whl") else METADATA
        self.send_response(200)
        self.send_header("ETag", '"abc"')
        self.send_header("Last-Modified", "Mon, 12 Oct 2026 14:00:00 GMT")
        self.send_header("Cache-Control", "max-age=101")
        self.end_headers()
        self.wfile.write(body)


@contextmanager
def _source():
    with ThreadingHTTPServer(("127.0.0.1", 0), _Source) as http:
        thread = threading.Thread(target=http.serve_forever, args=(0.05,))
        thread.start()
        try:
            yield f"http://127.0.0.1:{http.server_port}"
        finally:
            http.shutdown()
            thread.join()


def _read(url, method="GET", **headers):
    opener = build_opener(ProxyHandler({}))
    try:
        response = opener.open(Request(url, method=method, headers=headers), timeout=5)
    except HTTPError as exc:
        response = exc
    with response:
        return response.status, response.headers, response.read()


def _exercise(index):
    status, headers, data = _read(index.url + "Demo/", Accept=JSON)
    assert status == 200
    assert headers["Cache-Control"] == "max-age=101"
    wheel = json.loads(data)["files"][0]["url"]
    assert wheel == index.base + "/packages/demo.whl"
    assert wheel.encode() in _read(index.url + "demo/")[2]
    assert _read(wheel, method="HEAD")[1]["Content-Length"] == "10"
    assert _read(wheel, Range="bytes=-5")[2] == WHEEL[-5:]
    assert _read(wheel, Range="bytes=0-3")[2] == WHEEL[:4]
    assert _read(wheel, Range="bytes=10-")[0] == 416
    assert _read(wheel)[2] == WHEEL
    assert _read(wheel + ".metadata")[2] == METADATA
    assert _read(wheel, **{"If-None-Match": headers["ETag"]})[0] == 304
    assert _read(wheel, **{"If-Modified-Since": headers["Last-Modified"]})[0] == 304
    assert _read(wheel + ".metadata?private=secret")[0] == 200
    assert "secret" not in json.dumps(index.requests)
    assert sum(r["bytes"] for r in index.requests if r["kind"] == "artifact") == 19
    assert index.misses == 0


def test_immutable_capture(tmp_path, monkeypatch):
    root = tmp_path / "snapshot"
    with _source() as origin, replay.capture(root, origin=origin) as live:
        _exercise(live)
    with pytest.raises(FileExistsError), replay.capture(root):
        pass
    monkeypatch.setattr(replay, "_fetch", lambda *args: pytest.fail("network access"))
    digest = replay.snapshot_digest(root)
    with replay.replay(root, digest) as frozen:
        assert frozen.url == live.url
        _exercise(frozen)
        assert _read(frozen.url + "unknown/")[0] == 502
        assert _read(frozen.url + "unknown/")[0] == 502
        assert frozen.requests[-1]["retry"] == 1
        assert frozen.misses == 2
    assert replay.snapshot_digest(root) == digest


def test_capture_does_not_follow_redirect_to_other_origin(tmp_path):
    root = tmp_path / "snapshot"
    with (
        pytest.raises(ValueError, match="incomplete"),
        _source() as origin,
        replay.capture(root, origin=origin) as live,
    ):
        assert _read(live.url + "other/")[0] == 502
    assert not (root / "index.json").exists()


@pytest.mark.parametrize("separator", ["\r", "\n", "\r\n"])
def test_reject_multiline_header_before_sending_response(tmp_path, separator):
    root = tmp_path / "snapshot"
    with _source() as origin, replay.capture(root, origin=origin) as live:
        assert _read(live.url + "demo/")[0] == 200
        entry = next(iter(live.entries.values()))
        entry["headers"]["ETag"] = f'"abc"{separator}X-Extra: value'
    with replay.replay(root, replay.snapshot_digest(root)) as frozen:
        status, headers, body = _read(frozen.url + "demo/")
        assert status == 502
        assert "X-Extra" not in headers
        assert "ETag" not in headers
        assert not body
        assert frozen.misses == 1


def test_only_fixture_headers_are_replayed(tmp_path):
    root = tmp_path / "snapshot"
    with _source() as origin, replay.capture(root, origin=origin) as live:
        assert _read(live.url + "demo/")[0] == 200
        entry = next(iter(live.entries.values()))
        entry["headers"].update({"X-Extra": "value", "Content-Length": "0"})
    with replay.replay(root, replay.snapshot_digest(root)) as frozen:
        status, headers, body = _read(frozen.url + "demo/")
        assert status == 200
        assert "X-Extra" not in headers
        assert headers.get_all("Content-Length") == [str(len(body))]
        assert body


def test_verify_every_blob_before_serving(tmp_path):
    root = tmp_path / "snapshot"
    with _source() as origin, replay.capture(root, origin=origin) as index:
        assert _read(index.url + "demo/")[0] == 200
        assert _read(index.base + "/packages/demo.whl")[0] == 200
    digest = replay.snapshot_digest(root)
    with pytest.raises(ValueError, match="snapshot digest"), replay.replay(root, "stale"):
        pass
    blob = root / hashlib.sha256(b"demo wheel").hexdigest()
    blob.write_bytes(b"changed")
    with pytest.raises(ValueError, match="blob digest"), replay.replay(root, digest):
        pass
    blob.unlink()
    with pytest.raises(FileNotFoundError), replay.replay(root, digest):
        pass


def test_build_child_missing_dependency_fails_offline(tmp_path):
    root = tmp_path / "snapshot"
    with _source() as origin, replay.capture(root, origin=origin) as index:
        _read(index.url + "demo/")
    with replay.replay(root, replay.snapshot_digest(root)) as index:
        # Stand in for a build hook that tries direct access as well as a
        # missing build requirement on the frozen index. No external DNS.
        script = """
import sys
from urllib.request import ProxyHandler, build_opener
from urllib.error import HTTPError
def only_local(event, args):
    if event == 'socket.getaddrinfo' and args[0] != '127.0.0.1':
        raise RuntimeError('outbound request')
sys.addaudithook(only_local)
opener = build_opener(ProxyHandler({}))
try:
    opener.open('https://outside.invalid/simple/')
except RuntimeError as e:
    assert str(e) == 'outbound request'
else:
    raise AssertionError('unexpected network access')
try:
    opener.open(sys.argv[1] + 'builder/')
except HTTPError as exc:
    assert exc.code == 502
else:
    raise AssertionError('unexpected build requirement')
"""
        subprocess.run(
            [sys.executable, "-I", "-c", script, index.url], check=True, timeout=10
        )
        assert index.misses == 1
