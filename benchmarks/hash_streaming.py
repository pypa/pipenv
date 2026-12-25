"""Measure peak Python allocation with PYTHONPATH=. python benchmarks/hash_streaming.py."""

import hashlib
import tracemalloc
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from pipenv.patched.pip._internal.models.link import Link
from pipenv.utils.sources import Sources

MIB = 1024 * 1024


class GeneratedResponse:
    status_code = 200

    def __init__(self, size):
        self.size = size
        self.max_read = 0
        self.closed = False

    @property
    def content(self):
        self.max_read = self.size
        return b"x" * self.size

    def iter_content(self, chunk_size):
        for start in range(0, self.size, chunk_size):
            count = min(chunk_size, self.size - start)
            self.max_read = max(count, self.max_read)
            yield b"x" * count

    def close(self):
        self.closed = True


class LocalSession:
    def __init__(self, size, workers):
        self.size = size
        self.barrier = Barrier(workers)
        self.responses = []

    def get(self, url, *, headers, stream):
        response = GeneratedResponse(self.size)
        self.responses.append(response)
        self.barrier.wait(timeout=30)
        return response


def measure(mib, workers):
    reference = hashlib.sha256()
    for _ in range(mib):
        reference.update(b"x" * MIB)
    session = LocalSession(mib * MIB, workers)
    link = Link("https://example.invalid/demo.whl")
    with ThreadPoolExecutor(max_workers=workers) as pool:
        tracemalloc.start()
        try:
            futures = [
                pool.submit(Sources._get_file_hash, session, link) for _ in range(workers)
            ]
            for future in futures:
                assert future.result() == "sha256:" + reference.hexdigest()
            peak = tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
    assert all(r.closed for r in session.responses)
    assert len(session.responses) == workers
    print(
        f"{workers} worker(s), {mib} MiB, requests={len(session.responses)}, "
        f"largest read={max(r.max_read for r in session.responses)} bytes, "
        f"peak={peak / MIB:.3f} MiB"
    )
    return peak


if __name__ == "__main__":
    measure(1, 1)  # Warm up imports and terminal formatting.
    for workers in (1, 2):
        small = measure(32, workers)
        large = measure(128, workers)
        print(f"Peak growth per worker: {(large - small) / workers / MIB:.3f} MiB")
