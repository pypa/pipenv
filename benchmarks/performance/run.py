"""Run isolated benchmark trials and retain every pair, including failures."""

import argparse
import hashlib
import json
import os
import signal
import socket
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from math import isfinite
from pathlib import Path
from threading import Event, Thread

from .report import paired_stats

_BACKENDS = ("pure-python", "uv", "pip")
_OPERATIONS = (
    "import",
    "lock-cold",
    "lock-warm",
    "install-cold",
    "install-warm",
    "update-cold",
    "update-warm",
    "add-package",
)
_INTERVAL = 0.25


@contextmanager
def measurement_lock():
    """Serialize local trials even when their scratch roots differ."""
    # Kernel releases the binding even if the coordinator dies. No lockfile
    # cleanup or stale PID handling. Use a loopback port outside Linux.
    linux = sys.platform.startswith("linux")
    address = "\0pipenv-performance" if linux else ("127.0.0.1", 49177)
    with socket.socket(socket.AF_UNIX if linux else socket.AF_INET) as lock:
        try:
            lock.bind(address)
        except OSError as exc:
            raise RuntimeError("cannot acquire runner measurement lock") from exc
        yield


def _child_times():
    try:
        import resource
    except ImportError:
        return None, None
    usage = resource.getrusage(resource.RUSAGE_CHILDREN)
    return usage.ru_utime, usage.ru_stime


def _tree_rss(pid):
    """Best effort on Linux. Include children spawned by any thread."""
    pending = [pid]
    seen = set()
    pages = 0
    while pending:
        child = pending.pop()
        if child in seen:
            continue
        seen.add(child)
        proc = Path("/proc") / str(child)
        pages += int((proc / "statm").read_text().split()[1])
        for children in (proc / "task").glob("*/children"):
            pending.extend(map(int, children.read_text().split()))
    return pages * os.sysconf("SC_PAGE_SIZE")


def _sample(pid, cwd, done, peaks):
    while not done.is_set():
        try:
            rss = _tree_rss(pid)
            peaks["rss_bytes"] = max(peaks["rss_bytes"] or 0, rss)
        except (OSError, IndexError, ValueError, AttributeError):
            pass
        try:
            size = sum(p.lstat().st_size for p in Path(cwd).rglob("*"))
            peaks["project_bytes"] = max(peaks["project_bytes"] or 0, size)
        except OSError:
            pass
        done.wait(_INTERVAL)


def run_trial(command, *, cwd, env, timeout=900, diagnostic=False):
    """Execute one command. Keep streams local to the diagnostic collector."""
    peaks = None
    done = Event()
    user, system = _child_times()
    start = time.monotonic_ns()
    proc = subprocess.Popen(
        command,
        cwd=cwd,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        start_new_session=os.name == "posix",
    )
    timed_out = False
    if diagnostic:
        peaks = {
            "rss_bytes": None,
            "project_bytes": None,
            "interval_s": _INTERVAL,
            "limitations": "Short-lived children may be missed. RSS may count shared pages twice. Logical disk bytes.",
        }
        sampler = Thread(target=_sample, args=(proc.pid, cwd, done, peaks), daemon=True)
        sampler.start()
    try:
        stdout, stderr = proc.communicate(timeout=timeout)
    except BaseException as exc:
        if os.name == "posix":
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        else:
            proc.kill()
        stdout, stderr = proc.communicate()
        if not isinstance(exc, subprocess.TimeoutExpired):
            raise
        timed_out = True
    finally:
        end = time.monotonic_ns()
        done.set()
        if diagnostic:
            sampler.join()
    after_user, after_system = _child_times()
    return {
        "returncode": proc.returncode,
        "timed_out": timed_out,
        "start_ns": start,
        "end_ns": end,
        "elapsed_s": (end - start) / 1e9,
        "child_user_s": after_user - user if user is not None else None,
        "child_system_s": after_system - system if system is not None else None,
        "stdout": stdout.decode(errors="replace"),
        "stderr": stderr.decode(errors="replace"),
        "resources": peaks,
    }


def _measure(args, measure, arm, backend, operation):
    try:
        sample = measure(args, getattr(args, arm), backend, operation)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        return {"valid": False, "reason": type(exc).__name__}
    expected = None if operation.startswith("install-") else backend
    elapsed = sample.get("elapsed_s")
    reason = None
    if sample.get("timed_out"):
        reason = "timeout"
    elif sample.get("returncode", 0) or sample.get("valid") is not True:
        reason = sample.get("reason") or "failed"
    elif sample.get("profiled") or sample.get("diagnostic") or sample.get("resources"):
        reason = "instrumented"
    elif type(elapsed) not in (int, float) or not isfinite(elapsed) or elapsed < 0:
        reason = "invalid time"
    elif sample.get("observed_backend", "") != expected:
        reason = "wrong backend"
    elif not sample.get("identity"):
        reason = "missing inventory"
    if reason:
        return {"valid": False, "reason": reason}
    return {"valid": True, "elapsed_s": elapsed, "identity": sample["identity"]}


def _contrast(args, measure, backend, operation):
    """Balance the accepted arms. Repeat both arms on a failed pair."""
    rows = []
    valid = 0
    for pair in range(args.pairs * 2):
        order = ("base", "candidate") if valid % 2 == 0 else ("candidate", "base")
        attempt = []
        for arm in order:
            row = _measure(args, measure, arm, backend, operation)
            row.update(
                pair=pair, arm=arm, operation=operation, backend=backend, mode=args.mode
            )
            attempt.append(row)
        if all(row["valid"] for row in attempt):
            if attempt[0]["identity"] == attempt[1]["identity"]:
                valid += 1
            else:
                for row in attempt:
                    row.update(valid=False, reason="inventory mismatch")
        rows.extend(attempt)
        if valid == args.pairs or pair + 1 - valid >= 2:
            break
    return {"rows": rows, "summary": paired_stats(rows)}


def _paired(args, experiments):
    args.output = Path(tempfile.mkdtemp(dir=args.root, prefix="paired-"))
    digest = hashlib.sha256(args.manifest.read_bytes()).hexdigest()
    with experiments.session(args):
        if args.mode == "live" and getattr(args, "index", None) is not None:
            raise ValueError("live timing cannot use replay")
        for backend in [args.backend] if args.backend else _BACKENDS:
            for operation in [args.operation] if args.operation else _OPERATIONS:
                experiments.verify(args)
                contrast = _contrast(args, experiments.measure, backend, operation)
                experiments.verify(args)
                if hashlib.sha256(args.manifest.read_bytes()).hexdigest() != digest:
                    raise ValueError("manifest changed during measurement")
                contrast.update(version=1, manifest=digest, mode=args.mode)
                path = args.output / f"{backend}-{operation}.json"
                path.write_text(json.dumps(contrast, allow_nan=False), encoding="utf-8")
                if contrast["summary"]["pairs"] < args.pairs:
                    raise RuntimeError("incomplete contrast, see private paired results")
    return {"comparison": args.output.name, "mode": args.mode}


def parse_args(argv=None):
    parser = argparse.ArgumentParser(
        description=__doc__,
        epilog="""Examples:
  smoke --root /tmp/trials --manifest /tmp/trials/run.json --arm /tmp/control
  profile --experiments E --root /tmp/trials --manifest /tmp/trials/run.json --arm /tmp/combined
""",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("capture", "smoke", "compare", "profile", "paired"):
        cmd = commands.add_parser(name)
        cmd.add_argument("--root", type=Path, required=True)
        if name == "capture":
            cmd.add_argument("--output-manifest", type=Path, required=True)
        else:
            cmd.add_argument("--manifest", type=Path, required=True)
            cmd.set_defaults(arm=None, mode="replay")
        if name in ("profile", "smoke"):
            cmd.add_argument("--arm", type=Path)
        if name in ("compare", "paired"):
            cmd.add_argument("--pairs", type=int, default=10)
        if name == "compare":
            cmd.add_argument("--experiments", choices=("A,B", "C", "D"), required=True)
            cmd.add_argument("--locks", type=Path)
            cmd.add_argument("--arm", type=Path)
        elif name == "profile":
            cmd.add_argument("--experiments", choices=("E",), required=True)
        elif name == "paired":
            cmd.add_argument("--mode", choices=("live", "replay"), required=True)
            cmd.add_argument("--base", type=Path, required=True)
            cmd.add_argument("--candidate", type=Path, required=True)
            cmd.add_argument("--backend", choices=_BACKENDS)
            cmd.add_argument("--operation", choices=_OPERATIONS)
    args = parser.parse_args(argv)
    if getattr(args, "pairs", 1) < 1:
        parser.error("positive --pairs required")
    if args.command == "compare" and bool(args.locks) != (args.experiments in ("C", "D")):
        parser.error("only C and D require --locks")
    if args.command == "paired" and args.base.resolve() == args.candidate.resolve():
        parser.error("base and candidate must be distinct")
    if not args.root.is_absolute() or not args.root.is_dir():
        parser.error("--root must be an absolute existing directory")
    return args


def dispatch(args, experiments):
    args.run_trial = run_trial
    with measurement_lock():
        if args.command != "capture":
            experiments.verify(args)
        if args.command == "paired":
            return _paired(args, experiments)
        return experiments.execute(args)


def main(argv=None):
    args = parse_args(argv)
    from . import experiments

    result = dispatch(args, experiments)
    if isinstance(result, int):
        return result
    if result is not None:
        print(json.dumps(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
