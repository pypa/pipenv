"""Linux tmpfs selection for explicitly disposable virtual environments."""

import os
import shutil
import stat
import sys
from contextlib import suppress
from pathlib import Path

from pipenv.exceptions import VirtualenvException


def _tmpfs_mount():
    """Choose by mount options, never by fluctuating free space.

    A later run (especially pipenv remove) must find the same environment even
    after it has filled the filesystem.
    """
    if sys.platform == "linux":
        try:
            mounts = (
                Path("/proc/self/mountinfo")
                .read_text(encoding="utf-8", errors="surrogateescape")
                .splitlines()
            )
        except OSError as exc:
            raise VirtualenvException("Cannot read Linux mount information.") from exc
        for directory in ("/tmp", "/dev/shm"):
            for line in reversed(mounts):
                fields = line.split()
                if fields[4] != directory:
                    continue
                options = fields[5].split(",")
                if (
                    fields[fields.index("-", 6) + 1] == "tmpfs"
                    and "rw" in options
                    and "noexec" not in options
                ):
                    return Path(directory)
                break
    raise VirtualenvException(
        "PIPENV_VENV_IN_RAM requires a writable, executable Linux tmpfs "
        "mounted at /tmp or /dev/shm."
    )


def ram_venv_path(name):
    """Keep RAM environments in a private per-user directory."""
    if not name or name in (".", "..") or Path(name).name != name:
        raise VirtualenvException(
            "Expected a single directory name for the RAM virtualenv."
        )
    mount = _tmpfs_mount()
    root = mount / f"pipenv-{os.geteuid()}"
    dest = root / name
    try:
        root.mkdir(mode=0o700, exist_ok=True)
        info = root.lstat()
        if (
            not stat.S_ISDIR(info.st_mode)
            or info.st_uid != os.geteuid()
            or info.st_mode & 0o077
            or dest.is_symlink()
        ):
            raise VirtualenvException("Expected a private RAM virtualenv directory.")
    except OSError as exc:
        raise VirtualenvException(
            f"Cannot access RAM virtualenv directory: {exc}"
        ) from exc
    return dest


_MIB = 1024 * 1024
_LOW_SPACE = 256 * _MIB


def _memory_limits(proc, cgroups):
    """Yield available bytes from Linux and visible cgroup v2 ancestors."""
    with suppress(OSError, ValueError):
        for line in (proc / "meminfo").read_text().splitlines():
            if line.startswith("MemAvailable:"):
                yield "host memory", int(line.split()[1]) * 1024
                break

    # A container may expose only the root of its own cgroup hierarchy.
    group = cgroups
    with suppress(OSError):
        for line in (proc / "self/cgroup").read_text(errors="replace").splitlines():
            if line.startswith("0::/"):
                relative = line.removeprefix("0::/")
                if ".." not in Path(relative).parts and not relative.startswith("/"):
                    group = cgroups / relative
                break
    while True:
        with suppress(OSError, ValueError):
            limit = int((group / "memory.max").read_text())
            used = int((group / "memory.current").read_text())
            yield "cgroup memory", max(0, limit - used)
        if group == cgroups:
            break
        group = group.parent


def warn_if_low_memory(directory):
    """Give an advisory at creation, never change which venv is selected."""
    from pipenv.utils import err

    limits = list(_memory_limits(Path("/proc"), Path("/sys/fs/cgroup")))
    with suppress(OSError):
        limits.append(("tmpfs space", shutil.disk_usage(directory).free))
    if limits:
        resource, available = min(limits, key=lambda item: item[1])
        if available < _LOW_SPACE:
            err.print(
                f"Warning: only {available // _MIB} MiB of {resource} available. "
                "The RAM virtualenv may run out of space.",
                style="yellow",
            )
