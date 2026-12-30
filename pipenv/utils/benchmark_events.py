"""Opt-in, local timing spans for the public performance fixture.

Keep free-form strings (including exception messages) out of the event stream.
Child CPU counters are process-wide snapshots of reaped children. Overlapping
spans can cover the same work, so their deltas must not be summed.
"""

import json
import os
import re
import stat
import subprocess
import time
from contextlib import contextmanager, nullcontext, suppress
from contextvars import ContextVar
from functools import wraps
from threading import Lock

_parent: ContextVar[str | None] = ContextVar("benchmark_parent", default=None)
_current: ContextVar[tuple | None] = ContextVar("benchmark_fields", default=None)
_PHASES = {
    "project",
    "tags",
    "environment",
    "import",
    "lock",
    "resolve",
    "write",
    "prefetch",
    "download",
    "pip",
    "sync",
}
_REASONS = {
    "disabled",
    "no_targets",
    "no_index",
    "no_python",
    "no_tags",
    "manifest_miss",
    "no_wheel",
    "cache_hit",
    "cache_miss",
    "hash_mismatch",
    "download_failed",
    "timeout",
    "error",
    "success",
    "reuse",
    "created",
    "fallback",
}


class _Journal:
    # Threads share a per-PID file. Only serialize writes, after timing.
    lock = Lock()

    @classmethod
    def after_fork(cls):
        # The thread holding the parent's lock may not exist in the child.
        cls.lock = Lock()


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_Journal.after_fork)


def _safe(fields):
    for key, value in fields.items():
        if key == "backend":
            if value not in ("pip", "pure-python", "uv"):
                return False
        elif key == "reason":
            if not isinstance(value, str) or value not in _REASONS:
                return False
        elif key in ("bytes", "count"):
            if type(value) is not int or value < 0:
                return False
        elif key == "digest":
            if not isinstance(value, str) or not re.fullmatch("[a-f0-9]{64}", value):
                return False
        else:
            return False
    return True


def _usage():
    with suppress(ImportError, OSError, ValueError):
        import resource

        return resource.getrusage(resource.RUSAGE_CHILDREN)
    return None


def _append(directory, event):
    # Open relative to the checked directory, without following file symlinks.
    root = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        info = os.fstat(root)
        if info.st_uid != os.geteuid() or info.st_mode & 0o077:
            return
        flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK
        fd = os.open(f"{event['pid']}.jsonl", flags, 0o600, dir_fd=root)
        try:
            info = os.fstat(fd)
            if (
                stat.S_ISREG(info.st_mode)
                and info.st_nlink == 1
                and info.st_uid == os.geteuid()
                and not info.st_mode & 0o077
            ):
                # One append per record, including on concurrent worker threads.
                os.write(fd, (json.dumps(event, allow_nan=False) + "\n").encode())
        finally:
            os.close(fd)
    finally:
        os.close(root)


def traced(phase, **initial):
    """Time a whole synchronous function, keeping its signature visible."""

    def decorate(function):
        @wraps(function)
        def wrapped(*args, **kwargs):
            with span(phase, **initial):
                return function(*args, **kwargs)

        return wrapped

    return decorate


def annotate(phase, **fields):
    """Attach an outcome only if the matching span is active in this context."""
    current = _current.get()
    if current is not None and current[0] == phase:
        current[1].update(fields)


def span(phase, **fields):
    """Yield editable optional fields, recording the span only when opted in."""
    directory = os.environ.get("PIPENV_BENCH_DIR")
    if not directory or os.name != "posix":
        return nullcontext(fields)
    trial = os.environ.get("PIPENV_BENCH_TRIAL", "")
    if (
        not os.path.isabs(directory)
        or not re.fullmatch("[a-fA-F0-9]{1,64}", trial)
        or not isinstance(phase, str)
        or phase not in _PHASES
    ):
        return nullcontext(fields)
    return _record(directory, trial, phase, fields)


def read_events(directory):
    """Read the private, allowlisted event files for a completed trial."""
    events = []
    for path in sorted(directory.glob("*.jsonl")):
        if not path.name.removesuffix(".jsonl").isdigit() or path.is_symlink():
            raise ValueError("unsafe event file")
        for line in path.read_text(encoding="utf-8").splitlines():
            event = json.loads(line)
            if event.get("phase") not in _PHASES or not _safe(
                {
                    key: event[key]
                    for key in ("backend", "reason", "bytes", "count", "digest")
                    if key in event
                }
            ):
                raise ValueError("unsafe event content")
            events.append(event)
    return events


@contextmanager
def _record(directory, trial, phase, fields):
    try:
        span_id = os.urandom(12).hex()
    except OSError:
        yield fields
        return
    parent = _parent.get()
    token = _parent.set(span_id)
    current = _current.set((phase, fields))
    status = "error"
    before = _usage()
    start = time.monotonic_ns()
    try:
        yield fields
        if fields.get("reason") not in (
            "error",
            "timeout",
            "download_failed",
            "hash_mismatch",
        ):
            status = "ok"
    except BaseException as exc:
        # Resolver timeouts are wrapped in ResolutionFailure and then SystemExit.
        cause = exc.__context__
        if isinstance(exc, (subprocess.TimeoutExpired, TimeoutError)) or isinstance(
            getattr(cause, "__cause__", None), subprocess.TimeoutExpired
        ):
            fields["reason"] = "timeout"
        raise
    finally:
        end = time.monotonic_ns()
        after = _usage()
        _parent.reset(token)
        _current.reset(current)
        user = system = None
        if before is not None and after is not None:
            user = after.ru_utime - before.ru_utime
            system = after.ru_stime - before.ru_stime
        # An unavailable sink must never mask a command failure or change its result.
        with suppress(OSError, ValueError, TypeError, OverflowError), _Journal.lock:
            if _safe(fields):
                _append(
                    directory,
                    dict(
                        version=1,
                        trial=trial,
                        pid=os.getpid(),
                        span=span_id,
                        parent=parent,
                        phase=phase,
                        start_ns=start,
                        end_ns=end,
                        status=status,
                        child_user_s=user,
                        child_system_s=system,
                        **fields,
                    ),
                )
