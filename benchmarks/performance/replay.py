"""Single-source, content-addressed Simple API fixture for the benchmark.

Capture uses only the public PyPI and file origins, or an explicit loopback
test origin. Replay binds the original port and has no upstream client.
Clients (including build subprocesses) also need runner-level egress isolation.
"""

import hashlib
import json
import re
import threading
import time
from collections import Counter, defaultdict
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urljoin, urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

_PYPI = "https://pypi.org"
_FILES = "https://files.pythonhosted.org"
_KEEP = ("Content-Type", "Cache-Control", "ETag", "Last-Modified", "Vary")
_RESPONSE_HEADERS = (*_KEEP, "Location", "Accept-Ranges", "Content-Range")
_REDIRECTS = {301, 302, 303, 307, 308}


def _digest(data):
    return hashlib.sha256(data).hexdigest()


def snapshot_digest(root):
    """Pin this digest in the enclosing run manifest after capture exits."""
    return _digest((Path(root) / "index.json").read_bytes())


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        # Store redirects as responses. Never let the capture client follow one.
        return None


def _fetch(origin, base, path, accept):
    upstream = origin + path
    origins = {origin: base}
    if origin == _PYPI:
        origins[_FILES] = base + "/_files"
        if path.startswith("/_files/"):
            upstream = _FILES + path.removeprefix("/_files")

    # No forwarding of the client's auth, cookies, Host or proxy settings.
    opener = build_opener(ProxyHandler({}), _NoRedirect())
    try:
        response = opener.open(Request(upstream, headers={"Accept": accept}), timeout=60)
    except HTTPError as exc:
        response = exc
    with response:
        status = response.status
        headers = {h: response.headers[h] for h in _KEEP if h in response.headers}
        data = response.read()
        if status in _REDIRECTS:
            url = urlsplit(urljoin(upstream, response.headers["Location"]))
            target = origins.get(f"{url.scheme}://{url.netloc}")
            if target is None:
                raise ValueError("redirect outside fixture")
            headers["Location"] = target + url._replace(scheme="", netloc="").geturl()
        elif status not in (200, 404, 410):
            raise ValueError(f"unexpected upstream status {status}")
        elif path.startswith("/simple/"):
            # Only transform index links. Wheel, sdist and sidecar bytes must
            # remain identical to the artifacts whose hashes the index advertises.
            for source, local in origins.items():
                data = data.replace((source + "/").encode(), (local + "/").encode())
    return {"status": status, "headers": headers, "digest": _digest(data)}, data


class _Index:
    def __init__(self, root, entries, origin=None):
        self.root = root
        self.entries = entries
        self.origin = origin
        self.requests = []
        self.misses = 0
        self._locks = defaultdict(threading.Lock)
        self._log_lock = threading.Lock()
        self._failures = Counter()

    @property
    def url(self):
        return self.base + "/simple/"

    def get(self, key, path, accept):
        with self._locks[key]:
            if key in self.entries:
                entry = self.entries[key]
                data = (self.root / entry["digest"]).read_bytes()
                return entry, data, True
            if self.origin is None:
                raise KeyError(key)
            entry, data = _fetch(self.origin, self.base, path, accept)
            blob = self.root / entry["digest"]
            with self._locks[entry["digest"]]:
                if not blob.exists():
                    blob.write_bytes(data)
            self.entries[key] = entry
            return entry, data, False

    def record(self, key, status, **fields):
        with self._log_lock:
            retry = self._failures[key]
            if status >= 500:
                self._failures[key] += 1
                self.misses += 1
            else:
                self._failures[key] = 0
            self.requests.append(
                dict(
                    id=len(self.requests) + 1,
                    key=key,
                    status=status,
                    retry=retry,
                    time_ns=time.monotonic_ns(),
                    **fields,
                )
            )


def _select(entry, data, request):
    """Apply cache validators and single-range wheel reads to the full blob."""
    headers = entry["headers"].copy()
    status = entry["status"]
    if status == 200:
        if "If-None-Match" in request:
            if request["If-None-Match"] in ("*", headers.get("ETag")):
                return 304, headers, b""
        elif "If-Modified-Since" in request and request[
            "If-Modified-Since"
        ] == headers.get("Last-Modified"):
            return 304, headers, b""
        headers["Accept-Ranges"] = "bytes"
        match = re.fullmatch(r"bytes=(\d*)-(\d*)", request.get("Range", ""))
        if match:
            size = len(data)
            first, last = match.groups()
            start = int(first) if first else max(0, size - int(last or 0))
            end = min(int(last), size - 1) if first and last else size - 1
            if start > end:
                headers["Content-Range"] = f"bytes */{size}"
                return 416, headers, b""
            headers["Content-Range"] = f"bytes {start}-{end}/{size}"
            return 206, headers, data[start : end + 1]
    return status, headers, data


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        index = self.server.index
        path = self.path
        parsed = urlsplit(path)
        is_index = path.startswith("/simple/")
        kind = (
            "index"
            if is_index
            else "metadata"
            if parsed.path.endswith(".metadata")
            else "artifact"
        )
        accept = self.headers.get("Accept", "*/*") if is_index else "*/*"
        key = _digest(json.dumps([path, accept]).encode())
        cached = False
        digest = None
        try:
            if not path.startswith("/") or parsed.netloc:
                raise ValueError("invalid path")
            entry, data, cached = index.get(key, path, accept)
            digest = entry["digest"]
            status, selected, data = _select(entry, data, self.headers)
            # Validate the whole response before committing the status line.
            headers = {}
            for field in _RESPONSE_HEADERS:
                if field in selected:
                    value = selected[field]
                    if not isinstance(value, str) or not re.fullmatch(
                        r"[\t\x20-\x7e\x80-\xff]*", value
                    ):
                        raise ValueError("invalid response header")
                    headers[field] = value
        except (KeyError, OSError, ValueError):
            status, headers, data = 502, {}, b""
        index.record(
            key,
            status,
            method=self.command,
            kind=kind,
            digest=digest,
            cached=cached,
            bytes=len(data) if self.command == "GET" else 0,
        )
        self.send_response(status)
        for field, value in headers.items():
            self.send_header(field, value)
        if status != 304:
            self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        if self.command == "GET":
            self.wfile.write(data)

    do_HEAD = do_GET


@contextmanager
def _serve(index, port):
    with ThreadingHTTPServer(("127.0.0.1", port), _Handler) as server:
        server.daemon_threads = False
        server.index = index
        index.base = f"http://127.0.0.1:{server.server_port}"
        thread = threading.Thread(target=server.serve_forever, args=(0.05,))
        thread.start()
        try:
            yield index
        finally:
            server.shutdown()
            thread.join()


@contextmanager
def capture(root, *, port=0, origin=_PYPI):
    """Capture into a new private directory and seal it on successful exit."""
    if origin != _PYPI and not re.fullmatch(r"http://127\.0\.0\.1:\d+", origin):
        raise ValueError("expected PyPI or a loopback fixture")
    root = Path(root)
    root.mkdir(mode=0o700, parents=True)
    index = _Index(root, {}, origin)
    with _serve(index, port):
        yield index
    if index.misses:
        raise ValueError("incomplete capture")
    manifest = {
        "version": 1,
        "url": index.url,
        "origin": origin,
        "entries": index.entries,
    }
    (root / "index.json").write_text(
        json.dumps(manifest, sort_keys=True), encoding="utf-8"
    )


@contextmanager
def replay(root, digest):
    """Validate every recorded response before starting the offline server."""
    root = Path(root)
    raw = (root / "index.json").read_bytes()
    if _digest(raw) != digest:
        raise ValueError("snapshot digest mismatch")
    manifest = json.loads(raw)
    if manifest["version"] != 1:
        raise ValueError("unsupported snapshot version")
    for name in {e["digest"] for e in manifest["entries"].values()}:
        if not re.fullmatch("[0-9a-f]{64}", name):
            raise ValueError("invalid blob name")
        with (root / name).open("rb") as blob:
            if hashlib.file_digest(blob, "sha256").hexdigest() != name:
                raise ValueError("snapshot blob digest mismatch")
    index = _Index(root, manifest["entries"])
    with _serve(index, urlsplit(manifest["url"]).port):
        if index.url != manifest["url"]:
            raise ValueError("snapshot endpoint changed")
        yield index


@contextmanager
def expand_public_snapshot(root, digest):
    """Fill missing public responses during capture calibration only."""
    root = Path(root)
    raw = (root / "index.json").read_bytes()
    if _digest(raw) != digest:
        raise ValueError("snapshot digest mismatch")
    manifest = json.loads(raw)
    if manifest["origin"] != _PYPI:
        raise ValueError("only the public fixture may be expanded")
    for entry in manifest["entries"].values():
        blob = root / entry["digest"]
        if _digest(blob.read_bytes()) != entry["digest"]:
            raise ValueError("corrupt snapshot")
    index = _Index(root, manifest["entries"], _PYPI)
    with _serve(index, urlsplit(manifest["url"]).port):
        yield index
    if index.misses:
        raise ValueError("incomplete expansion")
    manifest["entries"] = index.entries
    (root / "index.json").write_text(
        json.dumps(manifest, sort_keys=True), encoding="utf-8"
    )
