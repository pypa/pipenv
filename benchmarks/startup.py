"""Run from the checkout root with python benchmarks/startup.py."""

import statistics
import subprocess
import sys
import time
from pathlib import Path


def measure(*args):
    start = time.perf_counter()
    subprocess.run(
        [sys.executable, "-m", "pipenv", *args],
        cwd=Path(__file__).resolve().parents[1],
        stdout=subprocess.DEVNULL,
        check=True,
    )
    return (time.perf_counter() - start) * 1000


if __name__ == "__main__":
    for flag in ("--version", "--help", "--where"):
        measure(flag)
        samples = [measure(flag) for _ in range(7)]
        print(f"{flag} median {statistics.median(samples):.1f} ms")
